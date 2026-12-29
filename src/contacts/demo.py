"""Generate data/demo.db: an invented archive to develop and photograph the interface.

Every person, address, phone number, group and message here is made up (names
drawn from Brazilian, Italian and English lists, domains under .example). The raw
tables are written the way the importers write them, then the real pipeline runs
on them (identity flags, people, closeness, interactions), and the tables of the
understanding and action layers are filled with plausible invented content, using
each module's own schema when the module is there. So every screen can be shown
and tested without a single real name.

    uv run python tests/demo.py              # data/demo.db, about 600 people
    uv run python tests/demo.py --people 150 --out /tmp/x.db
    uv run python tests/demo.py --lang en --out /tmp/en.db   # an English-speaking owner

The default (`--lang pt`) is the base tests and screenshots are built on: keep it as it is
(tests/test_lexicon.py holds a fingerprint of it). `--lang en` is an owner who writes English,
with an archive mostly in English: people, messages, quote headers and footers, groups, his
notes and address-book names for relatives, stories and campaigns; his preferences say so (language
en, phones from GB), in the settings file beside the database.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

NOW = datetime(2026, 11, 20, 18, tzinfo=timezone.utc)
OWNER = ("Alex Prado", ["alex@prado.example", "alex.prado@correio.example"])
# The owner's language, set by generate(): "pt" (the default demo) or "en".
HOME = "pt"
OWNERS = {"pt": OWNER, "en": ("Alex Morgan", ["alex@morgan.example", "alex.morgan@post.example"])}
REGION = {"pt": "BR", "en": "GB"}   # the country of the owner's phones (setting default_region)
MIX = {"pt": ["pt", "it", "en"], "en": ["en", "it", "pt"]}   # people's languages, the owner's first

FIRST = {
    "pt": ["Ana", "Beatriz", "Camila", "Daniela", "Fernanda", "Gabriela", "Helena", "Isabela", "Juliana", "Larissa",
           "Mariana", "Natália", "Patrícia", "Renata", "Sofia", "Tatiana", "Vanessa", "Bruno", "Carlos", "Diego",
           "Felipe", "Gustavo", "Henrique", "Igor", "João", "Lucas", "Marcelo", "Otávio", "Paulo", "Rafael",
           "Rodrigo", "Thiago", "Vinícius", "Leonardo", "André", "Cecília", "Lívia", "Márcia", "Roberto", "Sérgio"],
    "it": ["Giulia", "Francesca", "Chiara", "Alessandra", "Valentina", "Elena", "Marco", "Luca", "Matteo",
           "Giovanni", "Alessandro", "Davide", "Federico", "Lorenzo", "Paolo", "Stefano", "Silvia", "Roberta"],
    "en": ["Emily", "Sarah", "Jessica", "Laura", "Rachel", "Hannah", "Olivia", "James", "Michael", "David",
           "Daniel", "Andrew", "Thomas", "Peter", "Richard", "Mark", "Claire", "Simon"],
}
LAST = {
    "pt": ["Silva", "Souza", "Zamith", "Santos", "Pereira", "Lima", "Carvalho", "Ferreira", "Rodrigues", "Almeida",
           "Costa", "Quintela", "Martins", "Araújo", "Barbosa", "Ribeiro", "Cardoso", "Teixeira", "Moreira",
           "Nascimento", "Corvelo", "Yunes", "Freitas", "Vieira", "Monteiro", "Cavalcanti", "Duarte", "Queiroz",
           "Bezerra", "Campos", "Fontes", "Siqueira", "Toledo", "Valente"],
    "it": ["Rossi", "Russo", "Ferrari", "Esposito", "Bianchi", "Romano", "Colombo", "Ricci", "Marino", "Greco",
           "Gallo", "Conti", "De Luca", "Mancini", "Giordano", "Rizzo", "Lombardi", "Moretti"],
    "en": ["Smith", "Johnson", "Brown", "Taylor", "Miller", "Wilson", "Moore", "Clark", "Walker", "Hall", "Young",
           "King", "Wright", "Scott", "Green", "Baker"],
}
CITY = {"pt": [("São Paulo", "Brasil"), ("Rio de Janeiro", "Brasil"), ("Campinas", "Brasil"), ("Belo Horizonte", "Brasil"),
               ("Florianópolis", "Brasil"), ("Lisboa", "Portugal"), ("Porto Alegre", "Brasil"), ("Recife", "Brasil")],
        "it": [("Milano", "Itália"), ("Torino", "Itália"), ("Bologna", "Itália"), ("Roma", "Itália")],
        "en": [("London", "Reino Unido"), ("Boston", "EUA"), ("Toronto", "Canadá"), ("Dublin", "Irlanda")]}
DOMAINS = {"pt": ["mail.example", "correio.example", "caixa.example"], "it": ["posta.example", "mail.example"],
           "en": ["mail.example", "inbox.example"]}
OLD_DOMAINS = ["antigoprovedor.example", "discada.example", "provedor90.example"]
WORK = {"equipe": ("aurora.example", "Aurora Sistemas"), "socio": ("aurora.example", "Aurora Sistemas"),
        "academico": ("univ.example.edu", "Universidade Exemplo"), "prestador": ("consultoria.example", "Consultoria Exemplo")}
TITLES = {"equipe": ["Desenvolvedora", "Engenheiro de software", "Gerente de produto", "Designer", "Analista de dados",
                     "Assistente administrativa", "Estagiário"],
          "socio": ["Sócio-fundador", "Diretora de operações", "CTO"],
          "academico": ["Professora associada", "Pesquisador", "Doutorando", "Professor titular", "Pós-doc"],
          "prestador": ["Advogado", "Contadora", "Médica", "Treinador", "Corretor de imóveis", "Arquiteta"],
          "amigo": ["Jornalista", "Médica", "Engenheiro", "Professora", "Músico", "Empresário", ""],
          "familia": ["", "Aposentada", "Arquiteto", "Estudante"], "conhecido": ["", "", "Consultor", "Analista", "Gerente"]}

CHAT = {
    "pt": ["Oi! Tudo bem?", "Chego em 10 min", "Viu a notícia?", "Haha verdade", "Bom dia!", "Vamos almoçar sábado?",
           "Te mando o link depois", "Que saudade!", "Combinado", "Obrigado!", "Pode ser às 19h?", "Parabéns!!",
           "Mandei o arquivo por e-mail", "Como foi a viagem?", "Beijos", "Tô saindo agora", "Me liga quando puder",
           "Adorei o texto que você escreveu", "Vou pensar e te falo", "Feliz aniversário!", "Já chegou?",
           "Que dia bom ontem", "Precisamos marcar aquele café", "Boa sorte amanhã!", "Hahaha", "Sim, pode ser"],
    "it": ["Ciao! Come stai?", "Ci vediamo domani", "Grazie mille", "Perfetto", "A presto!", "Che bello!",
           "Ti mando il file stasera", "Buon compleanno!", "Va bene", "Sono in ritardo, scusa"],
    "en": ["Hi! How are you?", "Sounds good", "Let's catch up next week", "Thanks a lot!", "Great news!",
           "I'll send the draft tonight", "Happy birthday!", "See you soon", "Running late, sorry", "Love it"],
}
ICQ_CHAT = {
    "pt": ["Oi! Tá online?", "uh-oh! Fazia tempo que não via sua florzinha verde",
           "Acabei de conectar na discada, depois da meia-noite é um pulso só",
           "A conexão caiu aqui, atenderam o telefone na sala haha",
           "Salvei os arquivos do trabalho no disquete pra levar amanhã",
           "Tô gravando um CD agora, não posso mexer em mais nada senão perde a mídia",
           "Você vai passar no laboratório depois da aula?",
           "Fiquei invisível pra terminar o relatório, mas pode chamar",
           "Baixei aquela música finalmente, levou quase duas horas",
           "Me avisa quando entrar de madrugada pra gente revisar o código",
           "Anotei seu número novo na agenda",
           "Vou desconectar agora que já passa das duas, até amanhã!"],
    "it": ["Ciao! Sei online?", "Appena connesso col modem, dopo le dieci la tariffa costa meno",
           "Che bello rivedere il fiore verde su ICQ!",
           "È caduta la linea, hanno alzato il telefono in cucina haha",
           "Ho salvato gli appunti sul dischetto per il laboratorio di domani",
           "Sto masterizzando un CD, meglio non aprire altri programmi",
           "Sono in modalità invisibile per finire la relazione, scrivimi pure",
           "Buonanotte, mi disconnetto che è tardissimo!"],
    "en": ["Hey! Are you online?", "uh-oh! Nice to see the green flower light up again",
           "Just dialed in, late-night rate finally kicked in",
           "Line dropped for a minute, someone picked up the phone downstairs haha",
           "Saved the lab notes on a floppy disk for tomorrow morning",
           "Burning a CD right now, afraid to touch the mouse or the buffer will underrun",
           "Sitting on invisible mode to finish the paper, ping me anytime",
           "Logging off now before 2am, talk tomorrow!"],
}
SUBJECTS = {
    "pt": ["Reunião de quinta", "Proposta revisada", "Fotos da viagem", "Artigo para revisão", "Orçamento",
           "Convite: aniversário", "Notícias", "Capítulo 3", "Contrato", "Relatório mensal", "Ideia para o projeto",
           "Livro que comentei", "Almoço?", "Documentos", "Planejamento 2015"],
    "it": ["Riunione", "Bozza dell'articolo", "Foto", "Seminario di venerdì", "Notizie"],
    "en": ["Meeting notes", "Draft paper", "Quick question", "Conference in May", "Catching up"],
}
BODY = {
    "pt": ["Segue em anexo a versão que conversamos.", "Achei ótimo, só mudaria o começo.",
           "Podemos falar amanhã de manhã?", "Lembrei de você quando li isso.", "Obrigado pela ajuda de ontem.",
           "Estou mandando os números atualizados.", "Fiquei pensando no que você disse sobre o projeto.",
           "Que tal marcarmos na semana que vem?", "Abraço grande e até breve."],
    "it": ["Ti allego la bozza.", "Ci sentiamo la settimana prossima.", "Grazie ancora per l'aiuto.",
           "Ho letto il tuo articolo, molto interessante."],
    "en": ["Attached is the latest version.", "Let me know what you think.", "Thanks again for your help.",
           "Great to hear from you."],
}
GROUPS = [  # title, source, from, to, who (archetypes), size, messages
    ("Família Prado", "whatsapp", 2013, 2026, ("familia",), 12, 1400),
    ("Turma Engenharia 96", "whatsapp", 2014, 2026, ("amigo", "conhecido"), 28, 900),
    ("Aurora — sócios", "whatsapp", 2012, 2016, ("socio", "equipe"), 7, 600),
    ("Vôlei de domingo", "whatsapp", 2017, 2026, ("amigo", "conhecido"), 16, 700),
    ("Laboratório de Redes", "telegram", 2016, 2022, ("academico",), 14, 400),
    ("Clube de leitura", "signal", 2020, 2026, ("amigo",), 10, 500),
    ("Condomínio Jardim", "whatsapp", 2019, 2026, ("conhecido", "prestador"), 40, 800),
    ("Ex-colleghi Milano", "whatsapp", 2015, 2024, ("academico",), 9, 250),
]
TOPICS = [  # label, archetypes it is common among, noise
    ("inteligência artificial", ("equipe", "socio", "academico", "conhecido"), 0),
    ("startups e investimento", ("socio", "equipe", "conhecido"), 0),
    ("pesquisa em redes", ("academico",), 0),
    ("família e filhos", ("familia", "amigo", "romance"), 0),
    ("viagens", ("amigo", "familia", "romance", "conhecido"), 0),
    ("música e shows", ("amigo", "conhecido"), 0),
    ("política brasileira", ("amigo", "familia", "conhecido"), 0),
    ("livros e escrita", ("amigo", "academico", "conhecido"), 0),
    ("contratos e impostos", ("prestador", "socio"), 0),
    ("saúde e corrida", ("amigo", "prestador", "familia"), 0),
    ("culinária italiana", ("academico", "amigo"), 0),
    ("combinar encontros", (), 1),
    ("saudações e parabéns", (), 1),
]


# What an English-speaking owner's demo says instead (HOME == "en").
EN = {
    "family": "Morgan",
    "companies": ["Example Bank", "Imaginary Books", "Fictional Telecom", "Model Clinic", "Test Insurance",
                  "Invented Store", "Demo Language School", "Example Realty"],
    "desk": ("Customer Service", "support"),
    "countries": {"Brasil": "Brazil", "Itália": "Italy", "Reino Unido": "United Kingdom", "EUA": "USA",
                  "Canadá": "Canada", "Irlanda": "Ireland"},
    "work": {"equipe": ("aurora.example", "Aurora Systems"), "socio": ("aurora.example", "Aurora Systems"),
             "academico": ("univ.example.edu", "Example University"),
             "prestador": ("consulting.example", "Example Consulting")},
    "titles": {"equipe": ["Developer", "Software engineer", "Product manager", "Designer", "Data analyst",
                          "Office assistant", "Intern"],
               "socio": ["Co-founder", "Chief operating officer", "CTO"],
               "academico": ["Associate professor", "Researcher", "PhD student", "Full professor", "Postdoc"],
               "prestador": ["Lawyer", "Accountant", "Doctor", "Coach", "Real estate agent", "Architect"],
               "amigo": ["Journalist", "Doctor", "Engineer", "Teacher", "Musician", "Entrepreneur", ""],
               "familia": ["", "Retired", "Architect", "Student"], "conhecido": ["", "", "Consultant", "Analyst", "Manager"]},
    "label": "Books",
    "order": "Your order was updated",
    "news": ("This week's news", "See our deals.", "Demo Deals"),
    "vcf": "contacts.vcf",
    "groups": [
        ("Morgan Family", "whatsapp", 2013, 2026, ("familia",), 12, 1400),
        ("Engineering Class of 96", "whatsapp", 2014, 2026, ("amigo", "conhecido"), 28, 900),
        ("Aurora — partners", "whatsapp", 2012, 2016, ("socio", "equipe"), 7, 600),
        ("Sunday volleyball", "whatsapp", 2017, 2026, ("amigo", "conhecido"), 16, 700),
        ("Networks Lab", "telegram", 2016, 2022, ("academico",), 14, 400),
        ("Book club", "signal", 2020, 2026, ("amigo",), 10, 500),
        ("Garden Building residents", "whatsapp", 2019, 2026, ("conhecido", "prestador"), 40, 800),
        ("Ex-colleghi Milano", "whatsapp", 2015, 2024, ("academico",), 9, 250),
    ],
    "topics": [
        ("artificial intelligence", ("equipe", "socio", "academico", "conhecido"), 0),
        ("startups and investment", ("socio", "equipe", "conhecido"), 0),
        ("networking research", ("academico",), 0),
        ("family and children", ("familia", "amigo", "romance"), 0),
        ("travel", ("amigo", "familia", "romance", "conhecido"), 0),
        ("music and concerts", ("amigo", "conhecido"), 0),
        ("politics", ("amigo", "familia", "conhecido"), 0),
        ("books and writing", ("amigo", "academico", "conhecido"), 0),
        ("contracts and taxes", ("prestador", "socio"), 0),
        ("health and running", ("amigo", "prestador", "familia"), 0),
        ("Italian cooking", ("academico", "amigo"), 0),
        ("making plans", (), 1),
        ("greetings and congratulations", (), 1),
    ],
    # His notes and address-book names for relatives, in his words (relations.owner_kin reads them).
    "said": {"familia": ({"familia": "atual"}, ["Sister, the younger one; lives in Lisbon since 2019.",
                                               "Cousin; we played football as kids.",
                                               "My sister in law; she lives in Boston.", ""]),
             "romance": ({"romance": "atual"}, ["Partner since 2015."]),
             "socio": ({"socio": "passado", "amigo": "atual"}, ["We founded Aurora together in 2010; I left in 2018."]),
             "amigo": ({"amigo": "atual"}, ["College friend.", "Best man at my wedding.", ""])},
    "kin_cards": {"f": ["Mom", "Grandma", "Aunt {first}", "Sis", "Sister in law {first}"],
                  "m": ["Dad", "Grandpa", "Uncle {first}", "Bro", "Brother in law {first}"]},
    # The line a mail client writes above a quoted reply, and its footer, in the writer's language.
    "quote": {"en": "On {day}, {name} <{email}> wrote:", "pt": "Em {day}, {name} <{email}> escreveu:",
              "it": "Il giorno {day} {name} <{email}> ha scritto:"},
    "footer": {"en": "Sent from my phone", "pt": "Enviado do meu celular", "it": "Inviato da iPhone"},
    "stories": {
        "familia": (
            "You have spoken almost every week for over two decades, across email in the early years and "
            "daily messages on WhatsApp and Signal more recently.\n\n"
            "Holiday plans, family milestones, and news from the shared family group chat run through the "
            "whole correspondence, alongside mutual help with travel and everyday logistics.\n\n"
            "The relationship remains very close and active today, with messages exchanged this month."
        ),
        "amigo": (
            "A close friendship that began during your college years and carried on across moves between "
            "cities, shared reading groups, and weekend sports.\n\n"
            "Over the years you traded book recommendations, recipe notes, and travel plans, resuming "
            "warmly whenever work kept both sides busy for a stretch.\n\n"
            "You remain in warm, regular contact today across messaging apps and occasional long emails."
        ),
        "socio": (
            "You founded Aurora together in 2008 and worked side by side through eight intense years of "
            "product launches, hiring, and client projects.\n\n"
            "After your exit from the company, the day-to-day operational threads gave way to personal "
            "catch-ups and advice on new ventures.\n\n"
            "The business partnership belongs to the past, while a steady friendship continues today."
        ),
        "academico": (
            "You met through university research seminars and collaborated on papers, reading lists, "
            "and workshop submissions over several years.\n\n"
            "Contact is occasional today, mostly around new publications and conference invitations."
        ),
        "equipe": (
            "Worked with you at Aurora on product deliveries, sprint schedules, and release reviews.\n\n"
            "Since that chapter ended, exchanges have been brief and cordial."
        ),
    },
    "campaign": ("Why I went back to writing letters", "https://blog.demo.example/back-to-letters",
                 "An essay on letters, attention and conversations that take time.", "End-of-year reunions"),
    "drafts": {
        "proximos": "Hi {first}! I wrote a piece on why I went back to writing letters and thought of our "
                    "conversations about it. I'd love to know what you think: {url}\n\nBest,\nAlex",
        "reconectar": "{first}, it's been a while! I thought of you the other day, of our years at {where}. I wrote "
                      "something I think you'll enjoy: {url}\n\nHow are you?\nAlex",
        "relevantes": "Hello {first}. I published an essay on letters and long conversations; from what we talked "
                      "about years ago, I thought it might interest you: {url}\n\nBest,\nAlex",
    },
    "college": "college",
    "subject": "Something I wrote",
    "group_draft": "Everyone, I wrote a piece on why I went back to writing letters. It's here for anyone who "
                   "wants to read it: {url}",
}


def ts_of(year: int, rnd: random.Random) -> int:
    start = datetime(year, 1, 1, tzinfo=timezone.utc).timestamp()
    end = min(datetime(year + 1, 1, 1, tzinfo=timezone.utc).timestamp(), NOW.timestamp())
    return int(rnd.uniform(start, max(start + 86400, end)))


def slug(text: str) -> str:
    from contacts.identity import norm_name

    return norm_name(text).replace(" ", ".")


def make_people(rnd: random.Random, n: int) -> list[dict]:
    plan = [("familia", 9), ("romance", 2), ("amigo", 24), ("socio", 4), ("equipe", 38), ("academico", 34),
            ("prestador", 26), ("org", 16)]
    scale = n / 600
    counts = [(a, max(1, round(c * scale))) for a, c in plan]
    counts.append(("conhecido", max(10, n - sum(c for _, c in counts))))
    people, used = [], set()
    for arch, count in counts:
        for _ in range(count):
            lang = HOME if arch in ("familia", "romance", "socio", "prestador") else \
                rnd.choices(MIX[HOME], [70, 18, 12] if arch == "academico" else [78, 10, 12])[0]
            while True:
                first = rnd.choice(FIRST[lang])
                family = "Prado" if HOME == "pt" else EN["family"]
                last = family if arch == "familia" and rnd.random() < 0.7 else rnd.choice(LAST[lang])
                if rnd.random() < 0.25 and lang == "pt":
                    last = f"{rnd.choice(LAST['pt'])} {last}"
                name = f"{first} {last}"
                if name not in used or rnd.random() < 0.02:  # a few homonyms on purpose
                    used.add(name)
                    break
            people.append({"arch": arch, "lang": lang, "name": name, "first": first, "last": last})
    for i, p in enumerate(people):
        p["i"] = i
        arch = p["arch"]
        y0 = {"familia": rnd.randint(1998, 2004), "romance": 2001 if i % 2 else 2013, "amigo": rnd.randint(1996, 2012),
              "socio": 2008, "equipe": rnd.randint(2008, 2016), "academico": rnd.randint(1998, 2012),
              "prestador": rnd.randint(2004, 2021), "org": rnd.randint(2005, 2018), "conhecido": rnd.randint(1996, 2025)}[arch]
        if arch == "familia":
            periods = [(y0, 2026, rnd.uniform(25, 70))]
        elif arch == "romance":
            periods = [(2013, 2026, 230)] if y0 == 2013 else [(2001, 2006, 150), (2007, 2010, 6), (2011, 2026, 2)]
        elif arch == "amigo":
            if rnd.random() < 0.55:
                periods = [(y0, 2026, rnd.uniform(8, 45))]
            else:
                end = rnd.randint(max(y0 + 3, 2008), 2020)
                periods = [(y0, end, rnd.uniform(25, 60)), (end + 1, 2026, rnd.uniform(0.5, 2.5))]
        elif arch == "socio":
            periods = [(2008, 2016, rnd.uniform(60, 100)), (2017, 2026, 18 if i % 4 == 0 else 3)]
        elif arch == "equipe":
            end = min(2026, y0 + rnd.randint(2, 7))
            periods = [(y0, end, rnd.uniform(20, 50))] + ([(end + 1, 2026, 1.5)] if rnd.random() < 0.3 else [])
        elif arch == "academico":
            end = min(2026, y0 + rnd.randint(2, 9))
            periods = [(y0, end, rnd.uniform(8, 35))] + ([(2019, 2026, 6)] if rnd.random() < 0.2 else [])
        elif arch == "prestador":
            periods = [(y0, min(2026, y0 + rnd.randint(1, 8)), rnd.uniform(2, 8))]
        elif arch == "org":
            periods = [(y0, 2026, rnd.uniform(6, 14))]
        else:
            periods = [(y0, min(2026, y0 + rnd.randint(0, 4)), rnd.uniform(1, 6))]
        p["periods"] = periods
        local = slug(p["name"])
        p["email"] = f"{local}@{rnd.choice(DOMAINS[p['lang']])}"
        work = WORK if HOME == "pt" else EN["work"]
        p["work_email"] = f"{slug(p['first'])}.{slug(p['last']).split('.')[-1]}@{work[arch][0]}" \
            if arch in work and rnd.random() < 0.6 else None
        p["old_email"] = f"{local.replace('.', '')}{rnd.randint(1, 99)}@{rnd.choice(OLD_DOMAINS)}" \
            if y0 < 2006 and rnd.random() < 0.5 else None
        if arch == "org":
            company = rnd.choice(["Banco Exemplo", "Livraria Imaginária", "Operadora Fictícia", "Clínica Modelo",
                                  "Seguradora Teste", "Loja Inventada", "Escola de Idiomas Demo", "Imobiliária Exemplo"]
                                 if HOME == "pt" else EN["companies"])
            desk, local = ("Atendimento", "atendimento") if HOME == "pt" else EN["desk"]
            p.update(name=f"{desk} {company}", first=desk, last=company, work_email=None, old_email=None,
                     email=f"{local}{i}@{slug(company).replace('.', '')}.example")
        p["emails"] = [e for e in (p["old_email"], p["work_email"], p["email"]) if e]
        country = {"pt": "55", "it": "39", "en": "44"}[p["lang"]]
        p["phone"] = f"+{country}{rnd.randint(11, 99)}9{rnd.randint(10000000, 99999999)}" \
            if arch not in ("org",) and (arch != "conhecido" or rnd.random() < 0.45) else None
        apps = set()
        if p["phone"]:
            apps.add("whatsapp")
            if rnd.random() < (0.5 if arch in ("amigo", "familia", "romance") else 0.15):
                apps.add("signal")
            if rnd.random() < 0.2:
                apps.add("telegram")
        p["apps"] = apps
        p["linkedin"] = f"{slug(p['name']).replace('.', '-')}-{rnd.randint(100, 999)}" \
            if arch in ("equipe", "socio", "academico", "conhecido", "amigo") and rnd.random() < 0.6 else None
        p["facebook"] = f"{slug(p['name'])}.{rnd.randint(1, 999)}" if arch != "org" and rnd.random() < 0.4 else None
        p["twitter"] = f"{slug(p['first'])}{slug(p['last']).split('.')[-1]}{rnd.randint(1, 99)}"[:15] \
            if arch in ("amigo", "conhecido", "academico", "equipe") and rnd.random() < 0.2 else None
        city, country_name = rnd.choice(CITY[p["lang"]])
        if HOME == "en":
            country_name = EN["countries"].get(country_name, country_name)
        p.update(city=city, country=country_name, title=rnd.choice((TITLES if HOME == "pt" else EN["titles"]).get(arch, [""])),
                 org=work.get(arch, ("", ""))[1] if arch in work else "",
                 birthday=f"{rnd.randint(1950, 1995)}-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}",
                 in_agenda=arch in ("familia", "romance", "amigo", "socio", "prestador") or rnd.random() < 0.3)
    return people


def channel_for(p: dict, year: int, rnd: random.Random) -> str:
    personal = p["arch"] in ("familia", "romance", "amigo")
    email = (1.0 if year < 2010 else 0.3 if year < 2015 else 0.08) if personal else (1.0 if year < 2016 else 0.6)
    options = [("email", email if p["arch"] != "org" else 1.0)]
    if "whatsapp" in p["apps"] and year >= 2011:
        options.append(("whatsapp", 2.5 if personal else 0.6))
    if "signal" in p["apps"] and year >= 2017:
        options.append(("signal", 1.2 if personal else 0.3))
    if "telegram" in p["apps"] and year >= 2015:
        options.append(("telegram", 0.5))
    if p["linkedin"] and year >= 2010 and not personal:
        options.append(("linkedin", 0.06))
    return rnd.choices([c for c, _ in options], [w for _, w in options])[0]


def write_raw(con, people: list[dict], rnd: random.Random) -> dict:
    from contacts import db
    from contacts.text import strip_quotes

    con.executescript(db.RAW_SCHEMA)
    con.executescript(db.RAW_INDEXES)
    con.executescript(db.CARD_SCHEMA)
    con.execute("CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER)")
    con.executemany("INSERT INTO label_kinds VALUES (?, ?, 0)",
                    [("Sent", "sent"), ("Inbox", "inbox"), ("Spam", "spam"), ("Drafts", "draft"),
                     ("Livros" if HOME == "pt" else EN["label"], None)])
    owner_name, owner_emails = OWNERS[HOME]
    con.executemany("INSERT INTO me(email, source, n_sent, confirmed) VALUES (?, 'seed', 0, 1)",
                    [(e,) for e in owner_emails])
    addr: dict[str, int] = {}

    def address(email: str) -> int:
        if email not in addr:
            addr[email] = con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)",
                                      (email, email.split("@")[1])).lastrowid
        return addr[email]

    messages, maddr, labels = [], [], []
    threads: dict[tuple, int] = {}
    chat_rows = []

    def thread(source: str, p: dict) -> tuple[int, int]:
        """(thread id, the other person's identity) of the one-to-one chat on `source`."""
        key = (source, p["i"])
        if key not in threads:
            kind, value = {"whatsapp": ("phone", p["phone"]), "signal": ("signal", p.get("signal")),
                           "telegram": ("telegram", p.get("telegram")), "linkedin": ("linkedin", p["linkedin"])}[source]
            cur = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, NULL, 0)",
                              (source, f"{source}-{p['i']}"))
            member = db.identity_id(con, kind, value)
            con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, member))
            threads[key] = (cur.lastrowid, member)
        return threads[key]

    for p in people:
        if "signal" in p["apps"]:
            p["signal"] = str(uuid.UUID(int=rnd.getrandbits(128)))
        if "telegram" in p["apps"]:
            p["telegram"] = str(rnd.randint(10**8, 10**9))
    msg_id = 0
    for p in people:
        lang = p["lang"]
        for y0, y1, rate in p["periods"]:
            for year in range(y0, min(y1, NOW.year) + 1):
                n_days = sum(1 for _ in range(int(rate * 3)) if rnd.random() < 1 / 3)
                for _ in range(n_days):
                    ts = ts_of(year, rnd)
                    channel = channel_for(p, year, rnd)
                    if channel == "email":
                        if p["old_email"] and year < 2008 and rnd.random() < 0.8:
                            email = p["old_email"]
                        elif p["work_email"] and year <= p["periods"][0][1] and rnd.random() < 0.7:
                            email = p["work_email"]
                        else:
                            email = p["email"]
                        thread_id = hashlib.sha1(f"{p['i']}{ts}".encode()).hexdigest()[:12]
                        n_msgs = 1 if p["arch"] == "org" else rnd.choice([1, 2, 2, 3])
                        first_mine = rnd.random() < 0.5 and p["arch"] != "org"
                        earlier = None   # (name, address, text) of the message answered
                        for k in range(n_msgs):
                            mine = first_mine ^ (k % 2 == 1)
                            if p["arch"] == "org" and rnd.random() < 0.06:
                                mine = True
                            msg_id += 1
                            body = " ".join(rnd.sample(BODY[lang], k=min(len(BODY[lang]), rnd.randint(1, 3))))
                            subject = ("Re: " if k else "") + (rnd.choice(SUBJECTS[lang]) if p["arch"] != "org"
                                                               else "Seu pedido foi atualizado" if HOME == "pt"
                                                               else EN["order"])
                            me_addr = owner_emails[1] if year < 2010 else owner_emails[0]
                            sender, rcpt = (me_addr, email) if mine else (email, me_addr)
                            if HOME == "pt":
                                messages.append((msg_id, f"g{msg_id}", thread_id, f"<{msg_id}@demo.example>",
                                                 ts + k * 5400, subject, body, body))
                            else:   # a mail client's footer and the quoted message answered, cut as on import
                                written = HOME if mine else lang
                                full = body + (f"\n\n{EN['footer'][written]}" if rnd.random() < 0.25 else "")
                                if earlier:
                                    day = datetime.fromtimestamp(ts + (k - 1) * 5400, timezone.utc)
                                    header = EN["quote"][written].format(day=day.strftime("%a, %d %b %Y at %H:%M"),
                                                                        name=earlier[0], email=earlier[1])
                                    full += f"\n\n{header}\n> {earlier[2]}"
                                messages.append((msg_id, f"g{msg_id}", thread_id, f"<{msg_id}@demo.example>",
                                                 ts + k * 5400, subject, full, strip_quotes(full)))
                            sname = owner_name if mine else (p["name"] if rnd.random() < 0.8 else p["name"].upper())
                            earlier = (owner_name if mine else p["name"], sender, body)
                            maddr.append((msg_id, address(sender), "from", sname))
                            maddr.append((msg_id, address(rcpt), "to", None if mine and rnd.random() < 0.3 else
                                          (p["name"] if mine else owner_name)))
                            labels.append((msg_id, "Sent" if mine else "Inbox"))
                    else:
                        t, member = thread(channel, p)
                        close = p["arch"] in ("familia", "romance", "amigo")
                        lines = rnd.randint(2, 14 if close else 5)
                        mine = rnd.random() < 0.5
                        for k in range(lines):
                            if rnd.random() < 0.45:
                                mine = not mine
                            kind = "text"
                            r = rnd.random()
                            if r < 0.03:
                                kind = "call"
                            elif r < 0.09:
                                kind = "media"
                            text = rnd.choice(CHAT[lang]) if kind == "text" else None
                            chat_rows.append((t, ts + k * 47, None if mine else member, int(mine), kind, text,
                                              int(kind == "media"), 0))
    con.executemany("INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, subject, body, body_new)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", messages)
    con.execute("UPDATE messages SET body_kind = 'plain', n_att = 0, size = LENGTH(body) + 400, internal_ts = ts")
    con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, ?)", maddr)
    con.executemany("INSERT INTO message_labels VALUES (?, ?)", labels)
    # Newsletters: bulk mail that must not count as anyone's relationship.
    news = []
    for k in range(400):
        msg_id += 1
        ts = ts_of(rnd.randint(2003, 2026), rnd)
        title, line, sender = ("Novidades da semana", "Confira as ofertas.", "Ofertas Demo") if HOME == "pt" \
            else EN["news"]
        news.append((msg_id, f"g{msg_id}", f"n{msg_id}", ts, title, line, "list.demo.example"))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)",
                    (msg_id, address("newsletter@ofertas.example"), sender))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (msg_id, address(owner_emails[0])))
    con.executemany("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, list_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    news)
    con.executemany("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", chat_rows)

    # Address book and the messengers' own contact lists.
    for p in people:
        if p["arch"] == "org":
            continue
        written = p["name"] if rnd.random() < 0.85 else f"{p['last']}, {p['first']}"
        if HOME == "en" and p["arch"] == "familia" and rnd.random() < 0.4:   # "Mom", "Uncle Peter"
            from contacts.identity import norm_name
            from contacts.relations import gender

            names = EN["kin_cards"][gender(norm_name(p["first"])) or "f"]
            written = rnd.choice(names).format(first=p["first"])
        phone = [("phone", p["phone"], "cell", p["phone"])] if p["phone"] else []
        if p["in_agenda"]:
            db.add_card(con, "agenda", "contatos.vcf" if HOME == "pt" else EN["vcf"],
                        [("email", e, "", e) for e in p["emails"]] + phone,
                        name=written, given=p["first"], family=p["last"], org=p["org"] or None,
                        title=p["title"] or None, birthday=p["birthday"] if rnd.random() < 0.5 else None,
                        city=p["city"], country=p["country"], categories="[]")
        if "whatsapp" in p["apps"]:
            db.add_card(con, "whatsapp", "ChatStorage.sqlite", phone,
                        name=p["name"] if p["in_agenda"] else "", nickname=p["first"])
        if p.get("signal"):
            db.add_card(con, "signal", "signal", [("signal", p["signal"], "", "")] + phone, name=p["name"])
        if p.get("telegram"):
            db.add_card(con, "telegram", "chats", [("telegram", p["telegram"], "", "")] + phone, name=p["name"])
        if p["linkedin"]:
            extra = [("email", p["email"], "linkedin", p["email"])] if rnd.random() < 0.3 else []
            # Some profiles carry a middle name the mailbox never shows: a match to review.
            shown = p["name"] if rnd.random() < 0.85 else f"{p['first']} {rnd.choice(LAST['pt'])} {p['last']}"
            db.add_card(con, "linkedin", "Connections.csv", [("linkedin", p["linkedin"], "", "")] + extra,
                        name=shown, org=p["org"] or None, title=p["title"] or None)
        for net in ("facebook", "twitter"):
            if p[net]:
                db.add_card(con, net, net, [(net, p[net], "", "")], name=p["name"])
    return {"messages": len(messages), "chat": len(chat_rows)}


def write_groups_and_social(con, people: list[dict], rnd: random.Random) -> None:
    from contacts import db

    for title, source, y0, y1, archs, size, n_msgs in (GROUPS if HOME == "pt" else EN["groups"]):
        pool = [p for p in people if p["arch"] in archs and (p["phone"] if source != "telegram" else p.get("telegram") or p["phone"])]
        members = rnd.sample(pool, min(size, len(pool)))
        if not members:
            continue
        cur = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, ?, 1)",
                          (source, f"g-{title}", title))
        ids = []
        for p in members:
            kind, value = ("signal", p["signal"]) if source == "signal" and p.get("signal") else \
                ("telegram", p["telegram"]) if source == "telegram" and p.get("telegram") else ("phone", p["phone"])
            ids.append(db.identity_id(con, kind, value))
        con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(cur.lastrowid, i) for i in set(ids)])
        rows = []
        for _ in range(n_msgs):
            mine = rnd.random() < 0.15
            rows.append((cur.lastrowid, ts_of(rnd.randint(y0, y1), rnd), None if mine else rnd.choice(ids), int(mine),
                         "text", rnd.choice(CHAT[HOME]), 0, rnd.randint(0, 3)))
        con.executemany("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    events = []
    for p in people:
        if p["facebook"]:
            iid = db.identity_id(con, "facebook", p["facebook"])
            events.append(("facebook", "friend", ts_of(rnd.randint(2008, 2014), rnd), iid, "mutual", 0, None))
            for _ in range(rnd.randint(0, 25)):
                kind = rnd.choice(["like", "like", "comment", "tag", "event"])
                events.append(("facebook", kind, ts_of(rnd.randint(2009, 2018), rnd), iid, rnd.choice(["in", "out"]), 0, None))
        if p["twitter"]:
            iid = db.identity_id(con, "twitter", p["twitter"])
            events.append(("twitter", "follow", ts_of(rnd.randint(2010, 2016), rnd), iid, "out", 0, None))
            for _ in range(rnd.randint(0, 15)):
                kind = rnd.choice(["mention", "reply", "retweet", "like"])
                events.append(("twitter", kind, ts_of(rnd.randint(2010, 2021), rnd), iid,
                               rnd.choice(["in", "out"]), int(rnd.random() < 0.1), None))
    con.executemany("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated, ext_ref)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)", events)
    db.set_meta(con, "imported_at:facebook", int(NOW.timestamp()) - 86400 * 2)
    db.set_meta(con, "imported_at:twitter", int(NOW.timestamp()) - 86400 * 2)
    for source in ("whatsapp", "signal", "telegram", "linkedin", "agenda"):
        db.set_meta(con, f"imported_at:{source}", int(NOW.timestamp()) - 86400 * rnd.randint(3, 40))
    db.set_meta(con, "ingested_at", int(NOW.timestamp()) - 86400 * 30)


def write_icq(con, people: list[dict], seed: int) -> int:
    """Invented classic-ICQ conversations from 2001-2003, using an independent RNG stream so
    earlier people/email/group draws stay deterministic."""
    from contacts import db

    icq_rnd = random.Random(seed ^ 0x1C92001)
    early = [p for p in people if p["arch"] != "org" and p["periods"][0][0] <= 2004]
    if len(early) < 4:
        early = [p for p in people if p["arch"] != "org"]
    target_n = min(len(early), max(4, min(14, round(len(people) * 12 / 160))))
    chosen = early[:target_n]
    if not chosen:
        return 0

    rows = []
    for idx, p in enumerate(chosen):
        uin = 78100200 + p["i"] * 137
        mail = p["old_email"] or p["email"]
        identities = [("icq", str(uin), "", "")]
        if mail:
            identities.append(("email", mail, "icq", ""))
        db.add_card(
            con, "icq", "contacts", identities,
            name=p["name"], given=p["first"], family=p["last"],
            nickname=p["first"].lower(), city=p["city"],
        )
        partner = db.identity_id(con, "icq", str(uin))
        cur = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('icq', ?, NULL, 0)",
            (str(uin),),
        )
        tid = cur.lastrowid
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, partner))
        lines_pool = ICQ_CHAT[p["lang"]]
        # Give the first contact a rich 2001-2003 history (>120 messages across months) for paging.
        n_sessions = 14 if idx == 0 else icq_rnd.randint(3, 6)
        for s_idx in range(n_sessions):
            year = 2001 + ((idx + s_idx) % 3)
            month = ((s_idx * 2 + idx) % 12) + 1
            day_num = icq_rnd.randint(1, 27)
            hour = icq_rnd.choice((0, 1, 22, 23))  # late-night dial-up hours
            base = int(datetime(year, month, day_num, hour, icq_rnd.randint(0, 45), tzinfo=timezone.utc).timestamp())
            n_lines = icq_rnd.randint(9, 12) if idx == 0 else icq_rnd.randint(4, 9)
            mine = icq_rnd.random() < 0.5
            for k in range(n_lines):
                if k > 0 and icq_rnd.random() < 0.55:
                    mine = not mine
                is_contact_share = idx == 0 and s_idx == 3 and k == n_lines - 1
                kind = "contact" if is_contact_share else "text"
                text = None if is_contact_share else lines_pool[(s_idx * 3 + k) % len(lines_pool)]
                rows.append((tid, base + k * icq_rnd.randint(25, 95), None if mine else partner, int(mine), kind, text))

    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    db.set_meta(con, "imported_at:icq", int(NOW.timestamp()) - 86400)
    return len(rows)


