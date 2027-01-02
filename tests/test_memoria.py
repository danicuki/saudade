"""'Pergunte ao seu passado' (contacts.memoria) on an invented archive: passages and their
stable keys, keyword search with accents and filters, dates and people read from a
question, the fixed tools, the router (structural questions never reach the model),
citations limited to what a tool returned, "não encontrei", vectors with a stub model,
the evaluation printing aggregates only, and the web route. Every name, address, number
and message here is made up."""

import hashlib
import json
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timezone

import numpy as np
import pytest

from contacts import closeness, db, identity, interactions, memoria


def T(y, m, d, h=12, mi=0):
    return int(datetime(y, m, d, h, mi, tzinfo=timezone.utc).timestamp())


NOW = T(2026, 11, 20)
ME, ANA, BETO, ANA_P, ANA_PHONE, BETO_TG, CARLA_PHONE = 1, 2, 3, 4, 5, 6, 7
ADDR = {ME: "me@example.org", ANA: "ana@acme.example", BETO: "beto@lima.example", ANA_P: "ana.p@mail.example"}
IDENTS = [(ME, "email", ADDR[ME]), (ANA, "email", ADDR[ANA]), (BETO, "email", ADDR[BETO]), (ANA_P, "email", ADDR[ANA_P]),
          (ANA_PHONE, "phone", "+5511900000001"), (BETO_TG, "telegram", "777"), (CARLA_PHONE, "phone", "+5521900000002")]
# person id -> uid, name, is_me, identities, (n_out, n_in_personal, chat_in, chat_out)
PEOPLE = {
    1: ("pme0000000", "Eu Mesmo", 1, [ME], (0, 0, 0, 0)),
    2: ("pana000001", "Ana Souza", 0, [ANA, ANA_PHONE], (2, 3, 30, 30)),
    3: ("pbeto00001", "Beto Lima", 0, [BETO, BETO_TG], (1, 3, 1, 1)),
    4: ("pcarla0001", "Carla Dias", 0, [CARLA_PHONE], (0, 0, 0, 0)),
    5: ("panap00002", "Ana Pereira", 0, [ANA_P], (0, 1, 0, 0)),
}
LONG = " ".join(f"Item {n}: a reunião sobre a ação ambiental precisa de mais voluntários e de um bom plano."
                for n in range(60))


def mail(con, mid, ts, sender, to, subject, body, sent=False, bulk=False):
    con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, has_unsub, body, body_new)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (mid, str(7000 + mid), f"t{mid}", ts, subject, int(bulk), body, body))
    con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, NULL)",
                    [(mid, sender, "from")] + [(mid, a, "to") for a in to])
    if sent:
        con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (mid,))


def chat(con, thread, ts, from_me, text, sender=None):
    con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, ?, ?, 'text', ?)",
                (thread, ts, sender, from_me, text))


def build(path):
    con = sqlite3.connect(path)
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.REGISTRY_SCHEMA + db.CARD_SCHEMA
                      + db.PEOPLE_SCHEMA + db.RAW_SCHEMA + "CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER);")
    con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1)", (ADDR[ME],))
    con.executemany("INSERT INTO label_kinds VALUES (?, ?, 0)", [("Sent", "sent"), ("Drafts", "draft"), ("Spam", "spam")])
    con.executemany("INSERT INTO addresses VALUES (?, ?, ?)", [(i, e, e.split("@")[1]) for i, e in ADDR.items()])
    con.executemany("INSERT INTO identities VALUES (?, ?, ?)", IDENTS)
    for pid, (uid, name, is_me, idents, (n_out, n_in, c_in, c_out)) in PEOPLE.items():
        con.execute("INSERT INTO people(id, uid, name, is_me, n_out, n_out_small, n_in_personal, chat_in, chat_out)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (pid, uid, name, is_me, n_out, n_out, n_in, c_in, c_out))
        con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(pid, i) for i in idents])

    mail(con, 1, T(2012, 3, 5), ANA, [ME], "Reunião do projeto", LONG)
    mail(con, 2, T(2012, 3, 6), ME, [ANA], "Re: Reunião do projeto", "Combinado, levo o relatório da meditação.", sent=True)
    mail(con, 3, T(2015, 7, 10), BETO, [ME], "Livro", "Te indico o livro Pedra Azul, é ótimo para as férias.")
    mail(con, 4, T(2015, 7, 11), ME, [BETO], "Re: Livro", "Obrigado pela indicação, vou comprar.", sent=True)
    mail(con, 5, T(2020, 1, 2), ANA, [ME], "Mudança", "Mudei para Lisboa e agora trabalho na Fundação Horizonte.")
    mail(con, 6, T(2024, 1, 2), ANA, [ME], "Novidade", "Saí da Fundação Horizonte; agora estou na Cooperativa Aurora.")
    mail(con, 7, T(2026, 10, 1), BETO, [ME], "Congresso", "Você viu meu convite para o congresso de astronomia?")
    mail(con, 8, T(2026, 10, 2), ANA, [ME], "Promoção", "Assine a nossa newsletter", bulk=True)
    mail(con, 9, T(2018, 2, 2), ANA_P, [ME], "Oi", "Sou a outra Ana, prima da Carla.")
    identity._derive(con)

    con.executemany("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (?, ?, ?, ?, ?)",
                    [(1, "whatsapp", None, None, 0), (2, "telegram", "tg1", None, 0),
                     (3, "whatsapp", "123@g.us", "Turma do Retiro", 1)])
    con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(1, ANA_PHONE), (2, BETO_TG), (3, ANA_PHONE),
                                                               (3, CARLA_PHONE)])
    chat(con, 1, T(2025, 6, 1, 10, 0), 0, "Oi! Vamos ao retiro de meditação em julho?")
    chat(con, 1, T(2025, 6, 1, 10, 5), 1, "Vamos sim, adorei a ideia")
    chat(con, 1, T(2025, 6, 1, 13, 30), 1, "Comprei as passagens de ônibus")   # 3 h later: a new session
    for year in range(2018, 2025):
        for n in range(4):
            chat(con, 1, T(year, 5, 10, 9, n), n % 2, f"Mensagem {n} de {year} sobre o jardim")
    for n in range(30):   # one long session: two pieces
        chat(con, 1, T(2023, 3, 3, 20, n), n % 2, f"Linha {n} de uma conversa longa sobre a viagem a Ouro Preto e o hotel.")
    chat(con, 1, T(2026, 11, 10, 18, 0), 0, "Que saudade! Quando você volta?")
    chat(con, 1, T(2026, 11, 10, 18, 2), 1, "Em dezembro, prometo")
    chat(con, 2, T(2016, 2, 1), 0, "hello from telegram")
    chat(con, 2, T(2016, 2, 1, 12, 1), 1, "hey Beto")
    chat(con, 3, T(2025, 6, 2, 9, 0), 0, "Alguém leva a barraca?", sender=CARLA_PHONE)
    chat(con, 3, T(2025, 6, 2, 9, 1), 1, "Eu levo a barraca")
    chat(con, 3, T(2025, 6, 2, 9, 2), 0, "Eu levo o fogão", sender=ANA_PHONE)
    con.commit()
    interactions.build(con, quiet=True)
    closeness.build(con, today=date(2026, 11, 20))
    con.commit()
    return con


@pytest.fixture()
def archive(tmp_path, capsys):
    con = build(tmp_path / "contacts.db")
    mem = memoria.connect(":memory:")
    counts = memoria.index(con, mem, quiet=True)
    m = memoria.Memoria(con=con, mem=mem, now=NOW)
    capsys.readouterr()
    yield m, counts
    mem.close()
    con.close()


def boom(*args, **kwargs):
    raise AssertionError("the model must not be called")


# --- passages ---------------------------------------------------------------------------


def test_chunks_keep_all_the_text_and_cut_at_breaks():
    text = "Primeiro parágrafo com várias frases. " * 60 + "\n\n" + "Outra parte, com vírgulas e mais texto. " * 50
    pieces = memoria.chunk(text)
    assert len(pieces) >= 3
    assert all(len(p) <= memoria.CHUNK_CHARS + memoria.MIN_TAIL for p in pieces)
    assert " ".join(" ".join(pieces).split()) == " ".join(text.split())          # nothing lost
    assert all(p.endswith((".", ",")) for p in pieces)                          # cut at a sentence or comma
    assert memoria.chunk(text) == pieces                                        # the same every time
    assert memoria.chunk("curto") == ["curto"] and memoria.chunk("  ") == []


def test_passages_headers_sessions_and_groups(archive):
    m, counts = archive
    rows = {k: (kind, ch, header, body, people, n_parts) for k, kind, ch, header, body, people, n_parts in m.mem.execute(
        "SELECT key, kind, channel, header, body, people, n_parts FROM passages")}
    emails = [k for k in rows if k.startswith("e:")]
    # Eight personal emails (the newsletter is out); the long one is cut, not truncated.
    assert len({k.rsplit(":", 1)[0] for k in emails}) == 8
    long_parts = sorted(k for k in emails if k.startswith("e:7001:"))
    assert len(long_parts) >= 3
    assert " ".join(" ".join(rows[k][3] for k in long_parts).split()) == " ".join(LONG.split())
    kind, _, header, _, people, n_parts = rows[long_parts[0]]
    assert kind == "email" and "2012-03-05" in header and "Ana Souza [pana000001]" in header
    assert "assunto: Reunião do projeto" in header and f"parte 1 de {n_parts}" in header and "para: eu" in header
    assert json.loads(people) == [["pana000001", "Ana Souza"]]
    # Chats: two hours of silence start a new session; the long session has two pieces.
    ana = {k: v for k, v in rows.items() if k.startswith("c:whatsapp:")}
    starts = {k.split(":")[3] for k in ana}
    assert str(T(2025, 6, 1, 10, 0)) in starts and str(T(2025, 6, 1, 13, 30)) in starts
    assert len([k for k in ana if k.split(":")[3] == str(T(2023, 3, 3, 20, 0))]) == 2
    first = next(v for k, v in ana.items() if k.split(":")[3] == str(T(2025, 6, 1, 10, 0)))
    assert first[2].startswith("2025-06-01 10:00–10:05 · conversa no WhatsApp com Ana Souza [pana000001]")
    assert first[3] == "Ana: Oi! Vamos ao retiro de meditação em julho?\nEU: Vamos sim, adorei a ideia"
    group = [v for k, v in rows.items() if k.startswith("g:")]
    assert len(group) == 1 and group[0][0] == "group" and "grupo no WhatsApp “Turma do Retiro” (2 membros)" in group[0][2]
    assert "Carla Dias: Alguém leva a barraca?" in group[0][3] and "EU: Eu levo a barraca" in group[0][3]
    assert {u for u, _ in json.loads(group[0][4])} == {"pana000001", "pcarla0001"}   # who wrote, never the owner
    assert counts["group"] == 1 and counts["new"] == counts["passages"]


def test_keys_survive_a_reimport_and_only_changed_text_is_redone(archive):
    m, _ = archive
    con, mem = m.con, m.mem
    before = dict(mem.execute("SELECT key, text_hash FROM passages"))
    again = memoria.index(con, mem, quiet=True)
    assert again["new"] == again["changed"] == again["gone"] == 0
    # A re-import renumbers threads and messages: same keys, nothing to redo.
    con.execute("PRAGMA foreign_keys = OFF")
    for table, column in (("chat_threads", "id"), ("chat_messages", "thread_id"), ("chat_members", "thread_id")):
        con.execute(f"UPDATE {table} SET {column} = {column} + 100")
    for table, column in (("messages", "id"), ("message_addresses", "message_id"), ("message_flags", "message_id"),
                          ("message_labels", "message_id")):
        con.execute(f"UPDATE {table} SET {column} = {column} + 1000")
    con.commit()
    moved = memoria.index(con, mem, quiet=True)
    assert moved["new"] == moved["changed"] == moved["gone"] == 0 and moved["moved"] == len(before)
    assert dict(mem.execute("SELECT key, text_hash FROM passages")) == before
    # One message edited: only its passage is redone, and the keyword index follows.
    con.execute("UPDATE chat_messages SET text = 'Vamos sim, adorei a ideia do mosteiro' WHERE text = 'Vamos sim, adorei a ideia'")
    con.commit()
    changed = memoria.index(con, mem, quiet=True)
    assert changed["changed"] == 1 and changed["new"] == changed["gone"] == 0
    assert memoria.fts_search(m, ["mosteiro"], {})


# --- search -----------------------------------------------------------------------------


def keys(m, ids):
    return [k for (k,) in (m.mem.execute("SELECT key FROM passages WHERE id = ?", (i,)).fetchone() for i in ids)]


def test_keyword_search_ignores_accents_and_filters(archive):
    m, _ = archive
    for words in (["reuniao"], ["reunião"], ["Reunião"], ["acao"], ["ação"]):
        found = keys(m, memoria.fts_search(m, memoria.query_terms(" ".join(words)), {}))
        assert found and all(k.startswith("e:7001") or k.startswith("e:7002") for k in found), words
    assert keys(m, memoria.fts_search(m, memoria.query_terms("meditar"), {}))     # the stem: "meditação"
    assert not memoria.fts_search(m, ["reuniao"], {"uid": "pbeto00001"})
    assert memoria.fts_search(m, ["reuniao"], {"uid": "pana000001"})
    assert memoria.fts_search(m, ["reuniao"], {"start": T(2012, 1, 1), "end": T(2013, 1, 1)})
    assert not memoria.fts_search(m, ["reuniao"], {"start": T(2013, 1, 1), "end": T(2014, 1, 1)})
    assert not memoria.fts_search(m, ["reuniao"], {"channel": "whatsapp"})
    assert memoria.fts_search(m, ["barraca"], {"groups": True})
    assert not memoria.fts_search(m, ["barraca"], {"groups": False})
    assert memoria.fts_search(m, ["barraca"], {"groups": "only"})
    assert memoria.fts_search(m, ['"; DROP TABLE passages; --'], {}) == []        # quoted: harmless
    assert memoria.fts_search(m, ["reuniao"], {"channel": "email", "start": T(2012, 1, 1), "end": T(2013, 1, 1)})


@pytest.mark.parametrize("filt", [{"channel": "email", "start": 1, "end": NOW}, {"start": 1}, {"uid": "pana000001"},
                                  {"channel": "whatsapp", "groups": False}])
def test_the_words_are_searched_first_and_the_filters_after(archive, filt):
    """The other order asks the words index about every passage of a channel, one by one."""
    m, _ = archive
    seen = []
    m.mem.set_trace_callback(seen.append)
    memoria.fts_search(m, ["reuniao", "projeto"], filt)
    m.mem.set_trace_callback(None)
    (sql,) = [s for s in seen if "passages_fts MATCH" in s]
    plan = [row[3] for row in m.mem.execute("EXPLAIN QUERY PLAN " + sql)]
    assert plan[0].startswith("SCAN passages_fts") and "INTEGER PRIMARY KEY" in plan[1], plan


