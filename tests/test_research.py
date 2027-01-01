"""The research mode of Ask: several searches, findings with a source, the path. Invented archive, no model."""

from __future__ import annotations

import re
import sqlite3

import pytest
from test_sheets import _add_contact, _build_base, _ts

from contacts import db, interactions, memoria, research

NOW = "2026-12-30"
QUESTION = "Como decidi largar a padaria?"


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "research.db")
    con = _build_base(tmp_path / "research.db")
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example", [
        ("2014-03-02", 0, "Você parece cansado da padaria, acorda às três todo dia."),
        ("2015-06-10", 0, "Que notícia! Inscrição no curso de jardinagem feita, então?"),
        ("2016-01-20", 0, "Parabéns pelo viveiro de mudas, ficou lindo.")])
    _add_contact(con, 3, "pbru00003", "Bruno Valgrande", "bruno@inventario.example", [
        (f"2012-{m:02d}-05", 0, f"Lista de compras número {m}, sem novidade nenhuma.") for m in range(1, 13)])
    interactions.build(con, quiet=True)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    yield memoria.Memoria(con=con, mem=mem, now=_ts(NOW))
    mem.close()
    con.close()


class Model:
    """Plans three searches, notes the lines that hold one of `facts`, and writes from every finding."""

    facts = {"cansado da padaria": "Em março de 2014 Ana disse que você parecia cansado da padaria", "curso de jardinagem": "Em 2015 você se inscreveu no curso de jardinagem",
             "viveiro de mudas": "Em 2016 você já tinha um viveiro de mudas"}

    def __init__(self, **over):
        self.over, self.calls = over, []

    def __call__(self, _model, messages, schema):
        text = messages[-1]["content"]
        kind = {id(research.PLAN_SCHEMA): "plan", id(research.READ_SCHEMA): "read", id(research.WRITE_SCHEMA): "write"}.get(id(schema))
        self.calls.append(kind)
        if kind in self.over:
            return self.over[kind](text)
        if kind == "plan":
            return {"buscas": [{"texto": "cansado de acordar cedo padaria", "ano_de": 2014, "ano_ate": 2014}, {"texto": QUESTION, "ano_de": 0, "ano_ate": 0},
                               {"texto": "curso de jardinagem", "ano_de": 0, "ano_ate": 0}]}
        if kind == "read":
            found = [{"texto": fact + " (P1)", "citacoes": [code]} for code, body in re.findall(r"^\[(P\d+)\][^\n]*\n(.*?)(?=\n\n\[P|\n\nEscreva)", text, re.M | re.S)
                     for cue, fact in self.facts.items() if cue in body]
            return {"achados": found, "buscas": ["viveiro de mudas"] if found else []}
        if kind == "write":
            return {"frases": [{"texto": "Foi aos poucos.", "achados": []}, {"texto": "Você estava cansado (1).", "achados": [1]}, {"texto": "Depois veio o viveiro.", "achados": [2, 3, 99]}], "falta": "o dia exato"}
        return {}


def deep(m, model, **kw):
    return memoria.ask(QUESTION, memoria=m, chat=model, deep=True, **kw)


def test_it_searches_several_times_and_answers_from_findings_with_a_source(base):
    model, steps = Model(), []
    r = deep(base, model, progress=lambda *a: steps.append(a))
    assert r["found"] and r["route"] == "pesquisa" and r["data"]["findings"] == 3
    assert "Foi aos poucos" not in r["answer"]                      # a sentence with no finding behind it is cut
    assert re.search(r"Você estava cansado\. \[1\]", r["answer"]) and "O que não achei: o dia exato" in r["answer"]
    texts = [c["text"] for c in r["citations"]]
    assert "cansado da padaria" in texts[0] and any("viveiro" in x for x in texts)
    path = r["data"]["path"]
    assert path[0]["asked"] and path[1]["years"] == "2014" and [p["text"] for p in path].count(QUESTION) == 1
    assert sum(p["found"] for p in path) == 3 and sum(p["read"] for p in path) == r["data"]["read"] == len(r["consulted"])
    assert any("busca 1" in a[2] for a in steps if len(a) > 2)


