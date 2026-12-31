"""What was said in a transcribed voice message is read like typed text: by the snippets behind
roles and stories, the reader's blocks, the topic units, and the group sample of a story.

All names, numbers, and messages here are invented.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone

import pytest

from contacts import classify, db, embed, interactions, markers, story, story_notes, topics, voice

DAY = "2024-05-10"
SAID = "a oficina de cerâmica da Vila Imaginária ficou para sábado de manhã, leva o avental azul"


def _ts(day: str, hour: int = 12) -> int:
    return int(datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=timezone.utc).timestamp())


def _archive(with_voice_tables: bool = True) -> sqlite3.Connection:
    """Zuleica Fictícia (person 2) in a one-to-one chat (thread 1) and in a group (thread 2)."""
    con = sqlite3.connect(":memory:")
    con.executescript(db.RAW_SCHEMA + db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.REGISTRY_SCHEMA
                      + db.CARD_SCHEMA + db.PEOPLE_SCHEMA
                      + "CREATE TABLE IF NOT EXISTS message_flags (message_id INTEGER PRIMARY KEY, from_me INTEGER,"
                        " is_bulk INTEGER, is_spam INTEGER, is_draft INTEGER, n_rcpt INTEGER);")
    if with_voice_tables:
        voice.ensure_schema(con)
    else:
        con.executescript("DROP TABLE IF EXISTS chat_media; DROP TABLE IF EXISTS voice_transcripts;")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (2, 'pzuleica', 'Zuleica Fictícia', 0, 'pessoa')")
    con.execute("INSERT INTO identities VALUES (20, 'phone', '+5500000000020')")
    con.execute("INSERT INTO person_identities VALUES (2, 20)")
    for tid, group in ((1, 0), (2, 1)):
        con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (?, 'whatsapp', ?, ?, ?)",
                    (tid, f"conversa-{tid}", "Oleiros de Mentira" if group else None, group))
        con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (?, 20)", (tid,))
    return con


def _message(con, mid: int, text: str | None, *, thread: int = 1, from_me: int = 0, hour: int = 12, kind: str = "text"):
    con.execute("INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, thread, _ts(DAY, hour), None if from_me else 20, from_me, kind, text))


def _voice(con, mid: int, said: str | None, **where):
    _message(con, mid, where.pop("text", None), kind="voice", **where)
    sha = hashlib.sha256(str(mid).encode()).hexdigest()
    con.execute("INSERT INTO chat_media(message_id, kind, sha256, seconds) VALUES (?, 'voice', ?, 9)", (mid, sha))
    if said is not None:
        con.execute("INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
                    " VALUES (?, ?, 'pt', 'x', 'y', 9, 1)", (sha, said))


def test_snippets_and_reader_blocks_carry_what_was_said_in_a_voice_message():
    con = _archive()
    _message(con, 1, "oi, vou te mandar um áudio", hour=9)
    _voice(con, 2, SAID, hour=10)
    _voice(con, 3, "combinado, levo sim", from_me=1, hour=11)
    want = [f"[{DAY} whatsapp] CONTATO: oi, vou te mandar um áudio / {markers.TRANSCRIBED} {SAID}",
            f"[{DAY} whatsapp] EU: {markers.TRANSCRIBED} combinado, levo sim"]
    assert [text for _, text in classify.snippets(con, 2)] == want
    assert [text for _, text in story_notes._chat_only_snippets(con, 2)] == want


@pytest.mark.parametrize("said", [None, "", "   "])
def test_a_voice_message_without_words_adds_nothing(said):
    con = _archive()
    _message(con, 1, "só isto foi escrito", hour=9)
    before = classify.snippets(con, 2)
    _voice(con, 2, said, hour=10)
    assert classify.snippets(con, 2) == before
    assert [u[-1] for u in embed.chat_units(con)] == []      # too short for a topic, as before


def test_text_and_speech_of_one_message_come_together_once():
    con = _archive()
    _voice(con, 1, "o recado falado", text="legenda escrita")
    said = con.execute(f"SELECT {interactions.said_sql(con)} FROM chat_messages m").fetchall()
    assert said == [(f"legenda escrita {markers.TRANSCRIBED} o recado falado",)]


def test_people_without_transcripts_read_exactly_the_same():
    """Stories, roles, and vectors are kept by hash: nobody else may be read again."""
    texts = [None, "", "  ", "primeira linha\ncom quebra ", "uma mensagem inventada, comprida o bastante para virar"
             " uma unidade de assunto sobre a feira de livros usados da praça que não existe"]
    results = []
    for tables in (False, True):
        con = _archive(with_voice_tables=tables)
        for n, text in enumerate(texts, start=1):
            _message(con, n, text, hour=n)
        if tables:      # someone else's voice message, in another chat
            con.execute("INSERT INTO chat_threads(id, source, ext_id, is_group) VALUES (9, 'whatsapp', 'outra', 0)")
            _voice(con, 90, SAID, thread=9)
        results.append((classify.snippets(con, 2), story_notes._chat_only_snippets(con, 2),
                        [u for u in embed.chat_units(con) if u[3] == 1],
                        con.execute(f"SELECT {interactions.said_sql(con)} FROM chat_messages m WHERE thread_id = 1"
                                    " ORDER BY id").fetchall()))
    assert results[0] == results[1]
    assert results[0][3] == [(text,) for text in texts]


def test_topic_units_read_speech_without_the_mark_and_are_rebuilt_the_same():
    con = _archive()
    _voice(con, 1, SAID, hour=9)
    _voice(con, 2, "ótimo", from_me=1, hour=10)
    (unit,) = list(embed.chat_units(con))
    kind, key, message_id, thread_id, _, _, text = unit
    assert text == f"CONTATO: {SAID} EU: ótimo"
    assert markers.TRANSCRIBED not in text
    assert topics.unit_text(con, kind, key, message_id, thread_id) == text
    assert con.execute(topics.owner_chat_sql(con)).fetchall() == [(1, DAY, len("ótimo"), len("ótimo") + len(SAID))]


def test_a_storys_group_sample_includes_what_the_person_said_there():
    con = _archive()
    _voice(con, 1, SAID, thread=2)
    assert f"{markers.TRANSCRIBED} {SAID[:40]}" in story.groups(con, 2)


def test_the_ask_index_uses_the_same_mark():
    from contacts import memoria

    assert memoria._TRANSCRIBED_TAG == markers.TRANSCRIBED
