"""People by numbers in "Perguntar" (contacts.people_query): the owner's question "a list of
e-mails of people I sent more than 3 messages to and who sent me more than 3" and variants,
read by rules (the model never asked when the rules place every number), answered by one
fixed tool over typed filters, with organisations, the owner and dead addresses left out and
"do not contact" flagged, not dropped. Every name, address and number is made up."""

import sqlite3
from datetime import date

import pytest

from contacts import campaigns, closeness, db, deliverability, identity, interactions, kinds, memoria, people_query
from test_memoria import NOW, T, boom, chat, mail

QUESTION = ("quero uma lista de 100 emails de pessoas que eu já mandei mais de 3 mensagens e a pessoa também "
            "mandou mais de 3 mensagens")

ME = 1
# identity id -> (kind, value)
IDS = {1: ("email", "me@example.org"), 2: ("email", "ana@acme.example"), 3: ("phone", "+5511900000003"),
       4: ("email", "beto@lima.example"), 5: ("email", "carla@dias.example"), 6: ("email", "davi@corvelo.example"),
       7: ("email", "contato@empresa.example"), 8: ("phone", "+5511900000008"), 9: ("email", "fabio@velho.example"),
       10: ("email", "gil@exemplo.example")}
# person id -> uid, name, is_me, kind, identities
PEOPLE = {1: ("pme0000000", "Eu Mesmo", 1, "pessoa", [1]),
          2: ("pana000001", "Ana Souza", 0, "pessoa", [2]),
          3: ("pbeto00001", "Beto Lima", 0, "pessoa", [3, 4]),
          4: ("pcarla0001", "Carla Dias", 0, "pessoa", [5]),
          5: ("pdavi00001", "Davi Corvelo", 0, "pessoa", [6]),
          6: ("pempresa01", "Empresa Exemplo", 0, "organizacao", [7]),
          7: ("peva000001", "Eva Nunes", 0, "pessoa", [8]),
          8: ("pfabio0001", "Fabio Velho", 0, "pessoa", [9]),
          9: ("pgil000001", "Gil Prado", 0, "pessoa", [10])}


def build(path):
    con = sqlite3.connect(path)
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.REGISTRY_SCHEMA + db.CARD_SCHEMA
                      + db.PEOPLE_SCHEMA + db.RAW_SCHEMA + "CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER);")
    con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'seed', 1)", (IDS[ME][1],))
    con.executemany("INSERT INTO label_kinds VALUES (?, ?, 0)", [("Sent", "sent"), ("Drafts", "draft"), ("Spam", "spam")])
    con.executemany("INSERT INTO addresses VALUES (?, ?, ?)",
                    [(i, v, v.split("@")[1]) for i, (k, v) in IDS.items() if k == "email"])
    con.executemany("INSERT INTO identities VALUES (?, ?, ?)", [(i, k, v) for i, (k, v) in IDS.items()])
    for pid, (uid, name, is_me, kind, idents) in PEOPLE.items():
        con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, ?, ?)", (pid, uid, name, is_me, kind))
        con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(pid, i) for i in idents])
    mid = 0

    def exchange(address_id, n_in, n_out, year=2025):
        nonlocal mid
        for n in range(n_in):
            mid += 1
            mail(con, mid, T(year, 1 + n % 12, 3, 10, n), address_id, [ME], f"Assunto {mid}", f"Texto {mid} de exemplo.")
        for n in range(n_out):
            mid += 1
            mail(con, mid, T(year, 1 + n % 12, 4, 10, n), ME, [address_id], f"Re: {mid}", f"Resposta {mid}.", sent=True)

    exchange(2, 5, 4)              # Ana: 4 sent, 5 received by e-mail: in
    exchange(5, 2, 5)              # Carla: wrote back only twice: out
    exchange(6, 4, 4)              # Davi: in, but "do not contact"
    exchange(7, 10, 10)            # a company: never a person
    exchange(9, 6, 6, year=2012)   # Fabio: in by the numbers, but his only address is dead
    exchange(10, 4, 1)             # Gil: wrote 4, got 1 by e-mail...
    identity._derive(con)
    con.executemany("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (?, ?, ?, ?, ?)",
                    [(1, "whatsapp", None, None, 0), (2, "whatsapp", None, None, 0)])
    con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(1, 3), (2, 8)])
    for n in range(12):            # Beto: 6 and 6 on WhatsApp, an e-mail address with no mail
        chat(con, 1, T(2026, 10, 1, 9, n), n % 2, f"mensagem {n}")
    for n in range(10):            # Eva: 5 and 5 on WhatsApp, no e-mail at all
        chat(con, 2, T(2024, 6, 1, 9, n), n % 2, f"oi {n}")
    kinds.set_said(con, 6, 7, kinds.ORGANIZACAO)   # the owner's word: a company
    con.commit()
    interactions.build(con, quiet=True)
    closeness.build(con, today=date(2026, 11, 20))
    deliverability.ensure_schema(con)
    con.execute("INSERT INTO email_status(email, status, rule, reason) VALUES (?, 'dead', 'bounce', 'devolvido')",
                (IDS[9][1],))
    con.commit()
    campaigns.ensure_schema(con)
    campaigns.add_do_not_contact(con, "pdavi00001")
    return con


