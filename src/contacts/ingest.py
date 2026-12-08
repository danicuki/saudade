"""Index the whole mbox (every Gmail account's) into SQLite, in parallel.

The mbox stays the source of truth; this rebuilds the raw tables from scratch
and is safe to re-run. The new mailbox is written beside the old one (db.stage_raw)
and takes its place in one transaction at the end (db.swap_raw): until then every
reader keeps the previous mailbox, and an interrupted run leaves it whole.
meta 'ingest_state' is 'running' from the start until that swap, then 'done'.
Console output is aggregate numbers only.
"""

from __future__ import annotations

import mmap
import multiprocessing as mp
import time
from collections import Counter
from pathlib import Path

from . import db
from .mbox import GMAIL_FROM, parse_message, scan_boundaries
from .paths import MBOX

TASK_BYTES = 8 * 1024 * 1024  # messages are grouped into tasks of about this size

_mm: mmap.mmap | None = None
_langs: tuple[str, ...] | None = None


def _open(path: str, langs: tuple[str, ...] | None = None) -> None:
    global _mm, _langs
    f = open(path, "rb")
    _mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    _langs = langs


def _work(task: list[tuple[int, int]]) -> list[dict]:
    assert _mm is not None
    out = []
    for offset, length in task:
        raw = _mm[offset : offset + length]
        try:
            row = parse_message(raw, _langs)
        except Exception as exc:  # never let one broken message stop the run
            m = GMAIL_FROM.match(raw)
            row = {
                "gm_msgid": m.group(1).decode() if m else None,
                "size": length,
                "parse_error": type(exc).__name__,
            }
        row["mbox_offset"], row["mbox_length"] = offset, length
        out.append(row)
    return out


def _tasks(offsets: list[int], total: int) -> list[list[tuple[int, int]]]:
    tasks, current, current_bytes = [], [], 0
    for i, offset in enumerate(offsets):
        length = (offsets[i + 1] if i + 1 < len(offsets) else total) - offset
        current.append((offset, length))
        current_bytes += length
        if current_bytes >= TASK_BYTES:
            tasks.append(current)
            current, current_bytes = [], 0
    if current:
        tasks.append(current)
    return tasks


MESSAGE_COLUMNS = (
    "id gm_msgid gm_thrid message_id in_reply_to ts tz_min internal_ts subject list_id has_unsub "
    "precedence auto_submitted body body_new body_kind n_att size mbox_offset mbox_length mbox_file parse_error"
).split()
_INSERT_MESSAGE = (
    f"INSERT INTO messages{db.STAGED} ({', '.join(MESSAGE_COLUMNS)}) VALUES ({', '.join('?' * len(MESSAGE_COLUMNS))})"
)


def _archive_langs(langs: tuple[str, ...] | None = None) -> tuple[str, ...]:
    from . import lexicon

    return lexicon.langs("archive") if langs is None else tuple(langs)


def body_new_stale(con, langs: tuple[str, ...] | None = None) -> bool:
    """Whether `messages.body_new` was cut under different archive languages than `langs`."""
    from . import lexicon

    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "messages" not in tables:
        return False
    want = _archive_langs(langs)
    recorded = db.get_meta(con, "body_new_langs") if "meta" in tables else None
    if recorded is None:
        return want != lexicon.LANGS + lexicon.EXTRA
    return recorded != ",".join(want)


def recut_bodies(con, langs: tuple[str, ...] | None = None, *, force: bool = False) -> int:
    """Re-cut `messages.body_new` from the stored `messages.body` using `langs` (default:
    the archive's `data_languages`), without touching the mbox. No-op when already cut with
    the same languages unless `force=True`. Returns how many rows changed."""
    from .text import strip_quotes

    want = _archive_langs(langs)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "messages" not in tables:
        return 0
    if not force and not body_new_stale(con, want):
        return 0
    changed = 0
    last_id = -1
    while True:
        rows = con.execute(
            "SELECT id, body, body_new FROM messages WHERE id > ? AND body IS NOT NULL ORDER BY id LIMIT 2000",
            (last_id,),
        ).fetchall()
        if not rows:
            break
        last_id = rows[-1][0]
        updates = [(fresh, mid) for mid, body, old_new in rows if (fresh := strip_quotes(body, want)) != old_new]
        if updates:
            con.executemany("UPDATE messages SET body_new = ? WHERE id = ?", updates)
            changed += len(updates)
    if "meta" in tables:
        db.set_meta(con, "body_new_langs", ",".join(want))
    con.commit()
    return changed


def mboxes() -> list[Path]:
    """Every Gmail account's mbox: all-mail.mbox (the first account), then the other accounts'
    (`<conta>.mbox` beside it, from `contacts extract`), in name order."""
    others = sorted(p for p in MBOX.parent.glob("*.mbox") if p != MBOX) if MBOX.parent.exists() else []
    return ([MBOX] if MBOX.exists() else []) + others


