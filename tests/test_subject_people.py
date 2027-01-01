"""People by subject, each with the message that shows it. Invented archive only, no model."""

from __future__ import annotations

import pytest
from test_sheets import _add_contact, _build_base, _ts

from contacts import db, interactions, memoria, people_query, subject_people

NOW = "2026-12-30"


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "subject.db")
    con = _build_base(tmp_path / "subject.db")
    people = [
        ("pana00002", "Ana Prado", ["Voltei ontem do retiro de vipassana, dez dias em silêncio.", "Vamos almoçar na terça?"]),
        ("pbru00003", "Bruno Valgrande", ["Vi um filme sobre vipassana, nunca tive coragem de ir.", "O relatório segue em anexo."]),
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
    ("Chi ha fatto yoga?", True), ("Quem é a Ana?", False), ("Chicago trip: where did we stay?", False),
    ("Chimarrão: onde comprei?", False), ("The whole trip to the lake", False), ("Who was the plumber?", False), ("Como foi 2009?", False), ("O que a Ana disse sobre pessoas?", False),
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
    assert [p["name"] for p in r["mentioned"]] == ["Bruno Valgrande"]        # wrote about it, and never went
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
    assert {p["name"] for p in r["mentioned"]} == {"Ana Prado", "Bruno Valgrande", "Diego Reis"}
    assert "não conferi ninguém" in r["answer"]


def add(m, pid, name, mails):
    """One more invented person (their emails), and the archive as it is now."""
    uid = f"p{name.split()[0].lower():0<4.4}{pid:04d}"
    _add_contact(m.con, pid, uid, name, f"{uid}@inventario.example", mails)
    return now(m)


def now(m):
    interactions.build(m.con, quiet=True)
    memoria.index(m.con, m.mem, quiet=True)
    return memoria.Memoria(con=m.con, mem=m.mem, now=_ts(NOW))


def says(*words):
    return lambda _q, _n, passages, _m: 0.9 if any(w in p["text"] for p in passages for w in words) else 0.1


def listed(m, question, filters, unused, check, read=()):
    """The answer to a list whose filters are already read."""
    u = {"intent": "people_list", "filters": people_query.normalize(filters), "unused": unused, "model_read": [],
         "reading": {"read": list(read), "thresholds": []}, "plan": memoria.search_plan(m, question)}
    return subject_people.answer(m, question, "pt", u, "x", None, check)


def test_the_lists_own_filters_still_hold(base):
    base.con.execute("UPDATE closeness SET today = 90, peak = 90 WHERE person_id = 5")
    base.con.commit()
    found = listed(base, "Quem já fez vipassana?", {"min_received": 1}, ["vipassana"], went)
    assert [p["name"] for p in found["people"]] == ["Diego Reis", "Ana Prado"]      # as sure as the other, and closer today
    assert "Entendi:" in found["answer"] and "vipassana" in found["answer"]
    assert listed(base, "Quem já fez vipassana?", {"min_received": 50}, ["vipassana"], went) is None
    one = listed(base, "A pessoa mais próxima que fez vipassana", {"min_received": 1, "limit": 1}, ["vipassana"], went, ["limit"])
    assert [p["name"] for p in one["people"]] == ["Diego Reis"] and len(one["table"]["rows"]) == 1
    assert "Ana Prado" not in [p["name"] for p in one["mentioned"]]     # she did it too: one was asked for


def test_the_model_is_asked_only_about_what_the_filters_did_not_take(base):
    asked = []
    listed(base, "3 amigos próximos que fizeram vipassana", {"min_received": 1}, ["vipassana"], lambda q, *_a: asked.append(q) or 0.0)
    assert asked and all(q.endswith('confira só esta parte: "vipassana') for q in asked)


def test_a_filtered_list_with_nobody_confirmed_keeps_its_own_answer(base):
    assert listed(base, "Meus amigos que fizeram vipassana", {"min_received": 1}, ["vipassana"], lambda *_a: 0.0) is None


def test_the_message_is_inside_the_period_and_the_channel_and_meeting_someone_is_not_writing(base):
    m = add(base, 9, "Eva Sales", [("2015-02-01", 0, "Adoro jazz, toco toda semana."), ("2018-06-01", 0, "Adoro jazz ao vivo também.")])
    jazz = says("Adoro jazz")
    r = listed(m, "Quem falava de jazz em 2015?", {"start": _ts("2015-01-01", 0), "end": _ts("2016-01-01", 0)}, ["jazz"], jazz)
    assert [c["date"][:4] for c in r["citations"]] == ["2015"]
    r = listed(m, "Quem conheci em 2015 que adora jazz?", {"first_after": _ts("2015-01-01", 0), "first_before": _ts("2016-01-01", 0)}, ["jazz"], says("ao vivo"))
    assert [c["date"][:4] for c in r["citations"]] == ["2018"]
    assert listed(m, "Quem fala de jazz nas conversas?", {"channel": "conversas"}, ["jazz"], jazz) is None


def test_a_rare_verb_is_not_the_subject(base):
    for n in range(20, 32):
        _add_contact(base.con, n, f"pfut{n:05d}", f"Pessoa Inventada {n}", f"f{n}@inventario.example", [(f"2018-02-{n - 10:02d}", 0, "O futebol de domingo foi bom.")])
    m = add(base, 9, "Eva Sales", [("2015-02-01", 0, "Adoro o sofá novo.")])
    r = listed(m, "Liste quem adora futebol", {}, ["adora", "futebol"], lambda *_a: 0.0)
    assert len(r["mentioned"]) == 12 and "Eva Sales" not in [p["name"] for p in r["mentioned"]]
    assert subject_people._telling(m, ["adora"]) == ["adora"]       # with no other word, the verb is all there is


def test_a_word_the_closest_people_list_cannot_use_is_not_a_subject(base):
    add(base, 9, "Eva Sales", [("2015-02-01", 0, "Sinceramente, gostei.")])
    m = now(base)
    assert listed(m, "Quem são as pessoas mais próximas de mim, sinceramente?", {}, ["sinceramente"], lambda *_a: 0.0, ["order", "superlative"]) is None


def test_someone_with_hundreds_of_messages_does_not_push_the_others_out(base, monkeypatch):
    monkeypatch.setattr(subject_people, "MAX_PEOPLE", 3)
    add(base, 9, "Eva Sales", [(f"20{10 + n // 250:02d}-{n % 12 + 1:02d}-{n % 28 + 1:02d}", 0, f"Jazz número {n}: que jazz bom, jazz demais.") for n in range(320)])
    m = add(base, 10, "Hugo Melo", [("2016-05-01", 0, "Ontem foi um dia comprido no trabalho e em casa também, mas pratico jazz desde menino. " + "E a vida segue, entre contas e consertos. " * 9)])
    r = memoria.ask("Quem pratica jazz?", memoria=m, chat=no_answer, who_check=says("jazz", "Jazz"))
    assert {p["name"] for p in r["people"]} == {"Eva Sales", "Hugo Melo"}


def test_only_what_a_person_wrote_makes_them_someone_who_wrote_about_it(base):
    """The owner's own email, and a word a filter already took, say nothing about the person."""
    add(base, 9, "Eva Sales", [("2015-02-01", 1, "Comecei a praticar xadrez, acredita?"), ("2015-03-01", 0, "Que bom! Beijos da Eva.")])
    m = add(base, 10, "Hugo Melo", [("2016-05-01", 0, "Pratico xadrez desde menino, toda semana."), ("2016-06-01", 0, "Lisboa está linda.")])
    r = listed(m, "Quem mora em Lisboa e pratica xadrez?", {}, ["pratica", "xadrez"], lambda *_a: 0.0)
    assert [p["name"] for p in r["mentioned"]] == ["Hugo Melo"]
    asked = []
    memoria.ask("Quem pratica xadrez?", memoria=m, chat=no_answer, who_check=lambda _q, n, *_a: asked.append(n) or 0.0)
    assert "Eva Sales" in asked                     # what the owner wrote to her alone may still say it


def test_a_copied_email_says_nothing_about_who_was_copied(base):
    m = add(base, 9, "Eva Sales", [("2015-02-01", 0, "Pratico xadrez toda semana.")])
    mid = m.con.execute("SELECT a.message_id FROM message_addresses a JOIN addresses d ON d.id = a.address_id WHERE d.email LIKE 'peva%' LIMIT 1").fetchone()[0]
    m.con.execute("INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, 4, 'cc', 'Carla Nunes')", (mid,))
    m.con.execute("UPDATE messages SET body_new = body_new || ' Abraço.' WHERE id = ?", (mid,))
    m.con.commit()
    m = now(m)
    assert m.mem.execute("SELECT COUNT(*) FROM passages WHERE people LIKE '%Eva Sales%' AND people LIKE '%Carla Nunes%'").fetchone()[0] == 1
    r = memoria.ask("Quem pratica xadrez?", memoria=m, chat=no_answer, who_check=says("xadrez"))
    assert [p["name"] for p in r["people"]] == ["Eva Sales"] and not r["mentioned"]


def test_in_a_conversation_the_quote_is_a_whole_line_the_person_wrote(base):
    con = base.con
    _add_contact(con, 12, "panr00012", "Ana Reis", "anr@inventario.example", [("2018-01-02", 0, "Oi, tudo certo por aqui.")])
    for pid in (2, 3, 12):
        con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'phone', ?)", (700 + pid, f"+1555000{pid:04d}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, 700 + pid))
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (70, 'whatsapp', 'g1', 'Turma', 1)")
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (71, 'whatsapp', 'c1', NULL, 0)")
    con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (71, 702)")
    lines = [(70, 703, "Eu nunca fui, acho o curso de cerâmica caro, fiz as contas: cerâmica é caro"), (70, 712, "fiz cerâmica? eu não"),
             (70, 702, "Fiz o curso de cerâmica na serra"), (71, None, "e a cerâmica?"), (71, 702, "fiz cerâmica ontem, adorei"), (71, None, "que bom")]
    con.executemany("INSERT INTO chat_messages(thread_id, ts, from_me, sender_id, kind, text) VALUES (?, ?, ?, ?, 'text', ?)",
                    [(tid, _ts("2018-03-04", 10) + n * 60, int(sender is None), sender, text) for n, (tid, sender, text) in enumerate(lines)])
    con.commit()
    m = now(base)
    for only, said in (("group", "Ana Prado: Fiz o curso de cerâmica na serra"), ("chat", "Ana: fiz cerâmica ontem, adorei")):
        r = memoria.ask("Quem já fez cerâmica?", memoria=m, chat=no_answer,
                        who_check=lambda _q, n, ps, _m, only=only: 0.9 if n == "Ana Prado" and any(p["kind"] == only for p in ps) else 0.0)
        assert [(p["name"], p["quote"]) for p in r["people"]] == [("Ana Prado", said)]
    assert {p["name"] for p in r["mentioned"]} == {"Bruno Valgrande", "Ana Reis"}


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


def test_quote_shows_the_words_around_the_subject():
    text = "Oi! " + "Uma frase qualquer sobre o tempo. " * 12 + "Fiz vipassana na serra. " + "Outra frase qualquer. " * 12
    said = subject_people.quote(text, ["vipassana"])
    assert "vipassana" in said and said.startswith("…") and said.endswith("…") and len(said) < 200