@pytest.fixture()
def people(tmp_path, capsys):
    con = build(tmp_path / "contacts.db")
    m = memoria.Memoria(con=con, mem=memoria.connect(":memory:"), now=NOW)
    capsys.readouterr()
    yield m
    m.mem.close()
    con.close()


def uids(result) -> list[str]:
    return [r["uid"] for r in result["table"]["rows"]]


def test_the_owners_question_is_a_list_of_emails_both_ways(people):
    assert memoria.route(QUESTION) == "people_list"
    r = memoria.ask(QUESTION, memoria=people, chat=boom)       # every number placed by the rules: no model
    assert r["route"] == "estrutural" and r["intent"] == "people_list" and r["found"]
    f = r["table"]["filters"]
    assert f["min_sent"] == 4 and f["min_received"] == 4 and f["channel"] == "todos"
    assert f["has_email"] is True and f["limit"] == 100
    # Ana by e-mail, Beto by WhatsApp (his e-mail is still the one to write to), Davi flagged;
    # not Carla (2 back), Gil (1 sent), Eva (no e-mail), Fabio (dead address), the company, the owner.
    assert set(uids(r)) == {"pana000001", "pbeto00001", "pdavi00001"}
    rows = {row["uid"]: row for row in r["table"]["rows"]}
    assert rows["pana000001"]["email"] == "ana@acme.example"
    assert (rows["pana000001"]["sent"], rows["pana000001"]["received"]) == (4, 5)
    assert rows["pbeto00001"]["email"] == "beto@lima.example" and rows["pbeto00001"]["sent"] == 6
    assert rows["pbeto00001"]["last"] == "2026-10-01"
    assert rows["pdavi00001"]["dnc"] == campaigns.DNC and r["table"]["flagged"] == 1
    assert not rows["pana000001"]["dnc"]
    assert r["answer"].startswith("Entendi: pessoas a quem você mandou mais de 3 mensagens e que mandaram mais de 3 "
                                  "mensagens para você (e-mail e conversas um a um)")
    assert "São 3 pessoas" in r["answer"] and "não deve ser contatada" in r["answer"]
    assert r["table"]["interpretation"] in r["answer"]


def test_without_asking_for_emails_people_with_no_address_count_too(people):
    r = memoria.ask("Quais pessoas me mandaram mais de 3 mensagens e para quem eu mandei mais de 3?",
                    memoria=people, chat=boom)
    assert r["table"]["filters"]["min_sent"] == 4 and r["table"]["filters"]["min_received"] == 4
    assert "has_email" not in r["table"]["filters"]
    assert set(uids(r)) == {"pana000001", "pbeto00001", "pdavi00001", "peva000001", "pfabio0001"}
    assert {row["uid"]: row["email"] for row in r["table"]["rows"]}["peva000001"] is None


def test_counting_emails_only_and_never_replied(people):
    r = memoria.ask("Liste os e-mails de quem me mandou pelo menos 4 e-mails e a quem eu respondi no máximo 1 vez",
                    memoria=people, chat=boom)
    f = r["table"]["filters"]
    assert f["channel"] == "email" and f["min_received"] == 4 and f["max_sent"] == 1
    assert uids(r) == ["pgil000001"]
    r = memoria.ask("pessoas a quem mandei mais de 3 e-mails mas que nunca me responderam", memoria=people, chat=boom)
    assert r["table"]["filters"]["max_received"] == 0 and r["found"] is False
    assert "que nunca escreveram para você" in r["answer"] and "Não encontrei ninguém" in r["answer"]


