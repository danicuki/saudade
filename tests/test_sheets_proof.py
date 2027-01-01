"""What a note may rest on, when Ask is told a whole story instead of one fact, and what survives a night
with no model. Invented archive only."""

from __future__ import annotations

import json
import re

import pytest
from test_sheets import _add_contact, _build_base, _same_day, _ts  # noqa: F401

from contacts import db, interactions, memoria, shape, sheet_proof, sheets, story, story_notes

TODAY = "2026-12-30"


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "proof.db")
    con = _build_base(tmp_path / "proof.db")
    mem = memoria.connect(":memory:")
    yield con, mem
    mem.close()
    con.close()


def _read(con, pid, lines=None, **kw):
    """Notes for one person: a function of the numbered lines shown, or one note per line."""
    def chat(_m, msgs, **_kw):
        shown = re.findall(r"^(#\d+) \[(\d{4}-\d\d-\d\d) [^\]]*\] \w+: (?:\(assunto:[^)]*\) )?(.*)$", msgs[-1]["content"], re.M)
        return "\n".join(lines(shown) if lines else [f"- {day}: CONTATO: {text.rstrip('.')} ({n})." for n, day, text in shown])

    story_notes.read_person_notes(con, pid, model=story.MODEL, lang="pt", today=TODAY, chat=chat, **kw)


def _chat_thread(con, pid, messages):
    """messages: [(day, hour, text)], all from the contact, on one WhatsApp chat."""
    con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'phone', ?)", (900 + pid, f"+1555000{pid:04d}"))
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, 900 + pid))
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (?, 'whatsapp', ?, NULL, 0)", (pid, f"w{pid}"))
    con.execute("INSERT INTO chat_members(thread_id, identity_id) VALUES (?, ?)", (pid, 900 + pid))
    con.executemany("INSERT INTO chat_messages(thread_id, ts, from_me, sender_id, kind, text) VALUES (?, ?, 0, ?, 'text', ?)",
                    [(pid, _ts(day, hour), 900 + pid, text) for day, hour, text in messages])
    con.commit()


def _plan(m, question, uid=None):
    return memoria.search_plan(m, question, uid=uid)


def test_only_a_question_with_no_subject_of_its_own_gets_the_whole_story(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [(f"{y}-05-10", 0, f"Notícias do ateliê número {y}, com tinta e argila.") for y in range(2015, 2024)])
    interactions.build(con, quiet=True)
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts(TODAY))
    wide = ["Como foi 2019?", "O que rolou em 2019?", "O que marcou 2015?", "Como andava minha vida em 2015?",
            "O que eu estava fazendo em 2015?", "What was I doing in 2015?", "What was my 2019 mostly about?",
            "Com'è stato il mio 2019?", "Como mudou minha relação com a Ana Prado?", "Como foi 2019 com a Ana Prado?",
            "Como foi o último ano?", "Como foram os últimos 12 meses?", "How was the last year?",
            "Como mudou minha relação com a Ana Prado nos últimos 5 anos?", "Como foram os últimos dois anos?",
            "How has my life changed over the last ten years?", "O que aconteceu na minha vida nos últimos 10 anos?",
            "Quem é a Ana Prado?", "Me conta a história da minha amizade com a Ana Prado", "Faça um panorama de 2018"]
    one_fact = ["Que presente a Ana Prado me deu em 2019?", "Resuma minha última conversa com a Ana Prado",
                "O que a Ana Prado me falou por último?", "Quem foi o encanador que a Ana Prado indicou?",
                "Quando a Ana Prado mudou o endereço?", "Quantos anos a Ana Prado fez em 2019?",
                "O que a Ana Prado disse ontem?", "Onde foi a exposição de 2019?",
                "O que a Ana Prado disse sobre a mudança?", "Como foi a mudança da Ana Prado?", "Em que ano a Ana Prado mudou?",
                "O que a Ana Prado disse sobre a mudança em 2019?", "Como foi a mudança da Ana Prado em 2019?",
                "Fale da mudança da Ana Prado em 2019", "O que a Ana Prado está fazendo?", "What is Ana Prado up to?", "O que a Ana Prado fez?", "What did Ana Prado do?"]
    for question in wide + one_fact:
        assert sheets.is_wide_or_relationship(question, _plan(m, question)) is (question in wide), question