def ingest(workers: int = 8) -> None:
    files = mboxes()
    if not files:
        raise SystemExit(f"{MBOX} não existe; rode `contacts extract` primeiro")
    started = time.monotonic()
    total = sum(f.stat().st_size for f in files)
    print(f"Procurando mensagens em {total / 2**30:.1f} GB ({len(files)} conta(s) do Gmail)...", flush=True)

    con = db.connect()  # WAL with synchronous=NORMAL: this file also holds the owner's decisions
    try:
        db.set_meta(con, "ingest_state", "running")
        db.stage_raw(con)  # commits

        address_ids: dict[str, int] = {}
        errors: Counter[str] = Counter()
        next_id = 1
        done_bytes, next_report = 0, 0.1
        staged = {table: table + db.STAGED for table in db.RAW_TABLES}
        # A message in two accounts (one wrote to the other, or both were copied) is one message:
        # the first account's copy stays, with the labels of every copy.
        earlier: dict[str, int] = {}
        repeated = 0

        langs = _archive_langs()
        for path in files:
            name = None if path == MBOX else path.name
            size = path.stat().st_size
            with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                offsets, ignored = scan_boundaries(mm)
            print(f"  {path.name}: {len(offsets):,} mensagens; {ignored:,} linhas 'From ' ignoradas "
                  f"({time.monotonic() - started:.0f}s)", flush=True)
            if not offsets:
                if len(files) == 1:
                    raise SystemExit("Nenhum separador de mensagem do Gmail encontrado; o formato é outro?")
                done_bytes += size
                continue
            here: dict[str, int] = {}
            with mp.Pool(workers, initializer=_open, initargs=(str(path), langs)) as pool:
                for rows in pool.imap(_work, _tasks(offsets, size)):
                    messages, new_addresses, links, labels, attachments, more_labels = [], [], [], [], [], []
                    for r in rows:
                        done_bytes += r["mbox_length"]
                        same = earlier.get(r.get("message_id") or "")
                        if same is not None:
                            repeated += 1
                            more_labels.extend((same, label, same, label) for label in r.get("labels", ()))
                            continue
                        mid, next_id = next_id, next_id + 1
                        if r.get("message_id"):
                            here.setdefault(r["message_id"], mid)
                        if r.get("parse_error"):
                            errors[r["parse_error"]] += 1
                        r["id"] = mid
                        r["mbox_file"] = name
                        r["n_att"] = len(r.get("attachments", ()))
                        messages.append(tuple(r.get(col) for col in MESSAGE_COLUMNS))
                        for role, addr_name, addr in r.get("addrs", ()):
                            aid = address_ids.get(addr)
                            if aid is None:
                                aid = address_ids[addr] = len(address_ids) + 1
                                new_addresses.append((aid, addr, addr.rsplit("@", 1)[1]))
                            links.append((mid, aid, role, addr_name or None))
                        labels.extend((mid, label) for label in r.get("labels", ()))
                        attachments.extend((mid, *att) for att in r.get("attachments", ()))
                    con.executemany(_INSERT_MESSAGE, messages)
                    con.executemany(f"INSERT INTO {staged['addresses']} VALUES (?, ?, ?)", new_addresses)
                    con.executemany(f"INSERT INTO {staged['message_addresses']} VALUES (?, ?, ?, ?)", links)
                    con.executemany(f"INSERT INTO {staged['message_labels']} VALUES (?, ?)", labels)
                    con.executemany(
                        f"INSERT INTO {staged['message_labels']} SELECT ?, ? WHERE NOT EXISTS (SELECT 1 FROM"
                        f" {staged['message_labels']} WHERE message_id = ? AND label = ?)", more_labels)
                    con.executemany(f"INSERT INTO {staged['attachments']} VALUES (?, ?, ?, ?)", attachments)
                    con.commit()
                    if done_bytes / total >= next_report:
                        print(
                            f"  {100 * done_bytes / total:3.0f}%  {next_id - 1:,} mensagens  "
                            f"{time.monotonic() - started:.0f}s",
                            flush=True,
                        )
                        next_report += 0.1
            for key, mid in here.items():
                earlier.setdefault(key, mid)
        if repeated:
            print(f"  {repeated:,} mensagem(ns) que já estavam em outra conta (contadas uma vez só)", flush=True)

        print("Criando índices...", flush=True)
        db.swap_raw(
            con,
            ingested_messages=next_id - 1,
            ingested_at=int(time.time()),
            ingest_state="done",
            body_new_langs=",".join(langs),
        )
        con.execute("PRAGMA optimize")
    finally:
        con.close()  # an interrupted run: the open batch rolls back, the old mailbox stays

    print(
        f"Pronto: {next_id - 1:,} mensagens, {len(address_ids):,} endereços distintos, "
        f"{sum(errors.values()):,} com erro de leitura, {time.monotonic() - started:.0f}s."
    )
    for kind, n in errors.most_common():
        print(f"  erro {kind}: {n:,}")