def test_period_limit_order_and_total(people):
    r = memoria.ask("Quantas pessoas trocaram mais de 3 mensagens comigo em cada sentido em 2025? Só as 2 mais recentes",
                    memoria=people, chat=boom)
    f = r["table"]["filters"]
    assert f["min_sent"] == f["min_received"] == 4 and f["limit"] == 2 and f["order"] == "recente"
    assert r["period"]["label"] == "em 2025"
    assert r["table"]["total"] == 2 and set(uids(r)) == {"pana000001", "pdavi00001"}     # Beto was 2026, Eva 2024
    assert "São 2 pessoas" in r["answer"]
    r = memoria.ask("list of 1 email of people I sent more than 3 messages to and who sent me more than 3",
                    memoria=people, chat=boom)
    assert r["language"] == "en" and r["table"]["shown"] == 1 and r["table"]["total"] == 3
    assert "here are 1" in r["answer"]


def test_a_number_the_rules_cannot_place_goes_to_the_model_and_is_checked(people):
    asked = []

    def stub(model, messages, schema):
        asked.append(messages[-1]["content"])
        assert schema is memoria.PLAN_SCHEMA
        return {"ferramenta": "pessoas", "min_enviadas": -1, "max_enviadas": -1, "min_recebidas": 5,
                "max_recebidas": -1, "min_total": -1, "max_total": -1, "canal": "todos", "circulo": "", "papel": "",
                "so_com_email": False, "limite": 9999, "ordem": "volume"}

    question = "pessoas que me escreveram quase 5 vezes"
    assert memoria.route(question) == "people_list"
    r = memoria.ask(question, memoria=people, chat=stub)
    assert len(asked) == 1 and question in asked[0]
    f = r["table"]["filters"]
    # The limit is clamped; the order no word asked for is the model's own idea, and is dropped.
    assert f["min_received"] == 5 and f["limit"] == people_query.MAX_LIMIT and f["order"] == "proximidade"
    assert r["table"]["by_model"] and "Lido pelo modelo local: as contagens e quantas; confira." in r["answer"]
    assert "pempresa01" not in uids(r) and "pme0000000" not in uids(r)

    def down(model, messages, schema):
        raise OSError("modelo desligado")

    r = memoria.ask(question, memoria=people, chat=down)
    assert r["found"] is False and "“5”" in r["answer"] and r["table"] is None    # never a list of everyone


def test_accents_are_removed_from_any_script():
    """Accents, ligatures, several marks on one letter: the same as dropping every combining mark."""
    import unicodedata

    def letter_by_letter(text):
        return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()

    for start in range(0, 0x30000, 64):
        text = "A " + " ".join(chr(c) + "\u0301" for c in range(start, start + 64) if not 0xD800 <= c < 0xE000)
        assert people_query._plain(text) == letter_by_letter(text)
    assert people_query._plain("AÇÃO Às Três") == "acao as tres" and people_query._plain(None) == ""


@pytest.mark.parametrize("question, wanted", [
    ("com quem troquei mais de 1.000 mensagens", {"min_total": 1001}),
    ("people who sent me more than 1,500 messages", {"min_received": 1501}),
    ("quem me mandou mais de mil mensagens", {"min_received": 1001}),
    ("quem me mandou pelo menos 2 mil mensagens", {"min_received": 2000}),
    ("people I sent at least two thousand messages to", {"min_sent": 2000}),
    ("quem me escreveu entre 1.000 e 2.000 mensagens", {"min_received": 1000, "max_received": 2000}),
])
def test_a_number_written_with_thousands_is_one_number(question, wanted):
    """"mais de 1.000" was read as more than 1, and the answer listed almost everyone."""
    read = people_query.parse(question, NOW)
    assert {k: v for k, v in read["filters"].items() if k in people_query.COUNT_KEYS and v is not None} == wanted
    assert read["leftover"] == [] and read["unused"] == []


