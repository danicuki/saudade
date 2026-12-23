"""Tests for `contacts.text_index`: FTS5 trigram search index, folding, query escaping,
chunked building, incremental sync, triggers, stamps, and fallback to LIKE when missing,
incomplete, dirty, or unsupported. All data is invented.
"""

from __future__ import annotations

import sqlite3
import unicodedata
from datetime import datetime, timezone

import pytest

from contacts import db, identity, ingest, text_index
from contacts.web import messages_api


def utc_ts(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp())


@pytest.fixture
def idx_con(tmp_path):
    """Synthetic database with chat threads and personal + non-personal emails."""
    path = tmp_path / "text_index_test.db"
    con = sqlite3.connect(path)
    for schema in (
        db.RAW_SCHEMA,
        db.RAW_INDEXES,
        db.CURATED_SCHEMA,
        db.CARD_SCHEMA,
        db.CHAT_SCHEMA,
        db.SOCIAL_SCHEMA,
        db.REGISTRY_SCHEMA,
        db.PEOPLE_SCHEMA,
        identity._DERIVED_SCHEMA,
    ):
        con.executescript(schema)

    con.execute("INSERT INTO me(email, source, n_sent, confirmed) VALUES ('alex@owner.example', 'seed', 10, 1)")
    con.executemany(
        "INSERT INTO addresses(id, email, domain) VALUES (?, ?, ?)",
        [
            (1, "alex@owner.example", "owner.example"),
            (2, "joao@mail.example", "mail.example"),
            (3, "lista@boletim.example", "boletim.example"),
        ],
    )
    con.executemany(
        "INSERT INTO identities(id, kind, value) VALUES (?, ?, ?)",
        [
            (1, "email", "alex@owner.example"),
            (2, "email", "joao@mail.example"),
            (3, "phone", "+5511912340001"),
        ],
    )
    con.executemany(
        "INSERT INTO people(id, uid, name, is_me, in_agenda, kind) VALUES (?, ?, ?, ?, ?, 'pessoa')",
        [
            (1, "u_owner", "Alex Prado", 1, 0),
            (2, "u_joao", "João Valente", 0, 1),
        ],
    )
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(1, 1), (2, 2), (2, 3)])

    con.executemany(
        "INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (?, ?, ?, ?, ?)",
        [
            (10, "whatsapp", "wa-joao", None, 0),
            (20, "signal", "sig-joao", None, 0),
        ],
    )
    con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(10, 3), (20, 3)])
    con.executemany(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)",
        [
            (1, 10, utc_ts(2025, 3, 10, 9), 3, 0, "text", "Oi Alex, o João já chegou em São Paulo!"),
            (2, 10, utc_ts(2025, 3, 10, 9, 5), None, 1, "text", "Ótimo, levo o relatório de coração aberto."),
            (3, 10, utc_ts(2025, 3, 10, 9, 6), 3, 0, "media", None),
            (4, 20, utc_ts(2025, 4, 2, 15), 3, 0, "text", 'Código "A*B" - item:42 AND NOT rascunho'),
        ],
    )

    # Personal email #100 + bulk email #101 (must never enter email_text_fts)
    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                100,
                "g100",
                "th_joao",
                "<m100@mail.example>",
                utc_ts(2025, 5, 1, 11),
                "Revisão com João em Florianópolis",
                "Segue a versão final da apresentação.\n\n> trecho_apenas_citado_antigo",
                "Segue a versão final da apresentação.",
            ),
            (
                101,
                "g101",
                "th_bulk",
                "<m101@boletim.example>",
                utc_ts(2025, 5, 2, 8),
                "Promoção exclusiva",
                "Oferta imperdível de disquete raro",
                "Oferta imperdível de disquete raro",
            ),
        ],
    )
    con.executemany(
        "INSERT INTO message_flags(message_id, from_me, is_sent, is_draft, is_spam, is_trash, is_chat, is_bulk, n_rcpt)"
        " VALUES (?, ?, ?, 0, 0, 0, 0, ?, ?)",
        [
            (100, 0, 0, 0, 0),
            (101, 0, 0, 1, 0),  # bulk
        ],
    )
    con.executemany(
        "INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, ?, ?)",
        [
            (100, 2, "from", "João Valente"),
            (100, 1, "to", "Alex Prado"),
            (101, 3, "from", "Boletim"),
            (101, 1, "to", "Alex Prado"),
        ],
    )
    con.commit()
    try:
        yield con
    finally:
        con.close()