def test_every_search_reads_its_first_handful_before_any_reads_a_second(base):
    con = base.con
    _add_contact(con, 9, "peva00009", "Eva Sales", "eva@inventario.example", [
        (f"2013-{n % 12 + 1:02d}-{n % 28 + 1:02d}", 0, f"Como decidi largar a padaria, parte {n}: cansada da padaria.") for n in range(60)])
    interactions.build(con, quiet=True)
    memoria.index(con, base.mem, quiet=True)
    steps = []
    read = lambda text: {"achados": [{"texto": f"achado {len(steps)}", "citacoes": ["P1"]}], "buscas": []}  # noqa: E731
    r = deep(memoria.Memoria(con=con, mem=base.mem, now=_ts(NOW)), Model(read=read), progress=lambda *a: steps.append(a))
    order = [re.search(r"busca (\d+)", a[2]).group(1) for a in steps if len(a) > 2 and "busca " in a[2]]
    assert order[:3] == ["1", "2", "3"] and order[3:] and sorted(order[3:]) == sorted(set(order[3:]))
    assert r["data"]["path"][0]["read"] == 2 * memoria.TOP_K


def test_a_finding_with_no_source_or_that_the_messages_do_not_say_is_dropped(base):
    invented = Model(read=lambda _t: {"achados": [{"texto": "Você ganhou na loteria", "citacoes": ["P77"]}, {"texto": "Sem fonte", "citacoes": []}], "buscas": []})
    r = deep(base, invented)
    assert not r["found"] and "loteria" not in str(r["answer"]) and r["data"]["findings"] == 0
    r = deep(base, Model(), check=lambda finding, _p, _m: 0.9 if "jardinagem" in finding else 0.1)
    assert r["data"]["findings"] == 1 and "cansado da padaria" not in " ".join(c["text"] for c in r["citations"])


def test_it_stops_when_asked_and_answers_with_what_it_has(base):
    model = Model()
    r = deep(base, model, should_stop=lambda: model.calls.count("read") >= 1)
    assert r["found"] and r["data"]["stopped"] and "parou antes do fim" in r["answer"] and model.calls.count("read") == 1


def test_the_model_failing_halfway_keeps_the_findings_and_off_says_so(base):
    def second_fails(model):
        def read(text):
            if model.calls.count("read") > 1:
                raise OSError("connection refused")
            del model.over["read"]
            try:
                model.calls.pop()
                return model("", [{"content": text}], research.READ_SCHEMA)
            finally:
                model.over["read"] = read
        return read

    def off(*_a):
        raise OSError("connection refused")

    model = Model()
    model.over.update(read=second_fails(model), write=off)
    r = deep(base, model)
    assert r["found"] and r["citations"] and "parou a meio" in r["answer"]
    r = deep(base, off)
    assert not r["found"] and "modelo local" in r["answer"]


@pytest.mark.parametrize("reply", [[], "texto", {"buscas": "x", "achados": "y", "frases": 3}, {"buscas": [None, 3, {"texto": None}], "achados": [None, {"texto": 5}], "frases": [None, {"texto": "a", "achados": "1"}]}])
def test_odd_replies_never_break_it(base, reply):
    r = deep(base, lambda *_a: reply)
    assert r["route"] == "pesquisa" and not r["found"]


def test_years_stay_inside_the_question_and_the_possible(base):
    now = _ts(NOW)
    free = {"start": None, "end": None}
    assert research._years(2014, 2015, free, now) == {"start": _ts("2014-01-01", 0), "end": _ts("2016-01-01", 0)}
    for odd in ((0, 0), (2014, 2999), (12, 15), ("x", None)):
        assert research._years(*odd, free, now) is free
    asked = {"start": 1, "end": 2}
    assert research._years(2014, 2015, asked, now) is asked


def test_a_sentence_its_findings_messages_do_not_say_is_cut(base):
    write = lambda _t: {"frases": [{"texto": "Você estava cansado (2014) da padaria (1).", "achados": [1]}, {"texto": "Você se divorciou.", "achados": [1]}], "falta": "Nada."}  # noqa: E731
    r = deep(base, Model(write=write), check=lambda said, _p, _m: 0.1 if "divorciou" in said else 0.9)
    assert r["answer"] == "Você estava cansado (2014) da padaria. [1]"


def test_every_planned_search_runs_even_when_the_first_ones_find_nothing(base):
    plan = lambda _t: {"buscas": [{"texto": f"assunto número {w}", "ano_de": 0, "ano_ate": 0} for w in ("um", "dois", "três", "quatro")]  # noqa: E731
                       + [{"texto": "curso de jardinagem", "ano_de": 0, "ano_ate": 0}]}
    for n in range(40):
        _add_contact(base.con, 20 + n, f"pcon{n:05d}", f"Pessoa Inventada {n}", f"c{n}@inventario.example", [("2013-02-02", 0, f"O assunto número {n} da padaria ficou decidido.")])
    interactions.build(base.con, quiet=True)
    memoria.index(base.con, base.mem, quiet=True)
    model = Model(plan=plan)
    model.facts = {"curso de jardinagem": "Em 2015 você se inscreveu no curso de jardinagem"}
    r = deep(memoria.Memoria(con=base.con, mem=base.mem, now=_ts(NOW)), model)
    assert r["found"] and [p["text"] for p in r["data"]["path"]].count("curso de jardinagem") == 1