def test_filters_are_typed_and_bounded():
    f = people_query.normalize({"min_sent": "4", "max_sent": True, "limit": 10_000, "channel": "DROP TABLE",
                                "order": "random()", "circle": "proximos", "role": "amigo; --", "has_email": "yes",
                                "sql": "SELECT 1"})
    assert f["min_sent"] == 4 and f["max_sent"] is None and f["limit"] == people_query.MAX_LIMIT
    assert f["channel"] == "todos" and f["order"] == "proximidade" and f["circle"] == "proximos"
    assert f["role"] is None and f["has_email"] is False and "sql" not in f


def test_other_questions_keep_their_routes():
    assert memoria.route("Com quem eu mais falei em 2012?") == "top_people"
    assert memoria.route("A quem estou devendo resposta há mais de 30 dias?") == "owed"
    assert memoria.route("Quantas mensagens troquei com Beto Lima em 2015?") == "count"
    assert memoria.route("Quais pessoas me falaram sobre o retiro?") is None
    assert memoria.route("O que a Ana me disse sobre o retiro?") is None
    assert memoria.route("e-mails dos meus amigos com quem troquei mais de 20 mensagens") == "people_list"
    p = people_query.parse("e-mails dos meus amigos com quem troquei mais de 20 mensagens em cada sentido, "
                           "só os 50 mais recentes", NOW)
    f = p["filters"]
    assert (f["min_sent"], f["min_received"], f["role"], f["limit"], f["order"], f["has_email"]) == \
        (21, 21, "amigo", 50, "recente", True)
    f = people_query.parse("quem me mandou mais de 50 mensagens no WhatsApp até 2020?", NOW)["filters"]
    assert f["min_received"] == 51 and f["channel"] == "whatsapp" and f["end"] and f["max_sent"] is None


def test_sent_and_received_joined_before_one_count_is_each_side():
    from contacts import people_query
    q = "lista os emails das 100 pessoas que eu mandei e recebi mais  de 3 mensagens em qualquer fonte. Manda um email por linha"
    f = people_query.parse(q, 1_800_000_000)["filters"]
    assert f["min_sent"] == 4 and f["min_received"] == 4 and f["limit"] == 100
    f = people_query.parse("pessoas a quem enviei e também recebi pelo menos 5 mensagens", 1_800_000_000)["filters"]
    assert f["min_sent"] == 5 and f["min_received"] == 5
    # Two counts, one for each verb: each keeps its own.
    f = people_query.parse("quem eu mandei mais de 3 e que me mandou mais de 10", 1_800_000_000)["filters"]
    assert f["min_sent"] == 4 and f["min_received"] == 11


def test_an_organisation_is_matched_by_its_whole_name(people):
    con = people.con
    # Two banks sharing a generic first word, and one group that is not asked for.
    for n, (name, domain, kind) in enumerate([("Banco Alfa", "bancoalfa.example", "organizacao"),
                                              ("Banco Beta", "bancobeta.example", "organizacao"),
                                              ("Grupo Azul", "grupoazul.example", "organizacao"),
                                              ("Hugo Bragadin", "bancoalfa.example", "pessoa"),
                                              ("Iris Melo", "bancobeta.example", "pessoa"),
                                              ("Joao Cruz", "grupoazul.example", "pessoa")]):
        pid, ident = 20 + n, 50 + n
        address = f"{name.split()[0].lower()}@{domain}"
        con.execute("INSERT INTO identities VALUES (?, 'email', ?)", (ident, address))
        con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, ?)",
                    (pid, f"porg{n:06d}", name, kind))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, ident))
    con.commit()
    names = lambda org: {con.execute("SELECT name FROM people WHERE id = ?", (p,)).fetchone()[0]   # noqa: E731
                         for p in people_query.org_people(con, org)}
    assert names("Banco Alfa") == {"Hugo Bragadin"}
    assert names("Banco Beta") == {"Iris Melo"}
    assert names("Grupo Alfa") == set()                                    # no such organisation
    assert people_query.parse("quem trabalha no Banco Alfa?", NOW)["filters"]["org"] == "Banco Alfa"


