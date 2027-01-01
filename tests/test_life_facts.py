"""Dated facts of a person's life, read from the notes. Everybody here is invented."""

import json
import re
import sqlite3

import pytest

from contacts import db, interactions, life_facts as L, memoria, sheets
from test_sheets import _add_contact, _build_base, _same_day  # noqa: F401


def ev(day, kind, event, what="", place="", about="them", year="", keys=()):
    return {"day": day, "kind": kind, "event": event, "what": what, "place": place, "about": about, "year": year, "keys": list(keys) or [f"k{day}"]}


def test_a_job_that_started_and_ended_is_one_fact_with_both_dates():
    facts = L.fold([ev("2015-06-10", "work", "ended", "Padaria Sol"), ev("2012-03-04", "work", "started", "gerente na Padaria Sol"),
                    ev("2013-01-05", "work", "during", "Padaria Sol")])
    assert [(f["what"], f["start"], f["end"], f["keys"]) for f in facts] == [
        ("gerente na Padaria Sol", "2012-03", "2015-06", ["k2012-03-04", "k2013-01-05", "k2015-06-10"])]


def test_the_year_the_note_gives_wins_over_the_day_it_was_told():
    assert L.fold([ev("2015-06-10", "work", "during", "Padaria Sol", year="2009")])[0]["start"] == "2009"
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


def dates(*events):
    return [(f["what"] or f["place"], f["start"], f["end"]) for f in L.fold(list(events))]


def test_an_end_never_comes_before_its_start():
    assert dates(ev("2014-03-01", "home", "started", place="Lisboa"), ev("2015-03-01", "home", "during", place="Recife", year="2012")) == [
        ("Recife", "2012", "2014-03"), ("Lisboa", "2014-03", None)]
    assert dates(ev("2010-03-01", "work", "ended", "Padaria Sol"), ev("2015-03-01", "work", "during", "Padaria Sol", year="2012")) == [
        ("Padaria Sol", None, "2010-03"), ("Padaria Sol", "2012", None)]


def test_an_end_told_years_later_counts_when_it_happened():
    assert dates(ev("2016-03-01", "work", "ended", "Banco Azul", year="2009")) == [("Banco Azul", None, "2009")]
    assert dates(ev("2012-03-01", "work", "ended", "Banco Azul"), ev("2019-03-01", "work", "ended", "Banco Azul")) == [("Banco Azul", None, "2012-03")]


def test_different_things_stay_apart():
    assert len(dates(ev("2010-01-01", "work", "started", "engenheira"), ev("2018-01-01", "work", "started", "engenheira na Vela Norte"))) == 2
    assert len(dates(ev("2018-01-01", "work", "during", "engenheira"), ev("2018-05-01", "work", "started", "engenheira na Vela Norte"))) == 1
    assert len(dates(ev("2018-01-01", "family", "happened", "casamento"), ev("2018-02-01", "family", "happened", "casamento da prima"))) == 2
    assert len(dates(ev("2018-01-01", "work", "during", "gerente na Padaria Sol"), ev("2018-02-01", "work", "during", "gerente no Banco Azul"))) == 2


def test_homes_follow_the_moves_and_not_the_mentions():
    assert dates(ev("2010-01-01", "home", "started", place="Lisboa"), ev("2012-01-01", "home", "started", place="Recife"), ev("2015-01-01", "home", "started", place="Lisboa")) == [
        ("Lisboa", "2010-01", "2012-01"), ("Recife", "2012-01", "2015-01"), ("Lisboa", "2015-01", None)]
    assert dates(ev("2010-01-01", "home", "started", place="Lisboa"), ev("2012-01-01", "home", "during", place="Recife")) == [("Lisboa", "2010-01", None), ("Recife", None, None)]
    assert dates(ev("2010-01-01", "home", "started", place="Lisboa"), ev("2012-01-01", "home", "started", place="Lisboa, Portugal")) == [("Lisboa, Portugal", "2010-01", None)]


def test_the_messages_of_a_fact_are_in_order_of_time():
    f = L.fold([ev("2016-01-01", "work", "ended", "Padaria Sol", keys=["z"]), ev("2013-01-01", "work", "during", "Padaria Sol", year="2010", keys=["a"]), ev("2014-01-01", "work", "during", "Padaria Sol", keys=["m"])])[0]
    assert f["keys"] == ["a", "m", "z"]


NOTES = [{"day": "2012-03-04", "text": "Ana começou a trabalhar na Padaria Sol"}, {"day": "2014-02-01", "text": "Ana quer conhecer Roma um dia"}]


