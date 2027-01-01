"""People by subject, each with the message that shows it. Invented archive only, no model."""

from __future__ import annotations

import pytest
from test_sheets import _add_contact, _build_base, _ts

from contacts import db, interactions, memoria, subject_people

NOW = "2026-12-30"


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "subject.db")
    con = _build_base(tmp_path / "subject.db")
    people = [
        ("pana00002", "Ana Prado", ["Voltei ontem do retiro de vipassana, dez dias em silêncio.", "Vamos almoçar na terça?"]),
        ("pbru00003", "Bruno Lima", ["Vi um filme sobre vipassana, nunca tive coragem de ir.", "O relatório segue em anexo."]),
        ("pcar00004", "Carla Nunes", ["Comprei um sofá novo para a sala.", "Feliz aniversário!"]),
        ("pdie00005", "Diego Reis", ["Fiz vipassana em 2012 e recomendo muito.", "Chego às oito."]),
    ]
    for n, (uid, name, mails) in enumerate(people, start=2):
        _add_contact(con, n, uid, name, f"{uid}@inventario.example", [(f"2019-0{i + 3}-1{n}", 0, text) for i, text in enumerate(mails)])
    interactions.build(con, quiet=True)
    mem = memoria.connect(":memory:")
    memoria.index(con, mem, quiet=True)
    yield memoria.Memoria(con=con, mem=mem, now=_ts(NOW))
    mem.close()
    con.close()


def went(_question, _name, passages, _model):
    return 0.9 if any("Voltei ontem" in p["text"] or "Fiz vipassana" in p["text"] for p in passages) else 0.1


def no_answer(_m, _msgs, schema):
    return {"acao": "nao_encontrei", "consulta": "", "resposta": "", "citacoes": []} if schema is memoria.STEP_SCHEMA else {}


@pytest.mark.parametrize("question, people", [
    ("Quem já fez vipassana?", True), ("Pessoas que entendem de vinho", True), ("Com quem já conversei sobre permacultura?", True),
    ("Quem dos meus amigos já correu maratona?", True), ("People who practise yoga", True), ("Which of my friends like jazz?", True),
    ("Lista de pessoas que tocam violão", True), ("A quem emprestei livros?", True), ("Quem é bom em xadrez?", True),
    ("Quem é a Ana?", False), ("Who was the plumber?", False), ("Como foi 2009?", False), ("O que a Ana disse sobre pessoas?", False),
])
def test_which_questions_ask_for_people(question, people):
    assert subject_people.asks_who(question) is people


def test_each_person_comes_with_the_message_that_shows_it(base):
    steps = []
    r = memoria.ask("Quem já fez vipassana?", memoria=base, chat=no_answer, who_check=went, progress=lambda *a: steps.append(a))
    assert r["found"] and {p["name"] for p in r["people"]} == {"Ana Prado", "Diego Reis"}
    cited = {c["n"]: c for c in r["citations"]}
    for person in r["people"]:
        assert "vipassana" in cited[person["cite"]]["text"] and "vipassana" in person["quote"]
        assert person["uid"] in {p["uid"] for p in cited[person["cite"]]["people"]}
    assert [p["name"] for p in r["mentioned"]] == ["Bruno Lima"]        # wrote about it, and never went
    assert [row["name"] for row in r["table"]["rows"]] == [p["name"] for p in r["people"]]
    assert "Carla Nunes" not in str(r)
    assert any(len(a) > 2 and "pessoas" in a[2] for a in steps) and [a[2] for a in steps if len(a) > 2][-1] == ""


def test_the_message_shown_is_the_one_that_says_it_and_not_the_closest_to_the_words(base):
    _add_contact(base.con, 9, "peva00009", "Eva Sales", "eva@inventario.example", [
        ("2020-02-01", 0, "vipassana vipassana vipassana: o que é vipassana, afinal?"), ("2020-06-01", 0, "Fiz vipassana na serra, gostei.")])
    interactions.build(base.con, quiet=True)
    memoria.index(base.con, base.mem, quiet=True)
    m = memoria.Memoria(con=base.con, mem=base.mem, now=_ts(NOW))
    r = memoria.ask("Quem já fez vipassana?", memoria=m, chat=no_answer, who_check=went)
    eva = next(p for p in r["people"] if p["name"] == "Eva Sales")
    assert "na serra" in next(c for c in r["citations"] if c["n"] == eva["cite"])["text"]


