"""A battery of the owner's questions to "Perguntar" (memoria.understand / memoria.ask): how
each is read, which fixed tool answers it and with which typed filters. The questions the
rules must handle run with a model that must not be called; the others get stub plans from
the local planner, whose prompt must carry the question and nothing of the archive, and whose
bad plans must be clamped. Mostly Portuguese, some English, some without accents or with
light typos, as people type. Every name, address and number is made up."""

import re
from datetime import date

import pytest

from contacts import closeness, kinds, languages, memoria, people_query
from test_memoria import NOW, T, boom
from test_people_query import build

MIDNIGHT = T(2026, 11, 20, 0)
DAY = 86400
ABSENT = object()

# person id -> main language of the exchange (the table languages.py computes elsewhere)
LANGS = {2: "en", 3: "pt", 4: "pt", 5: "pt", 7: "it", 8: "pt", 9: "en"}


@pytest.fixture()
def archive(tmp_path, capsys):
    con = build(tmp_path / "contacts.db")
    con.executescript(languages.SCHEMA)
    con.executemany("INSERT INTO person_language VALUES (?, ?, 0.9, 100, 10, NULL, NULL, 1)", LANGS.items())
    # Two-way counters, as `people` writes them, so closeness ranks everyone who wrote both ways.
    con.execute("UPDATE people SET n_out = 1, n_in_personal = 1, chat_in = 1, chat_out = 1 WHERE is_me = 0")
    # Address-book cards: where two people live and when they were born (invented).
    con.executemany("INSERT INTO cards(id, origin, source, name, city, country, birthday) VALUES (?, 'agenda', 'x', ?, ?,"
                    " ?, ?)", [(1, "Ana Souza", "Lisboa", "Portugal", "1990-11-25"),
                               (2, "Beto Lima", "Porto Alegre", "Brasil", "--03-10")])
    con.executemany("INSERT INTO person_cards VALUES (?, ?)", [(2, 1), (3, 2)])
    con.commit()
    closeness.build(con, today=date(2026, 11, 20))
    m = memoria.Memoria(con=con, mem=memoria.connect(":memory:"), now=NOW)
    capsys.readouterr()
    yield m
    m.mem.close()
    con.close()


def down(*args, **kwargs):
    raise OSError("modelo desligado")


def filters_of(r) -> dict:
    return (r.get("data") or {}).get("filters") or {}


def check(r, u, intent, want: dict, question: str):
    """`r` the answer, `u` the reading (memoria.understand) of the same question."""
    got_intent = r["intent"] if r["route"] == "estrutural" else "open"
    assert got_intent == intent, (question, got_intent, r["answer"])
    f = u["filters"]
    for key, value in want.items():
        if key == "singular":
            assert u["singular"] is value, (question, key)
        elif value is ABSENT:
            assert f.get(key) in (None, False), (question, key, f.get(key))
        else:
            assert f.get(key) == value, (question, key, f.get(key), value)


# --- the rules alone (the model must not be called) ------------------------------------------------