@pytest.mark.parametrize("item, kept", [
    ({"n": 1, "kind": "work", "event": "started", "about": "them", "what": "Padaria Sol", "place": "", "year": ""}, 1),
    ({"n": 1, "kind": "work", "event": "started", "about": "them", "what": "Banco Azul", "place": "", "year": ""}, 0),        # not in the note
    ({"n": 1, "kind": "work", "event": "started", "about": "other", "what": "Padaria Sol", "place": "", "year": ""}, 0),
    ({"n": 2, "kind": "trip", "event": "planned", "about": "them", "what": "", "place": "Roma", "year": ""}, 0),
    ({"n": 9, "kind": "work", "event": "started", "about": "them", "what": "Padaria Sol", "place": "", "year": ""}, 0),
    ({"n": "1", "kind": "work"}, 0), ("nonsense", 0),
])
def test_only_what_a_note_states_is_kept(item, kept):
    con = sqlite3.connect(":memory:")
    L.ensure_schema(con)
    assert len(L.read_notes(con, NOTES, "Ana Prado", model="x", chat=lambda *a: {"facts": [item]})[0]) == kept


def test_a_year_the_note_does_not_give_is_not_a_beginning():
    con = sqlite3.connect(":memory:")
    L.ensure_schema(con)
    item = {"n": 1, "kind": "work", "event": "during", "about": "them", "what": "Padaria Sol", "place": "", "year": "2007"}
    assert L.read_notes(con, NOTES, "Ana Prado", model="x", chat=lambda *a: {"facts": [item]})[0][0]["year"] == ""