def test_the_total_does_not_depend_on_how_many_are_shown(people):
    con = people.con
    kinds.set_said(con, 4, 5, kinds.ORGANIZACAO)    # Carla, by a verdict newer than people.kind
    con.commit()
    for order in ("proximidade", "nome"):
        totals = {limit: people_query.find(con, {"limit": limit, "order": order})["total"] for limit in (1, 3, 5, 100)}
        assert set(totals.values()) == {6}, (order, totals)
        assert "pcarla0001" not in {r["uid"] for r in people_query.find(con, {"limit": 100, "order": order})["rows"]}


def test_language_filter_reads_person_language_and_says_when_it_is_missing(people):
    con = people.con
    f = {"language": "en", "limit": 10}
    found = people_query.find(con, f)
    assert found["missing"] == ["language"] and found["total"] == 0           # never every one, in silence
    assert "Ainda não sei a língua" in people_query.describe(found)
    con.execute("CREATE TABLE person_language (person_id INTEGER PRIMARY KEY, lang TEXT NOT NULL, share REAL,"
                " n_words INTEGER)")
    con.executemany("INSERT INTO person_language VALUES (?, ?, 0.9, 100)", [(2, "en"), (3, "pt"), (4, "en")])
    found = people_query.find(con, f)
    assert not found["missing"] and {r["uid"] for r in found["rows"]} == {"pana000001", "pcarla0001"}
    assert "com quem você conversa em inglês" in people_query.describe(found)
    assert people_query.normalize({"language": "klingon"})["language"] is None


def test_a_pasted_list_of_emails_leaves_those_people_out(people):
    """"tirando os que estão nesta lista" with a long pasted list: the addresses are a filter,
    read by code (no model), matched case-blind, and the answer says how many were given."""
    filler = [f"pessoa{n}@lista.example" for n in range(600)]
    q = ("quero os e-mails de quem me mandou mais de 3 mensagens e para quem mandei mais de 3, "
         "tirando os que estão nesta lista: " + ", ".join(["ANA@acme.example", *filler, "beto@lima.example"]))
    assert len(q) > 500
    r = memoria.ask(q, memoria=people, chat=boom)
    assert r["intent"] == "people_list" and r["route"] == "estrutural"
    assert set(uids(r)) == {"pdavi00001"}
    assert len(r["table"]["filters"]["exclude_emails"]) == 602
    assert "fora quem tem algum dos 602 e-mails da sua lista" in r["answer"]
    assert "pessoa1@" not in r["answer"]


def test_a_pasted_list_alone_keeps_only_those_people(people):
    r = memoria.ask("quais destas pessoas me mandaram mais de 3 mensagens? ana@acme.example, carla@dias.example",
                    memoria=people, chat=boom)
    assert set(uids(r)) == {"pana000001"}
    assert "que têm algum dos 2 e-mails da sua lista" in r["answer"]


def test_one_address_alone_still_names_someone():
    assert memoria.split_addresses("o que ana@acme.example me disse sobre o retiro?")[1] is None
    rest, key, found = memoria.split_addresses("todo mundo do WhatsApp exceto beto@lima.example")
    assert (rest, key, found) == ("todo mundo do WhatsApp", "exclude_emails", ["beto@lima.example"])
    assert people_query.normalize({"emails": ["X@Y.example", "x@y.example", "nada"]})["emails"] == ["x@y.example"]


def test_how_many_emails_said_first_is_the_limit(people):
    """"Cem e-mails das pessoas mais próximas, fora as desta lista": the number is how many."""
    for q, n in (("Cem emails das pessoas mais próximas", 100), ("30 e-mails das pessoas mais próximas", 30),
                 ("trinta emails das pessoas mais próximas", 30)):
        r = people_query.parse(q, NOW)
        assert (r["filters"]["limit"], r["filters"]["has_email"], r["leftover"]) == (n, True, []), q
    r = memoria.ask("Dois emails das pessoas mais próximas, fora as que estão nessa lista: ana@acme.example, "
                    "x@y.example", memoria=people, chat=boom)
    assert r["intent"] == "people_list" and r["found"] and r["table"]["filters"]["limit"] == 2
    assert "pana000001" not in uids(r)


def test_rebuilt_tables_get_planner_statistics(tmp_path):
    """Without statistics on message_flags, SQLite joined every message once per address."""
    con = build(tmp_path / "contacts.db")
    try:
        tables = {r[0] for r in con.execute("SELECT tbl FROM sqlite_stat1")}
        assert {"message_flags", "message_addresses"} <= tables
    finally:
        con.close()