def test_sqlite_trigram_diacritics_supported():
    assert sqlite3.sqlite_version_info >= (3, 45, 0)
    assert text_index.supported() is True


def test_folding_span_mapping_and_fts_phrase_escaping():
    assert text_index.fold_text("João em São Paulo — AÇÃO!") == "joao em sao paulo — acao!"
    nfd = unicodedata.normalize("NFD", "Oi João, tudo ótimo?")
    assert text_index.fold_text(nfd) == "oi joao, tudo otimo?"

    # Span mapping keeps combining accents attached to their base character in NFD strings
    span_full = text_index.find_folded(nfd, "joao")
    assert span_full is not None and nfd[span_full[0] : span_full[1]] == unicodedata.normalize("NFD", "João")
    span_prefix = text_index.find_folded(nfd, "joa")
    assert span_prefix is not None and nfd[span_prefix[0] : span_prefix[1]] == unicodedata.normalize("NFD", "Joã")

    # Emoji / non-BMP characters before accented match keep exact indices
    with_emoji = "😀 Olá Conceição!"
    sp = text_index.find_folded(with_emoji, "conceicao")
    assert sp is not None and with_emoji[sp[0] : sp[1]] == "Conceição"

    # Fewer than 3 folded characters (including 3-codepoint NFD "a\u0303b" -> 2 base chars) return None
    assert text_index.fts_phrase("") is None
    assert text_index.fts_phrase("oi") is None
    assert text_index.fts_phrase("lá") is None
    assert text_index.fts_phrase(unicodedata.normalize("NFD", "ãb")) is None
    assert text_index.fts_phrase("abc\x00def") is None

    # Plain-text FTS metacharacters become safe literal phrases
    assert text_index.fts_phrase('disse "sim"') == '"disse ""sim"""'
    assert text_index.fts_phrase('"""') == '""""""""'
    assert text_index.fts_phrase("foo:bar - baz* AND OR NOT (x)") == '"foo:bar - baz* AND OR NOT (x)"'


def test_chunked_build_and_outer_transaction_safety(idx_con):
    assert not text_index.chat_ready(idx_con)
    assert not text_index.email_ready(idx_con)

    # Chunked build with tiny batch_size=1 exercises multi-batch commits and 'optimize'
    info = text_index.sync(idx_con, batch_size=1)
    assert info["supported"] is True
    assert info["chat_mode"] == "rebuild" and info["chat_rows"] == 3  # row 3 has text=NULL
    assert info["email_mode"] == "rebuild" and info["email_rows"] == 1  # bulk row 101 excluded
    assert text_index.chat_ready(idx_con)
    assert text_index.email_ready(idx_con)

    # Second call with no mutations is an O(1) no-op
    noop = text_index.sync(idx_con)
    assert noop["chat_mode"] == "noop" and noop["email_mode"] == "noop"

    # Running sync inside an open caller transaction must NOT commit or break rollback!
    idx_con.execute("BEGIN")
    idx_con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text)"
        " VALUES (99, 10, ?, 3, 0, 'text', 'Mensagem provisória de transação')",
        (utc_ts(2025, 6, 1),),
    )
    assert idx_con.in_transaction
    text_index.sync(idx_con, batch_size=1)
    assert idx_con.in_transaction  # never called executescript or committed behind caller's back!
    assert messages_api.list_threads(idx_con, q="provisoria")["total"] == 1
    idx_con.rollback()
    assert messages_api.list_threads(idx_con, q="provisoria")["total"] == 0
    assert text_index.chat_ready(idx_con)