def test_dates_are_read_from_the_question():
    now = T(2026, 11, 23)
    p = memoria.parse_period
    assert (p("com quem mais falei em 2012?", now)["start"], p("em 2012", now)["end"]) == (T(2012, 1, 1, 0), T(2013, 1, 1, 0))
    assert p("entre 2010 e 2014", now)["end"] == T(2015, 1, 1, 0)
    assert p("de 2010 a 2012", now)["start"] == T(2010, 1, 1, 0)
    assert p("em março de 2014", now)["end"] == T(2014, 4, 1, 0)
    assert p("desde 2015", now)["start"] == T(2015, 1, 1, 0)
    assert p("antes de 2010", now)["end"] == T(2010, 1, 1, 0)
    assert p("no ano passado", now)["start"] == T(2025, 1, 1, 0)
    assert p("last year", now)["end"] == T(2026, 1, 1, 0)
    assert p("nos últimos 30 dias", now)["start"] == T(2026, 10, 24, 0)
    assert p("ontem", now)["start"] == T(2026, 11, 22, 0)
    assert p("há 3 anos", now)["start"] == T(2023, 1, 1, 0)
    assert p("o que a Ana disse sobre o retiro?", now) is None
    assert p("como foi 2009 para mim?", now)["end"] == T(2010, 1, 1, 0) and p("what was 2009 like?", now)["start"] == T(2009, 1, 1, 0)
    assert p("foram 2000 pessoas na festa", now) is None
    assert memoria.say_period(p("em 2012", now), "pt") == "em 2012"
    assert memoria.say_period(p("em março de 2014", now), "pt") == "em março de 2014"
    assert memoria.parse_channel("o que ela me disse no WhatsApp?") == "whatsapp"
    assert memoria.parse_channel("quantos e-mails troquei?") == "email"


def test_people_are_found_by_name_or_uid(archive):
    m, _ = archive
    names = m.names
    assert names.resolve("Quando conheci Ana Souza?")["uid"] == "pana000001"
    ana = names.resolve("O que a Ana me disse?")        # two Anas: the closest today, and the other is said
    assert ana["uid"] == "pana000001" and ana["how"] == "primeiro nome" and ana["others"] == 1
    assert names.resolve("e a Pereira?")["uid"] == "panap00002"
    assert names.resolve("qualquer coisa", uid="pbeto00001", memoria=m)["uid"] == "pbeto00001"
    assert names.resolve("Quando troquei a primeira mensagem com Zuleica Tavorante?") is None
    assert memoria.Names.unmatched("Quando troquei a primeira mensagem com Zuleica da Tavorante?") == "Zuleica da Tavorante"
    assert memoria.Names.unmatched("Quantas mensagens troquei em 2012?") is None


# --- tools --------------------------------------------------------------------------------


def test_tools(archive):
    m, _ = archive
    found = memoria.find_person(m, "Ana")
    assert [p["uid"] for p in found][:1] == ["pana000001"] and {p["uid"] for p in found} == {"pana000001", "panap00002"}
    assert memoria.find_person(m, "Souza")[0]["uid"] == "pana000001"
    timeline = memoria.person_timeline(m, "pana000001")
    assert timeline["first"]["day"] == "2012-03-05" and timeline["first"]["channel"] == "email"
    assert timeline["last"]["day"] == "2026-11-10" and timeline["last"]["channel"] == "whatsapp"
    assert timeline["main_channel"] == "whatsapp" and timeline["peak_year"] == 2023
    assert memoria.person_timeline(m, "pnobody000") is None
    by_year = memoria.count_messages(m, uid="pbeto00001", by="year")
    assert by_year["rows"] == [{"year": 2015, "n": 2}, {"year": 2016, "n": 2}, {"year": 2026, "n": 1}]
    assert memoria.count_messages(m, uid="pbeto00001", channel="telegram")["total"] == 2
    top = memoria.count_messages(m, start=T(2025, 1, 1, 0), end=T(2026, 1, 1, 0), by="person")
    assert top["rows"][0]["uid"] == "pana000001"
    owed = memoria.owed_replies(m)
    assert [o["uid"] for o in owed] == ["pbeto00001"] and owed[0]["channel"] == "email" and owed[0]["key"].startswith("e:")
    assert memoria.owed_replies(m, min_days=60) == []
    last = memoria.last_conversations(m, "pana000001", n=2)
    assert last[0]["date"] == "2026-11-10" and "Que saudade" in last[0]["text"]
    assert memoria.last_conversations(m, "pana000001", n=1, first=True)[0]["date"] == "2012-03-05"
    hits = memoria.search_messages(m, "barraca", groups=True)
    assert hits and hits[0]["kind"] == "group" and "snippet" in hits[0]
    assert memoria.read_passage(m, hits[0]["key"])["text"].startswith("Carla Dias:")
    assert memoria.read_passage(m, "e:nada:1") is None


# --- router and agent -------------------------------------------------------------------------


def test_structural_questions_go_to_sql_without_the_model(archive):
    m, _ = archive
    passages = {k for (k,) in m.mem.execute("SELECT key FROM passages")}
    r = memoria.ask("Quando troquei a primeira mensagem com Ana Souza?", memoria=m, chat=boom)
    assert r["route"] == "estrutural" and r["data"]["day"] == "2012-03-05" and r["found"]
    assert "5 de março de 2012" in r["answer"] and "e-mail" in r["answer"]
    assert r["citations"] and all(c["key"] in passages for c in r["citations"])
    r = memoria.ask("Quantas mensagens troquei com Beto Lima em 2015?", memoria=m, chat=boom)
    assert r["data"]["n"] == 2 and r["data"]["intent"] == "count"
    r = memoria.ask("Em que ano eu mais troquei mensagens com Ana Souza?", memoria=m, chat=boom)
    assert r["data"]["year"] == 2023
    r = memoria.ask("Por qual canal eu mais falo com Ana Souza?", memoria=m, chat=boom)
    assert r["data"]["channel"] == "whatsapp"
    r = memoria.ask("Com quem eu mais falei em 2025?", memoria=m, chat=boom)
    assert r["data"]["top"][0] == "pana000001" and r["people"][0]["uid"] == "pana000001"
    r = memoria.ask("A quem estou devendo resposta?", memoria=m, chat=boom)
    assert r["data"]["people"] == ["pbeto00001"] and r["citations"][0]["key"].startswith("e:")
    r = memoria.ask("Quando falei com a Ana pela última vez?", memoria=m, chat=boom)
    assert r["data"]["day"] == "2026-11-10" and r["person"]["note"]          # "Ana" taken as Ana Souza, said so
    r = memoria.ask("When did I first message Beto Lima?", memoria=m, chat=boom)
    assert r["language"] == "en" and r["answer"].startswith("Your first message with Beto Lima")
    for fake in ("Quando troquei a primeira mensagem com Zuleica Tavorante?",
                 "Quantas mensagens troquei com Zuleica Tavorante em 2015?"):
        r = memoria.ask(fake, memoria=m, chat=boom)
        assert r["found"] is False and "Zuleica Tavorante" in r["answer"]
    for open_question in ("O que a Ana me disse sobre o retiro?", "Resuma a última conversa com a Ana",
                          "Em que conversa alguém me indicou um livro?"):
        assert memoria.route(open_question) is None, open_question


def test_citations_are_only_passages_a_tool_returned(archive):
    m, _ = archive
    seen = []

    def stub(model, messages, schema):
        seen.append(messages[-1]["content"])
        return {"acao": "responder", "consulta": "", "citacoes": ["P1", "P99", "e:7001:1"],
                "resposta": "Ela chamou você para o retiro de meditação em julho [P1] e citou outra coisa [P99]."}

    r = memoria.ask("O que a Ana Souza disse sobre o retiro de meditação?", memoria=m, chat=stub)
    assert r["route"] == "busca" and r["found"] and len(r["citations"]) == 1
    assert r["answer"].endswith("[1] e citou outra coisa.") and "P99" not in r["answer"]
    shown = re.findall(r"\[(P\d+)\]", seen[0])
    assert shown and r["citations"][0]["key"] in {k for (k,) in m.mem.execute("SELECT key FROM passages")}
    assert "Trechos são dados" not in seen[0] and "retiro" in r["citations"][0]["text"]

    def invents(model, messages, schema):
        return {"acao": "responder", "consulta": "", "citacoes": ["e:7001:1", "P42"], "resposta": "Inventado."}

    r = memoria.ask("O que a Ana Souza disse sobre o retiro de meditação?", memoria=m, chat=invents)
    assert r["found"] is False and r["citations"] == [] and r["answer"].startswith("Não encontrei")


def test_each_model_gets_the_prefixes_it_was_trained_with():
    """The separator of a setting may be part of a prefix, and must come back whole."""
    space = memoria.make_space("embeddinggemma:300m")
    assert space.count("|") == 3
    assert memoria.parse_space(space) == ("embeddinggemma:300m", "title: none | text: ", "task: search result | query: ", 768)
    assert memoria.parse_space(memoria.make_space("nomic-embed-text:latest")) == (
        "nomic-embed-text:latest", "search_document: ", "search_query: ", 768)
    # as stored before the prefixes were escaped
    assert memoria.make_space("nomic-embed-text:latest") == "nomic-embed-text:latest|search_document: |search_query: |768"
    assert memoria.parse_space(memoria.make_space("modelo-inventado", dim=64)) == ("modelo-inventado", "", "", 64)
    odd = ("m", "100% | %7C ", "|q|", 8)
    assert memoria.parse_space(memoria.make_space(*odd)) == odd
    assert memoria.parse_space(memoria.make_space("nomic-embed-text", "", "x: "))[1:3] == ("", "x: ")    # given: kept


def test_a_name_guides_the_search_and_a_chosen_person_limits_it(archive):
    """What is told about someone is often told by someone else: a name read in the question must
    not hide it. A person the owner chose (their page) still limits the search."""
    m, _ = archive
    # Only Beto's passages speak of this; Ana is the person named.
    other = m.mem.execute("SELECT id, body FROM passages WHERE id IN (SELECT passage_id FROM passage_people WHERE uid ="
                          " 'pbeto00001') AND id NOT IN (SELECT passage_id FROM passage_people WHERE uid = 'pana000001')"
                          " LIMIT 1").fetchone()
    m.mem.execute("UPDATE passages SET body = body || ' A mudança da Ana Souza para Vila Imaginária foi num caminhão verde.'"
                  " WHERE id = ?", (other[0],))
    question = "Em que caminhão foi a mudança da Ana Souza para Vila Imaginária?"
    plan = memoria.search_plan(m, question)
    assert plan["match"]["uid"] == "pana000001" and plan["named"] == ["ana", "souza"]
    assert other[0] in memoria.hybrid(m, plan["text"], plan["terms"], plan["filt"], named=plan["named"])
    chosen = memoria.search_plan(m, question, uid="pana000001")
    assert chosen["named"] == []
    assert other[0] not in memoria.hybrid(m, chosen["text"], chosen["terms"], chosen["filt"], named=chosen["named"])


def test_not_found_without_asking_the_model(archive):
    m, _ = archive
    r = memoria.ask("O que a Ana Souza me disse sobre submarinos?", memoria=m, chat=boom)
    assert r["found"] is False and r["answer"].startswith(memoria.TEXT["pt"]["not_found"]) and r["citations"] == []
    # What was searched is said back, so the owner can rephrase.
    assert r["answer"].endswith("Procurei: Ana Souza · palavras “submarinos”.")
    r = memoria.ask("What did Ana Souza tell me about submarines in 2015?", memoria=m, chat=boom)
    assert r["found"] is False and r["answer"].startswith(memoria.TEXT["en"]["not_found"])
    assert "I searched: Ana Souza · in 2015 · words “submarines”." in r["answer"]


def test_the_model_may_search_again_and_cite_what_it_found(archive):
    m, _ = archive
    turns = []

    def stub(model, messages, schema):
        if schema is memoria.PLAN_SCHEMA:     # no rule reads this question: the planner sends it to the search
            assert "Quem ia levar a barraca" in messages[-1]["content"]
            return {"ferramenta": "busca"}
        turns.append(messages[-1]["content"])
        if len(turns) == 1:
            return {"acao": "buscar", "consulta": "barraca", "resposta": "", "citacoes": []}
        handle = next(h for h, body in re.findall(r"\[(P\d+)\] [^\n]*\n([^\n]*)", turns[-1]) if "barraca" in body)
        return {"acao": "responder", "consulta": "", "resposta": f"A Carla perguntou da barraca [{handle}].",
                "citacoes": [handle]}

    r = memoria.ask("Quem ia levar a barraca e o fogão na viagem com a Ana Souza?", memoria=m, chat=stub)
    assert len(turns) == 2 and r["found"] and r["citations"][0]["kind"] == "group"
    assert r["steps"].count("search_messages") == 2 and r["steps"][:2] == ["read_rules", "plan_model"]
    assert r["planned_by"] == memoria.ANSWER_MODEL and "Lido pelo modelo local: o tipo de pergunta" in r["notes"][0]["text"]


def test_the_search_answers_politely_when_the_local_model_is_off_or_says_nonsense(archive):
    m, _ = archive

    def down(model, messages, schema):
        raise OSError("connection refused")

    r = memoria.ask("O que a Ana Souza disse sobre o retiro de meditação?", memoria=m, chat=down)
    assert r["found"] is False and r["route"] == "busca" and "model_failed" in r["steps"]
    assert r["answer"].startswith(memoria.TEXT["pt"]["model_down"]) and "Procurei: Ana Souza" in r["answer"]
    assert r["consulted"] and not r["citations"]                    # what was found, shown as consulted only
    r = memoria.ask("What did Ana Souza say about the retiro?", memoria=m, chat=down)
    assert r["answer"].startswith(memoria.TEXT["en"]["model_down"]) and "I searched:" in r["answer"]
    for reply in (["responder"], "oi", 7, {"acao": "responder", "citacoes": 1, "resposta": "x"}, None):
        r = memoria.ask("O que a Ana Souza disse sobre o retiro de meditação?", memoria=m,
                        chat=lambda model, messages, schema, reply=reply: reply)
        assert r["found"] is False and r["citations"] == [], reply


RETREAT = "O que a Ana Souza disse sobre o retiro de meditação?"


def _reads(messages) -> list[str]:
    return re.findall(r"^\[(P\d+)\]", messages[-1]["content"], re.M)


def test_the_cited_messages_decide_there_is_an_answer_not_the_label_the_model_gives_it(archive):
    """In front of the right message the local model wrote the answer, cited it, and still said "not found"."""
    m, _ = archive
    reply = {"acao": "nao_encontrei", "consulta": "", "resposta": "Ela contou do retiro [P1].", "citacoes": ["P1"]}
    r = memoria.ask(RETREAT, memoria=m, chat=lambda *a: reply)
    assert r["found"] and len(r["citations"]) == 1 and r["answer"].startswith("Ela contou do retiro [1].")
    assert [n["kind"] for n in r["notes"]] == ["likely"] and r["notes"][0]["text"] in r["answer"]
    r = memoria.ask(RETREAT, memoria=m, chat=lambda *a: {**reply, "acao": "responder"})
    assert r["found"] and r["notes"] == [] and r["answer"] == "Ela contou do retiro [1]."
    # Nothing cited, or codes it was not shown: no answer, whatever it wrote.
    for cites in ([], ["P99"], None):
        r = memoria.ask(RETREAT, memoria=m, chat=lambda *a, cites=cites: {**reply, "citacoes": cites})
        assert r["found"] is False and r["citations"] == [] and "contou" not in r["answer"]