PEOPLE = "people_list"
A = "lista os emails das 200 pessoas mais próximas de mim hoje e que a lingua principal é portugues"
B = "qual a pessoa mais importante da minha vida hoje"
RULES = [
    # The owner's two failures, verbatim.
    (A, PEOPLE, {"has_email": True, "limit": 200, "order": "proximidade", "language": "pt", "start": ABSENT,
                 "end": ABSENT}),
    (B, PEOPLE, {"singular": True, "order": "proximidade", "start": ABSENT, "role": ABSENT}),
    # Superlatives and rankings: closeness today.
    ("quem é meu melhor amigo", PEOPLE, {"singular": True, "role": "amigo", "order": "proximidade"}),
    ("quem são as 10 pessoas mais importantes pra mim", PEOPLE, {"singular": False, "limit": 10, "order": "proximidade"}),
    ("com quem sou mais próximo", PEOPLE, {"singular": True, "order": "proximidade"}),
    ("quem é a pessoa mais próxima de mim", PEOPLE, {"singular": True, "order": "proximidade"}),
    ("Qual é a pessoa mais querida pra mim hoje?", PEOPLE, {"singular": True, "start": ABSENT}),
    ("qual a pessoa mais intima", PEOPLE, {"singular": True, "order": "proximidade"}),
    ("QUAL A PESSOA MAIS PROXIMA DE MIM HOJE", PEOPLE, {"singular": True, "start": ABSENT}),
    ("quem são meus melhores amigos", PEOPLE, {"singular": False, "role": "amigo", "order": "proximidade"}),
    ("me mostra as 5 pessoas mais proximas", PEOPLE, {"limit": 5, "order": "proximidade"}),
    ("me da os email das 30 pessoas mais proxmas", PEOPLE, {"has_email": True, "limit": 30, "order": "proximidade"}),
    ("quem vc acha mais importante pra mim", PEOPLE, {"order": "proximidade"}),
    ("com quem tenho mais contato", PEOPLE, {"order": "proximidade"}),
    ("who is the most important person in my life", PEOPLE, {"singular": True, "order": "proximidade"}),
    ("Who is my best friend?", PEOPLE, {"singular": True, "role": "amigo"}),
    ("who do I talk to the most", PEOPLE, {"order": "volume"}),
    # Languages.
    ("quem sao as pessoas mais proximas de mim q falam portugues", PEOPLE, {"language": "pt", "order": "proximidade"}),
    ("pessoas que falam inglês", PEOPLE, {"language": "en"}),
    ("pessoas que falam ingles", PEOPLE, {"language": "en"}),
    ("quantas pessoas falam inglês", PEOPLE, {"language": "en"}),
    ("com quem converso em italiano", PEOPLE, {"language": "it"}),
    ("emails dos contatos que não falam português", PEOPLE, {"exclude_language": "pt", "has_email": True}),
    ("os e-mails das 100 pessoas mais próximas que falam português", PEOPLE,
     {"has_email": True, "limit": 100, "language": "pt"}),
    ("pessoas cuja língua principal é o espanhol", PEOPLE, {"language": "es"}),
    ("people who speak English", PEOPLE, {"language": "en"}),
    ("how many people speak Portuguese", PEOPLE, {"language": "pt"}),
    ("list the emails of my 50 closest friends who speak English", PEOPLE,
     {"has_email": True, "limit": 50, "language": "en", "role": "amigo", "order": "proximidade"}),
    ("com quem eu mais falo em inglês", PEOPLE, {"language": "en", "order": "volume"}),
    # The last contact (calls count) and the first.
    ("com quem não falo há mais de 1 ano", PEOPLE, {"last_before": MIDNIGHT - 365 * DAY, "min_total": ABSENT}),
    ("Com quem não falo há mais de 1 ano?", PEOPLE, {"last_before": MIDNIGHT - 365 * DAY}),
    ("pessoas que não falo desde 2020", PEOPLE, {"last_before": T(2021, 1, 1, 0), "start": ABSENT}),
    ("com quem eu nao converso faz 6 meses", PEOPLE, {"last_before": MIDNIGHT - 180 * DAY}),
    ("quem eu não vejo há 2 anos", PEOPLE, {"last_before": MIDNIGHT - 730 * DAY}),
    ("who haven't I talked to in over a year", PEOPLE, {"last_before": MIDNIGHT - 365 * DAY}),
    ("com quem falei nos últimos 30 dias", PEOPLE, {"last_after": MIDNIGHT - 30 * DAY}),
    ("quem conheci em 2015", PEOPLE, {"first_after": T(2015, 1, 1, 0), "first_before": T(2016, 1, 1, 0),
                                      "start": ABSENT}),
    ("pessoas que conheci nos últimos 2 anos", PEOPLE, {"first_after": MIDNIGHT - 730 * DAY}),
    ("people I met in 2015", PEOPLE, {"first_after": T(2015, 1, 1, 0)}),
    # A messaging verb and a period, no number: at least one message in it.
    ("quem me escreveu hoje", PEOPLE, {"min_received": 1, "start": MIDNIGHT, "end": MIDNIGHT + DAY}),
    ("quem me escreveu esta semana", PEOPLE, {"min_received": 1, "start": T(2026, 11, 16, 0)}),
    ("a quem escrevi ontem", PEOPLE, {"min_sent": 1, "start": MIDNIGHT - DAY, "end": MIDNIGHT}),
    ("who wrote me this week", PEOPLE, {"min_received": 1, "start": T(2026, 11, 16, 0)}),
    ("quantas pessoas me escreveram este ano", PEOPLE, {"min_received": 1, "start": T(2026, 1, 1, 0)}),
    ("quem mais me escreveu este ano", PEOPLE, {"singular": True, "order": "recebidas", "min_received": 1,
                                               "start": T(2026, 1, 1, 0)}),
    # Circles, with "hoje" around them.
    ("pessoas com quem perdi contato", PEOPLE, {"circle": "passado"}),
    ("quem são as pessoas que esfriaram", PEOPLE, {"circle": "passado"}),
    ("quem são as pessoas próximas hoje", PEOPLE, {"circle": "proximos", "start": ABSENT}),
    ("e-mails das pessoas presentes hoje", PEOPLE, {"circle": "presentes", "has_email": True, "start": ABSENT}),
    ("who are the people I lost touch with in the last 5 years", PEOPLE, {"circle": "passado"}),
    ("quem são os contatos que sumiram", PEOPLE, {"circle": "passado"}),
    ("lista as pessoas que trampam comigo", PEOPLE, {"role": "colega"}),
    ("me mostra a galera do trampo", PEOPLE, {"role": "colega"}),
    ("colegas do trabalho que falam inglês", PEOPLE, {"role": "colega", "language": "en"}),
    # Organisations, recency and age.
    ("quem trabalha na Acme", PEOPLE, {"org": "Acme"}),
    ("quem mora em Lisboa", PEOPLE, {"place": "Lisboa"}),
    ("amigos que moram em Lisboa e falam português", PEOPLE, {"place": "Lisboa", "role": "amigo", "language": "pt"}),
    ("which of my contacts live in Lisbon", PEOPLE, {"place": "Lisbon"}),
    ("quem faz aniversário este mês", PEOPLE, {"birthday_from": "11-01", "birthday_to": "11-30", "start": ABSENT,
                                              "min_total": ABSENT}),
    ("quem faz aniversario hoje", PEOPLE, {"birthday_from": "11-20", "birthday_to": "11-20", "start": ABSENT}),
    ("aniversariantes de março", PEOPLE, {"birthday_from": "03-01", "birthday_to": "03-31"}),
    ("who has a birthday next week", PEOPLE, {"birthday_from": "11-23", "birthday_to": "11-29"}),
    ("e-mails de quem faz aniversário nos próximos 15 dias", PEOPLE,
     {"birthday_from": "11-20", "birthday_to": "12-05", "has_email": True}),
    ("e-mails de quem trabalha na Acme e fala inglês", PEOPLE, {"org": "Acme", "language": "en", "has_email": True}),
    ("qual o contato mais recente", PEOPLE, {"singular": True, "order": "recente"}),
    ("os 3 contatos mais recentes", PEOPLE, {"limit": 3, "order": "recente"}),
    ("meus amigos mais antigos", PEOPLE, {"role": "amigo", "order": "antigo"}),
    # Counts, as before.
    ("pessoas que me escreveram umas 5 vezes", PEOPLE, {"min_received": 3, "max_received": 7}),
    ("pessoas que me escreveram mais de 10 mensagens em 2025", PEOPLE,
     {"min_received": 11, "start": T(2025, 1, 1, 0), "end": T(2026, 1, 1, 0)}),
    ("lista os emails das 100 pessoas que eu mandei e recebi mais de 1 mensagem. Um email por linha", PEOPLE,
     {"min_sent": 2, "min_received": 2, "has_email": True, "limit": 100}),
    ("Lista de 100 e-mails de pessoas a quem mandei mais de 3 mensagens e que me mandaram mais de 3", PEOPLE,
     {"min_sent": 4, "min_received": 4, "has_email": True}),
    ("pessoas pra quem eu nunca escrevi mas que me mandaram pelo menos 2 msgs", PEOPLE,
     {"max_sent": 0, "min_received": 2}),
    ("quem me mandou mais de 3 mensagens por e-mail", PEOPLE, {"min_received": 4, "channel": "email"}),
    ("pessoas com quem troquei mais de 5 mensagens no whatsapp", PEOPLE, {"min_total": 6, "channel": "whatsapp"}),
    # Structural questions about one person or about counts keep their routes.
    ("Quando troquei a primeira mensagem com Ana Souza?", "first", {}),
    ("Quantas mensagens troquei com Beto Lima em 2025?", "count", {}),
    ("Quantas mensagens troquei com meu colega Beto Lima em 2025?", "count", {}),
    ("Em que ano eu mais troquei mensagens com Ana Souza?", "peak_year", {}),
    ("Por qual canal eu mais falo com Beto Lima?", "main_channel", {}),
    ("Quando falei com a Ana pela última vez?", "last", {}),
    ("desde quando conheço a Ana Souza?", "first", {}),
    ("When did I first message Beto Lima?", "first", {}),
    ("Com quem eu mais falei em 2025?", "top_people", {}),
    ("Who did I talk to the most in 2025?", "top_people", {}),
    ("com quem mais converso este ano", "top_people", {}),
    ("com quem eu mais falo hoje", "top_people", {}),
    ("A quem estou devendo resposta há mais de 30 dias?", "owed", {}),
    # Content: straight to the search, no plan.
    ("O que a Ana me disse sobre o retiro?", "open", {}),
    ("Quais pessoas me falaram sobre o retiro?", "open", {}),
    ("Em que conversa alguém me indicou um livro?", "open", {}),
    ("What did Ana Souza tell me about the trip?", "open", {}),
    ("Resuma a última conversa com a Ana", "open", {}),
    ("quem me desejou feliz aniversário este ano", "open", {}),        # a wish in the messages, not a card's birthday
    # Questions read wrong before, now read by the rules alone.
    # Relative periods, "último" never mended into "últimos".
    ("quero os e-mails de quem me mandou mais de 5 mensagens no último ano", PEOPLE,
     {"min_received": 6, "has_email": True, "start": MIDNIGHT - 365 * DAY, "end": MIDNIGHT + DAY}),
    ("quem me mandou mais de 5 mensagens nos últimos 12 meses", PEOPLE, {"min_received": 6, "start": MIDNIGHT - 360 * DAY}),
    ("quem me escreveu nos últimos 10 dias", PEOPLE, {"min_received": 1, "start": MIDNIGHT - 10 * DAY}),
    ("quem me escreveu nas últimas 3 semanas", PEOPLE, {"start": MIDNIGHT - 21 * DAY}),
    ("quem me escreveu no último mês", PEOPLE, {"start": MIDNIGHT - 30 * DAY}),
    ("quem me escreveu mês passado", PEOPLE, {"start": T(2026, 10, 1, 0), "end": T(2026, 11, 1, 0)}),
    ("quem me escreveu ano passado", PEOPLE, {"start": T(2025, 1, 1, 0), "end": T(2026, 1, 1, 0)}),
    ("quem me escreveu este ano", PEOPLE, {"start": T(2026, 1, 1, 0)}),
    ("quem me escreveu na última semana", PEOPLE, {"min_received": 1, "start": MIDNIGHT - 7 * DAY}),
    ("com quem falei no último trimestre", PEOPLE, {"last_after": MIDNIGHT - 91 * DAY}),
    ("pessoas que conheci no último ano", PEOPLE, {"first_after": MIDNIGHT - 365 * DAY, "start": ABSENT}),
    ("quem foi a última pessoa que me escreveu", PEOPLE, {"singular": True, "order": "recente", "min_received": 1}),
    # Superlatives of one side of the messages, and of the fewest.
    ("quem é a pessoa que mais me escreve", PEOPLE, {"singular": True, "order": "recebidas", "min_received": 1}),
    ("quem sao as pesoas q mais me mandam msg", PEOPLE, {"singular": False, "order": "recebidas"}),
    ("quem são as 3 pessoas que mais me mandaram mensagem em 2025", PEOPLE,
     {"order": "recebidas", "limit": 3, "start": T(2025, 1, 1, 0)}),
    ("quem eu mais respondo", PEOPLE, {"order": "enviadas", "min_sent": 1}),
    ("a quem eu mais escrevo", PEOPLE, {"order": "enviadas"}),
    ("who wrote me the most this year", PEOPLE, {"singular": True, "order": "recebidas", "min_total": ABSENT}),
    ("who did I email the most in 2025", PEOPLE, {"order": "enviadas", "channel": "email"}),
    ("quais colegas eu mais falei em 2020", PEOPLE, {"order": "volume", "role": "colega"}),
    ("quem é o amigo com quem menos falo", PEOPLE, {"singular": True, "order": "menos", "role": "amigo"}),
    ("com quem eu menos falo", PEOPLE, {"order": "menos", "min_total": 1}),
    # One person by a superlative or an order.
    ("qual o meu contato mais antigo", PEOPLE, {"singular": True, "order": "antigo"}),
    ("qual pessoa eu conheço há mais tempo", PEOPLE, {"singular": True, "order": "antigo"}),
    ("ql meu contato mais recente", PEOPLE, {"singular": True, "order": "recente"}),
    ("qual amigo eu conheço há mais tempo", PEOPLE, {"singular": True, "order": "antigo", "role": "amigo"}),
    ("qual a pesoa mais importante pra mim hj", PEOPLE, {"singular": True, "order": "proximidade"}),
    ("best friend?", PEOPLE, {"singular": True, "role": "amigo"}),
    # Birthdays, with or without "quem".
    ("próximos aniversários", PEOPLE, {"birthday_from": "11-20", "birthday_to": "12-20", "circle": ABSENT}),
    ("aniversários da semana que vem", PEOPLE, {"birthday_from": "11-23", "birthday_to": "11-29"}),
    ("whose birthday is in December", PEOPLE, {"birthday_from": "12-01", "birthday_to": "12-31"}),
    ("quem faz aniversário em fevereiro", PEOPLE, {"birthday_from": "02-01", "birthday_to": "02-29"}),
    ("quem faz aniversário nos próximos 400 dias", PEOPLE, {"birthday_from": "01-01", "birthday_to": "12-31"}),
    ("quem faz anos no natal", PEOPLE, {"birthday_from": "12-25", "birthday_to": "12-25"}),
    # Who went quiet, who is not, who never.
    ("quem sumiu", PEOPLE, {"circle": "passado"}),
    ("quem eu deixei de falar", PEOPLE, {"circle": "passado"}),
    ("c quem eu n falo faz tempo", PEOPLE, {"last_before": MIDNIGHT - 365 * DAY}),
    ("com quem eu falava muito em 2015 e não falo mais", PEOPLE, {"circle": "passado", "start": T(2015, 1, 1, 0)}),
    ("quem eram meus amigos próximos e esfriou", PEOPLE, {"circle": "passado", "role": "amigo"}),
    ("quem não é da família mas é próximo", PEOPLE, {"exclude_role": "familia", "role": ABSENT, "circle": "proximos"}),
    ("pessoas com quem nunca troquei mensagem", PEOPLE, {"max_total": 0}),
    # Channels said with punctuation around them; the e-mails counted, not wanted.
    ("Quem me mandou mais de 3 mensagens pelo WhatsApp?", PEOPLE, {"min_received": 4, "channel": "whatsapp"}),
    ("quem me mandou mais de 3 mensagens no WhatsApp, em 2026", PEOPLE, {"channel": "whatsapp"}),
    ("liste as pessoas do telegram?", PEOPLE, {"channel": "telegram"}),
    ("com quem eu mais troquei emails", "top_people", {}),
    ("com quem mais troquei e-mails em 2025", "top_people", {}),
    ("com quem eu mais falei no último trimestre", "top_people", {}),
    ("com quem eu mais falei pelo zap em 2026", "top_people", {}),
    # Words that were said back as unused, though understood.
    ("quantos prestadores de serviço eu tenho", PEOPLE, {"role": "prestador"}),
    ("who are my family members", PEOPLE, {"role": "familia"}),
    ("Family members", PEOPLE, {"role": "familia"}),
    ("me passa os email do pessoal q fala ingles", PEOPLE, {"language": "en", "has_email": True}),
    ("qnts pessoas eu conheci em 2019", PEOPLE, {"first_after": T(2019, 1, 1, 0)}),
    # Facts about one person the rules route alone.
    ("quantas mensagens a Ana Souza me mandou", "count", {}),
    ("quantas vezes o Beto Lima me ligou", "count", {}),
    ("a Ana Souza fala inglês?", "language", {}),
    ("em que língua converso com o Beto Lima", "language", {}),
    ("onde mora a Ana Souza", "city", {}),
    ("quando é o aniversário do Beto Lima", "birthday", {}),
    ("quem eu deixei sem resposta na semana passada", "owed", {}),
    # ...and the facts about someone not in the archive stay facts ("não encontrei ninguém chamado").
    ("Qual foi o último contato com Zé Ninguém?", "last", {}),
    ("Por qual canal eu mais falo com Zé Ninguém?", "main_channel", {}),
    ("Qual foi o ano em que mais conversei com Zé Ninguém?", "peak_year", {}),
]


