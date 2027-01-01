"""Turn the whole correspondence into vectors with a local embedding model.

Every personal email and every day of a one-to-one chat becomes one "unit" with
a vector. Unlike the language model, which only reads a sample, this covers
everything, and it is the base for classifiers, topics and later for matching
new writing to people.

The model is nomic-embed-text (v1.5), served by the local Ollama, with its
"clustering: " task prefix on both sides (archive and new writing). On the invented
benchmark (36 people, 24 articles) it ranks the right people far better than the Jina
v5 classification variant used before (MAP 0.69 vs 0.54), which it replaced. The vectors carry the model they came from (`SPACE`, kept in meta):
a different model or prefix empties them all and the next run embeds everything again,
and topics refits its clusters, since vectors of two models cannot be compared.

Units are keyed by message and chat thread ids, which a re-import renumbers. Every run
therefore drops the units nothing produces any more, refreshes the metadata of the ones
that stay, and gives a text that comes back under a new key the vector it already had:
an unchanged re-import costs no model call.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import db, i18n, interactions, markers, ollama

OLLAMA = "http://127.0.0.1:11434/api/embed"
MODEL = "nomic-embed-text:latest"
PREFIX = "clustering: "        # for the archive
QUERY_PREFIX = "clustering: "  # for a new piece of writing matched against it (same task: symmetric)
DIM = 768                      # the model's full width
SPACE = f"{MODEL}|{PREFIX}|{DIM}"
UNIT_CHARS = 1200
MIN_CHARS = 30
BATCH = 32
WORKERS = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS units (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,           -- email | chat_day
    key TEXT NOT NULL UNIQUE,     -- "email:<message id>" or "chat:<thread id>:<day>"
    message_id INTEGER,
    thread_id INTEGER,
    ts INTEGER,
    from_me INTEGER,              -- email: who wrote it; chat_day: NULL (both sides)
    n_chars INTEGER,
    text_hash TEXT NOT NULL,
    vector BLOB                   -- float16[DIM], unit length; NULL until embedded (by the model in meta embed_space)
);
CREATE INDEX IF NOT EXISTS idx_units_message ON units(message_id);
CREATE INDEX IF NOT EXISTS idx_units_thread ON units(thread_id);
-- How many wait for a vector, without walking over all the vectors.
CREATE INDEX IF NOT EXISTS idx_units_waiting ON units(id) WHERE vector IS NULL;
"""


def _clip(text: str) -> str:
    return " ".join(text.split())[:UNIT_CHARS]


def email_units(con):
    """Personal email: what the owner wrote to small groups, and what people wrote."""
    for mid, ts, from_me, subject, body in con.execute(
        """
        SELECT m.id, m.ts, f.from_me, m.subject, m.body_new
        FROM messages m JOIN message_flags f ON f.message_id = m.id
        WHERE f.is_spam = 0 AND f.is_draft = 0 AND m.body_new IS NOT NULL
          AND ((f.from_me = 1 AND f.n_rcpt <= 5) OR (f.from_me = 0 AND f.is_bulk = 0))
        """
    ):
        text = _clip(f"{subject or ''}\n{body}")
        if len(text) >= MIN_CHARS:
            yield ("email", f"email:{mid}", mid, None, ts, from_me, text)


def chat_units(con):
    """One unit per day of each one-to-one conversation, both sides together, with what was
    said in transcribed voice messages."""
    lines: list[str] = []
    key = None
    first_ts = None
    said = interactions.said_sql(con, mark=False)
    rows = con.execute(
        f"""
        SELECT t.id, date(m.ts, 'unixepoch'), m.ts, m.from_me, {said} AS said
        FROM chat_threads t JOIN chat_messages m ON m.thread_id = t.id
        WHERE t.is_group = 0 AND said IS NOT NULL AND m.ts IS NOT NULL
        ORDER BY t.id, m.ts
        """
    )
    for thread, day, ts, from_me, text in [*rows, (None, None, None, None, None)]:
        if (thread, day) != key:
            if lines:
                joined = _clip("\n".join(lines))
                if len(joined) >= MIN_CHARS:
                    yield ("chat_day", f"chat:{key[0]}:{key[1]}", None, key[0], first_ts, None, joined)
            lines, key, first_ts = [], (thread, day), ts
        if thread is not None:
            lines.append(f"{markers.who(from_me)}: {text}")


def _embed(texts: list[str]) -> np.ndarray:
    body = json.dumps({"model": MODEL, "input": [PREFIX + t for t in texts], "truncate": True}).encode()
    request = urllib.request.Request(OLLAMA, body, {"Content-Type": "application/json"})
    with ollama.urlopen(request, timeout=900) as response:
        vectors = np.asarray(json.load(response)["embeddings"], dtype=np.float32)[:, :DIM]
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True) + 1e-9
    return vectors.astype(np.float16)


def ensure_space(con) -> bool:
    """Empty every vector made by another model or prefix. True when it did."""
    if db.get_meta(con, "embed_space") == SPACE:
        return False
    had = con.execute("SELECT COUNT(*) FROM units WHERE vector IS NOT NULL").fetchone()[0]
    con.execute("UPDATE units SET vector = NULL WHERE vector IS NOT NULL")
    db.set_meta(con, "embed_space", SPACE)
    con.commit()
    if had:
        print(i18n.t("Modelo de vetores trocado ({model}): os {had} vetores antigos serão refeitos.",
                     model=MODEL, had=i18n.fmt_num(had)), flush=True)
    return bool(had)