def test_a_specific_question_reads_on_until_a_clear_answer_with_or_without_notes(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [(f"2019-{1 + n % 12:02d}-{1 + n:02d}", 0, f"Um presente para a feira número {n}, presente bonito.") for n in range(20)]
                 + [("2019-11-28", 0, "Mandei pelo correio o relógio de parede, é o teu presente de aniversário deste ano; "
                                      + "espero que chegue inteiro e que combine com a sala. " * 6)])
    interactions.build(con, quiet=True)
    _read(con, 2)
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts(TODAY))
    asked = []

    def chat(_m, msgs, schema):
        if schema is not memoria.STEP_SCHEMA:
            return {}                                   # the planner's turn
        asked.append(msgs)
        text = msgs[-1]["content"]
        found = re.search(r"^\[(P\d+)\][^\n]*\n[^\n]*relógio", text, re.M) or re.search(r"^\[(P\d+)\]", text, re.M)
        return {"acao": "nao_encontrei", "consulta": "", "resposta": "Um presente.", "citacoes": [found.group(1)]}

    r = memoria.ask("Que presente a Ana Prado me deu em 2019?", memoria=m, chat=chat,
                    check=lambda _q, cited, _m: 0.9 if "relógio" in cited[0]["text"] else 0.1)
    assert r["found"] and "relógio" in r["citations"][0]["text"]
    assert len(asked) == 3                              # the first two batches had no clear answer
    assert not any(text in asked[0][0]["content"] for text in memoria.SYSTEM_WIDE.values())


def test_the_notes_never_cost_a_specific_question_a_message_the_search_had_found(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [(f"2019-{1 + n % 12:02d}-{1 + n % 28:02d}", 0, f"Um presente para a feira número {n}, presente bonito, cor {n * 7}.") for n in range(40)])
    interactions.build(con, quiet=True)
    _read(con, 2)
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts(TODAY))

    def chat(_m, msgs, schema):
        return {"acao": "nao_encontrei", "consulta": "", "resposta": "", "citacoes": []} if schema is memoria.STEP_SCHEMA else {}

    def read():
        r = memoria.ask("Que presente a Ana Prado me deu em 2019?", memoria=m, chat=chat, check=lambda *_a: 0.1)
        return {c["key"] for c in r["consulted"]}

    with_notes = read()
    assert mem.execute("DELETE FROM sheet_notes").rowcount
    alone = read()
    assert len(alone) == memoria.TOP_K * memoria.READS and alone <= with_notes


def test_a_note_never_brings_a_message_from_outside_the_period_asked(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [("2019-03-05", 0, "A marcenaria entregou a estante nova."), ("2019-11-20", 0, "A marcenaria fechou de vez.")])
    interactions.build(con, quiet=True)
    _read(con, 2, lambda shown: [f"- 2019: CONTATO falou da marcenaria, a estante e o fecho ({shown[0][0]}, {shown[1][0]})."])
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts(TODAY))
    _wide, notes, pids = sheets.open_context(m, "O que a Ana Prado disse sobre a marcenaria em março de 2019?",
                                             _plan(m, "O que a Ana Prado disse sobre a marcenaria em março de 2019?"))
    days = {memoria._day(ts) for (ts,) in mem.execute(f"SELECT ts FROM passages WHERE id IN ({','.join(map(str, pids))})")}
    assert notes and days == {"2019-03-05"}