def test_nobody_confirmed_goes_back_to_the_usual_answer(base):
    r = memoria.ask("Quem já fez vipassana?", memoria=base, chat=no_answer, who_check=lambda *_a: 0.0)
    assert r["data"].get("intent") != "subject_people"


def test_the_model_off_still_says_who_wrote_about_it(base):
    def off(*_a):
        raise OSError("connection refused")

    r = memoria.ask("Lista de pessoas que já fizeram vipassana", memoria=base, chat=no_answer, who_check=off)
    assert r["data"]["intent"] == "subject_people" and not r["people"] and r["model"] is None
    assert {p["name"] for p in r["mentioned"]} == {"Ana Prado", "Bruno Lima", "Diego Reis"}
    assert "não conferi ninguém" in r["answer"]


def test_the_lists_own_filters_still_hold(base):
    base.con.execute("UPDATE closeness SET today = 90, peak = 90 WHERE person_id = 5")
    base.con.commit()
    found = subject_people.answer(base, "Quem já fez vipassana?", "pt", memoria.search_plan(base, "Quem já fez vipassana?"), {"min_received": 1, "last_after": None}, "x", None, went)
    assert {p["name"] for p in found["people"]} == {"Ana Prado", "Diego Reis"}
    assert found["people"][0]["name"] == "Diego Reis"                  # as sure as the other, and closer today
    only = subject_people.answer(base, "Quem já fez vipassana?", "pt", memoria.search_plan(base, "Quem já fez vipassana?"), {"min_received": 50}, "x", None, went)
    assert only is None


def test_in_a_group_only_who_wrote_about_it_counts():
    people = [["u1", "Ana Prado"], ["u2", "Bruno Lima"]]
    body = "Ana Prado: fui num retiro de vipassana\nBruno Lima: que legal"
    assert subject_people._speakers(body, people, ["vipassana"]) == {"u1"}


def test_a_question_that_is_not_for_a_list_gives_up_early(base):
    for n in range(20, 50):
        _add_contact(base.con, n, f"pcon{n:05d}", f"Pessoa Inventada {n}", f"c{n}@inventario.example", [(f"2018-02-{n % 27 + 1:02d}", 0, f"O jogo de xadrez número {n} foi bom.")])
    interactions.build(base.con, quiet=True)
    memoria.index(base.con, base.mem, quiet=True)
    m = memoria.Memoria(con=base.con, mem=base.mem, now=_ts(NOW))
    asked = []
    no = lambda *a: asked.append(a[1]) or 0.0  # noqa: E731
    memoria.ask("Quem ganhou o jogo de xadrez?", memoria=m, chat=no_answer, who_check=no)
    assert len(asked) == subject_people.GIVE_UP
    asked.clear()
    r = memoria.ask("Lista de pessoas que jogam xadrez", memoria=m, chat=no_answer, who_check=no)
    assert len(asked) == 30 and len(r["mentioned"]) == 30


def test_in_a_conversation_the_quote_is_one_whole_line_the_persons_before_the_owners():
    text = "EU: e o vipassana?\nAna: fiz vipassana na serra\nEU: que bom\nAna: foi mesmo"
    assert subject_people.quote(text, ["vipassana"], "Ana Prado") == "Ana: fiz vipassana na serra"
    assert subject_people.quote(text, ["meditacao"], "Ana Prado").startswith("EU: e o vipassana?")


def test_quote_shows_the_words_around_the_subject():
    text = "Oi! " + "Uma frase qualquer sobre o tempo. " * 12 + "Fiz vipassana na serra. " + "Outra frase qualquer. " * 12
    said = subject_people.quote(text, ["vipassana"])
    assert "vipassana" in said and said.startswith("…") and said.endswith("…") and len(said) < 200
