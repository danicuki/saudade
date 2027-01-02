"""Accents an export lost, recovered from the archive's own intact words. All data is invented."""

import sqlite3

import pytest

from contacts import accents, accents_ai, db, text_index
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


@pytest.fixture
def con(tmp_path):
    con = sqlite3.connect(tmp_path / "accents.db")
    for schema in (db.RAW_SCHEMA, db.RAW_INDEXES, db.CURATED_SCHEMA):
        con.executescript(schema)
    con.executescript("CREATE TABLE IF NOT EXISTS message_flags (message_id INTEGER PRIMARY KEY, is_spam INTEGER DEFAULT 0,"
                      " is_draft INTEGER DEFAULT 0, from_me INTEGER DEFAULT 0, is_personal INTEGER DEFAULT 1, is_bulk INTEGER DEFAULT 0);"
                      "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);")
    yield con
    con.close()


def test_the_archive_is_repaired_once_and_the_search_finds_it(con):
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


def test_names_come_back_and_the_others_stay(con):
    con.executemany("INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, 1, 'to', ?)", [
        (1, "João Exemplo"), (2, "João Exemplo"), (3, lose("João Exemplo")), (4, lose("João Exemplo")), (5, None), (6, f"Zor{LOST}bio")])
    con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (1, 1, 'oi', 'João João João', 'João João João')")
    con.commit()
    assert accents.run(con)["names"] == 1
    assert [n for (n,) in con.execute("SELECT name FROM message_addresses ORDER BY message_id")] == [
        *["João Exemplo"] * 4, None, f"Zor{LOST}bio"]


def test_mail_is_searched_for_marks_again_only_after_more_mail_came(con):
    read = []
    con.set_trace_callback(lambda sql: read.append(sql) if "instr(" in sql else None)

    def searched() -> bool:
        read.clear()
        accents.run(con)
        return bool(read)

    con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (1, 1, 'oi', 'tudo bem', 'tudo bem')")
    assert searched() and searched()                 # mail of unknown date: always looked at
    accents.db.set_meta(con, "ingested_at", 100)
    assert searched() and not searched()
    con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (2, 2, 'oi', ?, '')", (f"voc{LOST}",))
    accents.db.set_meta(con, "ingested_at", 101)
    assert searched() and not searched()
    assert accents.run(con, force=True)["lost"] == 1


def test_the_model_may_fill_a_mark_and_nothing_else():
    assert accents_ai.fits(f"l{LOST}", "lá") and accents_ai.fits(LOST, "–")
    for answer in ("la", "ela", "lás", "Lá", "", "?", f"l{LOST}", "l–x"):
        assert not accents_ai.fits(f"l{LOST}", answer)
    line = f"o mundo l{LOST} fora {LOST} {LOST}timo {LOST}"
    items = [("", line, "")]
    text, places = accents_ai.question(items)
    assert f"[1:l{LOST}] fora [2:{LOST}] [3:{LOST}timo]" in text
    assert accents_ai.fill(items, "1 lá\n2: é\n3 otimista\n4 -", places) == [f"o mundo lá fora é {LOST}timo –"]


def test_answers_are_kept_and_used_again_without_the_model(con, monkeypatch):
    asked = []

    def ask(model, items):
        asked.extend(line for _, line, _ in items)
        return [line.replace(f"l{LOST}", "lá") for _, line, _ in items]

    monkeypatch.setattr(accents_ai, "ask", ask)
    long = f"o mundo l{LOST} fora " * 60
    con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (1, 1, 'x', ?, ?)",
                (f"oi\n> como é o mundo l{LOST} fora?\r\nZor{LOST}bio\n{LOST * 9}", f"como é o mundo l{LOST} fora?"))
    con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (2, 2, 'x', ?, NULL)", (long,))
    con.commit()
    out = accents_ai.run(con, model="local")
    fixed = (f"oi\n> como é o mundo lá fora?\r\nZor{LOST}bio\n{LOST * 9}", "como é o mundo lá fora?")
    assert con.execute("SELECT body, body_new FROM messages WHERE id = 1").fetchone() == fixed
    assert con.execute("SELECT body FROM messages WHERE id = 2").fetchone()[0] == long.replace(LOST, "á")
    assert out["restored"] == 61 and out["failed"] == 0
    assert max(map(len, asked)) <= accents_ai.PIECE and not any(LOST * 3 in line for line in asked)
    before = len(asked)
    accents_ai.run(con, model="local")
    assert len(asked) == before                                  # what stayed unsure is not asked again
    con.execute("UPDATE messages SET body = ? WHERE id = 1", (f"como {LOST} o mundo l{LOST} fora?",))   # read again from the files
    con.commit()
    accents.run(con, force=True)
    assert con.execute("SELECT body FROM messages WHERE id = 1").fetchone()[0] == "como é o mundo lá fora?"
    assert len(asked) == before