def test_the_part_and_the_hour_that_say_it_are_the_proof(base):
    con, mem = base
    filler = "Hoje choveu muito e a rua ficou cheia de folhas, nada de especial por aqui. " * 25
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [("2021-04-10", 0, filler + "Ah, e comprei finalmente o veleiro azul do estaleiro.")])
    _chat_thread(con, 2, [("2022-06-01", 9, "bom dia, tudo certo por aí? o tempo está ótimo"),
                          ("2022-06-01", 20, "passei no concurso do tribunal, nem acredito"),
                          ("2022-06-02", 9, "oi"), ("2022-06-02", 21, "o meu irmão chegou de Lisboa com as malas todas")])
    interactions.build(con, quiet=True)
    _read(con, 2, lambda shown: [f"- {day}: {note} ({n})." for (n, day, _t), note in zip(shown, (
        "CONTATO comprou o veleiro azul do estaleiro", "CONTATO passou no concurso do tribunal", "O irmão de CONTATO chegou de Lisboa"))])
    memoria.index(con, mem, quiet=True)
    rows = mem.execute("SELECT text, passage_keys FROM sheet_notes ORDER BY sort_day").fetchall()
    assert len(rows) == 3
    for (text, keys), said in zip(rows, ("veleiro azul", "concurso do tribunal", "Lisboa")):
        keys = json.loads(keys)
        assert len(keys) == 1, text
        assert said in mem.execute("SELECT body FROM passages WHERE key = ?", keys).fetchone()[0]


@pytest.mark.parametrize("note, said, lang, denied", [
    ("CONTATO passou no concurso do tribunal", "não dormi nada essa noite / passei no concurso do tribunal", "pt", False),
    ("CONTATO comprou o barco", "de nada, comprei o barco ontem", "pt", False),
    ("CONTATO bought the boat", "No problem, I bought the boat", "en", False),
    ("CONTATO compró el barco", "No te preocupes, compré el barco", "es", False),
    ("CONTATO ha comprato la barca", "Non preoccuparti, ho comprato la barca", "it", False),
    ("CONTATO wants to sell the house", "I don’t want to sell the house", "en", True),
    ("CONTATO does not want to sell the house", "I don’t want to sell the house", "en", False),
    ("CONTATO could travel in June", "I couldnt travel in June", "en", True),
    ("CONTATO não aceitou a proposta", "Aceitei a proposta da editora! Não esquece o bolo.", "pt", True),
    ("CONTATO não aceitou a proposta", "A proposta da editora? Não aceitei. Beijos.", "pt", False),
    ("CONTATO vendeu a casa da praia", "I did not sell the beach house", "en", True),
    ("CONTATO vendeu a casa da praia", "Non ho venduto la casa al mare", "it", True),
    ("CONTATO vendeu a casa da praia", "I sold the beach house", "en", False),
    ("CONTATO comprou um carro", "Não vendi a casa mas comprei um carro", "pt", False),
    ("CONTATO comprou a casa", "Infelizmente, não comprei.", "pt", True),
    ("CONTATO comprou a casa da serra", "Oi, tudo bem? / a casa da serra / não comprei", "pt", True),
    ("CONTATO comprou o bolo de cenoura", "Você não vem? Comprei o bolo de cenoura", "pt", False),
    ("CONTACT got the job at the museum", "Why didn't you call? I got the job at the museum", "en", False),
    ("CONTATO vendeu a casa da praia", "Hi, I did not sell the beach house", "en", True),
    ("CONTATO comprou o apartamento da praia", "Não vou viajar em maio porque comprei o apartamento da praia", "pt", False),
    ("CONTATO passou no concurso", "Não acredito que passei no concurso", "pt", False),
    ("CONTATO não vendeu a casa da praia", "Vendi a casa da praia ontem. A casa nova não tem quintal.", "pt", True),
    ("CONTATO perdeu o emprego", "Não perdi o emprego, ufa. Quase perdi o ônibus.", "pt", True),
    ("CONTATO perdeu o emprego", "Perdi o emprego. Só não perdi o ônibus.", "pt", False),
])
def test_a_not_counts_only_when_it_is_about_the_same_thing(note, said, lang, denied):
    note_lang = lang if note.split()[1] in ("bought", "wants", "does", "could", "got", "compró", "ha") else "pt"
    assert sheet_proof._denied(note, note_lang, [said], lang) is denied