def test_never_stale_on_insert_delete_update_and_reimport(idx_con):
    text_index.sync(idx_con)
    assert messages_api.list_threads(idx_con, q="joao")["total"] == 2  # wa chat + personal email

    # 1. INSERT chat message: immediately marks dirty -> falls back to LIKE (never misses new row),
    #    then incremental sync makes unaccented query match accented new row via FTS5.
    idx_con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text)"
        " VALUES (50, 20, ?, 3, 0, 'text', 'Comprei maçã orgânica na feira')",
        (utc_ts(2025, 7, 1),),
    )
    idx_con.commit()
    assert not text_index.chat_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="feira")["total"] == 1  # LIKE sees it right away
    inc1 = text_index.sync(idx_con)
    assert inc1["chat_mode"] == "incremental" and inc1["chat_rows"] == 1
    assert text_index.chat_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="maca organica")["total"] == 1

    # 2. UPDATE chat message text: old text vanishes immediately (never stale!), new text matches
    idx_con.execute("UPDATE chat_messages SET text = 'Troquei por pêssego fresco' WHERE id = 50")
    idx_con.commit()
    assert not text_index.chat_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="feira")["total"] == 0
    assert messages_api.list_threads(idx_con, q="fresco")["total"] == 1
    inc2 = text_index.sync(idx_con)
    assert inc2["chat_mode"] == "incremental"
    assert messages_api.list_threads(idx_con, q="maca organica")["total"] == 0
    assert messages_api.list_threads(idx_con, q="pessego")["total"] == 1

    # 3. DELETE chat message: deleted row never appears before or after sync
    idx_con.execute("DELETE FROM chat_messages WHERE id = 50")
    idx_con.commit()
    assert not text_index.chat_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="pêssego")["total"] == 0
    text_index.sync(idx_con)
    assert text_index.chat_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="pessego")["total"] == 0

    # 4. Re-import a chat source (`db.clear_chats` + new thread and message IDs)
    idx_con.execute("BEGIN")
    db.clear_chats(idx_con, "whatsapp")
    cur = idx_con.execute(
        "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 'wa-joao-2', NULL, 0)"
    )
    new_tid = cur.lastrowid
    idx_con.execute("INSERT INTO chat_members VALUES (?, 3)", (new_tid,))
    idx_con.execute(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text)"
        " VALUES (?, ?, 3, 0, 'text', 'Conversa reimportada de Niterói')",
        (new_tid, utc_ts(2025, 8, 1)),
    )
    idx_con.commit()
    assert not text_index.chat_ready(idx_con)
    # Old WhatsApp text ("relatório de coração") must not come back before or after sync
    assert messages_api.list_threads(idx_con, q="relatório")["total"] == 0
    text_index.sync(idx_con)
    assert text_index.chat_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="coracao")["total"] == 0
    assert messages_api.list_threads(idx_con, q="niteroi")["threads"][0]["id"] == f"chat:{new_tid}"