def test_people_who_did_a_subject_are_those_who_mentioned_it(people):
    """"pessoas que já fizeram vipassana": the word is a subject, found in what was said (accents
    and case aside), with no model; the answer says it is a mention, not a proof."""
    chat(people.con, 1, T(2026, 10, 2, 9, 0), 0, "Voltei do retiro de Vipássana, 10 dias em silêncio")
    people.con.commit()
    r = memoria.ask("lista de pessoas que já fizeram vipassana", memoria=people, chat=boom)
    assert r["intent"] == "people_list" and r["found"]
    assert set(uids(r)) == {"pbeto00001"}
    assert "que citaram “vipassana” nas conversas com você" in r["answer"]
    assert people_query.mentioners(people.con, ["retiro", "silencio"]) == {3: 1}
    assert people_query.mentioners(people.con, ["nada disso"]) == {}


def test_a_subject_finds_a_circles_members_as_they_are_now_and_no_hidden_circle(people):
    """`contacts people` renumbers everybody before the circles are built again: a circle's members
    are found by uid. A circle the owner hid says nothing any more."""
    from contacts import circles

    con = people.con
    circles.ensure_overrides(con)
    con.executescript("""
        DROP TABLE IF EXISTS circles; DROP TABLE IF EXISTS circle_members;
        CREATE TABLE circles (id INTEGER PRIMARY KEY, key TEXT, name TEXT, auto_name TEXT, model_name TEXT);
        CREATE TABLE circle_members (circle_id INTEGER, person_id INTEGER, uid TEXT, core INTEGER);
        INSERT INTO circles VALUES (1, 'k1', 'Escalada Sul', 'x', NULL), (2, 'k2', 'Escalada Velha', 'y', NULL);
        INSERT INTO circle_members VALUES (1, 4, 'pana000001', 1), (1, 9, 'pgil000001', 0), (2, 8, 'pfabio0001', 1);
        INSERT INTO circle_overrides(key, hidden) VALUES ('k2', 1);
    """)
    assert people_query.subject_circles(con, ["escalada"]) == ({2}, 1)      # Ana, who is person 2 now
    assert people_query.circle_people(con, "Escalada Sul") == {2}


def test_gender_filter_in_people_query_leaves_channels_and_planner_unchanged(people):
    from contacts import gender, settings

    assert people_query.MESSENGERS == ("whatsapp", "signal", "telegram", "linkedin", "facebook", "twitter", "instagram")
    assert people_query.CHANNELS == ("todos", "email", "conversas", *people_query.MESSENGERS)
    assert "genero" not in people_query.PLAN_PROPERTIES and "gender" not in people_query.PLAN_PROPERTIES

    con = people.con
    # Before person_gender is built: reported as missing, never silently dropped.
    missing_res = people_query.find(con, {"gender": "f"})
    assert missing_res["missing"] == ["gender"] and missing_res["total"] == 0
    assert "atualize as pessoas" in people_query.describe(missing_res, lang="pt")
    assert "update people" in people_query.describe(missing_res, lang="en")

    # Add an unidentified person ("K. X.", initials only, no messages) alongside women and men.
    con.execute("INSERT INTO identities VALUES (99, 'email', 'kx@exemplo.example')")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (99, 'pkx000001', 'K. X.', 0, 'pessoa')")
    con.execute("INSERT INTO person_identities VALUES (99, 99)")
    con.commit()
    gender.build(con, quiet=True)

    f_res = people_query.find(con, {"gender": "f"})
    m_res = people_query.find(con, {"gender": "m"})
    u_res = people_query.find(con, {"gender": "none"})
    all_res = people_query.find(con, {"limit": 500})

    f_uids = {r["uid"] for r in f_res["rows"]}
    m_uids = {r["uid"] for r in m_res["rows"]}
    u_uids = {r["uid"] for r in u_res["rows"]}

    assert {"pana000001", "pcarla0001", "peva000001"} <= f_uids
    assert {"pbeto00001", "pdavi00001", "pfabio0001"} <= m_uids
    assert {"pkx000001", "pgil000001"} <= u_uids
    assert "pempresa01" not in (f_uids | m_uids | u_uids)
    assert f_res["total"] + m_res["total"] + u_res["total"] == all_res["total"]

    # Combines with other filters (e.g. min_sent >= 4 & min_received >= 4 & has_email)
    combo = people_query.find(con, {"gender": "f", "min_sent": 4, "min_received": 4, "has_email": True})
    assert [r["uid"] for r in combo["rows"]] == ["pana000001"]
    assert "mulheres" in people_query.interpretation(combo["filters"], lang="pt")
    assert "women" in people_query.interpretation(combo["filters"], lang="en")

    # Multi-value filter ("f" or "none")
    both = people_query.find(con, {"gender": ["f", "none"], "limit": 500})
    assert {r["uid"] for r in both["rows"]} == f_uids | u_uids

    # When preference is turned off, find reports gender as missing
    settings.save({"estimate_gender": False})
    try:
        off_res = people_query.find(con, {"gender": "f"})
        assert off_res["missing"] == ["gender"] and off_res["total"] == 0
        assert "desligada nas preferências" in people_query.describe(off_res, lang="pt")
    finally:
        settings.save({"estimate_gender": True})