def test_a_bad_night_never_costs_a_year_its_summary(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [(f"2021-0{n}-10", 0, f"Conversamos sobre a cerâmica na oficina {n}.") for n in range(1, 6)])
    interactions.build(con, quiet=True)
    _read(con, 2)

    def write(reply, **kw):
        return sheets.write_year_sheets(con, mem, lang="pt", today=TODAY, chat=lambda *_a, **_kw: reply, **kw)

    kept = lambda: con.execute("SELECT text FROM year_sheets").fetchall()  # noqa: E731
    assert write("Vocês falaram da cerâmica na oficina [N1].")["written"] == 1
    good = kept()
    con.execute("UPDATE year_sheets SET input_hash = 'x'")
    r = write("Foi um ano tranquilo, sem códigos.")
    assert (r["written"], r["empty_cut"]) == (0, 1) and kept() == good
    r = write("Foi um ano tranquilo, sem códigos.")
    assert (r["current"], r["empty_cut"]) == (1, 0)                     # the same notes are not asked again every night

    # The messages were imported again under other keys: the summary follows them.
    con.execute("UPDATE messages SET gm_msgid = 'novo' || gm_msgid")
    con.commit()
    assert write("Vocês falaram da cerâmica na oficina [N1].")["written"] == 1
    assert mem.execute("SELECT COUNT(*) FROM sheet_years").fetchone()[0] == 1

    # The only person of that year is a company after all: no notes, no summary, once everyone is read.
    con.execute("UPDATE people SET kind = 'organizacao' WHERE id = 2")
    con.commit()
    write("")
    assert kept()
    write("", complete=True)
    assert not kept()


def test_a_new_message_does_not_take_the_years_notes_away_until_it_is_read(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [(f"2026-0{n}-10", 0, f"Conversamos sobre a cerâmica na oficina {n}.") for n in range(1, 9)])
    _add_contact(con, 3, "pbia00003", "Bia Rocha", "bia@inventario.example", [("2026-01-05", 0, "Olá do outro lado da serra.")])
    interactions.build(con, quiet=True)
    _read(con, 2)
    memoria.index(con, mem, quiet=True, today=TODAY)
    proven = lambda: mem.execute("SELECT COUNT(*) FROM sheet_notes WHERE backed = 1 AND uid = 'pana00002'").fetchone()[0]  # noqa: E731
    assert proven() == 8

    def message(mid, day, text, sender=2):
        con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new) VALUES (?, ?, ?, ?, 'Conversa', ?, ?)",
                    (mid, f"n{mid}", f"n{mid}", _ts(day), text, text))
        con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 0, 1)", (mid,))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (mid, sender))
        con.execute("INSERT INTO message_addresses VALUES (?, 1, 'to', NULL)", (mid,))
        con.commit()
        interactions.build(con, quiet=True)
        memoria.index(con, mem, quiet=True, today=TODAY)

    message(500, "2026-10-01", "Oi, tudo certo por aí?")
    assert proven() == 8
    message(501, "2026-10-02", "Chego amanhã de comboio, espera por mim.")
    assert proven() == 8
    _read(con, 2)                                       # read at last: the new notes take their place
    memoria.index(con, mem, quiet=True, today=TODAY)
    assert proven() == 10

    # A note whose messages the owner gave to someone else does not wait: it goes.
    message(502, "2026-10-03", "Mais uma novidade da oficina de cerâmica.")
    assert proven() == 10
    con.execute("UPDATE person_identities SET person_id = 3 WHERE identity_id = 2")
    con.commit()
    interactions.build(con, quiet=True)
    memoria.index(con, mem, quiet=True, today=TODAY)
    assert proven() == 0