def rewind_day() -> str:
    """The date the Rewind scenes are written for: today on the UTC calendar (never before
    NOW), as YYYY-MM-DD. 29 February counts as the 28th, so the date exists in every year."""
    day = datetime.fromtimestamp(max(NOW.timestamp(), time.time()), timezone.utc).date()
    return day.replace(day=28).isoformat() if (day.month, day.day) == (2, 29) else day.isoformat()


REWIND_REUNIONS = (2012, 2015, 2019, 2023)   # the years someone comes back after a long silence


def rewind_cast(people: list[dict]) -> dict[str, list]:
    """Who plays what in the Rewind scenes, chosen by rule (no draw, so a test can ask again):
    - "today": three people of little contact who write around the demo day (`rewind_day`);
    - "birthday": three more who write around their own birthday, so another date has a story;
    - "reunions": (year, person) for each year of REWIND_REUNIONS, someone whose contact ended
      four to eight calendar years before (three to eight years of silence).
    Only people in the address book with a phone (the card joins their one-to-one chat to their
    mail), never a company, a partner, or the first acquaintances (the demo calls two of them
    "not a person")."""
    acquaintances = [p["i"] for p in people if p["arch"] == "conhecido"]
    pool = [p for p in people if p["phone"] and p["in_agenda"] and p["arch"] not in ("org", "romance")
            and p["i"] not in acquaintances[:4]]

    def expected_days(p: dict) -> float:
        return sum((min(y1, NOW.year) - y0 + 1) * rate for y0, y1, rate in p["periods"])

    quiet, dates = [], set()
    for p in pool:
        if expected_days(p) <= 20 and p["birthday"][5:] not in dates and len(quiet) < 6:
            quiet.append(p)
            dates.add(p["birthday"][5:])
    taken = {p["i"] for p in quiet}
    reunions = []
    for year in REWIND_REUNIONS:
        for p in pool:
            last = max(y1 for _, y1, _ in p["periods"])
            if p["i"] not in taken and year - 8 <= last <= year - 4 and expected_days(p) >= 8:
                reunions.append((year, p))
                taken.add(p["i"])
                break
    return {"today": quiet[:3], "birthday": quiet[3:], "reunions": reunions}