def test_email_mutations_flags_recut_and_swap_raw(idx_con):
    text_index.sync(idx_con)
    assert messages_api.list_threads(idx_con, q="florianopolis")["total"] == 1
    assert messages_api.list_threads(idx_con, q="disquete")["total"] == 0  # only in bulk #101

    # 1. Reclassifying #101 from bulk to personal brings it into email_text_fts after sync
    idx_con.execute("UPDATE message_flags SET is_bulk = 0 WHERE message_id = 101")
    idx_con.commit()
    assert not text_index.email_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="disquete")["total"] == 1  # LIKE immediately sees it
    inc = text_index.sync(idx_con)
    assert inc["email_mode"] == "incremental"
    assert messages_api.list_threads(idx_con, q="imperdivel")["total"] == 1

    # Flipping #101 back to spam removes it immediately and after sync
    idx_con.execute("UPDATE message_flags SET is_spam = 1 WHERE message_id = 101")
    idx_con.commit()
    assert messages_api.list_threads(idx_con, q="disquete")["total"] == 0
    text_index.sync(idx_con)
    assert messages_api.list_threads(idx_con, q="imperdivel")["total"] == 0

    # 2. Updating body_new via `ingest.recut_bodies` updates email_text_fts automatically
    idx_con.execute(
        "UPDATE messages SET body = 'Texto recortado com êxito\n\nOn May 1 wrote:\n> apresentação' WHERE id = 100"
    )
    idx_con.commit()
    changed = ingest.recut_bodies(idx_con, ("en",), force=True)
    assert changed == 1
    assert text_index.email_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="apresentacao")["total"] == 0
    assert messages_api.list_threads(idx_con, q="exito")["total"] == 1

    # 3. `db.swap_raw` drops `messages` (and its triggers) and advances `ingested_at`:
    #    email_ready immediately becomes False until `identified_at` catches up and sync runs.
    db.stage_raw(idx_con)
    idx_con.execute(
        "INSERT INTO messages_new(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
        " VALUES (1, 'g_new', 'th_new', '<n1@mail.example>', ?, 'Novo ciclo em Belém', 'Olá', 'Olá')",
        (utc_ts(2026, 1, 10),),
    )
    idx_con.execute("INSERT INTO addresses_new VALUES (1, 'alex@owner.example', 'owner.example')")
    idx_con.execute("INSERT INTO addresses_new VALUES (2, 'joao@mail.example', 'mail.example')")
    idx_con.executemany(
        "INSERT INTO message_addresses_new VALUES (?, ?, ?, ?)",
        [(1, 2, "from", "João Valente"), (1, 1, "to", "Alex Prado")],
    )
    db.swap_raw(idx_con, ingested_at=500, ingest_state="done")
    assert not text_index.email_ready(idx_con)

    # Identify updates message_flags and identified_at=500, then sync rebuilds email_text_fts
    idx_con.execute("DELETE FROM message_flags")
    idx_con.execute("INSERT INTO message_flags VALUES (1, 0, 0, 0, 0, 0, 0, 0, 0)")
    db.set_meta(idx_con, "identified_at", 500)
    idx_con.commit()
    rebuilt = text_index.sync(idx_con, chat=False, email=True)
    assert rebuilt["email_mode"] == "rebuild" and rebuilt["email_rows"] == 1
    assert text_index.email_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="belem")["total"] == 1
    assert messages_api.list_threads(idx_con, q="florianopolis")["total"] == 0


def test_fallback_when_incomplete_missing_or_unsupported(idx_con, monkeypatch):
    # 1. Unsupported SQLite build -> sync is a clean no-op and searches fall back to LIKE
    monkeypatch.setattr(text_index, "supported", lambda: False)
    res_skip = text_index.sync(idx_con)
    assert res_skip["supported"] is False
    assert not text_index.chat_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="São Paulo")["total"] == 1
    monkeypatch.undo()

    # 2. Build normally, then simulate an interrupted/incomplete build (`building` stamp)
    text_index.sync(idx_con)
    assert text_index.chat_ready(idx_con)
    db.set_meta(idx_con, text_index.META_CHAT, text_index.STAMP_BUILDING)
    idx_con.commit()
    assert not text_index.chat_ready(idx_con)
    assert messages_api.list_threads(idx_con, q="São Paulo")["total"] == 1
    assert messages_api.get_thread(idx_con, "chat:10", q="São Paulo")["total_matches"] == 1


def test_another_process_writing_during_the_build_does_not_break_it(idx_con):
    path = idx_con.execute("PRAGMA database_list").fetchone()[2]
    idx_con.commit()
    idx_con.execute("PRAGMA journal_mode = WAL")
    other = sqlite3.connect(path, timeout=0, isolation_level=None)
    other.execute("CREATE TABLE elsewhere(n)")
    tried = []

    def meanwhile(sql):     # another program tries to write right before each batch is written
        if sql.lstrip().startswith("INSERT INTO") and "_text_fts" in sql:
            try:
                other.execute("INSERT INTO elsewhere VALUES (1)")
                tried.append("wrote")
            except sqlite3.OperationalError:
                tried.append("waits")

    idx_con.set_trace_callback(meanwhile)
    out = text_index.sync(idx_con, batch_size=1)
    idx_con.set_trace_callback(None)
    assert tried and out["chat_rows"] and out["email_rows"]
    assert text_index.is_present(idx_con)
    other.close()