def test_the_open_year_is_summed_up_with_tonights_messages_and_not_every_night(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [(f"2026-0{n}-10", 0, f"Conversamos sobre a cerâmica na oficina {n}.") for n in range(1, 6)])
    interactions.build(con, quiet=True)
    memoria.index(con, mem, quiet=True, today=TODAY)
    asked = []

    def night(day, text):
        if text:
            mid = 600 + len(asked) + int(day[-2:])
            con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new) VALUES (?, ?, ?, ?, 'Conversa', ?, ?)",
                        (mid, f"n{mid}", f"n{mid}", _ts(day), text, text))
            con.execute("INSERT INTO message_flags VALUES (?, 0, 0, 0, 0, 0, 0, 0, 1)", (mid,))
            con.execute("INSERT INTO message_addresses VALUES (?, 2, 'from', NULL)", (mid,))
            con.execute("INSERT INTO message_addresses VALUES (?, 1, 'to', NULL)", (mid,))
            con.commit()
            interactions.build(con, quiet=True)
        _read(con, 2)
        return sheets.write_year_sheets(con, mem, lang="pt", today=TODAY,
                                        chat=lambda _m, msgs, **_kw: asked.append(msgs[-1]["content"]) or "Falaram de cerâmica [N1].")["written"]

    assert night("2026-10-11", "O forno novo da oficina chegou hoje.") == 1
    assert "forno novo" in asked[0]                     # its message was indexed before the summary
    assert [night(f"2026-10-{d}", f"Mais uma peça de cerâmica, a número {d}.") for d in (12, 13, 14)] == [0, 0, 0]
    con.execute("UPDATE year_sheets SET created_at = created_at - 8 * 86400")
    con.commit()
    assert night("2026-10-15", None) == 1


def test_one_person_who_never_reads_does_not_hold_every_years_summary(base):
    con, _mem = base
    for pid, name in ((2, "Ana Prado"), (3, "Bia Rocha"), (4, "Caio Lemos")):
        _add_contact(con, pid, f"ppessoa{pid:03d}", name, f"p{pid}@inventario.example",
                     [(f"2019-{1 + n % 12:02d}-10", n % 2, f"Conversa {n} sobre a oficina de {name}.") for n in range(24)], today_score=30.0 - pid)
    interactions.build(con, quiet=True)
    con.commit()

    def reader(_m, msgs, **_kw):
        if "Caio Lemos" in msgs[-1]["content"]:
            raise RuntimeError("this block always fails")
        return "- 2019: CONTATO falou da oficina (#1)."

    mem = memoria.connect(":memory:")
    r = sheets.read_sheets(con, mem=mem, lang="pt", today=TODAY, quiet=True, min_messages=20, chat=reader,
                           year_chat=lambda *_a, **_kw: "Falaram da oficina [N1].")
    assert r["failed"] >= 1 and r["years_written"] == 1
    mem.close()


def test_a_wide_question_leaves_room_for_the_models_own_searches(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [(f"2019-{1 + n % 12:02d}-{1 + n % 27:02d}", 0, f"Conversamos sobre a cerâmica, encontro {n}.") for n in range(30)]
                 + [(f"2019-0{n}-28", 0, f"O veleiro azul saiu do estaleiro pela vez {n}.") for n in range(1, 9)])
    interactions.build(con, quiet=True)
    _read(con, 2, lambda shown: [f"- {day}: CONTATO falou de cerâmica ({n})." for n, day, text in shown if "cerâmica" in text])
    memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=_ts(TODAY))
    prompts = []

    def chat(_m, msgs, _s):
        prompts.append(msgs[-1]["content"])
        return ({"acao": "buscar", "consulta": "veleiro estaleiro", "resposta": "", "citacoes": []} if len(prompts) == 1
                else {"acao": "responder", "consulta": "", "resposta": "O veleiro saiu [P1].", "citacoes": ["P1"]})

    memoria.ask("Como foi 2019 com a Ana Prado?", memoria=m, chat=chat)
    assert "veleiro" not in prompts[0] and prompts[1].count("O veleiro azul") >= 5