def write_rewind(con, people: list[dict], seed: int) -> int:
    """Invented one-to-one chats that give Rewind something to tell (see `rewind_cast`): a short
    exchange around the same date in six to nine earlier years, once already this year, and a
    few days of talk after years of silence. Only chat messages, for people and identities that
    exist, in the person's own chat when there is one; an independent RNG stream, so the
    earlier draws stay as they were."""
    from contacts import db

    rnd = random.Random(seed ^ 0x2E71D)
    cast = rewind_cast(people)
    live = max(NOW.timestamp(), time.time())
    today = datetime.strptime(rewind_day(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    rows = []

    def chat(p: dict) -> tuple[int, int]:
        member = db.identity_id(con, "phone", p["phone"])
        found = con.execute("SELECT id FROM chat_threads WHERE source = 'whatsapp' AND ext_id = ? AND is_group = 0",
                            (f"whatsapp-{p['i']}",)).fetchone()
        if found:
            return found[0], member
        cur = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', ?, NULL, 0)",
                          (f"whatsapp-{p['i']}",))
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, member))
        return cur.lastrowid, member

    def exchange(p: dict, noon: datetime, latest: float | None = None) -> None:
        """Their greeting between 12:00 and 13:30 UTC (the same day on most clocks), then the owner's answer."""
        thread, member = chat(p)
        theirs = noon.timestamp() + rnd.randint(0, 5400)
        mine = theirs + rnd.randint(120, 1200)
        if latest is not None:
            theirs, mine = min(theirs, latest - 300), min(mine, latest)
        rows.append((thread, int(theirs), member, 0, "text", rnd.choice(CHAT[p["lang"]]), 0, 0))
        rows.append((thread, int(mine), None, 1, "text", rnd.choice(CHAT[HOME]), 0, 0))

    def yearly(p: dict, month: int, day: int, before: int, drift: bool) -> None:
        for year in sorted(rnd.sample(range(before - 10, before), rnd.randint(6, 9))):
            noon = datetime(year, month, day, 12, tzinfo=timezone.utc)
            exchange(p, noon + timedelta(days=rnd.choice((-1, 0, 0, 1)) if drift else 0))

    for k, p in enumerate(cast["today"]):
        yearly(p, today.month, today.day, today.year, drift=k == 2)
    if cast["today"]:   # this year's too, for one of them: never later than ten minutes ago
        exchange(cast["today"][0], today.replace(hour=12), latest=live - 600)
    for k, p in enumerate(cast["birthday"]):
        month, day = int(p["birthday"][5:7]), int(p["birthday"][8:])
        yearly(p, month, day, today.year, drift=k == 2)
    for year, p in cast["reunions"]:
        thread, member = chat(p)
        first = datetime(year, rnd.randint(2, 11), rnd.randint(1, 20), rnd.randint(9, 20), tzinfo=timezone.utc)
        for d in range(rnd.randint(3, 5)):
            ts = (first + timedelta(days=d)).timestamp() + rnd.randint(0, 3600)
            mine = rnd.random() < 0.5
            for line in range(rnd.randint(3, 6)):
                rows.append((thread, int(ts) + line * rnd.randint(40, 200), None if mine else member, int(mine), "text",
                             rnd.choice(CHAT[HOME if mine else p["lang"]]), 0, 0))
                mine = not mine
    con.executemany("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def _write_demo_community(con, people: list[dict]) -> None:
    """Add an invented community living across a large WhatsApp group and a mailing list
    (without consuming draws from `rnd`):
    - one first-name-only 'Lívia' in the group + one 'Lívia Exemplo Tavares' on the list -> context.unique;
    - one first-name-only 'Bruno' in the group + two 'Bruno Exemplo ...' on the list -> candidates = 2."""
    from contacts import db

    if len(people) < 100:
        return
    non_org = [p for p in people if p["arch"] != "org"]
    shared_pool = [
        p for p in non_org
        if p["in_agenda"] and p["phone"] and p["email"] and slug(p["first"]) not in ("livia", "bruno")
    ]
    n_shared = min(24 if len(people) >= 400 else 18, len(shared_pool))
    if n_shared < 6:
        return
    shared = shared_pool[:n_shared]
    shared_ids = {p["i"] for p in shared}

    addr_cache: dict[str, int] = dict(con.execute("SELECT email, id FROM addresses"))

    def addr_id(email: str) -> int:
        if email not in addr_cache:
            cur = con.execute("INSERT OR IGNORE INTO addresses(email, domain) VALUES (?, ?)",
                              (email, email.split("@")[1]))
            addr_cache[email] = cur.lastrowid or con.execute(
                "SELECT id FROM addresses WHERE email = ?", (email,),
            ).fetchone()[0]
        return addr_cache[email]

    owner_name, owner_emails = OWNERS[HOME]
    me_email = owner_emails[0]
    me_aid = addr_id(me_email)
    next_msg = (con.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]) + 1
    base_ts = int(datetime(2025, 6, 15, 14, tzinfo=timezone.utc).timestamp())
    recent_ts = int(NOW.timestamp()) - 12 * 86400

    # A broad alumni/community bulletin list so the archive has realistic community population N.
    broad_mails = [p["email"] for p in non_org[:int(len(non_org) * 0.8)] if p.get("email")]
    sender_bul = addr_id("boletim-coord@listas.example")
    for chunk_idx in range(0, len(broad_mails), 45):
        chunk = broad_mails[chunk_idx:chunk_idx + 45]
        mid = next_msg
        next_msg += 1
        ts = base_ts + chunk_idx * 60
        subj = "Boletim anual da rede" if HOME == "pt" else "Annual network bulletin"
        body = "Resumo dos encontros do semestre." if HOME == "pt" else "Summary of this term's meetups."
        con.execute(
            "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject, list_id,"
            " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 500)",
            (mid, f"g{mid}", f"bul{mid}", f"<{mid}@listas.example>", ts, ts, subj,
             "<boletim-geral.listas.example>", body, body),
        )
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)",
                    (mid, sender_bul, "Coordenação Boletim" if HOME == "pt" else "Bulletin Team"))
        con.executemany("INSERT INTO message_addresses VALUES (?, ?, 'cc', NULL)",
                        [(mid, addr_id(e)) for e in [me_email, *chunk]])
        con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (mid,))

    # New invented people on the mailing list side (no phone numbers, so never merged with WhatsApp):
    list_only = [
        ("Lívia Exemplo Tavares", "livia.tavares@comunidade.example", "livia-exemplo-tavares"),
        ("Bruno Exemplo Costa", "bruno.costa@comunidade.example", "bruno-exemplo-costa"),
        ("Bruno Exemplo Nogueira", "bruno.nogueira@comunidade.example", None),
    ]
    for full_name, email, li_handle in list_only:
        aid = addr_id(email)
        # Personal exchange with the owner so `people.py` builds each as an active person.
        for k, mine in enumerate((False, True)):
            mid = next_msg
            next_msg += 1
            ts = base_ts + 86400 * (10 + k)
            subj = ("Re: " if k else "") + ("Encontro da comunidade" if HOME == "pt" else "Community meetup")
            body = "Combinado, nos vemos lá!" if HOME == "pt" else "Sounds great, see you there!"
            con.execute(
                "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject,"
                " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 420)",
                (mid, f"g{mid}", f"p-{slug(full_name)}", f"<{mid}@comunidade.example>", ts, ts, subj, body, body),
            )
            if mine:
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, me_aid, owner_name))
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, aid, full_name))
                con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (mid,))
            else:
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, aid, full_name))
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, me_aid, owner_name))
                con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (mid,))
        if li_handle:
            db.add_card(
                con, "linkedin", "Connections.csv",
                [("linkedin", li_handle, "", ""), ("email", email, "linkedin", email)],
                name=full_name,
                org="Instituto Exemplo" if HOME == "pt" else "Example Institute",
                title="Pesquisadora" if HOME == "pt" else "Researcher",
            )

    # Mailing list `comunidade-rede.listas.example`: the shared people + the 3 list-only people.
    list_name = "Comunidade de Redes" if HOME == "pt" else "Networks Community"
    list_id_hdr = f"{list_name} <comunidade-rede.listas.example>"
    list_addr = addr_id("comunidade-rede@listas.example")
    list_participants = [(p["name"], p["email"]) for p in shared] + [(n, e) for n, e, _ in list_only]
    for idx, (sender_name, sender_email) in enumerate(list_participants):
        mid = next_msg
        next_msg += 1
        ts = base_ts + idx * 7200
        subj = "Debate da semana na lista" if HOME == "pt" else "Weekly list discussion"
        body = "Ótimo ponto levantado no grupo." if HOME == "pt" else "Great point raised in the group."
        con.execute(
            "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject, list_id,"
            " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 480)",
            (mid, f"g{mid}", "th-comunidade-lista", f"<{mid}@comunidade.example>", ts, ts, subj,
             list_id_hdr, body, body),
        )
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)",
                    (mid, addr_id(sender_email), sender_name))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)",
                    (mid, list_addr, list_name))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'cc', ?)",
                    (mid, me_aid, owner_name))
        con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (mid,))

    # Large WhatsApp group chat G (> MAX_GROUP when the demo is full size, scaled when small):
    # shared people + extra phone-only members + first-name-only "Lívia" and "Bruno".
    extra_pool = [
        p for p in non_org
        if p["phone"] and p["i"] not in shared_ids and slug(p["first"]) not in ("livia", "bruno")
    ]
    target_g = 66 if len(people) >= 400 else max(n_shared + 2, min(22, int(n_shared * len(broad_mails) / (5.8 * len(list_participants)))))
    n_extra = max(0, target_g - n_shared - 2)
    extra_members = extra_pool[:n_extra]

    livia_phone = "+5511998760201" if HOME == "pt" else "+447700900201"
    bruno_phone = "+5511998760202" if HOME == "pt" else "+447700900202"
    livia_iid = db.identity_id(con, "phone", livia_phone)
    bruno_iid = db.identity_id(con, "phone", bruno_phone)
    db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", livia_phone, "cell", livia_phone)],
                name="", nickname="Lívia")
    db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", bruno_phone, "cell", bruno_phone)],
                name="", nickname="Bruno")

    g_title = "Comunidade de Redes" if HOME == "pt" else "Networks Community"

    # Rewritten Google-Groups-style list posts ("X via Group" from the list address + Reply-To of the person),
    # by members who NEVER exchanged personal messages with the owner and have NO contact cards -> layer `so_listas`.
    via_only = (
        [
            ("Natália Exemplo Prado", "natalia.prado@comunidade.example"),
            ("Ana Silva", "ana.silva@comunidade.example"),
            ("Diego Exemplo Zamith", "diego.zamith@comunidade.example"),
        ]
        if HOME == "pt"
        else [
            ("Hannah Foster Clarke", "hannah.clarke@comunidade.example"),
            ("Jessica Wilson", "jessica.wilson@comunidade.example"),
            ("Simon Exemplo Brown", "simon.brown@comunidade.example"),
        ]
    )
    for v_idx, (v_name, v_email) in enumerate(via_only):
        mid = next_msg
        next_msg += 1
        ts = base_ts + (len(list_participants) + v_idx) * 7200
        subj = "Relato da oficina na lista" if HOME == "pt" else "Workshop notes on the list"
        body = "Segue o resumo do que discutimos ontem." if HOME == "pt" else "Here is the summary of yesterday's discussion."
        con.execute(
            "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject, list_id,"
            " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 460)",
            (mid, f"g{mid}", "th-comunidade-lista", f"<{mid}@comunidade.example>", ts, ts, subj,
             list_id_hdr, body, body),
        )
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)",
                    (mid, list_addr, f"{v_name} via {g_title}"))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'reply_to', NULL)",
                    (mid, addr_id(v_email)))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)",
                    (mid, list_addr, g_title))
        con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (mid,))

    # Preserve `bruno.nogueira@comunidade.example`'s identity id before allocating new community identities,
    # so every pre-existing person keeps the exact same deterministic uid.
    db.identity_id(con, "email", "bruno.nogueira@comunidade.example")
    natalia_phone = "+5511998760203" if HOME == "pt" else "+447700900203"
    ana_phone = "+5511998760204" if HOME == "pt" else "+447700900204"
    natalia_iid = db.identity_id(con, "phone", natalia_phone)
    ana_iid = db.identity_id(con, "phone", ana_phone)
    db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", natalia_phone, "cell", natalia_phone)],
                name="", nickname="Natália" if HOME == "pt" else "Hannah")
    db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", ana_phone, "cell", ana_phone)],
                name="", nickname="Ana Silva" if HOME == "pt" else "Jessica Wilson")

    cur_g = con.execute(
        "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 'g-comunidade-redes', ?, 1)",
        (g_title,),
    )
    gid = cur_g.lastrowid
    g_member_ids = {livia_iid, bruno_iid, natalia_iid, ana_iid}
    for p in shared + extra_members:
        g_member_ids.add(db.identity_id(con, "phone", p["phone"]))
    con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(gid, i) for i in sorted(g_member_ids)])
    g_msgs = [
        (gid, recent_ts + k * 600, livia_iid if k % 3 == 0 else (bruno_iid if k % 3 == 1 else None),
         1 if k % 3 == 2 else 0, "text", CHAT[HOME][k % len(CHAT[HOME])], 0, 0)
        for k in range(18)
    ]
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        g_msgs,
    )

    # Short 1-on-1 WhatsApp chats for the WhatsApp group profiles so they have closeness > 0 in Review
    # (the corresponding list-only e-mail members never exchanged 1-on-1 messages and stay at closeness 0).
    for tag, iid in (("livia", livia_iid), ("bruno", bruno_iid), ("natalia", natalia_iid), ("ana", ana_iid)):
        cur_dm = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', ?, NULL, 0)",
            (f"wa-ctx-{tag}",),
        )
        tid = cur_dm.lastrowid
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid))
        dm_msgs = [
            (tid, recent_ts + k * 1800, None if k % 2 else iid, k % 2, "text",
             CHAT[HOME][k % len(CHAT[HOME])], 0, 0)
            for k in range(8)
        ]
        con.executemany(
            "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            dm_msgs,
        )


