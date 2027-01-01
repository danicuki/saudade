"""Dated facts of a person's life, read from the notes. Everybody here is invented."""

import json
import sqlite3

import pytest

from contacts import db, i18n, interactions, life_facts as L, memoria, sheets
from test_sheets import _add_contact, _build_base, _same_day  # noqa: F401


def ev(day, kind, event, what="", place="", about="them", since="", keys=()):
    return {"day": day, "kind": kind, "event": event, "what": what, "place": place, "about": about, "since": since, "keys": list(keys) or [f"k{day}"]}


def test_a_job_that_started_and_ended_is_one_fact_with_both_dates():
    facts = L.fold([ev("2015-06-10", "work", "ended", "Padaria Sol"), ev("2012-03-04", "work", "started", "gerente na Padaria Sol"),
                    ev("2013-01-05", "work", "during", "Padaria Sol")])
    assert [(f["what"], f["start"], f["end"], f["keys"]) for f in facts] == [
        ("gerente na Padaria Sol", "2012-03", "2015-06", ["k2012-03-04", "k2013-01-05", "k2015-06-10"])]


def test_the_year_the_note_gives_wins_over_the_day_it_was_told():
    assert L.fold([ev("2015-06-10", "work", "during", "Padaria Sol", since="2009")])[0]["start"] == "2009"
    assert L.fold([ev("2015-06-10", "work", "during", "Padaria Sol")])[0]["start"] is None      # only "seen in 2015"


def test_going_back_to_an_old_job_is_a_second_fact():
    facts = L.fold([ev("2010-01-01", "work", "started", "Padaria Sol"), ev("2012-01-01", "work", "ended", "Padaria Sol"), ev("2016-01-01", "work", "started", "Padaria Sol")])
    assert [(f["start"], f["end"]) for f in facts] == [("2010-01", "2012-01"), ("2016-01", None)] and len({f["key"] for f in facts}) == 2


def test_a_new_home_closes_the_one_before_it_only_for_that_person():
    facts = L.fold([ev("2010-01-01", "home", "during", place="Lisboa"), ev("2014-05-02", "home", "started", place="Recife"),
                    ev("2011-01-01", "home", "during", place="Curitiba", about="me")])
    assert {(f["about"], f["place"], f["start"], f["end"]) for f in facts} == {
        ("them", "Lisboa", None, "2014-05"), ("them", "Recife", "2014-05", None), ("me", "Curitiba", None, None)}


def test_two_trips_to_one_place_stay_two_and_notes_of_one_trip_join():
    facts = L.fold([ev("2012-07-01", "trip", "happened", place="Roma"), ev("2012-07-20", "trip", "happened", place="Roma"), ev("2017-02-03", "trip", "happened", place="Roma")])
    assert [(f["start"], len(f["keys"])) for f in facts] == [("2012-07-01", 2), ("2017-02-03", 1)]


def test_keys_do_not_change_when_more_is_read():
    first = L.fold([ev("2012-03-04", "work", "started", "Padaria Sol")])
    later = L.fold([ev("2012-03-04", "work", "started", "Padaria Sol"), ev("2018-01-01", "work", "ended", "Padaria Sol")])
    assert first[0]["key"] == later[0]["key"]


NOTES = [{"day": "2012-03-04", "text": "Ana começou a trabalhar na Padaria Sol"}, {"day": "2014-02-01", "text": "Ana quer conhecer Roma um dia"}]


@pytest.mark.parametrize("item, kept", [
    ({"n": 1, "kind": "work", "event": "started", "about": "them", "what": "Padaria Sol", "place": "", "since": ""}, 1),
    ({"n": 1, "kind": "work", "event": "started", "about": "them", "what": "Banco Azul", "place": "", "since": ""}, 0),        # not in the note
    ({"n": 1, "kind": "work", "event": "started", "about": "other", "what": "Padaria Sol", "place": "", "since": ""}, 0),
    ({"n": 2, "kind": "trip", "event": "planned", "about": "them", "what": "", "place": "Roma", "since": ""}, 0),
    ({"n": 9, "kind": "work", "event": "started", "about": "them", "what": "Padaria Sol", "place": "", "since": ""}, 0),
    ({"n": "1", "kind": "work"}, 0), ("nonsense", 0),
])
def test_only_what_a_note_states_is_kept(item, kept):
    con = sqlite3.connect(":memory:")
    L.ensure_schema(con)
    assert len(L.read_notes(con, NOTES, "Ana Prado", model="x", chat=lambda *a: {"facts": [item]})[0]) == kept