def test_notes_of_an_older_shape_are_made_again_and_the_word_index_with_them(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example", [("2019-05-10", 0, "Comprei um violino usado na feira.")])
    interactions.build(con, quiet=True)
    _read(con, 2)
    memoria.index(con, mem, quiet=True)
    mem.execute("INSERT INTO sheet_notes(uid, when_date, sort_day, end_day, text, block_hash, passage_keys, score, backed)"
                " VALUES ('pcaio0009', '2018', '2018-01-01', '2018-12-31', 'caio pintou o muro', 'velho', '[\"e:x:1\"]', 1, 1)")
    mem.execute("DELETE FROM meta WHERE key = 'sheets_shape'")
    mem.commit()
    sheets.sync_memoria(con, mem, today=TODAY)
    found = lambda w: [t for (t,) in mem.execute("SELECT text FROM sheet_notes_fts WHERE sheet_notes_fts MATCH ?", (w,))]  # noqa: E731
    assert found("caio") == [] and len(found("violino")) == 1
    mem.execute("INSERT INTO sheet_notes_fts(sheet_notes_fts, rank) VALUES ('integrity-check', 1)")


@pytest.mark.parametrize("answer, clean", [
    ("Mudou de casa [N1 -> P1].", "Mudou de casa [1]."), ("Mudou de casa [N1 e N2].", "Mudou de casa [1][2]."),
    ("Mudou de casa [N1-N3].", "Mudou de casa [1][2][3]."), ("Mudou de casa (N1, N2).", "Mudou de casa [1][2]."),
    ("Usou a máscara (N95) na rodovia N1 [N2].", "Usou a máscara (N95) na rodovia N1 [2]."),
    ("Mudou de casa [N1 ou N2].", "Mudou de casa [1][2]."), ("Mudou de casa [nota N1].", "Mudou de casa [1]."),
    ("Mudou de casa (N1: 2019).", "Mudou de casa (2019) [1]."), ("Mudou de casa (2019-03, N2).", "Mudou de casa (2019-03) [2]."),
    ("Mudou de casa [n1].", "Mudou de casa [1]."), ("Foi pela estrada (a rodovia N1) [N2].", "Foi pela estrada (a rodovia N1) [2]."),
])
def test_no_code_reaches_the_reader_raw(answer, clean):
    shown = {f"P{n}": {"id": n, "key": f"k{n}"} for n in (1, 2, 3)}
    notes = {f"N{n}": {"passage_keys": [f"k{n}"]} for n in (1, 2, 3)}
    text, cited, _ok = sheets.resolve_open_citations(None, {"resposta": answer, "citacoes": ["P1", "P2", "P3"]}, shown, notes)
    assert text == clean and len(cited) == 3


def test_two_people_who_got_the_same_letter_each_keep_their_note(base):
    con, mem = base
    for pid, uid, name in ((2, "pana00002", "Ana Prado"), (3, "pbia00003", "Bia Rocha")):
        _add_contact(con, pid, uid, name, f"p{pid}@inventario.example", [("2019-05-10", 0, "Convido-te para a festa da vindima.")])
    con.execute("UPDATE messages SET ts = ?", (_ts("2019-05-10"),))
    con.commit()
    interactions.build(con, quiet=True)
    _read(con, 2)
    _read(con, 3)
    for _ in range(3):
        memoria.index(con, mem, quiet=True, today=TODAY)
        assert [u for (u,) in mem.execute("SELECT uid FROM sheet_notes WHERE backed = 1 ORDER BY uid")] == ["pana00002", "pbia00003"]


def test_a_note_stored_while_the_years_are_written_reaches_ask_at_the_next_sync(base):
    con, mem = base
    for pid, uid, name in ((2, "pana00002", "Ana Prado"), (3, "pbia00003", "Bia Rocha")):
        _add_contact(con, pid, uid, name, f"p{pid}@inventario.example", [("2019-05-10", 0, f"{name} foi à festa da vindima.")])
    interactions.build(con, quiet=True)
    _read(con, 2)

    def writer(*_a, **_kw):
        _read(con, 3)                                   # another process, meanwhile
        return "Foram à festa da vindima [N1]."

    assert sheets.write_year_sheets(con, mem, lang="pt", today=TODAY, chat=writer)["written"] == 1
    assert sheets.sync_memoria(con, mem, today=TODAY)["backed"] == 2


@pytest.mark.parametrize("question, start", [
    ("o que a Ana disse nas últimas duas semanas de 2015?", "2015-01-01"),
    ("the last 2 weeks of December 2015", "2015-12-01"),
    ("nas últimas duas semanas da viagem", None),
    ("como foram as últimas duas semanas?", "2026-12-16"),
    ("nos últimos 12 meses de trabalho", "2026-01-04"),
])
def test_the_last_weeks_of_something_are_not_counted_from_today(question, start):
    period = memoria.parse_period(question, _ts(TODAY))
    assert (period and memoria._day(period["start"])) == start


@pytest.mark.parametrize("line", [
    "2021-04 – mudou de cidade", "- **2019-04-02**: mudou de cidade", "2019-04-02 14:30: mudou de cidade", "2019-04-02/05: mudou de cidade",
    "2019-04 a 06: mudou de cidade", "2019-04 – 2019-06: mudou de cidade", "[2019 a 2020] - mudou de cidade", "2019-04-02 mudou de cidade",
])
def test_the_privacy_check_looks_for_a_note_without_its_date(line):
    assert shape._NOTE_DATE_PREFIX.sub("", line) == "mudou de cidade"


def test_dates_a_reader_writes_in_other_ways():
    blk = story_notes.Block(first_day="2019-01-01", last_day="2019-12-31", first_year=2019, last_year=2019, text="", stamps=())
    for line in ("- 2019-04 - 2019-06: mudou de casa", "- 2019-04 até 2019-06: mudou de casa", "- 2019-04 to 2019-06: mudou de casa",
                 "- 2019-04, 2019-06: mudou de casa", "2019-04/2019-06: mudou de casa"):
        note, = sheet_proof.parse_note_lines(line, blk)
        assert (note.when_date, note.sort_day, note.end_day, note.text) == ("2019-04..2019-06", "2019-04-01", "2019-06-30", "mudou de casa"), line
    for line in ("- **2019-04**: mudou de casa", "2019-04 (e-mail): mudou de casa", "1. 2019-04: mudou de casa", "[2019-04]: mudou de casa",
                 "- 2019-04 – mudou de casa"):
        note, = sheet_proof.parse_note_lines(line, blk)
        assert (note.when_date, note.text) == ("2019-04", "mudou de casa"), line
    note, = sheet_proof.parse_note_lines("- 2019: mudou de casa", blk)
    assert (note.when_date, note.text) == ("2019", "mudou de casa")


def test_the_end_of_a_long_message_is_found_and_a_blind_guess_is_no_proof(base):
    con, mem = base
    long_one = "olha que semana comprida esta, com chuva e vento e a rua cheia de folhas secas, " * 28
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [("2021-04-10", 0, "It was a long week with rain and wind all over the valley. " * 60 + "I finally bought the blue sailboat.")])
    _chat_thread(con, 2, [("2022-06-01", 9, "bom dia, tudo bem por aí? que frio hoje"),
                          ("2022-06-01", 20, long_one + "e passei no concurso do tribunal")])
    interactions.build(con, quiet=True)
    _read(con, 2, lambda shown: [f"- {shown[0][1]}: CONTATO comprou o veleiro ({shown[0][0]}).",
                                 f"- {shown[1][1]}: CONTATO passou no concurso do tribunal ({shown[1][0]})."])
    memoria.index(con, mem, quiet=True)
    rows = dict(mem.execute("SELECT text, passage_keys FROM sheet_notes").fetchall())
    assert json.loads(rows["CONTATO comprou o veleiro"]) == []          # several parts, and no word says which
    key, = json.loads(rows["CONTATO passou no concurso do tribunal"])
    assert "concurso do tribunal" in mem.execute("SELECT body FROM passages WHERE key = ?", (key,)).fetchone()[0]