def person_of(con, people: list[dict]) -> dict[int, tuple[int, str, int]]:
    """Invented person index -> (people.id, uid, anchor identity) after the real people build."""
    out = {}
    for p in people:
        row = con.execute(
            "SELECT pi.person_id, pe.uid FROM identities i JOIN person_identities pi ON pi.identity_id = i.id"
            " JOIN people pe ON pe.id = pi.person_id WHERE i.kind = 'email' AND i.value = ?", (p["email"],)
        ).fetchone()
        if row:
            anchor = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (row[0],)).fetchone()[0]
            out[p["i"]] = (row[0], row[1], anchor)
    return out


def write_understanding(con, people: list[dict], index: dict, rnd: random.Random) -> None:
    from contacts import classify, tags

    ranked = [r[0] for r in con.execute("SELECT person_id FROM closeness ORDER BY MAX(today, peak * 0.6) DESC LIMIT 300")]
    by_pid = {index[p["i"]][0]: p for p in people if p["i"] in index}
    tags._schema(con)
    rows = []
    base = {"familia": {"familia": 0.93}, "romance": {"romance": 0.9}, "socio": {"socio": 0.88, "equipe": 0.3},
            "equipe": {"equipe": 0.8}, "academico": {"academico": 0.85}, "prestador": {"prestador": 0.82}}
    for pid in ranked:
        p = by_pid.get(pid)
        if not p:
            continue
        anchor = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (pid,)).fetchone()[0]
        last_year = max(y for _, y, rate in p["periods"] if rate >= 3) if any(r >= 3 for *_, r in p["periods"]) else 2000
        for tag in ("familia", "socio", "romance", "academico", "prestador", "equipe"):
            prob = base.get(p["arch"], {}).get(tag, 0.04)
            prob = min(0.99, max(0.01, prob + rnd.uniform(-0.12, 0.08)))
            if rnd.random() < 0.025:
                prob = rnd.uniform(0.38, 0.62)  # the model is unsure: goes to the review queue
            current = None if prob < 0.5 else (0.85 if last_year >= 2024 else 0.12)
            rows.append((anchor, tag, round(prob, 3), current, "qwen3.8:latest", "demo", int(time.time())))
    con.executemany("INSERT OR REPLACE INTO person_tags VALUES (?, ?, ?, ?, ?, ?, ?)", rows)

    classify.ensure_schema(con)
    said = {"familia": ({"familia": "atual"}, ["Irmã mais nova; mora em Lisboa desde 2019.", "Primo; jogamos bola juntos na infância.", ""]),
            "romance": ({"romance": "atual"}, ["Companheira desde 2015."]),
            "socio": ({"socio": "passado", "amigo": "atual"}, ["Fundamos a Aurora juntos em 2010; saí em 2018."]),
            "amigo": ({"amigo": "atual"}, ["Amigo da faculdade.", "Padrinho do meu casamento.", ""])} \
        if HOME == "pt" else EN["said"]
    done = 0
    for pid in ranked[:60]:
        p = by_pid.get(pid)
        if not p or p["arch"] not in said or rnd.random() < 0.4:
            continue
        roles, notes = said[p["arch"]]
        if p["arch"] == "romance" and p["periods"][0][0] < 2010:
            roles = {"romance": "passado", "amigo": "atual"}
        anchor = index[p["i"]][2]
        con.execute("INSERT OR REPLACE INTO profile_overrides(anchor, relation, roles, note) VALUES (?, ?, ?, ?)",
                    (anchor, next(iter(roles)), json.dumps(roles), rnd.choice(notes) or None))
        done += 1
    for p in [p for p in people if p["arch"] == "conhecido" and p["i"] in index][:2]:  # "not a person"
        con.execute("INSERT OR REPLACE INTO profile_overrides(anchor, relation, roles) VALUES (?, 'nao_pessoa', ?)",
                    (index[p["i"]][2], json.dumps({"nao_pessoa": "atual"})))
    con.executescript("CREATE TABLE IF NOT EXISTS person_org (anchor INTEGER PRIMARY KEY, p REAL NOT NULL,"
                      " model TEXT NOT NULL, created_at INTEGER)")
    for p in people:
        if p["i"] in index:
            prob = 0.93 if p["arch"] == "org" else round(rnd.uniform(0.01, 0.2), 3)
            con.execute("INSERT OR REPLACE INTO person_org VALUES (?, ?, 'gemma4:26b-a4b-it-q8_0', ?)",
                        (index[p["i"]][2], prob, int(time.time())))
    con.commit()
    import contextlib
    import io

    from contacts import closeness

    with contextlib.redirect_stdout(io.StringIO()):
        closeness.build(con)  # organisations and "not a person" leave the ranking, as after `contacts orgs`