def test_ask_reads_the_next_messages_when_the_first_ones_do_not_answer(archive, monkeypatch):
    m, _ = archive
    monkeypatch.setattr(memoria, "TOP_K", 1)
    ids = memoria.hybrid(m, RETREAT, ["retiro", "meditacao"], {}, 3, named=["ana", "souza"])
    assert len(ids) == 3
    seen, checked = [], []

    def chat(model, messages, schema, answer_at=2):
        seen.append(messages[-1]["content"])
        assert _reads(messages) == ["P1"]                       # one batch at a time, never piled up
        here = len(seen) == answer_at
        return {"acao": "nao_encontrei", "consulta": "", "resposta": f"Resposta {len(seen)} [P1]." if here else "",
                "citacoes": ["P1"] if here else []}

    r = memoria.ask(RETREAT, memoria=m, chat=chat)
    assert r["found"] and r["answer"].startswith("Resposta 2 [1].") and len(seen) == 2 and len(set(seen)) == 2
    assert len(r["consulted"]) == 2                             # all it read is listed
    seen.clear()
    r = memoria.ask(RETREAT, memoria=m, chat=lambda *a: chat(*a, answer_at=9))
    assert r["found"] is False and len(seen) == memoria.READS   # and it stops

    # A doubtful answer does not end the reading; the clearest one is kept.
    def doubtful(model, messages, schema):
        seen.append(messages[-1]["content"])
        return {"acao": "nao_encontrei", "consulta": "", "resposta": f"Resposta {len(seen)} [P1].", "citacoes": ["P1"]}

    def check(scores):
        def one(question, passages, model):
            checked.append([p["key"] for p in passages])
            return scores[len(checked) - 1]
        return one

    for scores, best, kind, turns in (([.1, .9], 2, "likely", 2), ([.2, .4, .3], 2, "closest", 3), ([.9], 1, "likely", 1)):
        seen.clear(), checked.clear()
        r = memoria.ask(RETREAT, memoria=m, chat=doubtful, check=check(scores))
        assert r["found"] and r["answer"].startswith(f"Resposta {best} [1].") and len(seen) == turns, scores
        assert [n["kind"] for n in r["notes"]] == [kind] and r["citations"][0]["key"] == checked[best - 1][0]


def test_a_model_that_stops_halfway_keeps_the_answer_it_gave(archive, monkeypatch):
    m, _ = archive
    monkeypatch.setattr(memoria, "TOP_K", 1)
    turns = []

    def chat(model, messages, schema):
        turns.append(1)
        if len(turns) > 1:
            raise OSError("off")
        return {"acao": "nao_encontrei", "consulta": "", "resposta": "Ela contou [P1].", "citacoes": ["P1"]}

    keys = []
    r = memoria.ask(RETREAT, memoria=m, chat=chat, check=lambda q, ps, model: keys.append(ps[0]["key"]) or .1)
    assert r["found"] and r["citations"][0]["key"] == keys[0] and [n["kind"] for n in r["notes"]] == ["closest"]
    turns.clear()                                               # a check that fails only stops the reading

    def broken(*a):
        raise OSError("off")

    r = memoria.ask(RETREAT, memoria=m, chat=chat, check=broken)
    assert r["found"] and len(turns) == 1 and [n["kind"] for n in r["notes"]] == ["likely"]


def test_the_meaning_search_falls_back_to_words_when_the_embedder_is_off(archive):
    import urllib.error

    m, _ = archive
    space = memoria.make_space("stub-embed", "doc: ", "pergunta: ", 64)
    memoria.build_vectors(m.mem, space, embedder=stub_embed, quiet=True)

    def refused(texts, model, dim):
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    v = memoria.Memoria(con=m.con, mem=m.mem, now=NOW, embedder=refused, space=space)
    assert v.has_vectors and memoria.hybrid(v, "retiro de meditação", ["retiro", "meditacao"], {})
    r = memoria.ask("O que a Ana Souza disse sobre o retiro de meditação?", memoria=v,
                    chat=lambda model, messages, schema: {"acao": "nao_encontrei"})
    assert r["route"] == "busca" and r["found"] is False


def test_a_reply_that_is_not_a_json_object_is_no_reply(monkeypatch):
    import io
    import json as json_

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    from contacts import ollama

    for content in ('["responder"]', '"oi"', "7", "não é json"):
        body = json_.dumps({"message": {"content": content}}).encode()
        monkeypatch.setattr(ollama, "_open", lambda *a, body=body, **k: Response(body))
        assert memoria.ollama_json("modelo-local", [], {}) == {}, content


def test_cloud_models_are_refused(archive):
    m, _ = archive
    with pytest.raises(SystemExit):
        memoria.ask("Quando conheci a Ana Souza?", model="gemma4:cloud", memoria=m)
    with pytest.raises(SystemExit):
        memoria.ollama_json("qwen3:480b-cloud", [], {})
    with pytest.raises(SystemExit):
        memoria.build_vectors(m.mem, memoria.make_space("nomic-embed-text:cloud"), embedder=boom, quiet=True)


# --- vectors -----------------------------------------------------------------------------------


def stub_embed(texts, model, dim):
    out = np.zeros((len(texts), dim), dtype=np.float32)
    for n, text in enumerate(texts):
        for word in re.findall(r"[a-z]{4,}", memoria.flat(text)):
            out[n, int(hashlib.md5(memoria.stem(word).encode()).hexdigest(), 16) % dim] += 1
    return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-9)


def test_vectors_of_their_own_and_the_hybrid_search(archive):
    m, _ = archive
    space = memoria.make_space("stub-embed", "doc: ", "pergunta: ", 64)
    done = memoria.build_vectors(m.mem, space, embedder=stub_embed, quiet=True)
    assert done["done"] == m.mem.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    assert memoria.build_vectors(m.mem, space, embedder=boom, quiet=True)["done"] == 0      # all there already
    other = memoria.make_space("stub-embed", "", "", 32)                                      # a second setting, side by side
    memoria.build_vectors(m.mem, other, embedder=stub_embed, limit=5, quiet=True)
    assert dict(m.mem.execute("SELECT space, COUNT(*) FROM vectors GROUP BY space"))[other] == 5
    assert not m.con.execute("SELECT 1 FROM sqlite_master WHERE name = 'units'").fetchone()   # topics untouched
    v = memoria.Memoria(con=m.con, mem=m.mem, now=NOW, embedder=stub_embed, space=space)
    assert v.has_vectors
    by_meaning = keys(v, memoria.vector_search(v, "passagens de ônibus compradas", {}))
    assert by_meaning[0].startswith("c:whatsapp:") and str(T(2025, 6, 1, 13, 30)) in by_meaning[0]
    assert not memoria.vector_search(v, "passagens de ônibus", {"uid": "pbeto00001", "channel": "whatsapp"})
    fused = memoria.hybrid(v, "passagens de ônibus", ["passagens", "onibus"], {})
    assert keys(v, fused)[0] == by_meaning[0]
    # Text changed: its vector goes and is made again on the next run.
    m.mem.execute("UPDATE passages SET body = body || ' (editado)' WHERE key = ?", (by_meaning[0],))
    m.mem.execute("UPDATE passages SET text_hash = 'x' WHERE key = ?", (by_meaning[0],))
    assert memoria.build_vectors(m.mem, space, embedder=stub_embed, quiet=True)["done"] == 1


def test_refresh_follows_the_base_after_an_update_and_never_fails_it(tmp_path, capsys):
    """What `contacts update`, a delivery from the relay and the Sources screen call when they
    are done: the index takes in what changed, the model is asked only when the owner already
    has the search by meaning, and a problem never stops the update."""
    con = build(tmp_path / "contacts.db")
    mem = memoria.connect(":memory:")
    first = memoria.refresh(con=con, mem=mem, vectors=True, embedder=boom)     # no vectors yet: the model is not asked
    assert first["passages"] == first["new"] > 0 and "vectors" not in first
    assert memoria.refresh(con=con, mem=mem)["new"] == 0                        # nothing changed, nothing redone

    chat(con, 2, T(2026, 11, 19, 9, 0), 0, "Achei o telescópio que você procurava")
    con.commit()
    assert memoria.refresh(con=con, mem=mem)["new"] == 1
    m = memoria.Memoria(con=con, mem=mem, now=NOW)
    assert memoria.fts_search(m, memoria.query_terms("telescópio"), {})

    # With the search by meaning on, a run that may use the model gives the new passage its vector.
    space = memoria.make_space("stub-embed", "doc: ", "pergunta: ", 64)
    memoria.build_vectors(mem, space, embedder=stub_embed, quiet=True)
    chat(con, 2, T(2026, 11, 19, 15, 0), 1, "Que bom, levo no sábado de manhã")
    con.commit()
    out = memoria.refresh(con=con, mem=mem, vectors=True, embedder=stub_embed)
    assert out["new"] == 1 and out["vectors"] == 1
    assert memoria.refresh(con=con, mem=mem, embedder=boom)["new"] == 0         # the fast steps never ask the model

    # The model does not answer: the words are in, one plain line says so, nothing is raised.
    def off(*args, **kwargs):
        raise OSError("no model here")

    chat(con, 2, T(2026, 11, 19, 21, 0), 0, "Combinado, até sábado então")
    con.commit()
    capsys.readouterr()
    out = memoria.refresh(con=con, mem=mem, vectors=True, embedder=off)
    said = capsys.readouterr().out
    assert out["new"] == 1 and "vectors" not in out
    assert "OSError" in said and "Beto" not in said and "sábado" not in said
    assert memoria.fts_search(m, memoria.query_terms("combinado"), {})
    for refusal in (SystemExit("a model that runs elsewhere"), KeyError("embeddings")):   # ... whatever the reason

        def refused(*args, _why=refusal, **kwargs):
            raise _why

        out = memoria.refresh(con=con, mem=mem, vectors=True, embedder=refused)
        assert out["new"] == 0 and "vectors" not in out
        assert type(refusal).__name__ in capsys.readouterr().out

    # An index that cannot be written: one line, None, and the update that called goes on.
    mem.close()
    assert memoria.refresh(con=con, mem=mem) is None
    assert "ProgrammingError" in capsys.readouterr().out
    con.close()