def note(mem, uid, day, text, key):
    mem.execute("INSERT INTO sheet_notes(uid, when_date, sort_day, end_day, text, block_hash, passage_keys, score, backed) VALUES (?, ?, ?, ?, ?, 'b', ?, 1, 1)",
                (uid, day, day, day, text, json.dumps([key])))
    mem.commit()


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    con = _build_base(tmp_path / "contacts.db")
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example", [
        ("2012-03-04", 0, "Comecei hoje na Padaria Sol, que alegria!"), ("2015-06-10", 0, "Saí da Padaria Sol, acabou.")])
    _add_contact(con, 3, "pbru00003", "Bruno Valgrande", "bruno@inventario.example", [("2013-11-02", 1, "Mudei para Recife!"), ("2016-02-02", 1, "Estou de volta a Lisboa.")])
    for pid in (2, 3):
        con.execute("INSERT OR IGNORE INTO identities(id, kind, value) VALUES (?, 'phone', ?)", (900 + pid, f"+1555000{900 + pid:04d}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, 900 + pid))
    interactions.build(con, quiet=True)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    sheets.ensure_memoria_schema(mem)
    keys = {day: key for key, day in mem.execute("SELECT key, date(ts, 'unixepoch') FROM passages")}
    for uid, day, text in (("pana00002", "2012-03-04", "Ana começou na Padaria Sol"), ("pana00002", "2015-06-10", "Ana saiu da Padaria Sol"),
                           ("pbru00003", "2013-11-02", "EU mudou para Recife"), ("pbru00003", "2016-02-02", "EU voltou para Lisboa")):
        note(mem, uid, day, text, keys[day])
    monkeypatch.setattr(sheets, "sync_memoria", lambda con, mem, **k: {})
    monkeypatch.setattr(L, "test_keys", [keys["2012-03-04"], keys["2015-06-10"]], raising=False)
    return con, mem


SAYS = {"Ana começou na Padaria Sol": ("work", "started", "them", "Padaria Sol", ""), "Ana saiu da Padaria Sol": ("work", "ended", "them", "Padaria Sol", ""),
        "Ana é gerente na Padaria Sol": ("work", "during", "them", "gerente na Padaria Sol", ""), "Ana voltou para a Padaria Sol": ("work", "started", "them", "Padaria Sol", ""),
        "EU mudou para Recife": ("home", "started", "me", "", "Recife"), "EU voltou para Lisboa": ("home", "started", "me", "", "Lisboa"),
        "Casamento de Ana com Pedro": ("family", "happened", "them", "Casamento de Ana com Pedro", ""), "Nascimento do filho de Ana": ("family", "happened", "them", "Nascimento do filho de Ana", ""),
        "Ana viajou para Roma": ("trip", "happened", "them", "", "Roma")}


def reader(calls=None):
    """A model that reads the invented notes of SAYS, and nothing else."""
    def chat(_model, messages, _schema):
        if calls is not None:
            calls.append(1)
        lines = re.findall(r"^(\d+)\. \S+: (.*)$", messages[-1]["content"], re.M)
        return {"facts": [dict(zip(("kind", "event", "about", "what", "place"), SAYS[text]), n=int(n), year="") for n, text in lines if text in SAYS]}
    return chat


def build(con, mem, p=0.9, **kw):
    return L.build(con, mem, model="x", **{"chat": reader(), "check": lambda *_a: p, "quiet": True, **kw})


def test_facts_point_at_messages_and_a_second_run_asks_nothing(base):
    con, mem = base
    calls, checks = [], []
    for _ in range(2):
        build(con, mem, chat=reader(calls), check=lambda fact, *_a: checks.append(fact["key"]) or 0.9)
    assert len(calls) == 2 and len(checks) == 3
    fact = L.of_person(con, 2)[0]
    assert (fact["what"], fact["start"], fact["end"], fact["keys"]) == ("Padaria Sol", "2012-03", "2015-06", L.test_keys)
    assert (L.say(fact, "Ana"), L.say_when(fact)) == ("Trabalho de Ana: Padaria Sol", "2012–2015")


def test_a_fact_its_messages_do_not_show_is_left_out(base):
    con, mem = base
    assert build(con, mem, p=0.2)["dropped"] == 3
    assert L.of_person(con, 2) == []


def test_nobody_waits_for_the_database_while_the_model_thinks(base):
    con, mem = base
    for n in range(30):
        note(mem, "pana00002", f"2013-01-{n % 28 + 1:02d}", "Ana é gerente na Padaria Sol", L.test_keys[0])
    other = sqlite3.connect(db.DB, timeout=0.2)
    other.execute("CREATE TABLE lock_probe (n INTEGER)")
    read = reader()

    def write(*_a):
        other.execute("INSERT INTO lock_probe VALUES (1)")
        other.commit()
        return 0.9
    build(con, mem, chat=lambda *a: write() and read(*a), check=write)
    assert other.execute("SELECT COUNT(*) FROM lock_probe").fetchone()[0] >= 5


def test_a_failure_keeps_what_was_read_and_what_was_known(base):
    con, mem = base
    build(con, mem)
    for n in range(30):
        note(mem, "pana00002", f"2013-01-{n % 28 + 1:02d}", "Ana é gerente na Padaria Sol", L.test_keys[0])
    read, calls = reader(), []

    def dies(*a):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("the model is off")
        return read(*a)
    before = con.execute("SELECT COUNT(*) FROM note_facts").fetchone()[0]
    assert build(con, mem, chat=dies)["failed"] == 1
    assert con.execute("SELECT COUNT(*) FROM note_facts").fetchone()[0] == before + 1
    assert [f["what"] for f in L.of_person(con, 2)] == ["Padaria Sol"]


def test_it_stops_between_two_readings_of_one_person(base):
    con, mem = base
    for n in range(60):
        note(mem, "pana00002", f"2013-01-{n % 28 + 1:02d}", "Ana é gerente na Padaria Sol", L.test_keys[0])
    calls = []
    build(con, mem, chat=reader(calls), should_stop=lambda: len(calls) >= 1)
    assert len(calls) == 1 and L.of_person(con, 2) == []


def test_the_owners_line_has_its_own_short_time_and_goes_on_next_time(base, monkeypatch):
    con, mem = base
    clock = [0.0]
    monkeypatch.setattr(L.time, "monotonic", lambda: clock[0])
    checks = []

    def slow(fact, *_a):
        checks.append(fact["about"])
        clock[0] += 20 if fact["about"] == "me" else 0
        return 0.9
    me = con.execute("SELECT id FROM people WHERE is_me = 1").fetchone()[0]
    build(con, mem, check=slow, minutes=1)              # 15 seconds for the owner's line: one check, then it stops
    assert checks.count("me") == 1 and L.of_person(con, me) == [] and len(L.of_person(con, 2)) == 1
    build(con, mem, check=slow, minutes=1)
    build(con, mem, check=slow, minutes=1)
    assert checks == ["them", "me", "me"] and [f["place"] for f in L.of_person(con, me)] == ["Recife", "Lisboa"]


def test_a_reply_cut_short_is_asked_again_in_halves_and_never_kept(base):
    con, _mem = base
    L.ensure_schema(con)
    notes, read = [{"day": f"2012-03-{n:02d}", "text": "Ana começou na Padaria Sol"} for n in range(1, 13)], reader()
    sizes = []

    def short(model, messages, schema):
        sizes.append(len(re.findall(r"^\d+\. ", messages[-1]["content"], re.M)))
        return {} if sizes[-1] > 6 else read(model, messages, schema)
    found, asked = L.read_notes(con, notes, "Ana", model="x", chat=short)
    assert sizes == [12, 6, 6] and asked == 3 and [f["n"] for f in found] == list(range(1, 13))
    with pytest.raises(ValueError):
        L.read_notes(con, notes[:5], "Bruno", model="x", chat=lambda *_a: {})
    assert len(L.read_notes(con, notes[:5], "Bruno", model="x", chat=read)[0]) == 5


def test_the_owners_word_survives_a_rebuild_and_can_be_taken_back(base):
    con, mem = base
    build(con, mem)
    key = L.of_person(con, 2)[0]["key"]
    L.set_said(con, 2, 902, key, "wrong")
    build(con, mem)
    assert [f["wrong"] for f in L.of_person(con, 2)] == [True]
    key = L.set_said(con, 2, 902, key, "mine", {"kind": "work", "what": "Padaria Lua", "start": "2011", "end": "2015-06"})
    build(con, mem)
    mine = L.of_person(con, 2)[0]
    assert (mine["what"], mine["start"], mine["source"], mine["keys"]) == ("Padaria Lua", "2011", "owner", L.test_keys)
    key = L.set_said(con, 2, 902, key, "mine", {"kind": "work", "what": "Padaria Lua Nova", "start": "2011"})
    own = L.set_said(con, 2, 902, None, "mine", {"kind": "home", "place": "Recife", "start": "2016"})
    assert [(f["key"], f["what"] or f["place"]) for f in L.of_person(con, 2)] == [(key, "Padaria Lua Nova"), (own, "Recife")]
    L.set_said(con, 2, 902, own, None)
    L.set_said(con, 2, 902, key, None)
    assert [(f["what"], f["source"]) for f in L.of_person(con, 2)] == [("Padaria Sol", "notes")]
    assert con.execute("SELECT COUNT(*) FROM owner_life_fact").fetchone()[0] == 0


@pytest.mark.parametrize("verdict, values", [("wrong", None), ("mine", {"kind": "work", "what": "Padaria Lua", "start": "2011"})])
def test_the_owners_word_follows_a_fact_told_in_fuller_words(base, verdict, values):
    con, mem = base
    build(con, mem)
    L.set_said(con, 2, 902, L.of_person(con, 2)[0]["key"], verdict, values)
    note(mem, "pana00002", "2013-01-05", "Ana é gerente na Padaria Sol", L.test_keys[0])
    build(con, mem)
    facts = L.of_person(con, 2)
    assert len(facts) == 1 and facts[0]["wrong"] == (verdict == "wrong") and facts[0]["what"] == ("Padaria Lua" if values else "gerente na Padaria Sol")


def test_the_owners_word_on_the_second_time_stays_with_the_second_time(base):
    con, mem = base
    mem.execute("DELETE FROM sheet_notes")
    note(mem, "pana00002", "2016-08-01", "Ana voltou para a Padaria Sol", L.test_keys[1])
    build(con, mem)
    L.set_said(con, 2, 902, L.of_person(con, 2)[0]["key"], "wrong")
    note(mem, "pana00002", "2010-03-04", "Ana começou na Padaria Sol", L.test_keys[0])
    note(mem, "pana00002", "2012-06-10", "Ana saiu da Padaria Sol", L.test_keys[1])
    build(con, mem)
    assert [(f["start"], f["wrong"]) for f in L.of_person(con, 2)] == [("2010-03", False), ("2016-08", True)]


def test_a_fact_the_owner_confirmed_stays_when_a_check_changes_its_mind(base):
    con, mem = base
    build(con, mem)
    L.set_said(con, 2, 902, L.of_person(con, 2)[0]["key"], "right")
    con.execute("DELETE FROM fact_checks")
    build(con, mem, p=0.1)
    assert [(f["what"], f["right"], f["keys"]) for f in L.of_person(con, 2)] == [("Padaria Sol", True, L.test_keys)]


@pytest.mark.parametrize("values", [{"kind": "x", "what": "a"}, {"kind": "home", "what": "Recife"}, {"kind": "work", "what": " "},
                                    {"kind": "work", "what": "Padaria", "start": "maio"}, {"kind": "work", "what": "Padaria", "start": "2015", "end": "2012"}])
def test_what_the_owner_writes_has_to_make_sense(base, values):
    with pytest.raises(ValueError):
        L.set_said(base[0], 2, 902, None, "mine", values)


# --- Ask ---------------------------------------------------------------------------------------------


@pytest.fixture
def told(base):
    con, mem = base
    for day, text in (("2013-05-05", "Casamento de Ana com Pedro"), ("2014-05-05", "Nascimento do filho de Ana"), ("2013-07-07", "Ana viajou para Roma")):
        note(mem, "pana00002", day, text, L.test_keys[0])
    build(con, mem)
    return con, mem


def ask(con, mem, question, uid=None):
    """What the facts answer, with everything the rules of Ask read from the question."""
    m = memoria.Memoria(con=con, mem=mem, now=1798700000)
    return L.answer(m, question, "pt", memoria.understand(m, question, uid, chat=lambda *_a: {}))


@pytest.mark.parametrize("question", ["Quando a Ana mudou de emprego?", "Quando a Ana Prado saiu da Padaria Sol?", "Onde a Ana trabalhava em 2013?", "When did Ana Prado leave her job?"])
def test_a_question_about_a_fact_is_answered_from_it_with_its_messages(told, question):
    def no_model(*_a):
        raise AssertionError("the model was asked")
    r = memoria.ask(question, memoria=memoria.Memoria(con=told[0], mem=told[1], now=1798700000), chat=no_model)
    assert r["intent"] == "life_facts" and "2012–2015" in r["answer"] and "Padaria Sol" in r["answer"]
    assert [c["date"] for c in r["citations"]] == ["2012-03-04", "2015-06-10"] and "[1][2]" in r["answer"]


def test_the_owners_own_line_is_told_by_everybody(told):
    assert ask(*told, "Onde eu morei?")["answer"].split("\n") == ["2013–2016: Você morou em Recife [1]", "desde 2016: Você morou em Lisboa [2]"]
    assert ask(*told, "Quando me mudei para Recife?")["answer"].startswith("2013–2016: Você morou em Recife")


def test_a_family_question_wants_that_event_of_that_person(told):
    assert "Casamento de Ana com Pedro" in ask(*told, "Quando a Ana casou?")["answer"]
    assert "filho" in ask(*told, "Quando nasceu o filho da Ana?")["answer"]


@pytest.mark.parametrize("question, uid", [(q, None) for q in (
    "Quando a Ana trabalhou no Banco Azul?", "Onde a Ana trabalhava em 1999?", "O que a Ana disse do trabalho?", "Quando a Ana nasceu?", "Quando a Ana se divorciou?", "Quando a Ana casou a prima?",
    "última vez que viajei com a Ana", "Quando viajei com a Ana?", "Quando falei com a Ana sobre trabalho?", "When did I work with Ana?", "When did I tell Ana about my job?", "Onde trabalha o irmão da Ana?",
    "Quando a Ana trabalhou na HP?", "Onde a Ana trabalhou antes da Padaria Sol?", "Quando a Ana me falou do trabalho dela?", "Quando a Ana foi com o Bruno para Roma de viagem?", "Quem mora em Lisboa?",
    "Quando eu mudei para SP?", "Quando a Ana saiu?", "Quando a Ana saiu com o Bruno?", "Quando nasceu o irmão da Ana?", "Onde a Ana não trabalhou?")] + [(q, "pana00002") for q in ("Onde eu trabalho?", "Onde trabalho?", "Quando mudei de casa?", "Quando viajei para Roma?")])
def test_anything_else_in_the_question_goes_to_the_search(told, question, uid):
    assert ask(*told, question, uid) is None


def test_a_fact_with_no_date_says_where_and_never_when(told):
    con, mem = told
    L.set_said(con, 3, 903, None, "mine", {"kind": "work", "what": "Banco Azul"})
    assert L.say_when(L.of_person(con, 3)[0]) == "sem data"
    assert ask(con, mem, "Onde o Bruno trabalha?")["answer"] == "sem data: Trabalho de Bruno Valgrande: Banco Azul (dito por você)"
    assert ask(con, mem, "Quando o Bruno mudou de emprego?") is None and ask(con, mem, "Onde o Bruno trabalhava em 1999?") is None


def test_the_owners_correction_is_what_ask_says(told):
    con, mem = told
    key = next(f["key"] for f in L.of_person(con, 2) if f["kind"] == "work")
    key = L.set_said(con, 2, 902, key, "mine", {"kind": "work", "what": "Padaria Lua", "start": "2011"})
    assert ask(con, mem, "Onde a Ana trabalha?")["answer"] == "desde 2011: Trabalho de Ana Prado: Padaria Lua [1](dito por você)"
    L.set_said(con, 2, 902, key, "wrong")
    assert ask(con, mem, "Onde a Ana trabalha?") is None