def write_optional(con, people: list[dict], index: dict, rnd: random.Random) -> list[str]:
    """Tables of the modules written alongside this one, through their own schemas when present."""
    import importlib

    from contacts import db

    def module(name):
        try:
            return importlib.import_module(f"contacts.{name}")
        except Exception:
            return None

    filled = []
    now = int(NOW.timestamp())
    if (m := module("interactions")) and hasattr(m, "build"):
        m.build(con, quiet=True)
        filled.append("interactions")
    if (m := module("deliverability")) and hasattr(m, "SCHEMA"):
        con.executescript(m.SCHEMA)
        rows = []
        for p in people:
            for k, email in enumerate(p["emails"]):
                last_in = con.execute(
                    "SELECT MAX(m.ts) FROM addresses a JOIN message_addresses x ON x.address_id = a.id AND x.role = 'from'"
                    " JOIN messages m ON m.id = x.message_id WHERE a.email = ?", (email,)).fetchone()[0]
                if any(d in email for d in OLD_DOMAINS):
                    status, rule = ("dead", "no_domain") if rnd.random() < 0.6 else ("dead", "bounce")
                elif last_in and last_in > now - 3 * 365 * 86400:
                    status, rule = "active", "inbound"
                elif k < len(p["emails"]) - 1:
                    status, rule = "stale", "superseded"
                elif last_in:
                    status, rule = ("valid", "ok") if rnd.random() < 0.8 else ("stale", "purge")
                else:
                    status, rule = "unknown", "no_history"
                rows.append((email, status, rule, m.RULES.get(rule, rule), last_in, None, None, now))
        con.executemany("INSERT OR REPLACE INTO email_status VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        # Mark one imported contact without direct messages (`so_contatos`) as kept by the owner
        # (confirmed email + personal note, with no role or kin word so derived tables stay unchanged).
        kept_email = (
            "marina.vasconcelos@instituto.example"
            if HOME == "pt"
            else "marina.crawford@institute.example"
        )
        kept_note = (
            "Conhecemos no simpósio de redes."
            if HOME == "pt"
            else "Met at the networks symposium."
        )
        kept_anchor = con.execute(
            "SELECT MIN(pi.identity_id) FROM identities i"
            " JOIN person_identities pi ON pi.identity_id = i.id"
            " WHERE i.kind = 'email' AND i.value = ?",
            (kept_email,),
        ).fetchone()
        if kept_anchor and kept_anchor[0] is not None:
            m.set_owner_verdict(con, kept_email, "ok")
            if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'profile_overrides'").fetchone():
                con.execute(
                    "INSERT INTO profile_overrides(anchor, note) VALUES (?, ?)"
                    " ON CONFLICT(anchor) DO UPDATE SET note = excluded.note",
                    (kept_anchor[0], kept_note),
                )
        filled.append("email_status")
    if (m := module("topics")) and hasattr(m, "ensure_schema"):
        m.ensure_schema(con)
        from contacts import embed

        blank = bytes(embed.DIM * 4)  # float32 centroids in the vector model's width
        db.set_meta(con, "topics_fit_space", embed.SPACE)  # fitted on today's model: `contacts topics` keeps them
        topics = TOPICS if HOME == "pt" else EN["topics"]
        for k, (label, _, noise) in enumerate(topics, start=1):
            con.execute("INSERT OR REPLACE INTO topic_clusters(id, label, size, centroid, sample_hash, is_noise, p_subject,"
                        " model, label_lang) VALUES (?, ?, ?, ?, 'demo', ?, ?, 'demo', ?)",
                        (k, label, rnd.randint(200, 4000), blank, noise, 0.2 if noise else 0.9, HOME))
        rows = []
        for p in people:
            if p["i"] not in index:
                continue
            fits = [k for k, (_, archs, noise) in enumerate(topics, start=1) if p["arch"] in archs and not noise]
            picked = rnd.sample(fits, min(len(fits), rnd.randint(1, 4))) if fits else []
            weights = sorted((rnd.random() for _ in picked), reverse=True)
            total = sum(weights) or 1
            rows += [(index[p["i"]][1], k, round(w / total, 3)) for k, w in zip(picked, weights)]
        con.executemany("INSERT OR REPLACE INTO person_topics VALUES (?, ?, ?)", rows)
        db.set_meta(con, "topics_built_at", now)
        if HOME != "pt":
            db.set_meta(con, "topics_label_lang", HOME)
        filled.append("topics")
    if (m := module("resolve")) and hasattr(m, "generate"):
        m.generate(con)  # rules only; the local judge is never called here
        _write_demo_merges(con)
        filled.append("match_candidates")
    if (m := module("campaigns")) and hasattr(m, "create"):
        write_campaigns(con, m, people, index, rnd)
        filled.append("campaigns")
    if (m := module("story")) and hasattr(m, "SCHEMA"):
        try:
            con.executescript(m.SCHEMA)
            cols = [r[1] for r in con.execute("PRAGMA table_info(person_story)")]
            texts = {
                "familia": (
                    "Vocês conversam quase toda semana há mais de duas décadas, primeiro por e-mail e ICQ "
                    "e, nos últimos anos, diariamente pelo WhatsApp e pelo Signal.\n\n"
                    "Almoços de domingo, viagens, aniversários e notícias do grupo da família atravessam "
                    "todo o histórico, com apoio mútuo em mudanças de casa e decisões do dia a dia.\n\n"
                    "A relação segue muito próxima e ativa hoje, com trocas recentes nesta semana."
                ),
                "amigo": (
                    "Amizade que começou nos tempos da faculdade e atravessou mudanças de cidade, grupos "
                    "de vôlei e clubes de leitura em comum.\n\n"
                    "Ao longo dos anos vocês dividiram dicas de livros, receitas e roteiros de viagem, "
                    "retomando a conversa com naturalidade mesmo depois de meses corridos no trabalho.\n\n"
                    "Hoje continuam próximos e em contato frequente pelos mensageiros e por e-mail."
                ),
                "socio": (
                    "Fundaram juntos a Aurora em 2008 e dividiram oito anos intensos de produto, entregas "
                    "e decisões de equipe.\n\n"
                    "Depois da saída da empresa, os fios diários de trabalho deram lugar a conversas "
                    "pessoais, almoços e troca de ideias sobre novos projetos.\n\n"
                    "A sociedade ficou no passado, mas a amizade segue firme hoje."
                ),
                "academico": (
                    "Colegas de pesquisa por vários anos, com seminários, revisões e artigos em comum.\n\n"
                    "O contato hoje é esporádico e cordial, ligado a novas publicações e eventos da área."
                ),
                "equipe": (
                    "Trabalhou com você na Aurora, com conversas focadas em entregas, prazos e produto.\n\n"
                    "Desde o fim daquele ciclo, o contato ficou raro."
                ),
            } if HOME == "pt" else EN["stories"]
            rows = []
            for p in people:
                if p["i"] in index and p["arch"] in texts and rnd.random() < 0.7:
                    values = {"uid": index[p["i"]][1], "text": texts[p["arch"]], "model": "gemma4:26b-a4b-it-q8_0",
                              "input_hash": "demo", "updated_at": now, "created_at": now, "language": HOME, "lang": HOME,
                              "flags": "[]"}
                    rows.append(tuple(values.get(c) for c in cols))
            con.executemany(f"INSERT OR REPLACE INTO person_story VALUES ({', '.join('?' * len(cols))})", rows)
            filled.append("person_story")
        except sqlite3.Error as exc:
            from . import i18n

            print(i18n.t("  person_story não preenchida ({error})", error=type(exc).__name__))
    if (m := module("photos")) and hasattr(m, "PHOTOS_SCHEMA"):
        _write_demo_photos(con, m, now)
        filled.append("photos")
    con.commit()
    if (m := module("text_index")) and hasattr(m, "sync"):
        m.sync(con)
    return filled


_DEMO_PALETTES = (
    ((188, 92, 68), (242, 226, 206), (45, 62, 80)),
    ((34, 96, 108), (232, 168, 72), (240, 236, 225)),
    ((58, 70, 128), (226, 109, 92), (230, 235, 246)),
    ((68, 118, 92), (218, 174, 88), (242, 244, 238)),
    ((112, 62, 104), (230, 184, 86), (238, 228, 240)),
    ((44, 98, 168), (126, 188, 232), (245, 242, 235)),
    ((196, 138, 52), (42, 86, 68), (246, 240, 226)),
    ((52, 74, 94), (108, 192, 164), (236, 242, 244)),
)


def _encode_png_rgb(rgb) -> bytes:
    """Encode an `(H, W, 3)` uint8 numpy array as a standard PNG (stdlib `struct` + `zlib` only)."""
    import struct
    import zlib

    h, w, _ = rgb.shape
    # Prepend filter byte 0 (None) to each scanline.
    raw_lines = b"".join(b"\x00" + rgb[y].tobytes() for y in range(h))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw_lines, level=1)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _geometric_png(variant: int, palette_idx: int, size: int = 96) -> bytes:
    """Pure abstract geometric tile (shapes and colours only; never a face or silhouette)."""
    import numpy as np

    bg, c1, c2 = _DEMO_PALETTES[palette_idx % len(_DEMO_PALETTES)]
    lin = np.linspace(-1.0, 1.0, size, dtype=np.float32)
    y, x = np.meshgrid(lin, lin, indexing="ij")
    img = np.empty((size, size, 3), dtype=np.uint8)
    img[:] = bg

    kind = variant % 6
    if kind == 0:
        # Diagonal split + centered contrasting ring.
        img[x + y > 0.05] = c2
        r = np.hypot(x, y)
        img[(r >= 0.28) & (r <= 0.56)] = c1
    elif kind == 1:
        # Bauhaus quadrants + corner quarter-arc.
        img[(x > 0) & (y < 0)] = c2
        img[(x <= 0) & (y >= 0)] = c2
        r_corner = np.hypot(x + 1.0, y + 1.0)
        img[r_corner <= 1.35] = c1
    elif kind == 2:
        # Nested rotated diamonds.
        d = np.abs(x) + np.abs(y)
        img[d <= 0.78] = c1
        img[d <= 0.38] = c2
    elif kind == 3:
        # Diagonal bands + solid center disc.
        bands = np.mod((x + y + 2.0) * 2.5, 1.0) < 0.48
        img[bands] = c2
        img[np.hypot(x, y) <= 0.46] = c1
    elif kind == 4:
        # Overlapping off-center geometric circle and ring.
        img[np.hypot(x + 0.26, y - 0.22) <= 0.58] = c1
        r2 = np.hypot(x - 0.28, y + 0.26)
        img[(r2 >= 0.22) & (r2 <= 0.46)] = c2
    else:
        # Horizon band + rising semicircle.
        img[y > 0.16] = c2
        img[(np.hypot(x, y - 0.16) <= 0.54) & (y <= 0.16)] = c1
    return _encode_png_rgb(img)