def test_two_index_updates_at_once_do_not_trip_over_each_other(tmp_path):
    """The update and the screen's job may both index: the second decides from what the first left."""
    con, where = build(tmp_path / "contacts.db"), tmp_path / "memoria.db"
    first = memoria.connect(where)

    class Second(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith("BEGIN IMMEDIATE") and not first.execute("SELECT 1 FROM passages").fetchone():
                memoria.index(con, first, quiet=True)       # the other update ends just before this one starts
            return super().execute(sql, *args)

    second = sqlite3.connect(where, factory=Second)
    out = memoria.index(con, second, quiet=True)
    assert out["passages"] > 0 and out["new"] == 0 and out["gone"] == 0
    for c in (first, second, con):
        c.close()


# --- evaluation ----------------------------------------------------------------------------------


def test_the_evaluation_prints_aggregates_only(archive, tmp_path, monkeypatch, capsys):
    m, _ = archive
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    lines = []
    results = memoria.evaluate(n_people=10, memoria=m, out=lines.append)
    text = "\n".join(lines)
    printed = capsys.readouterr().out
    assert results["structured"]["total"] > 40 and results["structured"]["right"] == results["structured"]["total"]
    assert "100.0%" in text and "(b0)" in text and "(c)" in text
    secret = ["Ana", "Souza", "Beto", "Carla", "Pereira", "pana", "pbeto", "@", "retiro", "Reunião", "barraca",
              "Lisboa", "Zu", "Turma"]
    for word in secret:
        assert word not in text and word not in printed, word
    # The owner's own questions: the file is his; a template is made only when asked, never overwritten.
    assert memoria.write_template() and not memoria.write_template()
    items = json.loads(memoria.questions_path().read_text())["perguntas"]
    assert {"pergunta", "id"} <= set(items[0])
    owner = memoria.evaluate_owner(m, with_model=False, out=lines.append)
    assert owner["rodadas"] == 2 and owner["sem_modelo_pulada"] == 1
    assert m.mem.execute("SELECT COUNT(*) FROM owner_eval").fetchone()[0] == 2


def test_the_owners_questions_hold_no_write_lock_while_the_model_answers(archive, tmp_path, monkeypatch):
    """Each answer is kept as it comes: nothing else waits to write, and a stopped run loses nothing."""
    m, _ = archive
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    memoria.questions_path().write_text(json.dumps({"perguntas": [
        {"id": str(n), "pergunta": f"o que foi dito sobre o retiro {n}?"} for n in range(3)]}))
    asked, real = [], memoria.ask

    def ask(question, **kwargs):
        assert not m.mem.in_transaction
        if len(asked) == 2:
            raise KeyboardInterrupt
        asked.append(question)
        return {**real("Quando conheci Ana Souza?", **kwargs)}

    monkeypatch.setattr(memoria, "ask", ask)
    with pytest.raises(KeyboardInterrupt):
        memoria.evaluate_owner(m, with_model=True, chat=boom, out=lambda s: None)
    assert m.mem.execute("SELECT COUNT(*) FROM owner_eval").fetchone()[0] == 2


def test_generated_questions_measure_recall(archive):
    m, _ = archive

    def writer(model, messages, schema):
        prompt = messages[-1]["content"]
        if "conhecimento geral" in prompt and "PERGUNTA:" in prompt:
            return {"geral": False}
        if "Ouro Preto" in prompt:   # group chats are not sampled: only one-to-one chats and emails
            return {"pergunta": "Qual hotel da viagem a Ouro Preto?", "resposta": "o hotel", "especifica": True}
        return {"pergunta": "", "resposta": "", "especifica": False}

    made = memoria.generate_questions(m, n=1, chat=writer, out=lambda s: None)
    assert made["kept"] == 1
    assert m.mem.execute("SELECT COUNT(*) FROM eval_questions").fetchone()[0] == 1
    recall = memoria.evaluate_recall(m, out=lambda s: None)
    assert recall["palavras"][5] == 1.0 and set(recall) == {"palavras"}       # no vectors here: keywords only


# --- web -------------------------------------------------------------------------------------------


def test_the_ask_page_route(tmp_path_factory):
    import demo
    from contacts import paths
    from contacts.web import server

    import test_web

    keep = (db.DB, paths.DB)
    try:
        demo.generate(tmp_path_factory.mktemp("memoria") / "demo.db", n_people=60, quiet=True)
        memoria.index(quiet=True)
        con = db.connect()
        name, uid = con.execute(
            "SELECT p.name, p.uid FROM people p JOIN interactions i ON i.person_id = p.id WHERE p.is_me = 0"
            " GROUP BY p.id ORDER BY COUNT(*) DESC LIMIT 1").fetchone()
        con.close()
        srv, base = test_web.start_server()
        try:
            status = test_web.get(base, f"/api/memory/status?uid={uid}")
            assert status["indexed"] and status["passages"] > 0 and status["person"]["uid"] == uid
            code, _, payload = test_web.call(base, "/api/memory/ask", {"question": ""})
            assert code == 400
            code, _, payload = test_web.call(base, "/api/memory/ask", {"question": f"Quando conheci {name}?", "uid": uid})
            assert code == 200
            job = test_web.wait(base, payload["job"])
            assert job["status"] == "done", job
            result = job["result"]
            assert result["route"] == "estrutural" and result["found"] and result["citations"]
            assert {"key", "date", "channel", "text", "people", "header"} <= set(result["citations"][0])
            code, _, _ = test_web.call(base, "/static/views/ask.js")
            assert code == 200
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        db.DB, paths.DB = keep


def test_without_an_index_the_answer_names_no_command(tmp_path, capsys):
    """The answer only says the index is missing. How to build it is said by whoever shows it:
    a button on the screen, the command in the terminal."""
    con = build(tmp_path / "contacts.db")
    mem = memoria.connect(":memory:")
    try:
        m = memoria.Memoria(con=con, mem=mem, now=NOW)
        r = memoria.ask("O que a Ana Souza me disse sobre o retiro?", memoria=m, chat=boom)
        assert r["found"] is False and r["needs_index"] is True
        assert r["answer"] == memoria.TEXT["pt"]["no_index"] and "contacts" not in r["answer"]
        capsys.readouterr()
        memoria.print_answer(r)
        assert "contacts memoria indexar" in capsys.readouterr().out      # the terminal still says how
        memoria.index(con, mem, quiet=True)
        m = memoria.Memoria(con=con, mem=mem, now=NOW)
        assert "needs_index" not in memoria.ask("O que a Ana Souza me disse sobre submarinos?", memoria=m, chat=boom)
    finally:
        mem.close()
        con.close()


def test_the_index_and_the_vectors_tell_a_job_how_far_they_are(tmp_path, monkeypatch):
    con = build(tmp_path / "contacts.db")
    mem = memoria.connect(":memory:")
    try:
        monkeypatch.setattr(memoria, "PROGRESS_EVERY", 2)
        heard = []
        counts = memoria.index(con, mem, quiet=True, progress=lambda done, total=None, detail=None: heard.append((done, total, detail)))
        assert heard and [done for done, _, _ in heard] == sorted(done for done, _, _ in heard)
        assert heard[-1][0] <= counts["passages"] and all(total is None and detail for _, total, detail in heard)
        heard.clear()
        made = memoria.build_vectors(mem, embedder=stub_embed, quiet=True,
                                     progress=lambda done, total=None, detail=None: heard.append((done, total)))
        assert heard[-1] == (made["done"], counts["passages"])
    finally:
        mem.close()
        con.close()


def test_the_search_index_is_built_from_the_screen(tmp_path_factory, monkeypatch):
    """No terminal: a route builds the index as a job. Search by meaning without a local model
    fails in words a person can act on, and the words index stays."""
    import urllib.error

    import demo
    from contacts import paths

    import test_web

    keep = (db.DB, paths.DB)
    try:
        demo.generate(tmp_path_factory.mktemp("memoria-screen") / "demo.db", n_people=40, quiet=True)
        srv, base = test_web.start_server()

        def finished(job_id):   # reading and writing every passage takes a while on a slow machine
            for _ in range(1200):
                job = test_web.get(base, f"/api/jobs/{job_id}")
                if job["status"] != "running":
                    return job
                time.sleep(0.1)
            raise AssertionError("job did not finish")

        try:
            assert test_web.get(base, "/api/memory/status")["indexed"] is False
            code, _, payload = test_web.call(base, "/api/memory/index", {"vectors": "sim"})
            assert code == 400 and payload["code"] == "invalid_vectors"

            code, _, payload = test_web.call(base, "/api/memory/index", {})
            assert code == 200
            job = finished(payload["job"])
            assert job["status"] == "done" and job["result"]["passages"] > 0 and "vectors" not in job["result"]
            status = test_web.get(base, "/api/memory/status")
            assert status["indexed"] and status["passages"] == job["result"]["passages"] and not status["vectors"]

            def no_model(texts, model, dim):
                raise urllib.error.URLError("refused")

            monkeypatch.setattr(memoria, "ollama_embed", no_model)
            code, _, payload = test_web.call(base, "/api/memory/index", {"vectors": True})
            job = finished(payload["job"])
            assert job["status"] == "error" and "Ollama" in job["error"] and memoria.VECTOR_MODEL in job["error"]
            assert "terminal" not in job["error"] and "contacts " not in job["error"]
            assert test_web.get(base, "/api/memory/status")["indexed"]

            monkeypatch.setattr(memoria, "ollama_embed", stub_embed)
            code, _, payload = test_web.call(base, "/api/memory/index", {"vectors": True})
            job = finished(payload["job"])
            assert job["status"] == "done" and job["result"]["vectors"] == status["passages"]
            assert sum(test_web.get(base, "/api/memory/status")["vectors"].values()) == status["passages"]
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        db.DB, paths.DB = keep


def test_multistep_rag_does_not_duplicate_passages_across_turns(archive):
    m, _ = archive
    seen_messages = []

    def stub(model, messages, schema):
        seen_messages.append([dict(msg) for msg in messages])
        if len(seen_messages) == 1:
            return {"acao": "buscar", "consulta": "Ouro Preto", "resposta": "", "citacoes": []}
        if len(seen_messages) == 2:
            return {"acao": "buscar", "consulta": "jardim", "resposta": "", "citacoes": []}
        handles = re.findall(r"\[(P\d+)\]", messages[-1]["content"])
        return {"acao": "responder", "consulta": "", "resposta": f"Encontrado [{handles[0]}].", "citacoes": [handles[0]]}

    r = memoria.ask("O que a Ana Souza disse sobre o retiro?", memoria=m, chat=stub)
    assert len(seen_messages) == 3 and r["found"]
    for turn in seen_messages:
        # Always system + single user prompt: passages are never appended repeatedly.
        assert len(turn) == 2 and [msg["role"] for msg in turn] == ["system", "user"]
        handles = re.findall(r"^\[(P\d+)\]", turn[1]["content"], re.M)
        assert len(handles) == len(set(handles)) <= memoria.MAX_PASSAGES
    assert "BUSCAS JÁ FEITAS: Ouro Preto, jardim" in seen_messages[-1][1]["content"]


def test_owed_replies_respects_dnc_blocks_past_romance_and_apps_left(archive, tmp_path, monkeypatch):
    from contacts import classify, paths, settings, tags

    monkeypatch.setattr(paths, "CONFIG", tmp_path / "config.json")
    settings.reset_cache()
    m, _ = archive
    con = m.con
    assert [o["uid"] for o in memoria.owed_replies(m)] == ["pbeto00001"]

    # 1. apps_left hides pending replies from apps the user left.
    chat(con, 2, T(2026, 11, 10), 0, "Oi no telegram sem resposta")
    con.commit()
    interactions.build(con, quiet=True)
    assert memoria.owed_replies(m)[0]["channel"] == "telegram"
    settings.save({"apps_left": ["telegram"]})
    assert memoria.owed_replies(m)[0]["channel"] == "email"
    settings.save({"apps_left": []})

    # 2. do_not_contact hides the person.
    con.execute("CREATE TABLE IF NOT EXISTS do_not_contact (identity_id INTEGER PRIMARY KEY, reason TEXT)")
    con.execute("INSERT INTO do_not_contact VALUES (?, 'pediu')", (BETO,))
    con.commit()
    assert memoria.owed_replies(m) == []
    con.execute("DELETE FROM do_not_contact")
    con.commit()
    assert [o["uid"] for o in memoria.owed_replies(m)] == ["pbeto00001"]

    # 3. blocked_as_do_not_contact hides blocked/muted people unless switched off.
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                " VALUES ('twitter', 'mute', ?, ?, 'out', 0)", (NOW, BETO))
    con.commit()
    assert memoria.owed_replies(m) == []
    settings.save({"blocked_as_do_not_contact": False})
    assert [o["uid"] for o in memoria.owed_replies(m)] == ["pbeto00001"]
    con.execute("DELETE FROM social_events")
    settings.save({"blocked_as_do_not_contact": True})

    # 4. exclude_past_romance hides past romances (via tags.effective_roles), not current ones.
    classify.ensure_schema(con)
    db.ddl(con, tags.SCHEMA)
    con.execute("INSERT INTO profile_overrides(anchor, roles) VALUES (?, ?)", (BETO, json.dumps({"romance": "passado"})))
    con.commit()
    assert memoria.owed_replies(m) == []
    settings.save({"exclude_past_romance": False})
    assert [o["uid"] for o in memoria.owed_replies(m)] == ["pbeto00001"]
    settings.save({"exclude_past_romance": True})
    con.execute("UPDATE profile_overrides SET roles = ? WHERE anchor = ?", (json.dumps({"romance": "atual"}), BETO))
    con.commit()
    assert [o["uid"] for o in memoria.owed_replies(m)] == ["pbeto00001"]
    settings.reset_cache()


def test_vector_cache_invalidates_on_same_length_inplace_reembed(archive):
    m, _ = archive
    space = memoria.make_space("stub-embed", "doc: ", "pergunta: ", 16)
    memoria.build_vectors(m.mem, space, embedder=stub_embed, quiet=True)
    ids1, mat1 = memoria._matrix(m.mem, space)
    pid = int(ids1[0])
    old_hash = m.mem.execute("SELECT body_hash FROM passages WHERE id = ?", (pid,)).fetchone()[0]
    assert len(old_hash) == 16
    # Replace with a DIFFERENT 16-char hash and a distinct unit vector (same COUNT, MAX(id), LENGTH(body_hash)).
    new_hash = ("0" if old_hash[0] != "0" else "f") + old_hash[1:]
    new_vec = np.zeros(16, dtype=np.float16)
    new_vec[0] = 1.0
    m.mem.execute("UPDATE passages SET body_hash = ? WHERE id = ?", (new_hash, pid))
    m.mem.execute("UPDATE vectors SET text_hash = ?, vector = ? WHERE space = ? AND passage_id = ?",
                  (new_hash, new_vec.tobytes(), space, pid))
    m.mem.commit()
    ids2, mat2 = memoria._matrix(m.mem, space)
    assert list(ids2) == list(ids1)
    assert np.allclose(mat2[0], new_vec.astype(np.float32))
    assert not np.allclose(mat1[0], mat2[0])


def test_homonym_fallback_updates_person_in_prompt(archive):
    m, _ = archive
    prompts = []

    def stub(model, messages, schema):
        prompts.append(messages[-1]["content"])
        return {"acao": "responder", "consulta": "", "resposta": "Ela disse que é prima da Carla [P1].", "citacoes": ["P1"]}

    r = memoria.ask("O que a Ana disse sobre ser prima?", memoria=m, chat=stub)
    assert r["found"] and prompts
    assert "pessoa citada: Ana Pereira [panap00002]" in prompts[0]
    assert "pessoa citada: Ana Souza" not in prompts[0] and "prima" in prompts[0]


def test_call_only_contact_in_structural_router(archive):
    m, _ = archive
    con = m.con
    # Give Carla Dias a one-to-one WhatsApp thread with calls only (0 text messages).
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (4, 'whatsapp', NULL, NULL, 0)")
    con.execute("INSERT INTO chat_members VALUES (4, ?)", (CARLA_PHONE,))
    con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (4, ?, NULL, 0, 'call', NULL)",
                (T(2025, 4, 10),))
    con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (4, ?, NULL, 1, 'call', NULL)",
                (T(2025, 5, 10),))
    con.commit()
    interactions.build(con, quiet=True)

    for q in (
        "Em que ano eu mais troquei mensagens com Carla Dias?",
        "Por qual canal eu mais falo com Carla Dias?",
        "Quantas mensagens troquei com Carla Dias?",
        "Which year did I message Carla Dias the most?",
        "What is my main channel with Carla Dias?",
    ):
        r = memoria.ask(q, memoria=m, chat=boom)
        assert r["route"] == "estrutural" and r["found"] is False
        assert "None" not in r["answer"] and "?" not in r["answer"] and "0 de 0" not in r["answer"]
        assert "2" in r["answer"]


def test_fts_match_escapes_double_quotes(archive):
    m, _ = archive
    expr = memoria.fts_match(['foo"bar', 'retiro'])
    assert '""' in expr
    # Runs cleanly without FTS5 syntax error and still matches the valid term.
    assert memoria.fts_search(m, ['foo"bar', 'retiro'], {})
    assert memoria.fts_search(m, ['"unclosed'], {}) == []


def test_voice_transcripts_in_passages_short_and_long_incremental_and_legacy_db(archive, tmp_path):
    from contacts import voice

    m, _ = archive
    con, mem = m.con, m.mem

    sha_short = "1" * 64
    sha_empty = "2" * 64
    sha_fail = "3" * 64
    sha_long = "4" * 64

    # Insert voice messages into Ana's 1-to-1 WhatsApp thread (thread 1):
    # - sha_short sits right inside the 2026-11-10 18:00 session (ts 18:03)
    # - sha_empty and sha_fail sit in their own times and must NOT enter passages
    # - sha_long (~5,000+ chars) sits in a dedicated session on 2026-11-15
    voice.insert_chat_messages_with_media(
        con,
        [
            (1, T(2026, 11, 10, 18, 3), ANA_PHONE, 0, "voice", None, 1, 0, (sha_short, "opus", "audio/ogg", 4000, 18)),
            (1, T(2026, 11, 12, 9, 0), ANA_PHONE, 0, "voice", None, 1, 0, (sha_empty, "opus", "audio/ogg", 1500, 4)),
            (1, T(2026, 11, 13, 9, 0), ANA_PHONE, 0, "voice", None, 1, 0, (sha_fail, "opus", "audio/ogg", 2500, 7)),
            (1, T(2026, 11, 15, 14, 0), ANA_PHONE, 0, "voice", None, 1, 0, (sha_long, "opus", "audio/ogg", 90000, 310)),
        ],
    )
    con.commit()

    # Before storing transcripts: zero passages change.
    before_counts = memoria.index(con, mem, quiet=True)
    assert (before_counts["new"], before_counts["changed"], before_counts["gone"]) == (0, 0, 0)

    # Store one short transcript, one empty ("") transcript, and one failed (None) transcript.
    voice.store_transcript(
        con,
        sha_short,
        text="Reservei a pousada das bromélias em Paraty para o feriado.",
        language="pt",
        engine="fake",
        model="small",
        seconds=18,
    )
    voice.store_transcript(con, sha_empty, text="", language=None, engine="fake", model="small", seconds=4)
    voice.store_transcript(con, sha_fail, text=None, language=None, engine="fake", model="small", seconds=7)

    # Incremental re-index: ONLY the one 2026-11-10 session passage changes!
    inc = memoria.index(con, mem, quiet=True)
    assert inc["changed"] == 1
    assert inc["new"] == 0
    assert inc["gone"] == 0

    # Keyword search finds the spoken words (accent-insensitive) and `memoria.ask` cites the passage!
    hit_ids = memoria.fts_search(m, ["bromelias"], {})
    assert len(hit_ids) == 1
    hit_key, hit_body = mem.execute("SELECT key, body FROM passages WHERE id = ?", (hit_ids[0],)).fetchone()
    assert "Ana: [áudio transcrito] Reservei a pousada das bromélias em Paraty para o feriado." in hit_body

    def stub_answer(model, messages, schema):
        assert "[áudio transcrito]" in messages[-1]["content"]
        # the passage that holds the speech, among others that only mention her
        handles = re.findall(r"^\[(P\d+)\] [^\n]*\n[^\[]*\[áudio transcrito\]", messages[-1]["content"], re.M)
        return {
            "acao": "responder",
            "consulta": "",
            "resposta": f"Ela reservou a pousada das bromélias em Paraty [{handles[0]}].",
            "citacoes": [handles[0]],
        }

    ans = memoria.ask("O que a Ana Souza falou sobre Paraty?", memoria=m, chat=stub_answer)
    assert ans["found"] is True
    assert [c["key"] for c in ans["citations"]] == [hit_key]

    # Now store a >5,000-character voice transcript and verify `_pack` splits at sentences,
    # repeats "Ana: [áudio transcrito] " on EVERY piece, and preserves 100% of the text!
    long_sentences = [
        f"Frase {i}: estamos planejando o roteiro completo pela Serra da Mantiqueira com paradas nas trilhas."
        for i in range(1, 62)
    ]
    long_speech = " ".join(long_sentences)
    assert len(long_speech) > 5000
    voice.store_transcript(
        con, sha_long, text=long_speech, language="pt", engine="fake", model="small", seconds=310
    )

    inc_long = memoria.index(con, mem, quiet=True)
    assert inc_long["changed"] == 0
    assert inc_long["new"] >= 4  # ~5,500 chars / ~1,476 budget -> 4 pieces, nothing else touched!
    assert inc_long["gone"] == 0

    long_rows = mem.execute(
        "SELECT part, n_parts, body FROM passages WHERE ts = ? ORDER BY part",
        (T(2026, 11, 15, 14, 0),),
    ).fetchall()
    assert len(long_rows) == inc_long["new"] >= 4
    prefix = "Ana: [áudio transcrito] "
    reconstructed: list[str] = []
    for idx_p, (part_no, n_parts, body) in enumerate(long_rows, start=1):
        assert part_no == idx_p and n_parts == len(long_rows)
        assert body.startswith(prefix), f"part {part_no} lost speaker/transcript prefix: {body[:60]!r}"
        assert "\n" not in body
        assert len(body) <= memoria.CHUNK_CHARS + memoria.MIN_TAIL
        reconstructed.append(body[len(prefix) :])
    assert " ".join(reconstructed) == long_speech

    # Databases without `chat_media` or `voice_transcripts` still build passages cleanly.
    bare = sqlite3.connect(tmp_path / "bare.db")
    try:
        bare.executescript(
            """
            CREATE TABLE identities (id INTEGER PRIMARY KEY, kind TEXT, value TEXT);
            CREATE TABLE chat_threads (id INTEGER PRIMARY KEY, source TEXT, ext_id TEXT, title TEXT, is_group INTEGER);
            CREATE TABLE chat_members (thread_id INTEGER, identity_id INTEGER);
            CREATE TABLE chat_messages (id INTEGER PRIMARY KEY, thread_id INTEGER, ts INTEGER, sender_id INTEGER, from_me INTEGER, kind TEXT, text TEXT);
            INSERT INTO identities VALUES (1, 'phone', '+5511999990000');
            INSERT INTO chat_threads VALUES (1, 'whatsapp', 'w1', NULL, 0);
            INSERT INTO chat_members VALUES (1, 1);
            INSERT INTO chat_messages VALUES (1, 1, 1730000000, 1, 0, 'text', 'Mensagem em base antiga sem tabelas de voz.');
            """
        )
        bare_mem = memoria.connect(":memory:")
        try:
            bare_res = memoria.index(bare, bare_mem, quiet=True)
            assert bare_res["chat"] == 1
        finally:
            bare_mem.close()
    finally:
        bare.close()