@pytest.mark.parametrize("question,intent,want", RULES, ids=[q[:60] for q, _, _ in RULES])
def test_the_rules_read_it_without_the_model(archive, question, intent, want):
    r = memoria.ask(question, memoria=archive, chat=boom)
    check(r, memoria.understand(archive, question, chat=boom), intent, want, question)
    assert "plan_model" not in r["steps"] and not r["planned_by"]     # rules only: instant
    if r["intent"] == "people_list":
        assert r["answer"].startswith(("Entendi: ", "I understood: ")), r["answer"]
        assert "Não usei" not in r["answer"] and not r["data"].get("unused"), (question, r["answer"])


def test_the_owners_list_by_language_and_closeness(archive):
    r = memoria.ask(A, memoria=archive, chat=boom)
    assert "com quem você conversa em português" in r["answer"] and "hoje a" not in r["answer"]
    assert "24 de novembro" not in r["answer"] and r["period"] is None          # "hoje" is no period here
    rows = r["table"]["rows"]
    assert rows and all(LANGS[{"pana000001": 2, "pbeto00001": 3, "pcarla0001": 4, "pdavi00001": 5,
                                "pfabio0001": 8}[row["uid"]]] == "pt" for row in rows)
    assert {row["uid"] for row in rows} == {"pbeto00001", "pcarla0001", "pdavi00001"}    # Fabio's address is dead
    # Closest today first: the counts are of all time, not of today.
    assert [row["today"] for row in rows] == sorted((row["today"] for row in rows), key=lambda t: -(t or -1))
    assert rows[0]["sent"] > 0