def _write_demo_photos(con, photos_mod, now: int) -> None:
    """Attach generated geometric PNG tiles to ~55% of ranked people (and some unranked ones),
    leaving the rest on initials so every screen exercises both side by side."""
    from contacts import db

    dest = photos_mod.fotos_dir()
    ranked = con.execute(
        "SELECT p.id, p.in_agenda FROM people p LEFT JOIN closeness c ON c.person_id = p.id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa'"
        " ORDER BY c.today IS NULL, MAX(COALESCE(c.today, 0), COALESCE(c.peak, 0) * 0.6) DESC, p.id"
    ).fetchall()
    tile_cache: dict[tuple[int, int], tuple[str, str, int]] = {}

    def tile(v: int, pal: int) -> tuple[str, str, int]:
        key = (v % 6, pal % len(_DEMO_PALETTES))
        if key not in tile_cache:
            rel, sha, n_bytes, _ = photos_mod.store_bytes(_geometric_png(*key), dest)
            tile_cache[key] = (rel, sha, n_bytes)
        return tile_cache[key]

    rows: list[tuple[int, str, str, str, int, int]] = []
    for idx, (pid, in_agenda) in enumerate(ranked):
        # Deterministic ~55% mix: index 0 (#1 closest) gets a photo; index 1, 3, 6... stay initials.
        if idx % 5 in (1, 3):
            continue
        idents = con.execute(
            "SELECT i.id, i.kind FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " WHERE pi.person_id = ? ORDER BY i.id",
            (pid,),
        ).fetchall()
        if not idents:
            continue
        by_kind: dict[str, int] = {}
        for iid, ikind in idents:
            by_kind.setdefault(ikind, iid)
        if "linkedin" in by_kind and idx % 7 == 2:
            iid, src = by_kind["linkedin"], "linkedin"
        elif "twitter" in by_kind and idx % 9 == 4:
            iid, src = by_kind["twitter"], "twitter"
        elif "phone" in by_kind and (not in_agenda or idx % 3 == 1):
            iid, src = by_kind["phone"], "whatsapp"
        elif in_agenda and ("phone" in by_kind or "email" in by_kind):
            iid, src = by_kind.get("phone") or by_kind["email"], "agenda"
        else:
            iid, src = idents[0][0], "pasta"
        rel, sha, n_bytes = tile(idx, idx * 3 + 1)
        rows.append((iid, src, rel, sha, n_bytes, now - (idx % 90) * 86400))
        # Give a handful of people a second photo from another source to exercise `photo_sources`.
        if idx % 11 == 0 and "email" in by_kind and src != "pasta":
            rel2, sha2, nb2 = tile(idx + 3, idx + 5)
            rows.append((by_kind["email"], "pasta", rel2, sha2, nb2, now - 10 * 86400))

    db.reset(con, photos_mod.PHOTOS_TABLES, photos_mod.PHOTOS_SCHEMA)
    if rows:
        con.executemany(
            "INSERT INTO photos(identity_id, source, file, sha256, bytes, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
    photos_mod._prune_orphans(dest, {r[2] for r in rows})


def _write_demo_news(con, live_ts: int) -> dict[tuple[str, str], int]:
    """Simulate a fresh incremental delivery on top of the baseline demo archive so `#/news`
    always has both kinds of new people (first conversation vs imported contact), moved
    conversations across single and multiple channels, long-silence resumptions, and active
    groups. Returns `{(kind, value): first_seen}` for the newly arrived identities."""
    from contacts import db

    owner_name, owner_emails = OWNERS[HOME]
    me_email = owner_emails[0]
    addr_cache: dict[str, int] = dict(con.execute("SELECT email, id FROM addresses"))

    def addr_id(email: str) -> int:
        if email not in addr_cache:
            cur = con.execute("INSERT OR IGNORE INTO addresses(email, domain) VALUES (?, ?)",
                              (email, email.split("@")[1]))
            addr_cache[email] = cur.lastrowid or con.execute(
                "SELECT id FROM addresses WHERE email = ?", (email,),
            ).fetchone()[0]
        return addr_cache[email]

    me_aid = addr_id(me_email)
    next_mid = (con.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]) + 1
    lines = CHAT[HOME]
    bodies = BODY[HOME]
    subjects = SUBJECTS[HOME]

    def add_mail_exchange(email: str, name: str, base_ts: int, count: int, thr_tag: str) -> None:
        nonlocal next_mid
        aid = addr_id(email)
        subj_base = subjects[count % len(subjects)]
        for k in range(count):
            mine = (k % 2 == 1)
            mid = next_mid
            next_mid += 1
            ts = base_ts + k * 3600
            subj = ("Re: " if k else "") + subj_base
            body = bodies[(count + k) % len(bodies)]
            con.execute(
                "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject,"
                " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 420)",
                (mid, f"g{mid}", thr_tag, f"<{mid}@demo.example>", ts, ts, subj, body, body),
            )
            if mine:
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, me_aid, owner_name))
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, aid, name))
                con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (mid,))
            else:
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, aid, name))
                con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, me_aid, owner_name))
                con.execute("INSERT INTO message_labels VALUES (?, 'Inbox')", (mid,))

    arrivals: dict[tuple[str, str], int] = {}

    # 1. Two brand-new people whose very first conversation happened in the last few days.
    p1_name, p1_first, p1_phone = (
        ("Clara Monteiro", "Clara", "+5511998760301") if HOME == "pt"
        else ("Clara Bennett", "Clara", "+447700900301")
    )
    p1_ts = live_ts - 2 * 86400
    p1_iid = db.identity_id(con, "phone", p1_phone)
    db.add_card(con, "whatsapp", "ChatStorage.sqlite", [("phone", p1_phone, "cell", p1_phone)],
                name=p1_name, nickname=p1_first)
    t1 = con.execute(
        "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 'wa-news-clara', NULL, 0)"
    ).lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (t1, p1_iid))
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, 'text', ?, 0, 0)",
        [(t1, p1_ts + k * 900, None if k % 2 else p1_iid, k % 2, lines[k % len(lines)]) for k in range(7)],
    )
    arrivals[("phone", p1_phone)] = p1_ts

    p2_name, p2_email = (
        ("Tomás Silveira", "tomas.silveira@caixa.example") if HOME == "pt"
        else ("Thomas Fletcher", "thomas.fletcher@mail.example")
    )
    p2_ts = live_ts - 3 * 86400
    add_mail_exchange(p2_email, p2_name, p2_ts, 4, "th-news-tomas")
    arrivals[("email", p2_email)] = p2_ts

    # 2. Two brand-new imported contacts (LinkedIn connection & address book), no recent chats.
    p3_name, p3_slug, p3_email, p3_org, p3_title = (
        ("Marina Vasconcelos", "marina-vasconcelos-demo", "marina.vasconcelos@instituto.example",
         "Instituto Exemplo", "Pesquisadora")
        if HOME == "pt"
        else ("Marina Crawford", "marina-crawford-demo", "marina.crawford@institute.example",
              "Example Institute", "Researcher")
    )
    p3_ts = live_ts - 2 * 86400 + 3600
    db.add_card(
        con, "linkedin", "Connections.csv",
        [("linkedin", p3_slug, "", ""), ("email", p3_email, "linkedin", p3_email)],
        name=p3_name, org=p3_org, title=p3_title,
    )
    arrivals[("linkedin", p3_slug)] = p3_ts
    arrivals[("email", p3_email)] = p3_ts

    p4_name, p4_first, p4_last, p4_phone, p4_email = (
        ("Eduardo Queiroz", "Eduardo", "Queiroz", "+5521998760304", "eduardo.queiroz@correio.example")
        if HOME == "pt"
        else ("Edward Hughes", "Edward", "Hughes", "+447700900304", "edward.hughes@inbox.example")
    )
    p4_ts = live_ts - 86400
    db.add_card(
        con, "agenda", "contatos.vcf" if HOME == "pt" else EN["vcf"],
        [("phone", p4_phone, "cell", p4_phone), ("email", p4_email, "", p4_email)],
        name=p4_name, given=p4_first, family=p4_last, categories="[]",
    )
    arrivals[("phone", p4_phone)] = p4_ts
    arrivals[("email", p4_email)] = p4_ts

    # 3. Recent messages on 3 close existing people (first one across both WhatsApp and Email).
    top_existing = con.execute(
        "SELECT p.id, p.name,"
        " (SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        "  WHERE pi.person_id = p.id AND i.kind = 'email' ORDER BY i.id LIMIT 1) AS email,"
        " (SELECT t.id FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id"
        "  JOIN person_identities pi ON pi.identity_id = cm.identity_id"
        "  WHERE pi.person_id = p.id AND t.is_group = 0 AND t.source IN ('whatsapp', 'signal')"
        "  ORDER BY t.source != 'whatsapp', t.id LIMIT 1) AS tid"
        " FROM people p JOIN closeness c ON c.person_id = p.id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa'"
        " ORDER BY MAX(c.today, c.peak * 0.6) DESC, p.id LIMIT 6"
    ).fetchall()
    used_pids: set[int] = set()
    picked_close = [r for r in top_existing if r[2] or r[3]][:3]
    for idx, (pid, pname, pmail, tid) in enumerate(picked_close):
        used_pids.add(pid)
        base_t = live_ts - (idx + 1) * 43200
        if tid is not None:
            partner_iid = con.execute("SELECT identity_id FROM chat_members WHERE thread_id = ? LIMIT 1", (tid,)).fetchone()[0]
            n_m = 4 if idx == 0 else 5
            chat_base = base_t - 7200 if idx == 0 else base_t
            con.executemany(
                "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
                " VALUES (?, ?, ?, ?, 'text', ?, 0, 0)",
                [(tid, chat_base + k * 420, None if k % 2 else partner_iid, k % 2, lines[(idx + k) % len(lines)])
                 for k in range(n_m)],
            )
        if pmail and (idx == 0 or tid is None):
            add_mail_exchange(pmail, pname, base_t, 2 if idx == 0 else 3, f"th-news-close-{pid}")

    # 4. Two old friends silent for >= 3 years who just resumed contact.
    silent_cutoff = min(int(NOW.timestamp()), live_ts) - 3 * 365 * 86400
    silent_rows = con.execute(
        "SELECT p.id, p.name,"
        " MAX(COALESCE(p.last_ts, 0), COALESCE(p.chat_last_ts, 0)) AS last_any,"
        " (SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        "  WHERE pi.person_id = p.id AND i.kind = 'email' ORDER BY i.id LIMIT 1) AS email,"
        " (SELECT t.id FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id"
        "  JOIN person_identities pi ON pi.identity_id = cm.identity_id"
        "  WHERE pi.person_id = p.id AND t.is_group = 0 ORDER BY t.id LIMIT 1) AS tid"
        " FROM people p JOIN closeness c ON c.person_id = p.id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND c.peak BETWEEN 8 AND 24"
        "   AND MAX(COALESCE(p.last_ts, 0), COALESCE(p.chat_last_ts, 0)) BETWEEN 800000000 AND ?"
        " ORDER BY c.peak ASC, p.id LIMIT 6",
        (silent_cutoff,),
    ).fetchall()
    picked_silent = [r for r in silent_rows if r[0] not in used_pids and (r[3] or r[4])][:2]
    for s_idx, (pid, pname, _last_any, pmail, tid) in enumerate(picked_silent):
        base_t = live_ts - (2 + s_idx) * 86400
        if tid is not None:
            partner_iid = con.execute("SELECT identity_id FROM chat_members WHERE thread_id = ? LIMIT 1", (tid,)).fetchone()[0]
            con.executemany(
                "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
                " VALUES (?, ?, ?, ?, 'text', ?, 0, 0)",
                [(tid, base_t + k * 600, None if k % 2 else partner_iid, k % 2, lines[(5 + k) % len(lines)])
                 for k in range(4)],
            )
        elif pmail:
            add_mail_exchange(pmail, pname, base_t, 3, f"th-news-silent-{pid}")

    # 5. Two existing group chats with fresh messages (shown in the collapsed groups row).
    grp_rows = con.execute(
        "SELECT id FROM chat_threads WHERE is_group = 1 AND title IS NOT NULL ORDER BY id LIMIT 2"
    ).fetchall()
    for g_idx, (gid,) in enumerate(grp_rows):
        members = [r[0] for r in con.execute("SELECT identity_id FROM chat_members WHERE thread_id = ? ORDER BY identity_id", (gid,))]
        if not members:
            continue
        base_t = live_ts - (g_idx + 1) * 54000
        con.executemany(
            "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, ?, ?, ?, 'text', ?, 0, 0)",
            [(gid, base_t + k * 500, None if k % 4 == 3 else members[k % len(members)],
              1 if k % 4 == 3 else 0, lines[(g_idx * 3 + k) % len(lines)])
             for k in range(9)],
        )

    for src_key in ("whatsapp", "linkedin", "agenda"):
        db.set_meta(con, f"imported_at:{src_key}", live_ts - 3600)
    return arrivals