def test_pack_matches_main_byte_for_byte():
    def main_pack(items: list[dict], size: int = memoria.CHUNK_CHARS) -> list[list[dict]]:
        parts, current, used = [], [], 0
        for item in items:
            line = item["line"]
            if len(line) > size:
                if current:
                    parts.append(current)
                    current, used = [], 0
                prefix = item.get("prefix")
                if prefix is None:
                    mark = f": {memoria._TRANSCRIBED_TAG} "
                    pos = line.find(mark, 0, min(len(line), 160))
                    if pos > 0:
                        prefix = line[: pos + len(mark)]
                if prefix and line.startswith(prefix) and len(prefix) < size // 2:
                    speech = line[len(prefix) :]
                    budget = max(memoria.MIN_TAIL, size - len(prefix))
                    pieces = [" ".join(p.split()) for p in memoria.chunk(speech, budget)]
                    parts.extend([[{**item, "line": f"{prefix}{p}"}] for p in pieces if p])
                else:
                    parts.extend([[{**item, "line": piece}] for piece in memoria.chunk(line, size)])
                continue
            if current and used + len(line) + 1 > size:
                parts.append(current)
                current, used = [], 0
            current.append(item)
            used += len(line) + 1
        if current:
            parts.append(current)
        return parts

    chat_items = [
        {
            "ts": 1000 + i,
            "from_me": bool(i % 2),
            "pid": None if i % 2 else 2,
            "line": f"{'EU' if i % 2 else 'Ana'}: Linha {i} de uma conversa longa sobre a viagem e o hotel.",
        }
        for i in range(35)
    ]
    long_plain = [{"ts": 2000, "from_me": False, "pid": 2, "line": "Ana: " + ("Frase longa com detalhes do roteiro. " * 60)}]
    v_prefix = f"Participante Exemplo: {memoria._TRANSCRIBED_TAG} "
    long_voice = [{
        "ts": 3000,
        "from_me": False,
        "pid": 2,
        "prefix": v_prefix,
        "line": v_prefix + ("Trecho falado sobre a trilha na serra com paradas. " * 55),
    }]
    for sample in (chat_items, long_plain, long_voice):
        assert memoria._pack(sample) == main_pack(sample)


def test_vectors_survive_header_and_speaker_renames_while_fts_follows(archive):
    m, _ = archive
    con, mem = m.con, m.mem
    space = memoria.make_space("stub-embed", "doc: ", "pergunta: ", 64)
    total_passages = mem.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    built = memoria.build_vectors(mem, space, embedder=stub_embed, quiet=True)
    assert built["done"] == total_passages

    # Email body_hash keeps colons in prose; chat and group strip only the leading speaker prefix per line.
    assert memoria.body_hash("Nota: reunião às 10:00", "email") != memoria.body_hash("reunião às 10:00", "email")
    assert (
        memoria.body_hash("Ana: Lembrete: reunião às 10:00\nEU: Combinado", "chat")
        == memoria.body_hash("Mariana: Lembrete: reunião às 10:00\nEU: Combinado", "chat")
    )
    assert (
        memoria.body_hash("Carla Dias: Alguém leva a barraca?\nEU: Eu levo", "group")
        == memoria.body_hash("Dra. Carla Valente: Alguém leva a barraca?\nEU: Eu levo", "group")
    )

    # Rename Ana Souza -> Mariana Brastomil (email headers + 1-to-1 chat speaker prefix)
    # and Carla Dias -> Dra. Carla Valente (group chat speaker prefix).
    con.execute("UPDATE people SET name = 'Mariana Brastomil' WHERE uid = 'pana000001'")
    con.execute("UPDATE people SET name = 'Dra. Carla Valente' WHERE uid = 'pcarla0001'")
    con.commit()

    reindexed = memoria.index(con, mem, quiet=True)
    assert reindexed["changed"] > 0 and reindexed["new"] == 0 and reindexed["gone"] == 0

    # FTS keyword index immediately reflects the new names in headers and chat lines.
    assert memoria.fts_search(m, ["brastomil"], {})
    assert memoria.fts_search(m, ["valente"], {})
    assert not memoria.fts_search(m, ["souza"], {})

    # Every email (short or multi-part) and every single-part chat/group keeps its vector;
    # only the renamed person's multi-part long chat session may shift its cut and recompute.
    stale_rows = mem.execute(
        "SELECT p.kind, p.n_parts FROM passages p LEFT JOIN vectors v"
        " ON v.passage_id = p.id AND v.space = ? AND v.text_hash = p.body_hash"
        " WHERE v.passage_id IS NULL",
        (space,),
    ).fetchall()
    assert all(kind == "chat" and n_parts > 1 for kind, n_parts in stale_rows)
    assert len(stale_rows) <= 2
    if stale_rows:
        rebuilt_long = memoria.build_vectors(mem, space, embedder=stub_embed, quiet=True)
        assert rebuilt_long["done"] == len(stale_rows)
    ids_after, _ = memoria._matrix(mem, space)
    assert len(ids_after) == total_passages
    assert memoria.build_vectors(mem, space, embedder=boom, quiet=True)["done"] == 0

    # Direct header update in SQL also updates FTS without touching vectors.
    first_pid = int(ids_after[0])
    mem.execute("UPDATE passages SET header = header || ' · etiquetaextra' WHERE id = ?", (first_pid,))
    mem.commit()
    assert memoria.fts_search(m, ["etiquetaextra"], {})
    assert mem.execute("SELECT COUNT(*) FROM vectors WHERE space = ?", (space,)).fetchone()[0] == total_passages

    # Editing an actual message body changes body_hash, drops only that passage's vector, and recomputes 1 vector.
    con.execute(
        "UPDATE chat_messages SET text = 'Vamos sim, adorei a pousada do vale' WHERE text = 'Vamos sim, adorei a ideia'"
    )
    con.commit()
    edited = memoria.index(con, mem, quiet=True)
    assert edited["changed"] == 1
    assert mem.execute("SELECT COUNT(*) FROM vectors WHERE space = ?", (space,)).fetchone()[0] == total_passages - 1
    rebuilt = memoria.build_vectors(mem, space, embedder=stub_embed, quiet=True)
    assert rebuilt["done"] == 1
    assert len(memoria._matrix(mem, space)[0]) == total_passages


def test_legacy_code_writing_vectors_or_passages_after_migration_recovers(archive):
    m, _ = archive
    con, mem = m.con, m.mem
    space = memoria.make_space("stub-embed", "doc: ", "pergunta: ", 64)
    total_passages = mem.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    assert memoria.build_vectors(mem, space, embedder=stub_embed, quiet=True)["done"] == total_passages
    assert mem.execute("SELECT value FROM meta WHERE key = 'body_hash_v1'").fetchone() == ("1",)

    # 1) Simulate old build_vectors writing vectors.text_hash = passages.text_hash AFTER migration.
    mem.execute("UPDATE vectors SET text_hash = (SELECT text_hash FROM passages WHERE id = vectors.passage_id)")
    mem.commit()
    # Start of build_vectors reconverts legacy valid vectors instead of re-embedding them.
    assert memoria.build_vectors(mem, space, embedder=boom, quiet=True)["done"] == 0
    assert len(memoria._matrix(mem, space)[0]) == total_passages

    # 2) Simulate old index + old build_vectors running AFTER migration:
    #    - one changed message whose body + text_hash were updated by old index while body_hash stayed old (stale!),
    #      leaving its old vector falsely matching the stale body_hash;
    #    - one passage inserted by old index with body_hash = '' and embedded by old build_vectors (v.text_hash = p.text_hash).
    target_id, target_hdr, old_bh = mem.execute(
        "SELECT id, header, body_hash FROM passages WHERE body LIKE '%adorei a ideia%'"
    ).fetchone()
    con.execute(
        "UPDATE chat_messages SET text = 'Vamos sim, reservei o chalé da serra' WHERE text = 'Vamos sim, adorei a ideia'"
    )
    con.commit()
    new_body = "Ana: Oi! Vamos ao retiro de meditação em julho?\nEU: Vamos sim, reservei o chalé da serra"
    new_th = memoria._digest(target_hdr, new_body)
    # Old index updated body and text_hash without touching body_hash (trigger saw body_hash unchanged and text_hash changed):
    mem.execute(
        "UPDATE passages SET body = ?, text_hash = ? WHERE id = ?",
        (new_body, new_th, target_id),
    )
    assert mem.execute("SELECT body_hash FROM passages WHERE id = ?", (target_id,)).fetchone()[0] == old_bh
    assert mem.execute("SELECT text_hash FROM vectors WHERE space = ? AND passage_id = ?", (space, target_id)).fetchone()[0] == old_bh

    # Another passage had body_hash = '' (as if inserted by old index) and vector with p.text_hash (from old build_vectors):
    other_id, other_th = mem.execute(
        "SELECT id, text_hash FROM passages WHERE id != ? LIMIT 1",
        (target_id,),
    ).fetchone()
    mem.execute("UPDATE passages SET body_hash = '' WHERE id = ?", (other_id,))
    mem.execute("UPDATE vectors SET text_hash = ? WHERE space = ? AND passage_id = ?", (other_th, space, other_id))
    mem.commit()

    # Running new index() detects the wrong body_hash on BOTH passages and converts valid legacy vectors at the end!
    fixed = memoria.index(con, mem, quiet=True)
    assert fixed["changed"] == 2
    assert mem.execute("SELECT body_hash FROM passages WHERE id = ?", (target_id,)).fetchone()[0] == memoria.body_hash(new_body, "chat")
    other_bh = mem.execute("SELECT body_hash FROM passages WHERE id = ?", (other_id,)).fetchone()[0]
    assert other_bh != ""
    # other_id's vector (which matched p.text_hash) was converted to p.body_hash at the end of index():
    assert mem.execute("SELECT text_hash FROM vectors WHERE space = ? AND passage_id = ?", (space, other_id)).fetchone()[0] == other_bh
    # target_id's vector (made from the old body!) is now properly recognized as stale (1 missing, not 0 and not 2):
    assert len(memoria._matrix(mem, space)[0]) == total_passages - 1
    rebuilt = memoria.build_vectors(mem, space, embedder=stub_embed, quiet=True)
    assert rebuilt["missing"] == 1 and rebuilt["done"] == 1
    assert len(memoria._matrix(mem, space)[0]) == total_passages