UPSERT = (
    "INSERT INTO units(kind, key, message_id, thread_id, ts, from_me, n_chars, text_hash, vector)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT(key) DO UPDATE SET kind = excluded.kind, message_id = excluded.message_id,"
    " thread_id = excluded.thread_id, ts = excluded.ts, from_me = excluded.from_me,"
    " n_chars = excluded.n_chars, text_hash = excluded.text_hash, vector = excluded.vector"
)


def embed(limit: int | None = None) -> None:
    ollama.check_local(MODEL)
    con = db.connect()
    con.executescript(SCHEMA)
    ensure_space(con)
    # key -> (kind, message_id, thread_id, ts, from_me, text_hash, has a vector)
    stored = {row[0]: row[1:] for row in con.execute(
        "SELECT key, kind, message_id, thread_id, ts, from_me, text_hash, vector IS NOT NULL FROM units")}
    todo, refresh = [], []
    total = 0
    produced: set[str] = set()
    for kind, key, message_id, thread_id, ts, from_me, text in itertools.chain(email_units(con), chat_units(con)):
        total += 1
        produced.add(key)
        digest = hashlib.sha256(text.encode()).hexdigest()[:16]
        old = stored.get(key)
        if old and old[6] and old[5] == digest:
            # Same text, but who wrote it may have changed (the owner confirmed one more
            # address of his, and the flags were derived again): keep the vector, fix the rest.
            if old[:5] != (kind, message_id, thread_id, ts, from_me):
                refresh.append((kind, message_id, thread_id, ts, from_me, key))
        else:
            todo.append((kind, key, message_id, thread_id, ts, from_me, len(text), digest, text))
    # A re-import renumbers chat threads and a re-ingest renumbers messages, so the same text
    # comes back under a new key while its vector sits under the old one (about to be dropped)
    # or under another unit with the same text. Copy it instead of asking the model again.
    with_vector = dict(con.execute("SELECT text_hash, id FROM units WHERE vector IS NOT NULL"))
    reused, rest = [], []
    for unit in todo:
        if (source := with_vector.get(unit[7])) is None:
            rest.append(unit)
        else:
            vector = con.execute("SELECT vector FROM units WHERE id = ?", (source,)).fetchone()[0]
            reused.append((*unit[:8], vector))
    todo = rest
    # A message or chat that is gone (a re-import renumbers threads, a source dropped a
    # thread) must not keep a vector in the topics: drop units nothing produces any more.
    gone = [(k,) for k in stored if k not in produced]
    con.executemany("DELETE FROM units WHERE key = ?", gone)
    con.executemany("UPDATE units SET kind = ?, message_id = ?, thread_id = ?, ts = ?, from_me = ? WHERE key = ?",
                    refresh)
    con.executemany(UPSERT, reused)
    con.commit()
    if gone:
        print(i18n.t("{n} unidades de mensagens que não existem mais foram apagadas.",
                     n=i18n.fmt_num(len(gone))), flush=True)
    if reused:
        print(i18n.t(
            "{n} unidades com um texto igual a outro já vetorizado (em geral, mensagens "
            "reimportadas com outro número) reaproveitaram o vetor, sem chamar o modelo.",
            n=i18n.fmt_num(len(reused)),
        ), flush=True)
    # Newest first: recent relationships become usable early if the run is interrupted.
    todo.sort(key=lambda u: -(u[4] or 0))
    if limit:
        todo = todo[:limit]
    print(i18n.t("{total} unidades (e-mails pessoais e dias de conversa); {todo} a vetorizar.",
                 total=i18n.fmt_num(total), todo=i18n.fmt_num(len(todo))), flush=True)
    if not todo:
        con.close()
        return

    started = time.monotonic()
    done = 0
    batches = [todo[i : i + BATCH] for i in range(0, len(todo), BATCH)]
    next_report = 0.05
    with ollama.logged_step("embed", con), ThreadPoolExecutor(WORKERS) as pool:
        for batch, vectors in zip(batches, pool.map(lambda b: _embed([u[8] for u in b]), batches)):
            con.executemany(UPSERT, [(*u[:8], v.tobytes()) for u, v in zip(batch, vectors)])
            con.commit()
            done += len(batch)
            if done / len(todo) >= next_report:
                rate = done / (time.monotonic() - started)
                print("  " + i18n.t(
                    "{pct}%  {done} unidades  {rate}/s  faltam ~{mins} min",
                    pct=f"{100 * done / len(todo):3.0f}",
                    done=i18n.fmt_num(done),
                    rate=f"{rate:.0f}",
                    mins=f"{(len(todo) - done) / rate / 60:.0f}",
                ), flush=True)
                next_report += 0.05
    con.close()
    print(i18n.t("Pronto: {done} unidades vetorizadas em {mins} min.",
                 done=i18n.fmt_num(done), mins=f"{(time.monotonic() - started) / 60:.0f}"))


def load(con, where: str = "1", args: tuple = ()) -> tuple[np.ndarray, np.ndarray]:
    """-> (unit ids, float32 matrix) for the units matching `where`."""
    ids, blobs = [], []
    for uid, blob in con.execute(f"SELECT id, vector FROM units WHERE vector IS NOT NULL AND {where}", args):
        ids.append(uid)
        blobs.append(blob)
    matrix = np.frombuffer(b"".join(blobs), dtype=np.float16).reshape(len(ids), DIM).astype(np.float32)
    return np.asarray(ids), matrix