def test_the_most_important_person_is_named_with_why_and_the_next_few(archive):
    r = memoria.ask(B, memoria=archive, chat=boom)
    assert r["found"] and r["table"] is None and r["people"][0]["lead"]
    top = r["people"][0]["name"]
    assert r["answer"].startswith("Entendi: a pessoa mais próxima de você hoje.")
    assert f"É {top} — pela proximidade de hoje: mensagens e ligações recentes, nos dois sentidos." in r["answer"]
    assert "Depois vêm" in r["answer"] and 2 <= len(r["people"]) <= people_query.SINGULAR_CONTEXT
    assert "proximidade" in r["people"][0]["detail"] and "/100" in r["people"][0]["detail"]
    r = memoria.ask("who is the most important person in my life", memoria=archive, chat=boom)
    assert r["answer"].startswith("I understood: the person closest to you today.") and "It is " in r["answer"]


def test_best_friend_with_no_roles_falls_back_to_closeness_said_plainly(archive):
    r = memoria.ask("quem é meu melhor amigo", memoria=archive, chat=boom)
    assert r["found"] and r["people"]
    assert "Ninguém tem o papel “amigo” marcado ainda; respondi só pela proximidade de hoje." in r["answer"]
    assert {"kind": "info", "text": "Ninguém tem o papel “amigo” marcado ainda; respondi só pela proximidade de hoje."} \
        in r["notes"]


def test_new_filters_find_the_right_people(archive):
    uids = lambda r: {row["uid"] for row in r["table"]["rows"]}   # noqa: E731
    r = memoria.ask("pessoas que falam inglês", memoria=archive, chat=boom)
    assert uids(r) == {"pana000001", "pgil000001"}
    r = memoria.ask("quem trabalha na Acme", memoria=archive, chat=boom)
    assert uids(r) == {"pana000001"} and "que trabalham em “Acme”" in r["answer"]
    r = memoria.ask("com quem não falo há mais de 1 ano", memoria=archive, chat=boom)
    assert "pbeto00001" not in uids(r) and {"peva000001", "pfabio0001"} <= uids(r)     # Beto wrote in October
    assert "mensagens e ligações contam" in r["answer"]
    r = memoria.ask("quem mora em Lisboa", memoria=archive, chat=boom)
    assert uids(r) == {"pana000001"} and "que moram em “Lisboa” (pela cidade ou país do cartão)" in r["answer"]
    r = memoria.ask("quem faz aniversário este mês", memoria=archive, chat=boom)
    assert uids(r) == {"pana000001"} and "que fazem aniversário este mês (pelo cartão)" in r["answer"]
    r = memoria.ask("aniversariantes de março", memoria=archive, chat=boom)    # '--03-10': a day with no year
    assert uids(r) == {"pbeto00001"} and "em março" in r["answer"]
    r = memoria.ask("emails dos contatos que não falam português", memoria=archive, chat=boom)
    assert uids(r) == {"pana000001", "pgil000001"}                                        # only known languages
    r = memoria.ask("pessoas que me escreveram mais de 3 mensagens em 2025", memoria=archive, chat=boom)
    assert uids(r) == {"pana000001", "pdavi00001", "pgil000001"} and r["period"]["label"] == "em 2025"


def test_today_words_are_said_as_such(archive):
    r = memoria.ask("quem me escreveu hoje", memoria=archive, chat=boom)
    assert r["period"]["label"] == "hoje" and "Entendi: pessoas que escreveram para você" in r["answer"]
    r = memoria.ask("com quem eu mais falo hoje", memoria=archive, chat=boom)    # "hoje" as "hoje em dia"
    assert r["intent"] == "top_people" and r["period"]["label"] == "nos últimos 12 meses"


def test_shorthand_and_typos_are_mended():
    assert people_query._words("vc q me manda msg pra mim") == "voce que me manda mensagens para mim"
    assert people_query._words("portuges proxmas pesoas") == "portugues proximas pessoas"
    assert people_query._words("contratos pessoal") == "contratos pessoal"            # real words stay


# --- the planner: the rules leave something, the model plans ---------------------------------------

class Planner:
    """A stub of the local model for the planning step: checks the prompt and the schema."""

    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def __call__(self, model, messages, schema):
        assert schema is memoria.PLAN_SCHEMA and model == memoria.ANSWER_MODEL
        assert len(messages) == 1 and messages[0]["role"] == "user"
        self.prompts.append(messages[0]["content"])
        return self.reply