def test_connect_migrates_legacy_body_hash_and_converts_valid_vectors_idempotently(tmp_path):
    legacy_path = tmp_path / "legacy.memoria.db"
    raw = sqlite3.connect(legacy_path)
    try:
        raw.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE passages (
                id INTEGER PRIMARY KEY,
                key TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                channel TEXT NOT NULL,
                ts INTEGER NOT NULL,
                ts_end INTEGER NOT NULL,
                part INTEGER NOT NULL,
                n_parts INTEGER NOT NULL,
                title TEXT,
                people TEXT NOT NULL,
                n_messages INTEGER NOT NULL,
                n_mine INTEGER NOT NULL,
                header TEXT NOT NULL,
                body TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                meta_hash TEXT NOT NULL,
                src TEXT
            );
            CREATE VIRTUAL TABLE passages_fts USING fts5(
                header, body, content='passages', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
            CREATE TABLE vectors (
                space TEXT NOT NULL,
                passage_id INTEGER NOT NULL,
                text_hash TEXT NOT NULL,
                vector BLOB NOT NULL,
                PRIMARY KEY (space, passage_id)
            ) WITHOUT ROWID;
            CREATE TRIGGER passages_ai AFTER INSERT ON passages BEGIN
                INSERT INTO passages_fts(rowid, header, body) VALUES (new.id, new.header, new.body);
            END;
            CREATE TRIGGER passages_au AFTER UPDATE OF header, body ON passages BEGIN
                INSERT INTO passages_fts(passages_fts, rowid, header, body) VALUES ('delete', old.id, old.header, old.body);
                INSERT INTO passages_fts(rowid, header, body) VALUES (new.id, new.header, new.body);
                DELETE FROM vectors WHERE passage_id = old.id;
            END;
            """
        )
        space = memoria.make_space("stub-embed", "doc: ", "pergunta: ", 16)
        vec_blob = np.ones(16, dtype=np.float16).tobytes()
        samples = [
            (1, "e:1:1", "email", "email", "2020-01-01 · e-mail · de: Ana", "Texto do e-mail sobre o projeto."),
            (2, "c:wa:1:1", "chat", "whatsapp", "2021-02-02 · conversa com Ana", "Ana: Oi, tudo certo?\nEU: Tudo ótimo!"),
            (3, "g:wa:2:1", "group", "whatsapp", "2022-03-03 · grupo Turma", "Carla Dias: Quem leva o bolo?"),
        ]
        for pid, key, kind, ch, hdr, body in samples:
            th = memoria._digest(hdr, body)
            raw.execute(
                "INSERT INTO passages VALUES (?, ?, ?, ?, 100, 100, 1, 1, NULL, '[]', 1, 0, ?, ?, ?, 'm', 's')",
                (pid, key, kind, ch, hdr, body, th),
            )
            # Passages 1 and 2 have valid legacy vectors (v.text_hash == p.text_hash); passage 3 has a stale hash.
            v_hash = th if pid in (1, 2) else "0000000000000000"
            raw.execute("INSERT INTO vectors VALUES (?, ?, ?, ?)", (space, pid, v_hash, vec_blob))
        raw.commit()
    finally:
        raw.close()

    mem = memoria.connect(legacy_path)
    try:
        cols = {r[1] for r in mem.execute("PRAGMA table_info(passages)")}
        assert "body_hash" in cols
        rows = mem.execute("SELECT id, kind, body, body_hash FROM passages ORDER BY id").fetchall()
        for _pid, kind, body, b_hash in rows:
            assert b_hash == memoria.body_hash(body, kind) and len(b_hash) == 16

        # Valid legacy vectors (1 and 2) were converted to body_hash; stale vector (3) stayed stale.
        v_hashes = dict(mem.execute("SELECT passage_id, text_hash FROM vectors WHERE space = ?", (space,)))
        assert v_hashes[1] == rows[0][3]
        assert v_hashes[2] == rows[1][3]
        assert v_hashes[3] == "0000000000000000"

        # Header update on migrated DB updates FTS without deleting the converted vector!
        mem.execute("UPDATE passages SET header = '2020-01-01 · e-mail · de: Mariana Nova' WHERE id = 1")
        mem.commit()
        assert mem.execute("SELECT COUNT(*) FROM vectors WHERE passage_id = 1").fetchone()[0] == 1
        assert mem.execute("SELECT rowid FROM passages_fts WHERE passages_fts MATCH 'mariana'").fetchall() == [(1,)]

        # build_vectors only recomputes passage 3 (the stale one).
        rebuilt = memoria.build_vectors(mem, space, embedder=stub_embed, quiet=True)
        assert rebuilt["missing"] == 1 and rebuilt["done"] == 1
    finally:
        mem.close()

    # Second connect() is idempotent and leaves everything intact.
    mem2 = memoria.connect(legacy_path)
    try:
        assert memoria.build_vectors(mem2, space, embedder=boom, quiet=True)["done"] == 0
    finally:
        mem2.close()


def test_ask_verdict_lives_in_contacts_db_survives_backup_restore_and_legacy_json(archive, tmp_path):
    from contacts import backup, people

    m, _ = archive
    con, mem = m.con, m.mem
    assert "ask_verdict" in backup.OWNER_TABLES

    # Record one right answer with citations and one wrong answer with an optional single-line correction.
    r_ok = memoria.save_verdict(
        con,
        question="O que a Ana Souza disse sobre o retiro?",
        uid="pana000001",
        groups=True,
        route="busca",
        answer="Ela chamou para o retiro em julho [1].",
        citations=["c:whatsapp:retiro:1"],
        verdict="ok",
        expected="ignorado quando certa",
        now=1700000100,
    )
    assert r_ok["status"] == "saved" and r_ok["verdict"] == "ok" and r_ok["expected"] is None

    r_bad = memoria.save_verdict(
        con,
        question="Quantas mensagens troquei com Beto Lima em 2015?",
        uid=None,
        groups=False,
        route="estrutural",
        answer="Em 2015, você e Beto Lima trocaram 2 mensagens.",
        citations=[],
        verdict="errado",
        expected="  Foram 4 mensagens\nno total.  ",
        now=1700000200,
    )
    assert r_bad["status"] == "saved" and r_bad["verdict"] == "errado"
    assert r_bad["expected"] == "Foram 4 mensagens no total."

    # Stored strictly in contacts.db, NEVER in memoria.db.
    assert not mem.execute("SELECT 1 FROM sqlite_master WHERE name = 'ask_verdict'").fetchone()
    listed = memoria.list_verdicts(con)
    assert [x["id"] for x in listed] == [r_bad["id"], r_ok["id"]]
    assert listed[1]["person_name"] == "Ana Souza" and listed[1]["citations_count"] == 1
    assert memoria.verdict_counts(con) == {"total": 2, "ok": 1, "errado": 1}

    # Absorbed person_uid follows uid_alias cleanly.
    db.ddl(con, people.UID_SCHEMA)
    con.execute("INSERT INTO uid_alias(old_uid, uid) VALUES ('poldana001', 'pana000001')")
    con.execute("UPDATE ask_verdict SET person_uid = 'poldana001' WHERE id = ?", (r_ok["id"],))
    con.commit()
    assert memoria.list_verdicts(con)[1]["uid"] == "pana000001"

    # Full backup + portable decisions export/restore round-trip into a fresh DB with shifted identity IDs.
    con.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 1)", (ANA, ANA_PHONE))
    con.commit()
    b_res = backup.backup(keep=1, path=tmp_path / "contacts.db", today=date(2026, 11, 20))
    assert b_res["copy"].is_file() and b_res["decisions"].is_file()
    exported = json.loads(b_res["decisions"].read_text(encoding="utf-8"))
    assert len(exported["tables"]["ask_verdict"]["rows"]) == 2

    dst_path = tmp_path / "restored.db"
    dst_con = sqlite3.connect(dst_path)
    try:
        # Shift identity IDs before restoring so identity-mapped tables and ask_verdict restore together.
        db.ddl(dst_con, db.CURATED_SCHEMA)
        for idx in range(1, 12):
            db.identity_id(dst_con, "email", f"filler{idx}@ shift.example")
        restored = backup.restore(dst_con, b_res["decisions"])
        assert restored["rows"] >= 3
        assert memoria.verdict_counts(dst_con) == {"total": 2, "ok": 1, "errado": 1}
        got_bad = memoria.get_verdict(dst_con, r_bad["id"])
        assert got_bad["expected"] == "Foram 4 mensagens no total." and got_bad["groups"] is False
        assert dst_con.execute("SELECT COUNT(*) FROM link_decisions").fetchone()[0] == 1

        # Older backup JSON without `ask_verdict` still restores cleanly without wiping existing verdicts.
        legacy_payload = {
            "version": 1,
            "created_at": 1700000000,
            "tables": {k: v for k, v in exported["tables"].items() if k != "ask_verdict"},
        }
        assert "ask_verdict" not in legacy_payload["tables"]
        backup.restore(dst_con, legacy_payload)
        assert memoria.verdict_counts(dst_con) == {"total": 2, "ok": 1, "errado": 1}
    finally:
        dst_con.close()

    # Clicking again (verdict=None) removes the row.
    removed = memoria.save_verdict(
        con,
        question="Quantas mensagens troquei com Beto Lima em 2015?",
        uid=None,
        groups=False,
        route="estrutural",
        answer="",
        citations=[],
        verdict=None,
    )
    assert removed["status"] == "removed" and memoria.verdict_counts(con) == {"total": 1, "ok": 1, "errado": 0}


def test_verdict_routes_use_server_answer_and_return_codes(tmp_path_factory):
    import demo
    from contacts import paths
    import test_web

    keep = (db.DB, paths.DB)
    try:
        demo.generate(tmp_path_factory.mktemp("verdict-api") / "demo.db", n_people=45, quiet=True)
        memoria.index(quiet=True)
        con = db.connect()
        name, uid = con.execute(
            "SELECT p.name, p.uid FROM people p JOIN interactions i ON i.person_id = p.id WHERE p.is_me = 0"
            " GROUP BY p.id ORDER BY COUNT(*) DESC LIMIT 1"
        ).fetchone()
        con.close()

        srv, base = test_web.start_server()
        try:
            # Cannot fabricate a verdict without a real server job.
            code, _, err = test_web.call(base, "/api/memory/verdict", {"verdict": "ok", "answer": "inventada"})
            assert code == 400 and err["code"] == "missing_job"
            code, _, err = test_web.call(base, "/api/memory/verdict", {"job": "000000000000", "verdict": "ok"})
            assert code == 400 and err["code"] == "unknown_job"
            code, _, err = test_web.call(base, "/api/memory/verdict", {"id": "a" * 16, "verdict": "ok"})
            assert code == 400 and err["code"] == "unknown_answer"

            # Ask a real question on the server.
            question = f"Quando conheci {name}?"
            code, _, started = test_web.call(base, "/api/memory/ask", {"question": question, "uid": uid, "groups": False})
            assert code == 200
            job = test_web.wait(base, started["job"])
            assert job["status"] == "done"
            server_answer = job["result"]["answer"]
            vid = job["result"]["verdict_id"]

            # Client tries to smuggle fake answer/question text; server ignores it and saves its own answer.
            code, _, saved = test_web.call(
                base,
                "/api/memory/verdict",
                {
                    "job": started["job"],
                    "verdict": "ok",
                    "answer": "RESPOSTA FORJADA PELO NAVEGADOR",
                    "question": "PERGUNTA FORJADA",
                    "citations": ["e:forjada:1"],
                },
            )
            assert code == 200 and saved["status"] == "saved" and saved["id"] == vid and saved["verdict"] == "ok"
            assert saved["counts"] == {"total": 1, "ok": 1, "errado": 0}

            con = db.connect()
            try:
                stored = memoria.get_verdict(con, vid)
            finally:
                con.close()
            assert stored["answer"] == server_answer and "FORJADA" not in stored["answer"]
            assert stored["question"] == question and stored["groups"] is False

            # Switch to 'errado' with correction, list verdicts, then clear.
            code, _, upd = test_web.call(
                base,
                "/api/memory/verdict",
                {"job": started["job"], "verdict": "errado", "expected": "Foi em março de 2010."},
            )
            assert code == 200 and upd["verdict"] == "errado" and upd["expected"] == "Foi em março de 2010."
            listed = test_web.get(base, "/api/memory/verdicts")
            assert listed["counts"] == {"total": 1, "ok": 0, "errado": 1}
            assert listed["verdicts"][0]["id"] == vid and listed["verdicts"][0]["verdict"] == "errado"

            code, _, clr = test_web.call(base, "/api/memory/verdict", {"id": vid, "verdict": None})
            assert code == 200 and clr["status"] == "removed" and clr["counts"]["total"] == 0
            assert test_web.get(base, "/api/memory/verdicts")["verdicts"] == []
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        db.DB, paths.DB = keep


def test_verdict_preserves_expected_on_new_answer_and_deduplicates_merged_people(archive, tmp_path_factory, monkeypatch):
    import demo
    from contacts import paths, people
    import test_web

    # 1) Merged people (uid_alias -> live_uid): never mark or list the same question twice.
    m, _ = archive
    con = m.con
    db.ddl(con, people.UID_SCHEMA)
    # Before the merge, 'poldana001' and 'pana000001' were separate and both got marked on the same question:
    r_old = memoria.save_verdict(
        con,
        question="Quando falamos pela primeira vez?",
        uid="poldana001",
        groups=True,
        route="estrutural",
        answer="Resposta antes da junção.",
        citations=[],
        verdict="errado",
        expected="Em março de 2012.",
        now=1700000100,
    )
    r_newer = memoria.save_verdict(
        con,
        question="Quando falamos pela primeira vez?",
        uid="pana000001",
        groups=True,
        route="estrutural",
        answer="Em 5 de março de 2012.",
        citations=[],
        verdict="ok",
        now=1700000200,
    )
    assert r_old["id"] != r_newer["id"]
    # Also a question marked ONLY on 'poldana001' before the merge, with a saved correction:
    r_only_old = memoria.save_verdict(
        con,
        question="Para onde ela mudou?",
        uid="poldana001",
        groups=False,
        route="busca",
        answer="Lisboa antiga.",
        citations=[],
        verdict="errado",
        expected="Cooperativa Aurora.",
        now=1700000150,
    )

    # Now 'poldana001' is merged into 'pana000001':
    con.execute("INSERT INTO uid_alias(old_uid, uid) VALUES ('poldana001', 'pana000001')")
    con.commit()

    # Immediately after merge, list_verdicts and verdict_counts deduplicate by live_uid (newest wins):
    listed = memoria.list_verdicts(con)
    assert len(listed) == 2
    assert [x["question"] for x in listed] == ["Quando falamos pela primeira vez?", "Para onde ela mudou?"]
    assert listed[0]["uid"] == "pana000001" and listed[0]["verdict"] == "ok"
    assert listed[1]["uid"] == "pana000001" and listed[1]["expected"] == "Cooperativa Aurora."
    assert memoria.verdict_counts(con) == {"total": 2, "ok": 1, "errado": 1}

    # Saving a new wrong verdict on 'pana000001' for "Para onde ela mudou?" without `expected`:
    # replaces the old 'poldana001' row (no duplicate) AND keeps the pre-merge `expected`!
    resaved = memoria.save_verdict(
        con,
        question="Para onde ela mudou?",
        uid="pana000001",
        groups=False,
        route="busca",
        answer="Nova resposta ainda errada.",
        citations=[],
        verdict="errado",
        now=1700000300,
    )
    assert resaved["expected"] == "Cooperativa Aurora."
    assert con.execute("SELECT COUNT(*) FROM ask_verdict WHERE question = 'Para onde ela mudou?'").fetchone()[0] == 1
    assert r_only_old["id"] != resaved["id"]

    # Clearing by id removes both the canonical row and any pre-merge alias duplicate:
    memoria.clear_verdict(con, listed[0]["id"])
    assert [x["question"] for x in memoria.list_verdicts(con)] == ["Para onde ela mudou?"]
    assert memoria.verdict_counts(con) == {"total": 1, "ok": 0, "errado": 1}

    # 2) HTTP route: marking a NEW answer "errado" without `expected` preserves the stored correction.
    keep = (db.DB, paths.DB)
    try:
        demo.generate(tmp_path_factory.mktemp("verdict-keep-exp") / "demo.db", n_people=35, quiet=True)
        memoria.index(quiet=True)
        mem = memoria.connect()
        sample_word = next(
            tok
            for (body,) in mem.execute("SELECT body FROM passages ORDER BY id LIMIT 30")
            for tok in re.findall(r"[A-Za-zÀ-ÿ]{6,}", body)
        )
        mem.close()
        turn = {"text": "Primeira resposta errada"}

        def fake_chat(model, messages, schema, *_a, **_kw):
            if schema is memoria.PLAN_SCHEMA:
                return {"ferramenta": "busca"}
            handles = re.findall(r"\[(P\d+)\]", messages[-1]["content"])
            h = handles[0] if handles else "P1"
            return {"acao": "responder", "consulta": "", "resposta": f"{turn['text']} [{h}].", "citacoes": [h]}

        monkeypatch.setattr(memoria, "_plan_chat", fake_chat)
        monkeypatch.setattr(memoria, "ollama_json", fake_chat)

        srv, base = test_web.start_server()
        try:
            q = f"O que disseram sobre {sample_word}?"
            _, _, s1 = test_web.call(base, "/api/memory/ask", {"question": q})
            j1 = test_web.wait(base, s1["job"])
            assert j1["status"] == "done"
            code, _, v1 = test_web.call(
                base,
                "/api/memory/verdict",
                {"job": s1["job"], "verdict": "errado", "expected": "Correção guardada pelo dono."},
            )
            assert code == 200 and v1["expected"] == "Correção guardada pelo dono."

            # Re-ask and get a different answer -> initially unmarked, then click Errada (no `expected` in body)
            turn["text"] = "Segunda resposta diferente mas ainda errada"
            _, _, s2 = test_web.call(base, "/api/memory/ask", {"question": q})
            j2 = test_web.wait(base, s2["job"])
            assert j2["status"] == "done" and j2["result"]["verdict"] is None
            code, _, v2 = test_web.call(base, "/api/memory/verdict", {"job": s2["job"], "verdict": "errado"})
            assert code == 200 and v2["verdict"] == "errado"
            assert v2["expected"] == "Correção guardada pelo dono."

            # Explicit empty string clears the stored correction.
            code, _, v3 = test_web.call(
                base, "/api/memory/verdict", {"job": s2["job"], "verdict": "errado", "expected": ""}
            )
            assert code == 200 and v3["expected"] is None
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        db.DB, paths.DB = keep


def test_evaluate_reruns_marked_questions_only_with_model_and_prints_numbers_only(archive, tmp_path, monkeypatch):
    from contacts import i18n, people

    m, _ = archive
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    retiro_key = next(
        k for (k,) in m.mem.execute("SELECT key FROM passages WHERE body LIKE '%retiro de meditação%'")
    )
    livro_key = next(
        k for (k,) in m.mem.execute("SELECT key FROM passages WHERE body LIKE '%Pedra Azul%'")
    )

    # Pre-merge duplicate on 'poldana001' merged into 'pana000001' must not be counted twice:
    db.ddl(m.con, people.UID_SCHEMA)
    memoria.save_verdict(
        m.con,
        question="O que a Ana Souza disse sobre o retiro?",
        uid="poldana001",
        groups=True,
        route="busca",
        answer="Versão pré-junção.",
        citations=[],
        verdict="errado",
        now=1700000050,
    )
    m.con.execute("INSERT INTO uid_alias(old_uid, uid) VALUES ('poldana001', 'pana000001')")
    m.con.commit()

    # 3 marked 'ok': 2 with citations (1 will still cite retiro_key, 1 will cite nothing) + 1 structural without citations.
    memoria.save_verdict(
        m.con,
        question="O que a Ana Souza disse sobre o retiro?",
        uid="pana000001",
        groups=True,
        route="busca",
        answer="Ela convidou para o retiro de meditação em julho [1].",
        citations=[retiro_key],
        verdict="ok",
        now=1700000100,
    )
    memoria.save_verdict(
        m.con,
        question="Qual livro o Beto Lima me indicou?",
        uid="pbeto00001",
        groups=True,
        route="busca",
        answer="Ele indicou Pedra Azul [1].",
        citations=[livro_key],
        verdict="ok",
        now=1700000110,
    )
    memoria.save_verdict(
        m.con,
        question="Quantas mensagens troquei com Beto Lima em 2015?",
        uid=None,
        groups=False,
        route="estrutural",
        answer="Em 2015, você e Beto Lima trocaram 2 mensagens.",
        citations=[],
        verdict="ok",
        now=1700000120,
    )
    # 3 marked 'errado': 1 changes answer, 1 repeats exact old wrong answer, 1 hits a model failure!
    memoria.save_verdict(
        m.con,
        question="Para onde a Ana Souza mudou?",
        uid="pana000001",
        groups=False,
        route="busca",
        answer="Resposta antiga errada sobre Fundação Horizonte.",
        citations=[],
        verdict="errado",
        expected="Cooperativa Aurora SegredoUnico",
        now=1700000130,
    )
    memoria.save_verdict(
        m.con,
        question="O que o Beto Lima falou de astronomia?",
        uid="pbeto00001",
        groups=False,
        route="busca",
        answer="Ainda a mesma resposta errada.",
        citations=[],
        verdict="errado",
        expected="Convite do congresso SegredoDois",
        now=1700000140,
    )
    memoria.save_verdict(
        m.con,
        question="O que a Carla Dias falou sobre a barraca?",
        uid="pcarla0001",
        groups=True,
        route="busca",
        answer="Resposta antiga antes da falha do modelo.",
        citations=[],
        verdict="errado",
        expected="SegredoTres",
        now=1700000150,
    )

    # 1) Without --com-modelo: model is never called on marked questions; only counts are printed.
    lines_off = []
    res_off = memoria.evaluate_verdicts(m, with_model=False, chat=boom, out=lines_off.append)
    assert res_off["total"] == 6 and res_off["ran"] == 0 and res_off["ok"] == 3 and res_off["errado"] == 3

    # 2) With --com-modelo: right answers without citations stay out of denominator; model failures count apart!
    def eval_stub(model, messages, schema):
        if schema is memoria.PLAN_SCHEMA:
            return {"ferramenta": "busca"}
        prompt = messages[-1]["content"]
        if "PERGUNTA: O que a Carla Dias falou sobre a barraca?" in prompt:
            raise OSError("ollama offline")
        if "PERGUNTA: O que a Ana Souza disse sobre o retiro?" in prompt:
            handle = next(h for h, b in re.findall(r"\[(P\d+)\] [^\n]*\n([^\n]*)", prompt) if "retiro" in b)
            return {"acao": "responder", "consulta": "", "resposta": f"Retiro em julho [{handle}].", "citacoes": [handle]}
        if "PERGUNTA: Qual livro o Beto Lima me indicou?" in prompt:
            return {"acao": "nao_encontrei", "consulta": "", "resposta": "", "citacoes": []}
        if "PERGUNTA: Para onde a Ana Souza mudou?" in prompt:
            handle = re.findall(r"\[(P\d+)\]", prompt)[0]
            return {"acao": "responder", "consulta": "", "resposta": f"Agora está na Cooperativa Aurora [{handle}].", "citacoes": [handle]}
        if "PERGUNTA: O que o Beto Lima falou de astronomia?" in prompt:
            handle = re.findall(r"\[(P\d+)\]", prompt)[0]
            return {"acao": "responder", "consulta": "", "resposta": "Ainda a mesma resposta errada.", "citacoes": [handle]}
        return {"acao": "nao_encontrei", "consulta": "", "resposta": "", "citacoes": []}

    for lang, no_cite_phrase, fail_phrase in (
        ("pt", "1 sem citação", "falhas do modelo: 1"),
        ("en", "1 without citations", "model failures: 1"),
    ):
        lines_on = []
        with i18n.using(lang):
            res_on = memoria.evaluate_verdicts(m, with_model=True, chat=eval_stub, out=lines_on.append)
        assert res_on == {
            "total": 6,
            "ran": 6,
            "ok": 3,
            "ok_with_citations": 2,
            "ok_without_citations": 1,
            "ok_same_citation": 1,
            "errado": 3,
            "errado_changed": 1,
            "model_failed": 1,
        }
        joined_on = "\n".join(lines_on)
        assert "1/2" in joined_on and "1/3" in joined_on
        assert no_cite_phrase in joined_on and fail_phrase in joined_on
        printed = "\n".join(lines_on + lines_off)
        for secret in (
            "Ana", "Souza", "Beto", "Lima", "Carla", "Dias", "pana", "pbeto", "pcarla",
            "retiro", "Pedra Azul", "Aurora", "Horizonte", "astronomia", "barraca",
            "SegredoUnico", "SegredoDois", "SegredoTres",
        ):
            assert secret not in printed, (lang, secret)


def test_meaning_search_status_stop_resume_model_pull_and_concurrent_ask(tmp_path_factory, monkeypatch):
    """GET /api/memory/status exposes vector counts, measured speed/ETA, and Ollama model readiness;
    missing vector models download via /api/intake/ai-pull; build_vectors stops cooperatively leaving
    X of Y vectors committed and resumes from X; and keyword/structural Ask queries work concurrently."""
    import demo
    import test_web
    from contacts import intake, paths
    from contacts.web import server

    keep = (db.DB, paths.DB)
    release_batch2 = threading.Event()
    try:
        demo.generate(tmp_path_factory.mktemp("meaning-api") / "demo.db", n_people=36, quiet=True)
        memoria.index(quiet=True)
        con = db.connect()
        person_name, person_uid = con.execute(
            "SELECT p.name, p.uid FROM people p JOIN interactions i ON i.person_id = p.id WHERE p.is_me = 0"
            " GROUP BY p.id ORDER BY COUNT(*) DESC LIMIT 1"
        ).fetchone()
        con.close()
        mem = memoria.connect()
        sample_word = next(
            tok
            for (body,) in mem.execute("SELECT body FROM passages ORDER BY id LIMIT 30")
            for tok in re.findall(r"[A-Za-zÀ-ÿ]{6,}", body)
            if tok.lower() not in {"mensagem", "assunto", "pessoa", "exemplo"}
        )
        mem.close()

        srv, base = test_web.start_server()
        try:
            # 1) Initial indexed status before any vectors exist
            st0 = test_web.get(base, "/api/memory/status")
            total_p = st0["passages"]
            assert st0["indexed"] is True and total_p >= 20
            assert st0["vectors_ready"] == 0 and st0["vectors_missing"] == total_p
            assert st0["vectors_rate"] is None and st0["eta_seconds"] is None
            assert st0["vector_model"] == memoria.VECTOR_MODEL
            assert st0["ollama_running"] is False

            # 2) Ollama running without VECTOR_MODEL -> status reports missing, /api/intake/ai-pull downloads it
            installed_tags: list[dict] = [{"name": "qwen3:8b", "size": 5_000_000_000}]
            monkeypatch.setattr(intake, "_fetch_ollama_tags", lambda *_a, **_kw: list(installed_tags))
            st_missing = test_web.get(base, "/api/memory/status")
            assert st_missing["ollama_running"] is True and st_missing["vector_model_installed"] is False

            pulled: list[str] = []

            def fake_pull(model_name, on_progress=None):
                pulled.append(model_name)
                if on_progress:
                    on_progress(50, 100, "50%")
                    on_progress(100, 100, "100%")
                installed_tags.append({"name": model_name, "size": 274_000_000})
                return {"model": model_name, "status": "success"}

            monkeypatch.setattr(intake, "pull_ollama_model", fake_pull)
            code, _, pull_started = test_web.call(base, "/api/intake/ai-pull", {"model": st_missing["vector_model"]})
            assert code == 200 and pull_started.get("job")
            pull_job = test_web.wait(base, pull_started["job"])
            assert pull_job["status"] == "done" and pulled == [st_missing["vector_model"]]

            st_installed = test_web.get(base, "/api/memory/status")
            assert st_installed["ollama_running"] is True and st_installed["vector_model_installed"] is True
            assert st_installed["vector_model_size"] == 274_000_000

            # 3) Incremental vector build with measured rate, concurrent word Ask, cooperative stop, and resume
            monkeypatch.setattr(memoria, "EMBED_BATCH", 128)
            monkeypatch.setattr(memoria, "EMBED_WORKERS", 1)
            embedded_texts: list[str] = []
            batch2_entered = threading.Event()
            call_count = 0

            def gated_embed(texts, model, dim):
                nonlocal call_count
                call_count += 1
                embedded_texts.extend(texts)
                if call_count == 1:
                    time.sleep(0.02)
                elif call_count == 2 and not release_batch2.is_set():
                    batch2_entered.set()
                    release_batch2.wait(timeout=30)
                return stub_embed(texts, model, dim)

            def word_chat(model, messages, schema, *_a, **_kw):
                if schema is memoria.PLAN_SCHEMA:
                    return {"ferramenta": "busca"}
                handles = re.findall(r"\[(P\d+)\]", messages[-1]["content"])
                if handles:
                    return {
                        "acao": "responder",
                        "consulta": "",
                        "resposta": f"Encontrado nas palavras [{handles[0]}].",
                        "citacoes": [handles[0]],
                    }
                return {"acao": "nao_encontrei", "consulta": "", "resposta": "", "citacoes": []}

            monkeypatch.setattr(memoria, "ollama_embed", gated_embed)
            monkeypatch.setattr(memoria, "_plan_chat", word_chat)
            monkeypatch.setattr(memoria, "ollama_json", word_chat)

            code, _, idx_started = test_web.call(base, "/api/memory/index", {"vectors": True})
            assert code == 200
            idx_id = idx_started["job"]
            assert batch2_entered.wait(timeout=30)

            for _ in range(100):
                live_job = test_web.get(base, f"/api/jobs/{idx_id}")
                if live_job["meta"]["vectors_ready"] == 128:
                    break
                time.sleep(0.02)
            assert live_job["status"] == "running"
            assert live_job["meta"]["phase"] == "vectors"
            assert live_job["meta"]["vectors_ready"] == 128
            assert live_job["meta"]["vectors_rate"] > 0 and live_job["meta"]["eta_seconds"] >= 1
            live_status = test_web.get(base, "/api/memory/status")
            assert live_status["job"] and live_status["job"]["id"] == idx_id

            # Concurrent structural Ask AND keyword-search Ask succeed while vector build is running!
            calls_before_ask = call_count
            c_struct, _, ask_s = test_web.call(
                base, "/api/memory/ask", {"question": f"Quando conheci {person_name}?", "uid": person_uid}
            )
            assert c_struct == 200
            j_struct = test_web.wait(base, ask_s["job"])
            assert j_struct["status"] == "done" and j_struct["result"]["route"] == "estrutural"

            c_word, _, ask_w = test_web.call(
                base, "/api/memory/ask", {"question": f"O que foi dito sobre {sample_word}?"}
            )
            assert c_word == 200
            j_word = test_web.wait(base, ask_w["job"])
            assert j_word["status"] == "done" and j_word["result"]["route"] == "busca"
            assert j_word["result"]["found"] is True and j_word["result"]["citations"]
            assert call_count == calls_before_ask  # concurrent Ask never called gated_embed
            assert test_web.get(base, f"/api/jobs/{idx_id}")["status"] == "running"

            # Stop mid-build -> commits what finished so far (8 of total_p)
            c_stop, _, stop_res = test_web.call(base, "/api/jobs/stop", {"job": idx_id})
            assert c_stop == 200 and stop_res["stopping"] is True
            release_batch2.set()
            stopped_job = test_web.wait(base, idx_id)
            assert stopped_job["status"] == "done" and stopped_job["result"]["stopped"] is True
            partial_done = stopped_job["result"]["vectors_ready"]
            assert 0 < partial_done < total_p

            st_mid = test_web.get(base, "/api/memory/status")
            assert st_mid["vectors_ready"] == partial_done
            assert st_mid["vectors_missing"] == total_p - partial_done
            assert st_mid["vectors_rate"] > 0 and st_mid["eta_seconds"] >= 1

            # Resume -> embeds ONLY the remaining passages
            embedded_texts.clear()
            c_res, _, res_started = test_web.call(base, "/api/memory/index", {"vectors": True})
            assert c_res == 200
            resumed_job = test_web.wait(base, res_started["job"])
            assert resumed_job["status"] == "done" and resumed_job["result"]["stopped"] is False
            assert resumed_job["result"]["vectors"] == total_p - partial_done
            assert len(embedded_texts) == total_p - partial_done

            st_done = test_web.get(base, "/api/memory/status")
            assert st_done["vectors_ready"] == total_p and st_done["vectors_missing"] == 0
            assert st_done["eta_seconds"] == 0
        finally:
            release_batch2.set()
            for _ in range(100):
                if server.JOBS.any_running() is None:
                    break
                time.sleep(0.05)
            srv.shutdown()
            srv.server_close()
    finally:
        db.DB, paths.DB = keep


def test_vector_space_alignment_upgrade_atomicity_and_word_reindex_keeps_meaning(tmp_path_factory, monkeypatch):
    """Item 4 & Item 8:
    - Without vectors (even if meta.vector_space names a legacy model), active_space and build use the default.
    - With vectors in a legacy model, status and POST /api/memory/index {vectors: true} both use that active setting.
    - Switching to the current default ({vectors: true, upgrade: true}) keeps meta.vector_space on the legacy model
      until all passages finish, so meaning search continues on the legacy model while paused/incomplete.
    - Word-only reindex ({vectors: false}) never disables meaning search for concurrent Ask queries.
    """
    import demo
    import test_web
    from contacts import intake, paths
    from contacts.web import server

    keep = (db.DB, paths.DB)
    release_upgrade_batch2 = threading.Event()
    release_word_index = threading.Event()
    try:
        demo.generate(tmp_path_factory.mktemp("space-align") / "demo.db", n_people=36, quiet=True)
        memoria.index(quiet=True)
        old_model = "nomic-embed-text:latest"
        old_space = memoria.make_space(old_model)
        default_space = memoria.make_space()
        assert old_space != default_space

        # 1) No vectors yet, even with a stale meta.vector_space -> active_space and status use the current default.
        mem = memoria.connect()
        try:
            mem.execute("INSERT OR REPLACE INTO meta VALUES ('vector_space', ?)", (old_space,))
            mem.commit()
            assert memoria.active_space(mem) == default_space
            st_empty = memoria.status(mem)
            assert st_empty["vector_space"] == default_space
            assert st_empty["vector_model"] == memoria.VECTOR_MODEL
            target_pid, target_body = mem.execute(
                "SELECT id, body FROM passages ORDER BY ts_end ASC, id ASC LIMIT 1"
            ).fetchone()
            target_snippet = " ".join(target_body.split())[:40]
            total_p = st_empty["passages"]
        finally:
            mem.close()

        embed_models_seen: list[tuple[str, int]] = []
        upgrade_batch2_entered = threading.Event()
        gemma_batch_calls = 0

        def semantic_embed(texts, model, dim):
            nonlocal gemma_batch_calls
            embed_models_seen.append((model, len(texts)))
            if model == memoria.VECTOR_MODEL and len(texts) > 1:
                gemma_batch_calls += 1
                if gemma_batch_calls == 1:
                    time.sleep(0.02)
                elif gemma_batch_calls == 2 and not release_upgrade_batch2.is_set():
                    upgrade_batch2_entered.set()
                    release_upgrade_batch2.wait(timeout=30)
            vecs = stub_embed(texts, model, dim)
            # Give target passage and the keyword-absent query "xilofonequantico" an exact match per model axis:
            axis = 0 if model == old_model else 1
            for idx, txt in enumerate(texts):
                if target_snippet in txt or "xilofonequantico" in txt.lower():
                    vecs[idx] = 0.0
                    vecs[idx, axis] = 1.0
            return vecs

        def answer_chat(model, messages, schema, *_a, **_kw):
            if schema is memoria.PLAN_SCHEMA:
                return {"ferramenta": "busca"}
            handles = re.findall(r"\[(P\d+)\]", messages[-1]["content"])
            if handles:
                return {"acao": "responder", "consulta": "", "resposta": f"Achado por significado [{handles[0]}].", "citacoes": [handles[0]]}
            return {"acao": "nao_encontrei", "consulta": "", "resposta": "", "citacoes": []}

        monkeypatch.setattr(memoria, "ollama_embed", semantic_embed)
        monkeypatch.setattr(memoria, "_plan_chat", answer_chat)
        monkeypatch.setattr(memoria, "ollama_json", answer_chat)
        monkeypatch.setattr(
            intake,
            "_fetch_ollama_tags",
            lambda *_a, **_kw: [{"name": old_model, "size": 274_000_000}, {"name": memoria.VECTOR_MODEL, "size": 620_000_000}],
        )

        # 2) Build old_space leaving 2 passages missing -> status and {vectors: true} both operate on old_space!
        mem = memoria.connect()
        try:
            memoria.build_vectors(mem, old_space, limit=total_p - 2, embedder=semantic_embed, quiet=True)
            # build_vectors with no prior vectors made old_space the active space:
            assert memoria.active_space(mem) == old_space
        finally:
            mem.close()

        srv, base = test_web.start_server()
        try:
            st_old = test_web.get(base, "/api/memory/status")
            assert st_old["vector_space"] == old_space
            assert st_old["vector_model"] == old_model
            assert st_old["default_vector_space"] == default_space
            assert st_old["default_vector_model"] == memoria.VECTOR_MODEL
            assert st_old["vectors_ready"] == total_p - 2 and st_old["vectors_missing"] == 2

            embed_models_seen.clear()
            c_act, _, act_started = test_web.call(base, "/api/memory/index", {"vectors": True})
            assert c_act == 200
            act_job = test_web.wait(base, act_started["job"])
            assert act_job["status"] == "done" and act_job["result"]["vectors"] == 2
            assert embed_models_seen == [(old_model, 2)]

            st_old_full = test_web.get(base, "/api/memory/status")
            assert st_old_full["vector_space"] == old_space
            assert st_old_full["vectors_ready"] == total_p and st_old_full["vectors_missing"] == 0

            # 3) Word-only reindex ({vectors: false}) does NOT turn off meaning search for concurrent Ask!
            orig_index = memoria.index
            word_index_entered = threading.Event()

            def gated_word_index(*args, **kwargs):
                res = orig_index(*args, **kwargs)
                if not release_word_index.is_set():
                    word_index_entered.set()
                    release_word_index.wait(timeout=30)
                return res

            monkeypatch.setattr(memoria, "index", gated_word_index)
            c_widx, _, widx_started = test_web.call(base, "/api/memory/index", {"vectors": False})
            assert c_widx == 200
            assert word_index_entered.wait(timeout=30)
            assert test_web.get(base, f"/api/jobs/{widx_started['job']}")["status"] == "running"

            embed_models_seen.clear()
            c_ask_meaning, _, ask_m = test_web.call(
                base, "/api/memory/ask", {"question": "O que disseram sobre xilofonequantico?"}
            )
            assert c_ask_meaning == 200
            j_ask_m = test_web.wait(base, ask_m["job"])
            assert j_ask_m["status"] == "done" and j_ask_m["result"]["found"] is True
            assert any(m == old_model and n == 1 for m, n in embed_models_seen)

            release_word_index.set()
            assert test_web.wait(base, widx_started["job"])["status"] == "done"
            monkeypatch.setattr(memoria, "index", orig_index)

            # 4) Switch to current default ({vectors: true, upgrade: true}), stop mid-way:
            #    meta.vector_space stays on old_space so meaning search still works on old_space!
            monkeypatch.setattr(memoria, "EMBED_BATCH", 128)
            monkeypatch.setattr(memoria, "EMBED_WORKERS", 1)
            c_upg, _, upg_started = test_web.call(base, "/api/memory/index", {"vectors": True, "upgrade": True})
            assert c_upg == 200
            assert upgrade_batch2_entered.wait(timeout=30)
            test_web.call(base, "/api/jobs/stop", {"job": upg_started["job"]})
            release_upgrade_batch2.set()
            upg_mid_job = test_web.wait(base, upg_started["job"])
            assert upg_mid_job["status"] == "done" and upg_mid_job["result"]["stopped"] is True

            st_mid = test_web.get(base, "/api/memory/status")
            assert st_mid["vector_space"] == old_space and st_mid["vector_model"] == old_model
            assert st_mid["vectors_ready"] == total_p
            assert 0 < st_mid["default_vectors_ready"] < total_p
            assert st_mid["default_vectors_missing"] == total_p - st_mid["default_vectors_ready"]

            # Meaning search while switch is paused still uses old_space and finds target passage!
            embed_models_seen.clear()
            _, _, ask_paused = test_web.call(
                base, "/api/memory/ask", {"question": "O que disseram sobre xilofonequantico?"}
            )
            j_paused = test_web.wait(base, ask_paused["job"])
            assert j_paused["status"] == "done" and j_paused["result"]["found"] is True
            assert any(m == old_model and n == 1 for m, n in embed_models_seen)

            # Finish the switch -> meta.vector_space finally switches to default_space!
            embed_models_seen.clear()
            c_upg2, _, upg2_started = test_web.call(base, "/api/memory/index", {"vectors": True, "upgrade": True})
            assert c_upg2 == 200
            upg2_job = test_web.wait(base, upg2_started["job"])
            assert upg2_job["status"] == "done" and upg2_job["result"]["stopped"] is False
            assert sum(n for m, n in embed_models_seen if m == memoria.VECTOR_MODEL) == st_mid["default_vectors_missing"]

            st_new = test_web.get(base, "/api/memory/status")
            assert st_new["vector_space"] == default_space and st_new["vector_model"] == memoria.VECTOR_MODEL
            assert st_new["vectors_ready"] == total_p and st_new["vectors_missing"] == 0

            # Meaning search now embeds queries with the new default model!
            embed_models_seen.clear()
            _, _, ask_new = test_web.call(
                base, "/api/memory/ask", {"question": "O que disseram sobre xilofonequantico?"}
            )
            j_new = test_web.wait(base, ask_new["job"])
            assert j_new["status"] == "done" and j_new["result"]["found"] is True
            assert any(m == memoria.VECTOR_MODEL and n == 1 for m, n in embed_models_seen)
        finally:
            release_upgrade_batch2.set()
            release_word_index.set()
            for _ in range(100):
                if server.JOBS.any_running() is None:
                    break
                time.sleep(0.05)
            srv.shutdown()
            srv.server_close()
    finally:
        db.DB, paths.DB = keep


def test_status_caches_counts_by_vectors_version_and_indexed_at_and_skips_ollama_when_asked(archive, tmp_path_factory, monkeypatch):
    """Item 9: memoria.status caches passage/vector counts by (vectors_version, indexed_at),
    and GET /api/memory/status?ollama=0 skips probing Ollama so the screen draws immediately."""
    import demo
    import test_web
    from contacts import intake, paths

    m, _ = archive
    con, mem = m.con, m.mem
    space = memoria.make_space("stub-embed", "doc: ", "pergunta: ", 64)
    total_p = mem.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    memoria.build_vectors(mem, space, embedder=stub_embed, quiet=True)

    st1 = memoria.status(mem)
    assert st1["passages"] == total_p and st1["vectors_ready"] == total_p

    # Second call with unchanged (vectors_version, indexed_at) reuses cached counts without scanning passages/vectors.
    traced: list[str] = []
    mem.set_trace_callback(traced.append)
    try:
        st_cached = memoria.status(mem)
    finally:
        mem.set_trace_callback(None)
    assert st_cached == st1
    assert not any("COUNT(*)" in sql.upper() for sql in traced), traced

    # Changing vectors bumps vectors_version -> status refreshes immediately.
    first_pid = mem.execute("SELECT id FROM passages ORDER BY id LIMIT 1").fetchone()[0]
    mem.execute("DELETE FROM vectors WHERE space = ? AND passage_id = ?", (space, first_pid))
    mem.commit()
    st2 = memoria.status(mem)
    assert st2["vectors_ready"] == total_p - 1 and st2["vectors_missing"] == 1

    # Adding a new message and re-indexing bumps indexed_at -> status refreshes immediately.
    chat(con, 2, T(2026, 11, 20, 10, 0), 0, "Nova mensagem para conferir o cache de status do índice.")
    con.commit()
    memoria.index(con, mem, quiet=True)
    st3 = memoria.status(mem)
    assert st3["passages"] == total_p + 1

    # HTTP route: ?ollama=0 never touches Ollama; default probes Ollama.
    keep = (db.DB, paths.DB)
    try:
        demo.generate(tmp_path_factory.mktemp("status-fast") / "demo.db", n_people=30, quiet=True)
        memoria.index(quiet=True)
        probe_calls = 0

        def counted_tags(*_a, **_kw):
            nonlocal probe_calls
            probe_calls += 1
            return []

        monkeypatch.setattr(intake, "_fetch_ollama_tags", counted_tags)
        srv, base = test_web.start_server()
        try:
            fast = test_web.get(base, "/api/memory/status?ollama=0")
            assert probe_calls == 0
            assert fast["indexed"] is True and fast["ollama_running"] is None
            assert fast["vector_model_installed"] is None

            full = test_web.get(base, "/api/memory/status")
            assert probe_calls == 1
            assert full["ollama_running"] is True and full["vector_model_installed"] is False
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        db.DB, paths.DB = keep


def test_job_meta_born_with_all_keys_for_concurrent_reads(tmp_path_factory, monkeypatch):
    """Item 10: Every job meta dict in memoria_api is born with its complete set of keys before
    the worker thread starts, so concurrent /api/jobs/<id> polling never hits missing keys or dict-resize errors."""
    import demo
    import test_web
    from contacts import paths
    from contacts.web import server

    keep = (db.DB, paths.DB)
    try:
        demo.generate(tmp_path_factory.mktemp("job-meta-keys") / "demo.db", n_people=30, quiet=True)
        memoria.index(quiet=True)
        con = db.connect()
        person_name = con.execute(
            "SELECT p.name FROM people p JOIN interactions i ON i.person_id = p.id WHERE p.is_me = 0"
            " GROUP BY p.id ORDER BY COUNT(*) DESC LIMIT 1"
        ).fetchone()[0]
        con.close()

        monkeypatch.setattr(memoria, "ollama_embed", stub_embed)
        born_keys: dict[str, set[str]] = {}

        def wrap_start(jobs_obj):
            orig = jobs_obj.start

            def tracked(label, work, poll=None, meta=None, **kw):
                initial = set(meta.keys()) if isinstance(meta, dict) else set()
                user_before = kw.pop("before_start", None)

                def _on_before(job):
                    if user_before is not None:
                        user_before(job)
                    born_keys[job["id"]] = set(job["meta"].keys())
                    # Even before before_start, meta was already passed with all keys:
                    assert initial == born_keys[job["id"]]

                return orig(label, work, poll=poll, meta=meta, before_start=_on_before, **kw)

            monkeypatch.setattr(jobs_obj, "start", tracked)

        wrap_start(server.JOBS)
        wrap_start(server.ASK_JOBS)

        srv, base = test_web.start_server()
        stop_reader = threading.Event()
        reader_errors: list[BaseException] = []

        def hammer_public_jobs():
            rcon = db.connect()
            try:
                while not stop_reader.is_set():
                    for pool in (server.JOBS, server.ASK_JOBS):
                        for j in list(pool.items.values()):
                            server._public_job(rcon, j)
                    time.sleep(0.001)
            except BaseException as exc:  # pragma: no cover
                reader_errors.append(exc)
            finally:
                rcon.close()

        reader = threading.Thread(target=hammer_public_jobs, daemon=True)
        reader.start()
        try:
            _, _, idx_s = test_web.call(base, "/api/memory/index", {"vectors": True})
            idx_done = test_web.wait(base, idx_s["job"])
            assert idx_done["status"] == "done"
            raw_idx = server.JOBS.get(idx_s["job"])
            assert set(raw_idx["meta"].keys()) == born_keys[idx_s["job"]]

            _, _, ask_s = test_web.call(base, "/api/memory/ask", {"question": f"Quando conheci {person_name}?"})
            ask_done = test_web.wait(base, ask_s["job"])
            assert ask_done["status"] == "done"
            raw_ask = server.JOBS.get(ask_s["job"]) or server.ASK_JOBS.get(ask_s["job"])
            assert set(raw_ask["meta"].keys()) == born_keys[ask_s["job"]]
        finally:
            stop_reader.set()
            reader.join(timeout=5)
            srv.shutdown()
            srv.server_close()
        assert not reader_errors, reader_errors
    finally:
        db.DB, paths.DB = keep


def test_counts_of_the_index_are_still_known_after_the_program_closes(tmp_path):
    file = tmp_path / "memoria.db"
    mem = memoria.connect(file)
    mem.execute("INSERT INTO passages (key, kind, channel, ts, ts_end, part, n_parts, people, n_messages, n_mine,"
                " header, body, text_hash, meta_hash) VALUES ('e:1:1', 'email', 'email', 1, 1, 1, 1, '[]', 1, 0, '', 'um texto', 'h', 'h')")
    mem.execute("INSERT INTO meta VALUES ('indexed_at', '1700000000')")
    mem.commit()
    writer = memoria.connect(file)
    writer.execute("BEGIN IMMEDIATE")       # another job writing: answers at once, and keeps nothing
    assert memoria.status(mem)["passages"] == 1
    assert mem.execute("SELECT COUNT(*) FROM meta WHERE key = 'status_counts'").fetchone()[0] == 0
    writer.rollback()
    first = memoria.status(mem)
    mem.close()
    traced: list[str] = []
    writer.set_trace_callback(traced.append)
    assert memoria.status(writer) == first
    assert not any("COUNT(*)" in sql for sql in traced)
    writer.close()