def test_a_person_read_block_by_block_never_tells_a_fact_twice(base, monkeypatch):
    con, mem = base
    monkeypatch.setattr(story_notes, "BLOCK_CHARS", 1500)
    monkeypatch.setitem(story_notes.prepare_person.__kwdefaults__, "block_chars", 1500)
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example",
                 [(f"2019-{1 + n // 3:02d}-{1 + 9 * (n % 3):02d}", 0, f"Conversamos sobre a peça de cerâmica número {n}, " + "com esmalte e forno " * 6) for n in range(36)])
    interactions.build(con, quiet=True)
    _read(con, 2)
    memoria.index(con, mem, quiet=True, today=TODAY)
    told = lambda: [x for (x,) in mem.execute("SELECT text FROM sheet_notes WHERE backed = 1")]  # noqa: E731
    assert len(told()) == 36
    con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new) VALUES (700, 'x', 'x', ?, 'Conversa', ?, ?)",
                (_ts("2019-01-02"), "Um bilhete antigo, achado agora, " * 20, "Um bilhete antigo, achado agora, " * 20))
    con.execute("INSERT INTO message_flags VALUES (700, 0, 0, 0, 0, 0, 0, 0, 1)")
    con.execute("INSERT INTO message_addresses VALUES (700, 2, 'from', NULL)")
    con.execute("INSERT INTO message_addresses VALUES (700, 1, 'to', NULL)")
    con.commit()
    interactions.build(con, quiet=True)
    for _night in range(12):
        _read(con, 2, max_new_blocks=1)
        memoria.index(con, mem, quiet=True, today=TODAY)
        assert len(told()) == len(set(told())) and len(told()) >= 33
    assert len(told()) == 37