MODEL = [
    # (question, plan reply, intent, filters, groups the model read)
    ("quais contatos brasileiros eu tenho", {"ferramenta": "pessoas", "lingua": "pt"},
     PEOPLE, {"language": "pt"}, ["language"]),
    ("pessoas que me escreveram quase 5 vezes", {"ferramenta": "pessoas", "min_recebidas": 5},
     PEOPLE, {"min_received": 5}, ["min_received"]),
    # The order the model added on its own (no word asks for one) is dropped: the default stays.
    ("gente que eu conheci na faculdade", {"ferramenta": "pessoas", "papel": "academico", "ordem": "recente"},
     PEOPLE, {"role": "academico", "order": "proximidade"}, ["tool", "role"]),
    ("quem foi meu maior interlocutor em 2025",
     {"ferramenta": "mais_conversas", "inicio": "2025-01-01", "fim": "2025-12-31"},
     PEOPLE, {"order": "volume", "start": T(2025, 1, 1, 0), "end": T(2026, 1, 1, 0)}, ["period"]),
    ("me mostra a turma do vôlei", {"ferramenta": "pessoas", "papel": "amigo", "limite": 99999,
                                      "min_enviadas": -5, "lingua": "klingon", "ordem": "random()",
                                      "inicio": "2015-13-45", "so_com_email": "sim", "empresa": "'; DROP TABLE people"},
     PEOPLE, {"role": "amigo", "limit": people_query.MAX_LIMIT, "min_sent": ABSENT, "language": ABSENT,
              "order": "proximidade", "start": ABSENT, "has_email": ABSENT, "org": "DROP TABLE people"},
     ["tool", "role", "limit", "org"]),
    ("a Ana Souza ainda me escreve?", {"ferramenta": "fato", "pessoa": "Ana Souza", "fato": "ultimo_contato"},
     "last", {}, ["tool"]),
    ("tem alguém esperando eu responder?", {"ferramenta": "devendo"}, "owed", {}, ["tool"]),
    ("quem curte jazz", {"ferramenta": "busca", "nao_usei": []}, "open", {}, ["tool"]),
    ("which of my contacts are into jazz", {"ferramenta": "busca", "nao_usei": ["into jazz"]},
     "open", {}, ["tool"]),
    ("me lembra quem são os parças do vôlei", {"ferramenta": "busca"}, "open", {}, ["tool"]),
    ("com quem eu mais troco ideia ultimamente", {"ferramenta": "mais_conversas", "inicio": "2026-08-20",
                                                   "fim": "2026-11-20"}, "top_people", {}, ["period"]),
    ("quem são os contatos que viraram fantasmas", {"ferramenta": "pessoas", "circulo": "passado"},
     PEOPLE, {"circle": "passado"}, ["circle"]),
    ("lista as pessoas da firma", {"ferramenta": "pessoas", "papel": "colega"},
     PEOPLE, {"role": "colega"}, ["role"]),
    # "quantos": the total is the answer; a limit of 1 the model added must not turn it into "who is the one".
    ("quantos contatos gringos eu tenho", {"ferramenta": "pessoas", "lingua_excluir": "pt", "limite": 1,
                                           "ordem": "volume"},
     PEOPLE, {"exclude_language": "pt", "limit": people_query.DEFAULT_LIMIT, "order": "proximidade",
              "singular": False}, ["exclude_language"]),
    ("who are the people I've lost touch with since the pandemic",
     {"ferramenta": "pessoas", "sem_contato_ha_dias": 400, "nao_usei": ["since the pandemic"]},
     PEOPLE, {"circle": "passado", "last_before": MIDNIGHT - 400 * DAY}, ["last"]),
]


@pytest.mark.parametrize("question,reply,intent,want,groups", MODEL, ids=[q[:60] for q, *_ in MODEL])
def test_the_planner_fills_what_the_rules_left(archive, question, reply, intent, want, groups):
    planner = Planner(reply)
    r = memoria.ask(question, memoria=archive, chat=planner)
    assert len(planner.prompts) == 1
    # The model sees the question, today's date and the menu; nothing of the archive.
    assert planner.prompts[0] == memoria.PLAN_PROMPT.format(today="2026-11-20", question=question)
    check(r, memoria.understand(archive, question, chat=Planner(reply)), intent, want, question)
    assert "plan_model" in r["steps"] and r["planned_by"] == memoria.ANSWER_MODEL
    model_notes = [n["text"] for n in r["notes"] if n["kind"] == "model"]
    assert model_notes and model_notes[0].startswith("Lido pelo modelo local" if memoria.language(question) == "pt"
                                                     else "Read by the local model")
    if groups is not None and intent == PEOPLE:
        assert set(groups) <= set(memoria.understand(archive, question, chat=Planner(reply))["model_read"])


def test_rules_win_on_what_they_read_with_confidence(archive):
    question = "pessoas que me mandaram mais de 3 mensagens e gostam de jazz"
    planner = Planner({"ferramenta": "pessoas", "min_recebidas": 10, "lingua": "pt", "nao_usei": ["gostam de jazz"]})
    r = memoria.ask(question, memoria=archive, chat=planner)
    f = filters_of(r)
    assert f["min_received"] == 4 and f["language"] == "pt"           # the rules' count stays; the model adds
    assert "Lido pelo modelo local: a língua; confira." in r["answer"]
    assert "Não usei: “gostam de jazz”" in r["answer"]


def test_what_the_model_invents_or_repeats_is_not_taken(archive):
    # Replies the local model gave on the demo: "Lisboa" and "Brasil" were read by the rules as
    # places, so they were used; the channel "email" no word asked for; the birthday window
    # the rules read stays theirs.
    question = "amigos que curtem jazz e moram em Lisboa"
    r = memoria.ask(question, memoria=archive, chat=Planner({"ferramenta": "pessoas", "nao_usei": ["jazz", "Lisboa"]}))
    # "curtem" no rule and no filter of the plan used either: an empty or short "nao_usei" erases nothing.
    assert filters_of(r)["place"] == "Lisboa" and "Não usei: “curtem”, “jazz” — não sei" in r["answer"]
    assert [n["text"] for n in r["notes"] if n["kind"] == "unused"] == [people_query.unused_note(["curtem", "jazz"])]
    question = "quem do meu círculo faz anos na semana que vem e mora no Brasil"
    u = memoria.understand(archive, question, chat=Planner(
        {"ferramenta": "pessoas", "aniversario_inicio": "11-25", "aniversario_fim": "12-01", "circulo": "proximos",
         "canal": "email", "nao_usei": ["Brasil"]}))
    f = u["filters"]
    assert (f["birthday_from"], f["birthday_to"]) == ("11-23", "11-29") and f["place"] == "Brasil"
    assert f["circle"] == "proximos" and f["channel"] == "todos" and u["model_read"] == ["circle"]
    assert u["unused"] == []


def test_the_model_may_drop_only_a_weak_reading(archive):
    # "hoje" here was read by the rules as "hoje em dia" (a weak period): the plan leaves it out.
    question = "com quem mais converso hoje na firma"
    u = memoria.understand(archive, question, chat=Planner({"ferramenta": "mais_conversas", "papel": "colega"}))
    assert u["intent"] == PEOPLE and u["filters"]["role"] == "colega" and u["filters"]["order"] == "volume"
    assert u["dropped"] == ["period"] and u["filters"]["start"] is None and u["filters"]["min_total"] is None
    # A named period is no weak reading: it stays, whatever the plan.
    question = "com quem mais converso em 2025 na firma"
    u = memoria.understand(archive, question, chat=Planner({"ferramenta": "mais_conversas", "papel": "colega",
                                                            "inicio": "2010-01-01", "fim": "2010-12-31"}))
    assert u["filters"]["start"] == T(2025, 1, 1, 0) and "period" not in u["model_read"]


def test_with_the_model_off_nothing_said_is_dropped_in_silence(archive):
    r = memoria.ask("quais contatos brasileiros eu tenho", memoria=archive, chat=down)
    assert r["found"] is False and r["table"] is None                 # never a list of everyone
    assert "Não usei: “brasileiros”" in r["answer"] and "plan_model_failed" in r["steps"]
    r = memoria.ask("e-mails dos amigos que gostam de jazz", memoria=archive, chat=down)
    assert r["intent"] == PEOPLE and filters_of(r)["role"] == "amigo"
    assert "Não usei: “gostam”, “jazz”" in r["answer"]
    assert {"kind": "unused", "text": people_query.unused_note(["gostam", "jazz"])} in r["notes"]
    r = memoria.ask("pessoas que me escreveram quase 5 vezes", memoria=archive, chat=down)
    assert r["found"] is False and "“5”" in r["answer"] and r["table"] is None
    r = memoria.ask("me mostra a turma do vôlei", memoria=archive, chat=down)
    assert r["route"] == "busca" and "plan_model_failed" in r["steps"]     # the search, as before