def test_country_and_city_filters_in_people_query_leave_channels_and_planner_unchanged(people):
    from contacts import places

    assert people_query.MESSENGERS == ("whatsapp", "signal", "telegram", "linkedin", "facebook", "twitter", "instagram")
    assert people_query.CHANNELS == ("todos", "email", "conversas", *people_query.MESSENGERS)
    assert "country" not in people_query.PLAN_PROPERTIES and "pais" not in people_query.PLAN_PROPERTIES
    assert "place_sure" not in people_query.PLAN_PROPERTIES

    con = people.con
    # Before `person_place` exists, `find` reports `missing == ["place"]`, never dropping the filter.
    missing_res = people_query.find(con, {"country": "BR"})
    assert missing_res["missing"] == ["place"] and missing_res["total"] == 0
    assert "atualize as pessoas" in people_query.describe(missing_res, lang="pt")
    assert "update people" in people_query.describe(missing_res, lang="en")

    # Give Ana an agenda card in Lisboa (PT, sure), Carla a card in Campinas (BR, sure);
    # Beto and Eva already have +5511 phones (BR, likely); Davi/Fabio/Gil have no place.
    con.execute("INSERT INTO cards(id, origin, source, name, city, country) VALUES (1, 'agenda', 'vcf', 'Ana Souza', 'Lisboa', 'Portugal')")
    con.execute("INSERT INTO person_cards VALUES (2, 1)")
    con.execute("INSERT INTO cards(id, origin, source, name, city, country) VALUES (2, 'agenda', 'vcf', 'Carla Dias', 'Campinas', 'Brasil')")
    con.execute("INSERT INTO person_cards VALUES (4, 2)")
    con.commit()
    places.build(con, quiet=True)

    pt_res = people_query.find(con, {"country": "PT"})
    assert [r["uid"] for r in pt_res["rows"]] == ["pana000001"]
    assert "Portugal" in people_query.interpretation(pt_res["filters"], lang="pt")

    # Filtering by localized city name "Lisboa" or canonical "Lisbon" both match Ana
    assert [r["uid"] for r in people_query.find(con, {"city": "Lisboa"})["rows"]] == ["pana000001"]
    assert [r["uid"] for r in people_query.find(con, {"city": "Lisbon"})["rows"]] == ["pana000001"]

    br_res = people_query.find(con, {"country": "BR", "limit": 500})
    br_uids = {r["uid"] for r in br_res["rows"]}
    assert br_uids == {"pbeto00001", "pcarla0001", "peva000001"}

    likely_res = people_query.find(con, {"place_sure": "likely", "limit": 500})
    assert {r["uid"] for r in likely_res["rows"]} == {"pbeto00001", "peva000001"}

    none_res = people_query.find(con, {"country": "none", "limit": 500})
    none_uids = {r["uid"] for r in none_res["rows"]}
    assert {"pdavi00001", "pfabio0001", "pgil000001"} <= none_uids
    assert "pempresa01" not in (br_uids | none_uids)
    assert pt_res["total"] + br_res["total"] + none_res["total"] == people_query.find(con, {"limit": 500})["total"]