def test_a_block_with_nothing_worth_a_note_counts_as_read_and_a_joined_person_keeps_the_notes(base):
    con, mem = base
    _add_contact(con, 2, "pana00002", "Ana Prado", "ana@inventario.example", [("2019-05-10", 0, "Comprei um violino usado na feira.")])
    _add_contact(con, 3, "pbia00003", "Ana P.", "bia@inventario.example", [("2020-05-10", 0, "Vendi o violino da feira.")])
    interactions.build(con, quiet=True)
    _read(con, 2)
    _read(con, 3)
    memoria.index(con, mem, quiet=True, today=TODAY)
    con.execute("CREATE TABLE IF NOT EXISTS uid_alias (old_uid TEXT PRIMARY KEY, uid TEXT)")
    con.execute("INSERT INTO uid_alias(old_uid, uid) VALUES ('pbia00003', 'pana00002')")
    con.execute("UPDATE person_identities SET person_id = 2 WHERE person_id = 3")
    con.execute("DELETE FROM people WHERE id = 3")
    con.commit()
    interactions.build(con, quiet=True)
    memoria.index(con, mem, quiet=True, today=TODAY)
    mine = lambda: mem.execute("SELECT uid, COUNT(*) FROM sheet_notes WHERE backed = 1 GROUP BY uid").fetchall()  # noqa: E731
    assert mine() == [("pana00002", 2)]
    _read(con, 2, lambda _shown: [""])                  # read again, and nothing in it was worth a note
    con.execute("UPDATE story_notes SET notes = '' WHERE created_at = (SELECT MAX(created_at) FROM story_notes) AND rowid = (SELECT MAX(rowid) FROM story_notes)")
    con.commit()
    memoria.index(con, mem, quiet=True, today=TODAY)
    assert mine() == []
