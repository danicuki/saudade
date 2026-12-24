"""Accents an export lost, recovered from the archive's own intact words. All data is invented."""

import sqlite3

import pytest

from contacts import accents, db, text_index
from contacts.text import smart_decode

LOST = accents.LOST
INTACT = [
    "Você não vai acreditar: a reunião é amanhã às dez.",
    "Você viu a ação do comitê? Não é possível!",
    "não sei se você vem, mas a reunião é cedo",
    "O avô chegou. A avó ficou em casa.", "O avô dormiu. A avó cozinhou.", "o avô riu e a avó cantou",
]


def lose(text: str) -> str:
    return "".join(c if ord(c) < 128 else LOST for c in text)


@pytest.fixture
def words():
    return accents.Words.learn(INTACT * 3)


def test_a_mark_inside_latin1_mail_is_one_lost_letter_not_three():
    damaged = "voc".encode() + b"\xef\xbf\xbd" + " não".encode("latin-1")
    assert smart_decode(damaged, "iso-8859-1") == f"voc{LOST} não"
    assert smart_decode("ação ï¿½".encode("utf-8"), "utf-8") == "ação ï¿½"      # said on purpose, in UTF-8
    assert smart_decode("você".encode("latin-1"), "iso-8859-1") == "você"


def test_words_come_back_with_their_capitals(words):
    for text in ("Você não vem amanhã", "VOCÊ NÃO VEM", "a reunião é cedo", INTACT[0]):
        assert accents.restore(lose(text), words) == text
    assert accents.restore("voc" + accents.LOST_AS_LATIN1 + " vem", words) == "você vem"   # an older database


def test_words_that_look_alike_are_told_apart_by_their_neighbours(words):
    assert accents.restore(lose("o avô chegou"), words) == "o avô chegou"
    assert accents.restore(lose("a avó ficou"), words) == "a avó ficou"
    assert accents.restore(f"av{LOST}", words) == f"av{LOST}"          # nothing around it: not a guess


def test_an_unknown_word_keeps_its_mark_and_nothing_else_changes(words):
    text = f"o Zor{LOST}bio não respondeu {LOST}{LOST}{LOST} 100%"
    assert accents.restore(text, words) == text
    assert accents.restore("nada perdido aqui, você viu?", words) == "nada perdido aqui, você viu?"


def test_the_archive_is_repaired_once_and_the_search_finds_it(tmp_path):
    con = sqlite3.connect(tmp_path / "accents.db")
    for schema in (db.RAW_SCHEMA, db.RAW_INDEXES, db.CURATED_SCHEMA):
        con.executescript(schema)
    con.executescript("CREATE TABLE IF NOT EXISTS message_flags (message_id INTEGER PRIMARY KEY, is_spam INTEGER DEFAULT 0,"
                      " is_draft INTEGER DEFAULT 0, from_me INTEGER DEFAULT 0, is_personal INTEGER DEFAULT 1, is_bulk INTEGER DEFAULT 0);"
                      "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);")
    for i, text in enumerate(INTACT * 3, start=1):
        con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (?, ?, 'oi', ?, ?)", (i, i, text, text))
    old = lose("Você não vem?").replace(LOST, accents.LOST_AS_LATIN1)
    con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (90, 90, ?, ?, ?)", (lose("Reunião"), old + " > oi", old))
    con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (91, 91, 'x', ?, NULL)", (f"Zor{LOST}bio",))
    con.commit()
    out = accents.run(con)
    assert con.execute("SELECT subject, body, body_new FROM messages WHERE id = 90").fetchone() == ("Reunião", "Você não vem? > oi", "Você não vem?")
    assert out == {"messages": 1, "names": 0, "lost": 4, "restored": 3}
    assert con.execute("SELECT body FROM messages WHERE id = 91").fetchone()[0] == f"Zor{LOST}bio"
    assert accents.run(con) == {"messages": 0, "names": 0, "lost": 0, "restored": 0}     # nothing new: not read again
    if text_index.is_present(con):
        assert text_index.email_ready(con)