def test_a_year_the_note_does_not_give_is_not_a_beginning():
    con = sqlite3.connect(":memory:")
    L.ensure_schema(con)
    item = {"n": 1, "kind": "work", "event": "during", "about": "them", "what": "Padaria Sol", "place": "", "since": "2007"}
    assert L.read_notes(con, NOTES, "Ana Prado", model="x", chat=lambda *a: {"facts": [item]})[0][0]["since"] == ""


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    con = _build_base(tmp_path / "contacts.db")
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example", [
        ("2012-03-04", 0, "Comecei hoje na Padaria Sol, que alegria!"), ("2015-06-10", 0, "Saí da Padaria Sol, acabou.")])
    con.execute("INSERT OR IGNORE INTO identities(id, kind, value) VALUES (902, 'phone', '+15550000902')")
    con.execute("INSERT INTO person_identities VALUES (2, 902)")
    interactions.build(con, quiet=True)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    sheets.ensure_memoria_schema(mem)
    keys = [k for (k,) in mem.execute("SELECT key FROM passages ORDER BY ts")]
    for day, text, key in (("2012-03-04", "Ana começou na Padaria Sol", keys[0]), ("2015-06-10", "Ana saiu da Padaria Sol", keys[-1])):
        mem.execute("INSERT INTO sheet_notes(uid, when_date, sort_day, end_day, text, block_hash, passage_keys, score, backed) VALUES ('pana00002', ?, ?, ?, ?, 'b', ?, 1, 1)",
                    (day, day, day, text, json.dumps([key])))
    mem.commit()
    monkeypatch.setattr(sheets, "sync_memoria", lambda con, mem, **k: {})
    monkeypatch.setattr(L, "test_keys", keys, raising=False)
    return con, mem


def reader(calls):
    def chat(_model, _messages, _schema):
        calls.append(1)
        return {"facts": [{"n": 1, "kind": "work", "event": "started", "about": "them", "what": "Padaria Sol", "place": "", "since": ""},
                          {"n": 2, "kind": "work", "event": "ended", "about": "them", "what": "Padaria Sol", "place": "", "since": ""}]}
    return chat


def test_facts_point_at_messages_and_a_second_run_asks_nothing(base):
    con, mem = base
    calls, checks = [], []
    check = lambda fact, *_a: checks.append(fact["key"]) or 0.9  # noqa: E731
    for _ in range(2):
        counts = L.build(con, mem, model="x", chat=reader(calls), check=check, quiet=True)
    assert counts["facts"] == 1 and len(calls) == 1 and len(checks) == 1
    fact = L.of_person(con, 2)[0]
    assert (fact["what"], fact["start"], fact["end"], fact["keys"]) == ("Padaria Sol", "2012-03", "2015-06", L.test_keys)
    with i18n.using("en"):
        assert (L.say(fact, "Ana"), L.say_when(fact)) == ("Ana's work: Padaria Sol", "2012–2015")


def test_a_fact_its_messages_do_not_show_is_left_out(base):
    con, mem = base
    assert L.build(con, mem, model="x", chat=reader([]), check=lambda *_a: 0.2, quiet=True)["dropped"] == 1
    assert L.of_person(con, 2) == []


def test_the_owners_word_survives_a_rebuild_and_can_be_taken_back(base):
    con, mem = base
    build = lambda: L.build(con, mem, model="x", chat=reader([]), check=lambda *_a: 0.9, quiet=True)  # noqa: E731
    build()
    key = L.of_person(con, 2)[0]["key"]
    L.set_said(con, 2, 902, key, "wrong")
    build()
    assert [f["wrong"] for f in L.of_person(con, 2)] == [True]
    L.set_said(con, 2, 902, key, "mine", {"kind": "work", "what": "Padaria Lua", "start": "2011", "end": "2015-06"})
    build()
    mine = L.of_person(con, 2)[0]
    assert (mine["what"], mine["start"], mine["source"], mine["keys"]) == ("Padaria Lua", "2011", "owner", L.test_keys)
    own = L.set_said(con, 2, 902, None, "mine", {"kind": "home", "place": "Recife", "start": "2016"})
    assert [f["key"] for f in L.of_person(con, 2)] == [key, own]
    L.set_said(con, 2, 902, own, None)
    L.set_said(con, 2, 902, key, None)
    assert [(f["what"], f["source"]) for f in L.of_person(con, 2)] == [("Padaria Sol", "notes")]