def test_a_reading_cut_short_is_read_again_in_two_halves(base):
    for n in range(8):
        _add_contact(base.con, 20 + n, f"pcon{n:05d}", f"Pessoa Inventada {n}", f"c{n}@inventario.example", [("2013-02-02", 0, f"Decidi largar a padaria, versão {n}.")])
    interactions.build(base.con, quiet=True)
    memoria.index(base.con, base.mem, quiet=True)
    sizes = []

    def read(text):
        sizes.append(len(re.findall(r"^\[P\d+\]", text, re.M)))
        return {} if sizes[-1] > 4 else {"achados": [{"texto": f"achado {len(sizes)}", "citacoes": ["P1"]}], "buscas": []}
    r = deep(memoria.Memoria(con=base.con, mem=base.mem, now=_ts(NOW)), Model(read=read))
    assert sizes[:3] == [8, 4, 4] and r["data"]["findings"] >= 2


def test_another_person_with_the_same_first_name_when_only_they_spoke_of_it(base):
    _add_contact(base.con, 12, "panr00012", "Ana Reis", "anr@inventario.example", [("2018-01-02", 0, "Adorei a escalada no sábado.")])
    interactions.build(base.con, quiet=True)
    memoria.index(base.con, base.mem, quiet=True)
    m = memoria.Memoria(con=base.con, mem=base.mem, now=_ts(NOW))
    read = lambda _t: {"achados": [{"texto": "Ana adorou a escalada", "citacoes": ["P1"]}], "buscas": []}  # noqa: E731
    r = memoria.ask("O que a Ana contou da escalada?", memoria=m, chat=Model(read=read), deep=True)
    assert r["person"]["uid"] == "panr00012" and {c["title"] for c in r["citations"]} and "escalada" in r["citations"][0]["text"]


def test_stopped_before_reading_says_so(base):
    r = deep(base, Model(), should_stop=lambda: True)
    assert not r["found"] and r["answer"] == "A pesquisa parou antes de achar uma resposta."


def test_findings_that_differ_only_in_a_number_are_two():
    assert research._key("Pagou 50 reais em 2 de maio") != research._key("Pagou 80 reais em 9 de maio")


def test_when_the_answer_cannot_be_written_the_findings_say_they_are_notes(base, monkeypatch):
    monkeypatch.setattr(research, "LISTED", 2)
    r = deep(base, Model(write=lambda _t: {"frases": 3}))
    assert "Não consegui escrever a resposta" in r["answer"] and "Ficou 1 achado de fora" in r["answer"] and len(r["citations"]) == 2


def test_a_researched_answer_and_a_quick_one_are_marked_apart(base):
    both = {"question": QUESTION, "uid": None, "groups": True, "citations": []}
    memoria.save_verdict(base.con, **both, route="busca", answer="a", verdict="errado", expected="era a Ana")
    memoria.save_verdict(base.con, **both, route="pesquisa", answer="b", verdict="ok")
    assert memoria.find_verdict(base.con, QUESTION)["expected"] == "era a Ana"
    assert memoria.find_verdict(base.con, QUESTION, deep=True)["verdict"] == "ok"
    assert memoria.verdict_counts(base.con)["total"] == 2
    memoria.clear_verdict(base.con, memoria.verdict_id(QUESTION, deep=True))
    assert [v["route"] for v in memoria.list_verdicts(base.con)] == ["busca"]


def test_a_research_an_index_build_and_a_question_run_side_by_side(monkeypatch):
    from contacts.web import memoria_api, server

    started = []
    for name, busy in (("JOBS", {"label": "i", "meta": {"kind": "memoria_index"}}), ("ASK_JOBS", None), ("DEEP_JOBS", {"label": "p", "meta": {}})):
        jobs = server.Jobs()
        monkeypatch.setattr(jobs, "running", lambda busy=busy: busy)
        monkeypatch.setattr(jobs, "start", lambda *a, name=name, **k: started.append(name) or {"id": "0" * 12})
        monkeypatch.setattr(memoria_api, name, jobs)
    con = sqlite3.connect(":memory:")
    memoria_api.post_ask(con, {}, {"question": QUESTION})
    memoria_api.post_ask(con, {}, {"question": QUESTION, "deep": True})
    assert started == ["ASK_JOBS", "DEEP_JOBS"]