def _write_demo_merges(con) -> None:
    """Add two realistic invented merges for `#/review/merged`:
    (1) a close person whose new WhatsApp-only phone (profile nickname = full name, no saved card)
        was joined by the judge, with sequential chats and one shared group;
    (2) a person mistakenly joined by name to a company desk address (`orgs_left_out`)."""
    from contacts import db

    now_ts = int(NOW.timestamp())
    target = con.execute(
        """
        SELECT p.id, p.uid, p.name,
               MAX(COALESCE(p.last_ts, 0), COALESCE(p.chat_last_ts, 0)) AS side_last,
               (SELECT t.id FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id
                JOIN person_identities pi ON pi.identity_id = cm.identity_id
                WHERE pi.person_id = p.id AND t.is_group = 1 AND t.source = 'whatsapp' AND t.title IS NOT NULL
                ORDER BY t.id LIMIT 1) AS grp_id,
               EXISTS (SELECT 1 FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id
                       JOIN person_identities pi ON pi.identity_id = cm.identity_id
                       WHERE pi.person_id = p.id AND t.is_group = 0 AND t.source = 'whatsapp') AS has_wa
        FROM people p JOIN closeness c ON c.person_id = p.id
        WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.in_agenda = 1
        ORDER BY (has_wa = 1 AND side_last > 0 AND side_last < ? - 180 * 86400 AND grp_id IS NOT NULL
                  AND MAX(c.today, c.peak * 0.6) >= 16) DESC,
                 (has_wa = 1 AND grp_id IS NOT NULL) DESC,
                 MAX(c.today, c.peak * 0.6) DESC
        LIMIT 1
        """,
        (now_ts,),
    ).fetchone()
    if target and target[3] and target[4]:
        pid, uid, pname, wa_last, grp_id, _ = target
        side_a_ids = sorted(r[0] for r in con.execute(
            "SELECT identity_id FROM person_identities WHERE person_id = ?", (pid,)
        ))
        new_phone = "+5511998760101" if HOME == "pt" else "+447700900101"
        ib = db.identity_id(con, "phone", new_phone)
        ia = side_a_ids[0]
        con.execute("INSERT OR IGNORE INTO person_identities VALUES (?, ?)", (pid, ib))
        cid = db.add_card(
            con, "whatsapp", "ChatStorage.sqlite",
            [("phone", new_phone, "cell", new_phone)],
            name="", nickname=pname,
        )
        con.execute("INSERT OR IGNORE INTO person_cards VALUES (?, ?)", (pid, cid))
        con.execute("INSERT OR IGNORE INTO chat_members VALUES (?, ?)", (grp_id, ib))
        cur_t = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', ?, NULL, 0)",
            (f"whatsapp-new-{pid}",),
        )
        tid = cur_t.lastrowid
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, ib))
        start_ts = min(now_ts - 15 * 86400, wa_last + 45 * 86400)
        span = max(86400, (now_ts - 5 * 86400) - start_ts)
        sample_lines = CHAT[HOME]
        seq_msgs = [
            (tid, start_ts + int(span * k / 24), None if k % 2 else ib, k % 2, "text",
             sample_lines[k % len(sample_lines)], 0, 0)
            for k in range(24)
        ]
        con.executemany(
            "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            seq_msgs,
        )
        seq_no = (con.execute("SELECT COALESCE(MAX(seq), 0) FROM person_merges WHERE person_id = ?", (pid,)).fetchone()[0]) + 1
        a_lo, b_hi = (ia, ib) if ia < ib else (ib, ia)
        sa_json = json.dumps(side_a_ids if ia < ib else [ib])
        sb_json = json.dumps([ib] if ia < ib else side_a_ids)
        con.execute(
            "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
            " VALUES (?, ?, 'judge', ?, ?, ?, ?)",
            (pid, seq_no, a_lo, b_hi, sa_json, sb_json),
        )
        sources_pair = [["agenda", "email", "whatsapp"], ["whatsapp"]] if ia < ib else [["whatsapp"], ["agenda", "email", "whatsapp"]]
        feat = {
            "relation": "same",
            "names": "agree",
            "rarity": {"expected": 0.012, "carriers": 2, "class": "rare"},
            "name_source": ["profile", "saved"],
            "sources": sources_pair,
            "same_app": {"whatsapp": "sequence"},
            "mutual": 3,
            "mutual_expected": 0.25,
            "shared_groups": 1,
            "evidence": "name",
            "points": {"base": -2.0, "same_name": 2.0, "rare_name": 2.0, "sequence": 0.3, "mutual_some": 1.0, "same_group": -0.5},
        }
        con.execute(
            "INSERT OR REPLACE INTO match_candidates"
            "(uid_a, uid_b, ident_a, ident_b, features, prior, p_judge, model, input_hash, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, 0.94, 0.93, 'qwen3.8:latest', 'demo', 'auto', ?)",
            (uid, uid, a_lo, b_hi, json.dumps(feat), now_ts),
        )
        con.execute("UPDATE people SET n_phones = n_phones + 1, n_cards = n_cards + 1, merged_by = 'judge' WHERE id = ?", (pid,))
        con.execute("INSERT OR REPLACE INTO identity_seen(identity_id, first_seen) VALUES (?, NULL)", (ib,))

    other = con.execute(
        "SELECT p.id FROM people p JOIN closeness c ON c.person_id = p.id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.id != ? ORDER BY c.today DESC LIMIT 1",
        (target[0] if target else -1,),
    ).fetchone()
    if other:
        opid = other[0]
        oside_a = sorted(r[0] for r in con.execute(
            "SELECT identity_id FROM person_identities WHERE person_id = ?", (opid,)
        ))
        if oside_a:
            desk_mail = "atendimento@clinica-modelo.example" if HOME == "pt" else "support@model-clinic.example"
            desk_iid = db.identity_id(con, "email", desk_mail)
            con.execute("INSERT OR REPLACE INTO identity_seen(identity_id, first_seen) VALUES (?, NULL)", (desk_iid,))
            con.execute("INSERT OR IGNORE INTO addresses(email, domain) VALUES (?, ?)",
                        (desk_mail, desk_mail.split("@")[1]))
            con.execute("INSERT OR IGNORE INTO person_identities VALUES (?, ?)", (opid, desk_iid))
            oseq = (con.execute("SELECT COALESCE(MAX(seq), 0) FROM person_merges WHERE person_id = ?", (opid,)).fetchone()[0]) + 1
            oa, ob = (oside_a[0], desk_iid) if oside_a[0] < desk_iid else (desk_iid, oside_a[0])
            osa = json.dumps(oside_a if oside_a[0] < desk_iid else [desk_iid])
            osb = json.dumps([desk_iid] if oside_a[0] < desk_iid else oside_a)
            con.execute(
                "INSERT INTO person_merges(person_id, seq, evidence, ident_a, ident_b, side_a, side_b)"
                " VALUES (?, ?, 'name', ?, ?, ?, ?)",
                (opid, oseq, oa, ob, osa, osb),
            )