def test_a_plan_that_is_no_plan_is_ignored(archive):
    for reply in ({"ferramenta": "sql", "query": "DROP TABLE people"}, {}, None, ["pessoas"]):
        r = memoria.ask("me mostra a turma do vôlei", memoria=archive, chat=Planner(reply))
        assert r["route"] == "busca" and "plan_model_failed" in r["steps"] and not r["planned_by"]


def test_a_person_the_plan_names_is_found_by_code(archive):
    r = memoria.ask("e o Zé Ninguém, ainda fala comigo?", memoria=archive,
                    chat=Planner({"ferramenta": "fato", "pessoa": "Zé Ninguém", "fato": "ultimo_contato"}))
    assert r["found"] is False and "Zé Ninguém" in r["answer"]
    r = memoria.ask("aquela Carla ainda me escreve?", memoria=archive,
                    chat=Planner({"ferramenta": "fato", "pessoa": "Carla", "fato": "ultimo_contato", "nao_usei": ["xyz"]}))
    assert r["data"]["uid"] == "pcarla0001" and r["data"]["intent"] == "last"
    assert "Não usei" not in r["answer"]          # the model's "nao_usei" is kept only in the question's own words


def test_plan_filters_are_typed_and_clamped():
    f, groups = people_query.from_plan({"limite": "7", "min_total": 2.0, "max_total": -1, "canal": "todos",
                                        "inicio": "2020-02-30", "fim": "2021-01-31", "conheceu_inicio": "nope",
                                        "sem_contato_ha_dias": 10 ** 9, "papel": "chefe", "circulo": "proximos",
                                        "ordem": "volume", "empresa": 42}, NOW)
    assert f["limit"] == 7 and f["min_total"] == 2 and f["max_total"] is None and f["channel"] == "todos"
    assert f["start"] == memoria.interactions.MIN_TS and f["end"] == T(2021, 2, 1, 0)   # a broken start: open
    assert f["first_after"] is None and f["role"] is None and f["circle"] == "proximos" and f["org"] is None
    assert f["last_before"] == 0                    # 100 years at most, and never before 1970
    assert set(groups) == {"limit", "min_total", "period", "last", "circle", "order"}
    f, groups = people_query.from_plan({"fim": "2999-01-01", "contato_nos_ultimos_dias": 0}, NOW)
    assert f["start"] is None and f["last_after"] is None and groups == []


def test_the_planner_schema_and_prompt_offer_every_filter():
    props = memoria.PLAN_SCHEMA["properties"]
    assert props["ferramenta"]["enum"] == list(memoria.PLAN_TOOLS) and memoria.PLAN_SCHEMA["required"] == ["ferramenta"]
    for key in people_query.PLAN_PROPERTIES:
        assert key in props and key in memoria.PLAN_PROMPT, key
    assert set(props["lingua"]["enum"]) == {"", *people_query.LANGUAGES}
    assert "{question}" in memoria.PLAN_PROMPT and "{today}" in memoria.PLAN_PROMPT


def test_open_search_says_what_it_looked_for(archive):
    plan = memoria.search_plan(archive, "O que a Ana Souza me disse sobre o retiro em 2025?")
    assert memoria._searched(plan, "pt") == "Procurei: Ana Souza · em 2025 · palavras “retiro”."


def test_unused_words_are_said_as_written():
    p = people_query.parse("amigos que adoram música clássica", NOW)
    assert p["unused"] == ["adoram", "música", "clássica"]
    assert people_query.unused_note(p["unused"]).startswith("Não usei: “adoram”, “música”, “clássica”")
    assert "period" in people_query.parse("pessoas de este mês", NOW)["weak"]      # a bare period: weak
    assert people_query.parse(A, NOW)["unused"] == [] and people_query.parse(B, NOW)["unused"] == []


# --- what reviews found read wrong, each pinned ------------------------------------------------------

def uids_of(r) -> set[str]:
    return {row["uid"] for row in (r.get("table") or {}).get("rows", [])}


def test_a_channel_or_a_period_alone_means_a_message_there(archive):
    r = memoria.ask("Liste as pessoas com quem troquei mensagens no WhatsApp", memoria=archive, chat=boom)
    assert uids_of(r) == {"pbeto00001", "peva000001"}                        # only they wrote on WhatsApp
    assert "pessoas com quem você trocou alguma mensagem (só WhatsApp)" in r["answer"]
    assert all(row["sent"] + row["received"] > 0 for row in r["table"]["rows"])
    found = people_query.find(archive.con, {"channel": "telegram"})
    assert found["total"] == 0 and found["filters"]["min_total"] == 1 and people_query.narrowed({"channel": "telegram"})
    # The first and last contact are on that channel too: Beto's WhatsApp began in 2026, Eva's in 2024.
    r = memoria.ask("quais pessoas conheci pelo whatsapp em 2025", memoria=archive, chat=boom)
    assert r["found"] is False and "(só WhatsApp)" in r["answer"]
    r = memoria.ask("as 3 pessoas com quem falei mais recentemente no whatsapp", memoria=archive, chat=boom)
    assert [row["uid"] for row in r["table"]["rows"]] == ["pbeto00001", "peva000001"]
    assert r["table"]["filters"]["order"] == "recente"
    # A period the model read, with no count: someone with a message in it, said so.
    planner = Planner({"ferramenta": "pessoas", "inicio": "2025-01-01", "fim": "2025-12-31"})
    r = memoria.ask("liste as pessoas do meu tempo de faculdade", memoria=archive, chat=planner)
    assert uids_of(r) == {"pana000001", "pcarla0001", "pdavi00001", "pgil000001"}
    assert "com quem você trocou alguma mensagem" in r["answer"] and "Não usei" not in r["answer"]
    assert people_query.find(archive.con, {"start": T(2025, 1, 1, 0), "end": T(2026, 1, 1, 0)})["total"] == 4


def test_a_zero_in_the_plan_is_never(archive):
    f, groups = people_query.from_plan({"ferramenta": "pessoas", "max_enviadas": 0, "max_recebidas": 0,
                                        "min_recebidas": 5, "min_total": 0}, NOW)
    assert f["max_sent"] == 0 and f["max_received"] == 0 and f["min_received"] == 5 and f["min_total"] is None
    assert set(groups) == {"max_sent", "max_received", "min_received"}
    question = "pessoas que me escreveram quase 5 vezes sem nenhuma resposta minha"
    r = memoria.ask(question, memoria=archive, chat=Planner({"ferramenta": "pessoas", "min_recebidas": 5,
                                                              "max_enviadas": 0}))
    assert filters_of(r)["max_sent"] == 0 and "a quem você nunca escreveu" in r["answer"]
    assert "Não usei" not in r["answer"] and r["found"] is False           # everyone who wrote 5 got an answer


def test_birthday_windows_know_leap_days_and_whole_years(archive):
    archive.con.execute("INSERT INTO cards(id, origin, source, name, birthday) VALUES (3, 'agenda', 'x', 'Carla Dias',"
                        " '1992-02-29')")
    archive.con.execute("INSERT INTO person_cards VALUES (4, 3)")
    r = memoria.ask("quem faz aniversário em fevereiro", memoria=archive, chat=boom)
    assert uids_of(r) == {"pcarla0001"} and "em fevereiro" in r["answer"]
    r = memoria.ask("quem faz aniversário nos próximos 400 dias", memoria=archive, chat=boom)
    assert uids_of(r) == {"pana000001", "pbeto00001", "pcarla0001"}
    assert "nos próximos 400 dias" not in r["answer"] and "nos próximos 12 meses" in r["answer"]


