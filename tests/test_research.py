"""The research mode of Ask: several searches, findings with a source, the path. Invented archive, no model."""

from __future__ import annotations

import re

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
    _add_contact(con, 3, "pbru00003", "Bruno Lima", "bruno@inventario.example", [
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
