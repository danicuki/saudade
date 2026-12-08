"""Embedding units across re-imports, on invented chats and mail only. The embedding
model is replaced by a stand-in that records what it was sent; nothing calls Ollama."""

import hashlib
import json
import sqlite3
from datetime import datetime, timezone

import numpy as np
import pytest

from contacts import db, embed, identity, paths, sources, topics


def ts(day: str, minute: int = 0) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()) + 60 * minute


def vector_of(text: str) -> np.ndarray:
    """What the stand-in model returns: the same vector for the same text, unit length."""
    rng = np.random.default_rng(int(hashlib.sha256(text.encode()).hexdigest()[:8], 16))
    v = rng.standard_normal(embed.DIM).astype(np.float32)
    return (v / np.linalg.norm(v)).astype(np.float16)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """An empty database on disk, the Telegram folder, and a model that records its input."""
    monkeypatch.setattr(db, "DATA", tmp_path / "data")
    monkeypatch.setattr(db, "DB", tmp_path / "data" / "contacts.db")
    monkeypatch.setattr(db, "SOURCES", tmp_path / "sources", raising=False)
    monkeypatch.setattr(sources, "SOURCES", tmp_path / "sources")
    monkeypatch.setattr(paths, "CONFIG", tmp_path / "data" / "config.json")
    (tmp_path / "sources" / "telegram").mkdir(parents=True)
    sent: list[str] = []
    monkeypatch.setattr(embed, "_embed", lambda texts: sent.extend(texts) or np.stack([vector_of(t) for t in texts]))
    con = db.connect()
    empty_mailbox(con)
    con.executescript("""
        CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER);
        INSERT INTO label_kinds VALUES ('Sent', 'sent', 0);
        INSERT INTO me(email, source, confirmed) VALUES ('eu@example.org', 'seed', 1);
    """)
    identity._derive(con)        # message_flags, empty for now
    con.close()
    return tmp_path, sent


def connect() -> sqlite3.Connection:
    return sqlite3.connect(db.DB)


def empty_mailbox(con) -> None:
    """Fresh raw mail tables, as an ingest leaves them before it fills them."""
    for table in ("messages", "addresses", "message_addresses", "message_labels", "attachments"):
        con.execute(f"DROP TABLE IF EXISTS {table}")
    con.executescript(db.RAW_SCHEMA)


def check_units(con) -> None:
    """Every unit points at a message or chat that exists, under the key of what it holds,
    with the flag of who wrote it, and its text hash is that of the text it stands for."""
    rows = con.execute("SELECT kind, key, message_id, thread_id, from_me, text_hash FROM units").fetchall()
    assert rows
    for kind, key, message_id, thread_id, from_me, text_hash in rows:
        if kind == "email":
            assert key == f"email:{message_id}"
            assert con.execute("SELECT from_me FROM message_flags WHERE message_id = ?", (message_id,)).fetchone() == (from_me,)
        else:
            assert key.startswith(f"chat:{thread_id}:") and from_me is None
            assert con.execute("SELECT 1 FROM chat_threads WHERE id = ?", (thread_id,)).fetchone()
        text = topics.unit_text(con, kind, key, message_id, thread_id)
        assert hashlib.sha256(text.encode()).hexdigest()[:16] == text_hash


# --- chats: a re-import renumbers the threads ------------------------------------------

def telegram_chat(peer: int, name: str, days: list[str]) -> dict:
    messages = []
    for day in days:
        messages += [
            {"id": len(messages) + 1, "type": "message", "date_unixtime": str(ts(day, 1)), "from_id": peer,
             "text": f"Oi, aqui é {name}. Sobre o projeto da horta comunitária, consegui as sementes no dia {day}."},
            {"id": len(messages) + 2, "type": "message", "date_unixtime": str(ts(day, 2)), "from_id": 1,
             "text": f"Que ótimo, {name}! Passo aí para buscar e a gente planta junto no fim de semana."},
        ]
    return {"id": peer, "name": name, "type": "personal_chat", "messages": messages}


def import_telegram(root, *chats) -> None:
    export = {"personal_information": {"user_id": 1}, "contacts": {"list": []}, "chats": {"list": list(chats)}}
    (root / "sources" / "telegram" / "result.json").write_text(json.dumps(export))
    con = db.connect()
    sources.import_telegram(con)
    con.close()


def peers_by_hash(con) -> dict[str, str]:
    return dict(con.execute("SELECT u.text_hash, t.ext_id FROM units u JOIN chat_threads t ON t.id = u.thread_id"))