def test_counts_are_said_with_their_noun_and_never_as_one_messages(archive):
    said = {q: memoria.ask(q, memoria=archive, chat=boom)["answer"] for q in (
        "pessoas com quem troquei mensagens em 2025", "quem eu mais respondo", "a quem escrevi ontem",
        "quem me escreveu hoje", "who wrote me the most this year", "top 10 pessoas com quem mais falei em 2024",
        "pessoas com quem troquei menos de 1 mensagem", "pessoas a quem mandei pelo menos 0 mensagens",
        "quem me mandou exatamente 3 mensagens", "pessoas que me mandaram mais de 50 mensagens",
        "quem me mandou no máximo 1 mensagem", "how many friends do I have", "who are my colleagues")}
    for question, answer in said.items():
        assert not re.search(r"\b1 (mensagens|messages)\b|pelo menos 1 para|at least 1 messages|entre (\d+) e \1\b",
                             answer), (question, answer)
    assert "com quem você trocou alguma mensagem" in said["pessoas com quem troquei mensagens em 2025"]
    assert "a quem você mandou pelo menos 1 mensagem" in said["quem eu mais respondo"]
    assert "pessoas que escreveram para você" in said["quem me escreveu hoje"]
    assert "com quem você nunca trocou mensagens" in said["pessoas com quem troquei menos de 1 mensagem"]
    assert "Entendi: todas as pessoas." in said["pessoas a quem mandei pelo menos 0 mensagens"]
    assert "que mandaram exatamente 3 mensagens para você" in said["quem me mandou exatamente 3 mensagens"]
    assert "que mandaram mais de 50 mensagens para você" in said["pessoas que me mandaram mais de 50 mensagens"]
    assert "que mandaram no máximo 1 mensagem para você" in said["quem me mandou no máximo 1 mensagem"]
    assert "with the role “friend”" in said["how many friends do I have"]
    assert "with the role “colleague”" in said["who are my colleagues"]
    assert "the person who wrote to you the most, this year" in said["who wrote me the most this year"]


def test_the_circle_comes_right_after_people(archive):
    r = memoria.ask("com quem eu falava muito em 2015 e não falo mais", memoria=archive, chat=boom)
    assert r["answer"].startswith("Entendi: pessoas que já foram próximas, com quem você trocou alguma mensagem"
                                  " (e-mail e conversas um a um), em 2015.")


def test_a_person_the_rules_found_stays_the_subject(archive):
    for plan in ({"ferramenta": "pessoas", "min_recebidas": 1}, {"ferramenta": "mais_conversas"}):
        r = memoria.ask("a Ana Souza ainda me escreve?", memoria=archive, chat=Planner(plan))
        assert r["intent"] == "last" and r["data"]["uid"] == "pana000001" and r["table"] is None, plan
        assert r["answer"].startswith("O último contato com Ana Souza")
    # On her page ("ela"): the planner is told a person is open, never who.
    planner = Planner({"ferramenta": "devendo"})
    r = memoria.ask("ela ainda me escreve?", uid="pana000001", memoria=archive, chat=planner)
    assert r["intent"] == "owed" and r["person"]["uid"] == "pana000001"
    assert r["answer"].startswith("Não encontrei mensagem de Ana Souza esperando a sua resposta.")
    assert "PESSOA ABERTA" in planner.prompts[0] and "Ana" not in planner.prompts[0]
    assert planner.prompts[0] == memoria.plan_prompt("ela ainda me escreve?", NOW, selected=True)
    r = memoria.ask("e a gente, ainda se fala?", uid="pana000001", memoria=archive,
                    chat=Planner({"ferramenta": "ultimas_conversas"}))
    assert r["intent"] == "last_conversations" and r["data"]["uid"] == "pana000001"


def test_a_person_the_plan_names_is_looked_up_whatever_the_tool(archive):
    for plan in ({"ferramenta": "ultimas_conversas", "pessoa": "Zé Ninguém"},
                 {"ferramenta": "fato", "pessoa": "Zé Ninguém", "fato": "ultimas_conversas"},
                 {"ferramenta": "devendo", "pessoa": "Zé Ninguém"}):
        r = memoria.ask("e o papo recente com o Zé Ninguém?", memoria=archive, chat=Planner(plan))
        assert r["found"] is False and r["answer"].startswith("Não encontrei ninguém chamado “Zé Ninguém”"), plan
        assert not r["citations"]


def test_an_empty_nao_usei_never_erases_what_the_rules_could_not_use(archive):
    cases = [
        ("com quem do condomínio eu converso mais", {"ferramenta": "mais_conversas"}, ["condomínio"]),
        ("quais pessoas torcem pelo Grêmio", {"ferramenta": "pessoas", "limite": 20, "nao_usei": []},
         ["torcem", "Grêmio"]),
        ("quem gosta de jazz", {"ferramenta": "pessoas", "limite": 10, "nao_usei": []}, ["gosta", "jazz"]),
        ("liste os 10 vizinhos mais recentes", {"ferramenta": "pessoas", "so_com_email": True, "nao_usei": []},
         ["vizinhos"]),
    ]
    for question, plan, words in cases:
        r = memoria.ask(question, memoria=archive, chat=Planner(plan))
        assert r["found"] is False and r["table"] is None, (question, r["answer"])      # never a list of everyone
        assert people_query.unused_note(words) in r["answer"], (question, r["answer"])
    # A filter the model set uses only the words it stands for.
    r = memoria.ask("amigos brasileiros vegetarianos", memoria=archive,
                    chat=Planner({"ferramenta": "pessoas", "papel": "amigo", "lingua": "pt", "nao_usei": []}))
    assert people_query.unused_note(["vegetarianos"]) in r["answer"] and "brasileiros" not in r["answer"]
    r = memoria.ask("quais contatos são de Lisboa", memoria=archive,
                    chat=Planner({"ferramenta": "pessoas", "cidade": "Lisboa", "nao_usei": ["Lisboa"]}))
    assert uids_of(r) == {"pana000001"} and "Não usei" not in r["answer"]
    assert "Lido pelo modelo local: a cidade; confira." in r["answer"]
    r = memoria.ask("amigos que gostam de jazz", memoria=archive,
                    chat=Planner({"ferramenta": "pessoas", "nao_usei": ["amigos que gostam de jazz"]}))
    assert people_query.unused_note(["gostam", "jazz"]) in r["answer"]
    r = memoria.ask("com quem conversei desde o carnaval", memoria=archive,
                    chat=Planner({"ferramenta": "mais_conversas", "inicio": "2026-02-17", "nao_usei": ["carnaval"]}))
    assert r["intent"] == PEOPLE and filters_of(r)["start"] == T(2026, 2, 17, 0) and "Não usei" not in r["answer"]
    assert uids_of(r) == {"pbeto00001"}                                   # a list of who, not a top 10
    r = memoria.ask("quem sopra velinhas no fim do mês", memoria=archive,
                    chat=Planner({"ferramenta": "pessoas", "aniversario_inicio": "11-20", "aniversario_fim": "11-30"}))
    assert uids_of(r) == {"pana000001"} and "Lido pelo modelo local: o tipo de pergunta e o aniversário" in r["answer"]
    # The plan's list keeps what the rules read with confidence, even when they saw no list.
    u = memoria.understand(archive, "gente do whatsapp que curte samba", chat=Planner({"ferramenta": "pessoas",
                                                                                      "ordem": "recente"}))
    assert u["intent"] == PEOPLE and u["filters"]["channel"] == "whatsapp" and u["unused"] == ["curte", "samba"]