@pytest.mark.parametrize("values", [{"kind": "x", "what": "a"}, {"kind": "home", "what": "Recife"}, {"kind": "work", "what": " "},
                                    {"kind": "work", "what": "Padaria", "start": "maio"}, {"kind": "work", "what": "Padaria", "start": "2015", "end": "2012"}])
def test_what_the_owner_writes_has_to_make_sense(base, values):
    with pytest.raises(ValueError):
        L.set_said(base[0], 2, 902, None, "mine", values)


def ask(con, mem, question, **kw):
    def no_model(*_a):
        raise AssertionError("the model was asked")
    return memoria.ask(question, memoria=memoria.Memoria(con=con, mem=mem, now=1798700000), chat=no_model, **kw)


@pytest.fixture
def told(base):
    con, mem = base
    L.build(con, mem, model="x", chat=reader([]), check=lambda *_a: 0.9, quiet=True)
    con.execute("INSERT INTO life_facts VALUES ('pana00002', 'k1', 'me', 'home', '', 'Recife', '2014-05', NULL, '2014-05-02', '2014-05-02', ?, 0.9)", (json.dumps(L.test_keys[:1]),))
    con.execute("INSERT INTO life_facts VALUES ('pana00002', 'k2', 'me', 'home', '', 'Recife', '2013-11', NULL, '2013-11-02', '2016-05-02', ?, 0.9)", (json.dumps(L.test_keys[-1:]),))
    con.commit()
    return con, mem


@pytest.mark.parametrize("question", ["Quando a Ana mudou de emprego?", "Quando a Ana Prado saiu da Padaria Sol e mudou de trabalho?", "Onde a Ana trabalhava em 2013?", "When did Ana Prado leave her job?"])
def test_a_question_about_a_fact_is_answered_from_it_with_its_messages(told, question):
    r = ask(*told, question)
    assert r["intent"] == "life_facts" and "2012–2015" in r["answer"] and "Padaria Sol" in r["answer"]
    assert [c["date"] for c in r["citations"]] == ["2012-03-04", "2015-06-10"] and "[1][2]" in r["answer"]


def test_the_owners_own_life_joins_what_several_messages_tell(told):
    r = ask(*told, "Quando eu me mudei para Recife?")
    assert r["answer"].startswith("desde 2013: Você morou em Recife [1]") and "\n" not in r["answer"]


@pytest.mark.parametrize("question", ["Quando a Ana trabalhou no Banco Azul?", "Onde a Ana trabalhava em 1999?", "Quando a Ana viajou para Roma?", "O que a Ana disse do trabalho?"])
def test_what_the_facts_do_not_say_goes_to_the_search(told, question):
    con, mem = told
    m = memoria.Memoria(con=con, mem=mem, now=1798700000)
    assert L.answer(m, question, "pt", memoria.understand(m, question, chat=lambda *_a: {})) is None


def test_the_owners_correction_is_what_ask_says(told):
    con, mem = told
    key = L.of_person(con, 2)[0]["key"]
    L.set_said(con, 2, 902, key, "mine", {"kind": "work", "what": "Padaria Lua", "start": "2011"})
    assert ask(con, mem, "Onde a Ana trabalha?")["answer"] == "desde 2011: Trabalho de Ana Prado: Padaria Lua [1](dito por você)"
    L.set_said(con, 2, 902, key, "wrong")
    m = memoria.Memoria(con=con, mem=mem, now=1798700000)
    assert L.answer(m, "Onde a Ana trabalha?", "pt", memoria.understand(m, "Onde a Ana trabalha?", chat=lambda *_a: {})) is None