DRAFTS = {
    "proximos": "Oi, {first}! Escrevi um texto sobre por que voltei a escrever cartas e lembrei das nossas conversas "
                "sobre isso. Queria muito saber o que você acha. Está aqui: {url}\n\nUm abraço,\nAlex",
    "reconectar": "{first}, quanto tempo! Lembrei de você outro dia, dos anos da {where}. Escrevi um texto que "
                  "acho que vai te interessar: {url}\n\nComo você está?\nAlex",
    "relevantes": "Olá, {first}. Publiquei um ensaio sobre cartas e conversas longas; pelo que conversamos "
                  "anos atrás, achei que poderia te interessar: {url}\n\nAbraço,\nAlex",
}


def write_campaigns(con, campaigns, people: list[dict], index: dict, rnd: random.Random) -> None:
    """Two invented campaigns, filled the way `campaigns.suggest` fills them (no model involved)."""
    title, url, body, second = ("Por que voltei a escrever cartas", "https://blog.demo.example/voltar-as-cartas",
                                "Um ensaio sobre cartas, atenção e conversas que pedem tempo.",
                                "Reencontros de fim de ano") if HOME == "pt" else EN["campaign"]
    article = campaigns.create(con, title, "artigo", url=url, body=body, language=HOME)
    reconnect = campaigns.create(con, second, "reconectar", language=HOME)
    by_uid = {index[p["i"]][1]: p for p in people if p["i"] in index}
    ranked = con.execute("SELECT p.uid, c.today, c.peak FROM closeness c JOIN people p ON p.id = c.person_id"
                         " ORDER BY c.today DESC").fetchall()
    now = int(NOW.timestamp())
    rows = []
    close = [r for r in ranked if r[1] >= 20][:14]
    faded = [r for r in ranked if r[1] < 8 and r[2] >= 12][:18]
    weak = [r for r in ranked if r[1] < 8 and r[2] < 12
            and by_uid.get(r[0], {}).get("arch") in ("academico", "equipe", "conhecido")][:16]
    for tier, group in (("proximos", close), ("reconectar", faded), ("relevantes", weak)):
        for n, (uid, today, peak) in enumerate(group):
            p = by_uid.get(uid)
            if not p:
                continue
            channel, address = ("signal", p["phone"]) if p.get("signal") and tier == "proximos" and n % 3 == 0 \
                else ("email", p["email"])
            if HOME == "pt":
                reasons = {"proximos": [f"presente hoje (proximidade {today:.0f})", "falam de família e filhos"],
                           "reconectar": [f"muito próximos em {rnd.randint(2004, 2015)}", "o tema é de vocês: livros e escrita"],
                           "relevantes": ["tema forte: inteligência artificial", "laço fraco: e-mails em 2011"]}[tier]
            else:
                reasons = {"proximos": [f"close today (closeness {today:.0f})", "you talk about family and children"],
                           "reconectar": [f"very close in {rnd.randint(2004, 2015)}", "your theme: books and writing"],
                           "relevantes": ["strong theme: artificial intelligence", "weak tie: e-mails in 2011"]}[tier]
            status = "sugerido"
            if n in (0, 1) and tier == "proximos":
                status = "enviado"
            elif n == 2 and tier == "proximos":
                status = "respondeu"
            elif n == 3:
                status = "aprovado"
            elif n == 5:
                status = "pulado"
            drafts, college, subject = (DRAFTS, "faculdade", "Um texto que escrevi") if HOME == "pt" \
                else (EN["drafts"], EN["college"], EN["subject"])
            draft = drafts[tier].format(first=p["first"], url=url, where="Aurora" if p["arch"] in ("equipe", "socio")
                                        else college) if n % 4 != 3 or status != "sugerido" else None
            rows.append((article, uid, tier, round(0.9 - n * 0.03, 3), json.dumps(reasons, ensure_ascii=False),
                         channel, address, draft, status, now - n * 3600, subject if draft else None,
                         HOME, "gemma4:26b-a4b-it-q8_0" if draft else None))
    for n, (uid, today, peak) in enumerate(faded[:10]):
        p = by_uid.get(uid)
        if p:
            said = f"auge {peak:.0f} e hoje {today:.0f}" if HOME == "pt" else f"peak {peak:.0f} and today {today:.0f}"
            rows.append((reconnect, uid, "reconectar", round(0.8 - n * 0.04, 3),
                         json.dumps([said], ensure_ascii=False), "email", p["email"],
                         None, "sugerido", now, None, HOME, None))
    con.executemany(
        "INSERT OR REPLACE INTO campaign_people(campaign_id, uid, tier, score, reasons, channel, address, draft, status,"
        " updated_at, subject, language, draft_model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    sent = [(r[1], r[9], r[5], article) for r in rows if r[8] in ("enviado", "respondeu")]
    con.executemany("INSERT INTO contact_log(uid, ts, channel, campaign_id) VALUES (?, ?, ?, ?)", sent)
    con.commit()
    # Group chats, chosen by the real rules from the invented groups (no theme match here:
    # only groups that are mostly family or close friends can fit).
    try:
        from contacts import campaign_groups
    except ImportError:
        return
    campaign_groups.suggest_groups(con, article)
    for key, in con.execute("SELECT thread_key FROM campaign_groups WHERE campaign_id = ?", (article,)).fetchall():
        draft = f"Gente, escrevi um texto sobre por que voltei a escrever cartas. Fica aqui para quem quiser ler: {url}" \
            if HOME == "pt" else EN["group_draft"].format(url=url)
        con.execute("UPDATE campaign_groups SET draft = ? WHERE campaign_id = ? AND thread_key = ?",
                    (draft, article, key))
    con.commit()


def generate(out: Path, n_people: int = 600, seed: int = 7, quiet: bool = False,
             lang: str = "pt", showcase: bool = False, on_progress=None) -> dict:
    """Write an invented database at `out` (replacing it) and point the code at it. `lang` is the
    owner's language: "pt" (the default demo) or "en" (an English-speaking owner and archive, whose
    preferences are saved beside the database: language en, phones from GB). With `showcase=True`,
    builds the richer presentation profile (8-12 circles, top-40 stories, >=70% roles, >=12 companies,
    small review queue, and word search index); the default (`showcase=False`) stays byte-identical."""
    global HOME

    if lang not in OWNERS:
        raise ValueError(f"no demo in {lang!r}")
    if showcase:
        from .demo_showcase import SHOWCASE_PEOPLE, generate_showcase

        target_n = SHOWCASE_PEOPLE if n_people == 600 else n_people
        return generate_showcase(out, n_people=target_n, seed=seed, quiet=quiet, lang=lang, on_progress=on_progress)
    HOME = lang
    try:
        return _generate(out, n_people, seed, quiet)
    finally:
        HOME = "pt"


def generate_from_shape(out: Path, shape: dict, seed: int = 7, avoid=None, **kwargs) -> dict:
    """Build a synthetic archive at `out` strictly from a validated `shape.json` dict (and
    optional salted `avoid(str) -> bool` collision filter), with zero model calls."""
    from .demo_shape import generate_from_shape as _gen_shape

    return _gen_shape(out, shape, seed=seed, avoid=avoid, **kwargs)


def _generate(out: Path, n_people: int, seed: int, quiet: bool) -> dict:
    import contextlib
    import io

    from contacts import db, paths

    for suffix in ("", "-wal", "-shm"):
        Path(f"{out}{suffix}").unlink(missing_ok=True)
    paths.DB = db.DB = out  # db.py read the location at import time
    from contacts import settings

    # The demo's own preferences, always: a demo of another language built here before left its
    # own beside the database. `save` writes only what differs, so the default demo over a fresh
    # folder still leaves no preferences file.
    settings.save({"language": HOME, "default_region": REGION[HOME]})
    rnd = random.Random(seed)
    people = make_people(rnd, n_people)
    con = db.connect()
    counts = write_raw(con, people, rnd)
    write_groups_and_social(con, people, rnd)
    counts["chat"] += write_icq(con, people, seed)
    counts["chat"] += write_rewind(con, people, seed)
    con.commit()
    from contacts import identity

    identity._derive(con)
    con.close()

    from contacts import people as people_mod

    with contextlib.redirect_stdout(io.StringIO()) if quiet else contextlib.nullcontext():
        people_mod.build_people()
    if len(people) >= 100:
        con = db.connect()
        _write_demo_community(con, people)
        con.commit()
        identity._derive(con)
        con.close()
        with contextlib.redirect_stdout(io.StringIO()) if quiet else contextlib.nullcontext():
            people_mod.build_people()
    con = db.connect()
    index = person_of(con, people)
    write_understanding(con, people, index, rnd)
    live_ts = max(int(NOW.timestamp()), int(time.time()))
    con.execute("DELETE FROM identity_seen")
    con.execute("INSERT INTO identity_seen(identity_id, first_seen) SELECT id, NULL FROM identities")
    db.set_meta(con, db.SEEN_INIT_KEY, live_ts - 14 * 86400)
    arrivals = _write_demo_news(con, live_ts)
    con.commit()
    identity._derive(con)
    con.close()
    with contextlib.redirect_stdout(io.StringIO()) if quiet else contextlib.nullcontext():
        people_mod.build_people()
    con = db.connect()
    for (kind, value), arrived_ts in arrivals.items():
        iid = db.identity_id(con, kind, value)
        con.execute("INSERT OR REPLACE INTO identity_seen(identity_id, first_seen) VALUES (?, ?)", (iid, arrived_ts))
    con.commit()
    index = person_of(con, people)
    filled = write_optional(con, people, index, rnd)
    stats = {
        "people": con.execute("SELECT COUNT(*) FROM people WHERE is_me = 0").fetchone()[0],
        "ranked": con.execute("SELECT COUNT(*) FROM closeness").fetchone()[0],
        "emails": counts["messages"], "chat": counts["chat"], "optional": filled,
    }
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    return stats


def main() -> None:
    from . import i18n
    from .paths import DEMO_DB

    parser = argparse.ArgumentParser(description="gera a base de demonstração inventada")
    parser.add_argument("--people", type=int, default=600)
    parser.add_argument("--out", type=Path, default=DEMO_DB)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--lang", choices=sorted(OWNERS), default="pt", help="a língua do dono (pt ou en)")
    parser.add_argument("--showcase", action="store_true", help="monta o perfil vitrine para apresentação")
    args = parser.parse_args()
    started = time.monotonic()
    stats = generate(args.out.resolve(), args.people, args.seed, lang=args.lang, showcase=args.showcase)
    optional = ", ".join(stats["optional"]) or i18n.t("nenhuma")
    print(i18n.t(
        "Base de demonstração em {out}: {people} pessoas ({ranked} no ranking), "
        "{emails} e-mails, {chat} mensagens de chat; tabelas opcionais: {optional}; {seconds} s.",
        out=args.out, people=i18n.fmt_num(stats["people"]), ranked=i18n.fmt_num(stats["ranked"]),
        emails=i18n.fmt_num(stats["emails"]), chat=i18n.fmt_num(stats["chat"]), optional=optional,
        seconds=f"{time.monotonic() - started:.0f}",
    ))


if __name__ == "__main__":
    main()