def test_a_reimport_with_a_new_chat_first_reuses_every_vector(world):
    root, sent = world
    ana = telegram_chat(501, "Ana Teste", ["2024-03-01", "2024-03-02"])
    beto = telegram_chat(502, "Beto Teste", ["2024-04-01", "2024-04-02", "2024-04-03"])
    import_telegram(root, ana, beto)
    embed.embed()
    assert len(sent) == 5
    con = connect()
    before = peers_by_hash(con)
    vectors = dict(con.execute("SELECT text_hash, vector FROM units"))
    con.close()

    # A new export lists a new chat first: Ana's chat takes Beto's old number, Beto a new one.
    sent.clear()
    caio = telegram_chat(503, "Caio Teste", ["2024-05-01"])
    import_telegram(root, caio, ana, beto)
    embed.embed()
    assert sent == [embed._clip(f"CONTATO: {caio['messages'][0]['text']}\nEU: {caio['messages'][1]['text']}")]
    con = connect()
    assert con.execute("SELECT COUNT(*) FROM units").fetchone()[0] == 6
    after = peers_by_hash(con)
    assert {h: after[h] for h in before} == before          # each day still with the person who wrote it
    assert all(dict(con.execute("SELECT text_hash, vector FROM units"))[h] == v for h, v in vectors.items())
    check_units(con)
    con.close()

    sent.clear()
    import_telegram(root, caio, ana, beto)                   # the same export again: nothing to do
    embed.embed()
    assert sent == []
    con = connect()
    assert con.execute("SELECT COUNT(*) FROM units").fetchone()[0] == 6
    con.close()


# --- mail: a re-ingest renumbers the messages ---------------------------------------------

ADDRESSES = {"eu@example.org": 1, "eu.antigo@example.org": 2, "ana@example.com": 3}


def ingest(mails: list[tuple[str, str, str, str]]) -> None:
    """Rebuild the raw mail tables as `contacts ingest` does: ids in mailbox order.
    Each mail: (day, sender, recipient, body)."""
    con = db.connect()
    empty_mailbox(con)
    con.executemany("INSERT INTO addresses VALUES (?, ?, ?)",
                    [(i, e, e.split("@")[1]) for e, i in ADDRESSES.items()])
    for mid, (day, sender, to, body) in enumerate(mails, start=1):
        con.execute("INSERT INTO messages(id, gm_msgid, ts, subject, body, body_new) VALUES (?, ?, ?, 'Livro', ?, ?)",
                    (mid, f"g{day}{sender}", ts(day), body, body))
        con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, NULL)",
                        [(mid, ADDRESSES[sender], "from"), (mid, ADDRESSES[to], "to")])
    identity._derive(con)
    con.close()


MAILS = [
    ("2023-01-10", "ana@example.com", "eu@example.org", "Terminei o capítulo sobre bibliotecas públicas, segue anexo."),
    ("2023-01-11", "eu@example.org", "ana@example.com", "Li o capítulo, ficou ótimo. Só revisaria a parte das escolas."),
    ("2023-02-01", "eu.antigo@example.org", "eu@example.org", "Lembrete: rever o orçamento do livro com a editora."),
]


def test_a_reingest_with_a_mail_first_reuses_vectors_and_fixes_who_wrote(world):
    _, sent = world
    ingest(MAILS)
    embed.embed()
    assert len(sent) == 3
    con = connect()
    assert con.execute("SELECT key, from_me FROM units ORDER BY key").fetchall() == [
        ("email:1", 0), ("email:2", 1), ("email:3", 0)]
    con.close()

    # A message older than all the others shows up: every id moves by one, and 'email:1'
    # is now the owner's own mail (it was Ana's).
    sent.clear()
    new = ("2022-12-20", "eu@example.org", "ana@example.com", "Ana, topa escrever um livro sobre leitura comigo?")
    ingest([new, *MAILS])
    embed.embed()
    assert sent == [embed._clip(f"Livro\n{new[3]}")]
    con = connect()
    assert con.execute("SELECT key, from_me FROM units ORDER BY key").fetchall() == [
        ("email:1", 1), ("email:2", 0), ("email:3", 1), ("email:4", 0)]
    check_units(con)
    con.close()


def test_a_flag_that_changes_without_the_text_needs_no_model(world):
    _, sent = world
    ingest(MAILS)
    embed.embed()
    sent.clear()
    # The owner confirms his old address: the reminder he sent himself is now his own mail.
    con = connect()
    con.execute("INSERT INTO me(email, source, confirmed) VALUES ('eu.antigo@example.org', 'seed', 1)")
    identity._derive(con)
    con.close()
    embed.embed()
    assert sent == []
    con = connect()
    assert con.execute("SELECT from_me FROM units WHERE key = 'email:3'").fetchone() == (1,)
    check_units(con)
    con.close()