def test_a_weak_reading_the_plan_drops_is_said_and_an_order_needs_its_own_word(archive):
    question = "quem do vôlei sumiu nos últimos 2 anos"
    u = memoria.understand(archive, question, chat=Planner({"ferramenta": "pessoas", "ordem": "antigo",
                                                            "circulo": "passado"}))
    assert u["dropped"] == ["period"] and u["filters"]["order"] == "proximidade" and u["filters"]["start"] is None
    assert u["unused"] == ["vôlei", "nos últimos 2 anos"]


def test_facts_about_one_person_from_the_card_and_the_language(archive):
    said = lambda q, **kw: memoria.ask(q, memoria=archive, chat=boom, **kw)["answer"]     # noqa: E731
    assert said("a Ana Souza fala inglês?").startswith("Com Ana Souza você conversa em inglês")
    assert said("o Beto Lima fala inglês?").startswith("Com Beto Lima você conversa em português, não em inglês")
    assert said("Does Ana Souza speak English?").startswith("You talk with Ana Souza in English")
    assert said("onde mora a Ana Souza") == "Pelo cartão de contato, Ana Souza mora em Lisboa, Portugal."
    assert said("quando é o aniversário do Beto Lima") == "Pelo cartão de contato, Beto Lima faz aniversário em 10 de março."
    assert said("quando é o aniversário da Ana Souza") == "Pelo cartão de contato, Ana Souza nasceu em 25 de novembro de 1990."
    assert said("onde mora o Davi Corvelo") == "O cartão de contato de Davi Corvelo não diz onde mora."
    assert said("quantas mensagens a Ana Souza me mandou").startswith("Ao todo, Ana Souza mandou 5 mensagens para você")
    assert said("quantas mensagens mandei para a Ana Souza").startswith("Ao todo, você mandou 4 mensagens para Ana Souza")
    assert said("quantas vezes o Beto Lima me ligou") == "Não encontrei ligações com Beto Lima."
    assert said("quantas mensagens em inglês troquei com a Ana Souza").endswith(
        people_query.unused_note(["em inglês"]))                     # a count does not filter by language: said
    # The plan answering another fact than the one asked: said, never the other fact.
    r = memoria.ask("e a Ana Souza, já casou?", memoria=archive,
                    chat=Planner({"ferramenta": "fato", "pessoa": "Ana Souza", "fato": "canal_principal",
                                  "nao_usei": ["casou"]}))
    assert r["found"] is False and r["answer"].startswith("Não sei responder isso sobre Ana Souza")
    assert people_query.unused_note(["casou"]) in r["answer"] and "canal principal" not in r["answer"]
    r = memoria.ask("e a Ana Souza, em inglês ou não?", memoria=archive,
                    chat=Planner({"ferramenta": "fato", "pessoa": "Ana Souza", "fato": "ultimas_conversas"}))
    assert r["answer"].startswith("Não sei responder isso sobre Ana Souza") and "“em inglês”" in r["answer"]


def test_owed_replies_and_rankings_say_their_period_and_channel(archive):
    r = memoria.ask("quem eu deixei sem resposta na semana passada", memoria=archive, chat=boom)
    assert r["intent"] == "owed" and "na semana passada" in r["answer"] and "Não usei" not in r["answer"]
    r = memoria.ask("A quem estou devendo resposta há mais de 30 dias?", memoria=archive, chat=boom)
    assert r["intent"] == "owed" and "Não usei" not in r["answer"]
    r = memoria.ask("quem do condomínio está esperando a minha resposta", memoria=archive, chat=boom)
    assert r["intent"] == "owed" and r["answer"].endswith(people_query.unused_note(["condomínio"]))
    r = memoria.ask("com quem eu mais falo do condomínio", memoria=archive, chat=down)    # never a ranking of all
    assert r["found"] is False and r["answer"].startswith(memoria.TEXT["pt"]["refuse_top"])
    assert people_query.unused_note(["condomínio"]) in r["answer"]
    assert memoria.ask("com quem eu mais falei via telegram", memoria=archive, chat=boom)["answer"] \
        .startswith("Não encontrei mensagens por Telegram.")
    r = memoria.ask("com quem eu mais falei pelo zap em 2026", memoria=archive, chat=boom)
    assert r["answer"].startswith("Com quem você mais trocou mensagens em 2026 por WhatsApp:")
    r = memoria.ask("com quem eu mais troquei emails", memoria=archive, chat=boom)
    assert r["answer"].startswith("Com quem você mais trocou mensagens por e-mail:") and "Beto" not in r["answer"]
    for question, label in (("com quem eu mais falei no último trimestre", "nos últimos 3 meses"),
                            ("com quem eu mais falei no último ano", "nos últimos 12 meses")):
        r = memoria.ask(question, memoria=archive, chat=boom)
        assert r["intent"] == "top_people" and label in r["answer"] and "Não usei" not in r["answer"], r["answer"]


def test_an_empty_recent_period_says_until_when_the_archive_goes(archive):
    r = memoria.ask("quem me escreveu esta semana", memoria=archive, chat=boom)
    assert r["found"] is False and "Suas mensagens importadas vão até 1 de outubro de 2026." in r["answer"]
    r = memoria.ask("com quem eu mais falei no último mês", memoria=archive, chat=boom)
    assert "Suas mensagens importadas vão até 1 de outubro de 2026." in r["answer"]
    r = memoria.ask("quem me escreveu em 2010", memoria=archive, chat=boom)      # an old period: nothing to say
    assert r["found"] is False and "importadas" not in r["answer"]


def test_with_the_model_off_a_verb_alone_is_no_answer_to_a_content_question(archive):
    r = memoria.ask("quem me mandou o link do arquivo?", memoria=archive, chat=down)
    assert r["found"] is False and r["table"] is None and people_query.unused_note(["link", "arquivo"]) in r["answer"]


def test_short_english_questions_are_answered_in_english():
    for question in ("Friends from college", "Colleagues at Acme", "closest contacts", "best friend?",
                     "Brazilian contacts", "Family members", "who wrote me the most this year"):
        assert memoria.language(question) == "en", question
    for question in ("quem são meus amigos", "e-mails dos contatos que falam inglês", A, B):
        assert memoria.language(question) == "pt", question


def test_every_group_has_a_name_in_both_languages():
    for lang in ("pt", "en"):
        for group in [*people_query.GROUPS, "tool", "person", "counts"]:
            if group not in people_query.COUNT_KEYS:
                assert group in people_query.GROUP_SAY[lang], (lang, group)
    for key in people_query.ORDERS:
        assert key in people_query.ORDER_SAY["pt"] and key in people_query.ONE_SAY["en"], key
    assert set(people_query.ROLE_SAY_EN) == set(people_query.ROLES)


def test_the_battery_is_big_enough():
    assert len(RULES) + len(MODEL) >= 80
    assert A in [q for q, _, _ in RULES] and B in [q for q, _, _ in RULES]
