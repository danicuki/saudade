"""The main language of each exchange (contacts.languages): words and letters tell the
languages apart, legal notices and repeated footers are not read, each day of contact votes
so one long English text does not outweigh many short Portuguese notes, the recent years
decide when they have enough, thin evidence gives no row, one-to-one chats count and group
chats do not, and "Perguntar" finds people by it. Every name, address and message is made up."""

import shutil
import sqlite3
from collections import Counter
from datetime import datetime, timezone

import pytest

from contacts import db, identity, interactions, languages, people_query, settings, text
from contacts.languages import EN, IT, PT


def T(y, m, d, h=12, mi=0):
    return int(datetime(y, m, d, h, mi, tzinfo=timezone.utc).timestamp())


NOW = T(2026, 11, 20)

PT_NOTES = ["Oi, tudo bem? Você vem amanhã para o almoço?", "Obrigado pela ajuda, foi muito bom te ver ontem.",
            "Segue o arquivo que combinamos, depois me diz o que achou.", "Estou chegando agora, já te ligo.",
            "Que saudade! Quando você volta para casa?", "Não sei ainda, mas te aviso hoje."]
EN_NOTES = ["Thanks for the draft, I think it reads well.", "Could you send me the numbers by Friday?",
            "Great to hear from you, let me know when you are back.", "Sorry for the delay, we will talk next week.",
            "Hope all is well with you and the family."]
# A long English text pasted under a Portuguese line, with no mark of a quote or a forward.
LONG_EN = ("The committee has decided that all of the projects will be reviewed again in the spring, and the results "
           "will be shared with every team that took part in the program. We think this is the best way to make sure "
           "that the work is fair, and we hope that you will agree with us when you see the numbers, because they are "
           "much better than what we had last year and they show what the teams can do when they have the time.")
NOTICE = ("This message and any attachments are confidential and intended only for the named recipient. If you have "
          "received it in error, please tell the sender and delete it from your system.")
INVITATION = ("You have been invited to the following event. Join with the link or by phone, and let the organizer "
              "know if you can come. You are receiving this because you are an attendee of the event.")

ME, ANA, BIA, BEN, CAIO, DORA, ELI_PHONE, FIA_PHONE, GUS, LOJA, HUGO = range(1, 12)
IDS = {ME: ("email", "eu@exemplo.example"), ANA: ("email", "ana@acme.example"), BIA: ("email", "bia@banco.example"),
       BEN: ("email", "ben@mail.example"), CAIO: ("email", "caio@mail.example"), DORA: ("email", "dora@mail.example"),
       ELI_PHONE: ("phone", "+5511900000007"), FIA_PHONE: ("phone", "+390200000008"),
       GUS: ("email", "gus@mail.example"), LOJA: ("email", "contato@loja.example"),
       HUGO: ("email", "hugo@mail.example")}
# person id -> uid, name, is_me, kind, identities
PEOPLE = {1: ("pme0000000", "Eu Mesmo", 1, "pessoa", [ME]),
          2: ("pana000001", "Ana Souza", 0, "pessoa", [ANA]),
          3: ("pbia000001", "Bia Lima", 0, "pessoa", [BIA]),
          4: ("pben000001", "Ben Smith", 0, "pessoa", [BEN]),
          5: ("pcaio00001", "Caio Dias", 0, "pessoa", [CAIO]),
          6: ("pdora00001", "Dora Bragadin", 0, "pessoa", [DORA]),
          7: ("peli000001", "Eli Nunes", 0, "pessoa", [ELI_PHONE]),
          8: ("pfia000001", "Fia Rossi", 0, "pessoa", [FIA_PHONE]),
          9: ("pgus000001", "Gus Prado", 0, "pessoa", [GUS]),
          10: ("ploja00001", "Loja Exemplo", 0, "organizacao", [LOJA]),
          11: ("phugo00001", "Hugo Telles", 0, "pessoa", [HUGO])}
PID = {uid: pid for pid, (uid, *_) in PEOPLE.items()}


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

    def mail(who, ts, body, mine=False, subject="Assunto"):
        nonlocal mid
        mid += 1
        con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (mid, str(9000 + mid), f"t{mid}", ts, subject, body, body))
        sender, to = (ME, who) if mine else (who, ME)
        con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, NULL)", [(mid, sender, "from"), (mid, to, "to")])
        if mine:
            con.execute("INSERT INTO message_labels VALUES (?, 'Sent')", (mid,))

    # Ana: five short Portuguese days, and one day with a long English text under a Portuguese line.
    for n, note in enumerate(PT_NOTES[:5]):
        mail(ANA, T(2025, 2 + n, 3), note, mine=n % 2 == 1)
    mail(ANA, T(2026, 9, 1), "Olha isso que recebi hoje:\n\n" + LONG_EN)
    # Bia: every one of her mails carries the same English legal notice, and her calendar,
    # set in English, sends her invitations in English.
    for n, note in enumerate(PT_NOTES[:4]):
        mail(BIA, T(2026, 1 + n, 10), note + "\n\n" + NOTICE)
    for n in range(5):
        mail(BIA, T(2026, 6 + n, 2), INVITATION, subject=f"Invitation: Revisão {n} @ Wed Jun {n + 2}, 2026 10am - 11am "
                                                         "(BRT) (eu@exemplo.example)")
        mail(BIA, T(2026, 6 + n, 3), "Out of the office until Monday, I will answer when I am back.",
             subject="Automatic reply: Revisão")
    # Ben: English both ways.
    for n, note in enumerate(EN_NOTES[:4]):
        mail(BEN, T(2024 + n % 3, 3 + n, 5), note, mine=n % 2 == 0)
    # Caio: Portuguese years ago, English lately.
    for n, note in enumerate(PT_NOTES):
        mail(CAIO, T(2014 + n // 2, 2 + n, 7), note, mine=n % 2 == 0)
    for n, note in enumerate(EN_NOTES[:4]):
        mail(CAIO, T(2025, 3 + n, 8), note, mine=n % 2 == 1)
    # Gus: Portuguese years ago, only two English days lately: too few for the recent years to decide.
    for n, note in enumerate(PT_NOTES):
        mail(GUS, T(2012 + n // 2, 2 + n, 9), note, mine=n % 2 == 0)
    for n, note in enumerate(EN_NOTES[:2]):
        mail(GUS, T(2026, 5 + n, 9), note)
    # Hugo: one long conversation, all on one day.
    mail(HUGO, T(2025, 6, 6), " ".join(PT_NOTES))
    # Dora: two short messages.
    mail(DORA, T(2025, 5, 5), "Oi, tudo bem?")
    mail(DORA, T(2025, 5, 6), "Tudo ótimo, obrigado!", mine=True)
    # A shop, in English: an organisation, never a person in the answers.
    for n, note in enumerate(EN_NOTES[:4]):
        mail(LOJA, T(2026, 1 + n, 12), note)
    identity._derive(con)

    # Eli: Portuguese on WhatsApp, one to one; English with Fia in a group they share.
    con.executemany("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (?, ?, ?, ?, ?)",
                    [(1, "whatsapp", None, None, 0), (2, "whatsapp", "g1@g.us", "Grupo de leitura", 1)])
    con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(1, ELI_PHONE), (2, ELI_PHONE), (2, FIA_PHONE)])
    lines = [(0, "Oi! Tudo bem?"), (1, "Tudo ótimo, e você?"), (0, "Vamos almoçar amanhã?"), (1, "Pode ser, eu levo o bolo")]
    for day in range(4):
        for k, (mine, text) in enumerate(lines):
            con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (1, ?, ?, ?, 'text', ?)",
                        (T(2026, 1 + day, 15, 20, k), None if mine else ELI_PHONE, mine, text))
    for day in range(6):
        for k, (sender, text) in enumerate([(ELI_PHONE, "Thanks for the book, I think you will like it too"),
                                            (FIA_PHONE, "Grazie mille, ci vediamo domani sera alla libreria"),
                                            (None, "Great, see you all there and thanks again")]):
            con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (2, ?, ?, ?, 'text', ?)",
                        (T(2026, 2 + day, 20, 9, k), sender, int(sender is None), text))
    con.commit()
    return con


@pytest.fixture()
def con(tmp_path):
    c = build(tmp_path / "contacts.db")
    languages.build(c, quiet=True, now=NOW)
    yield c
    c.close()


def row(con, pid):
    return languages.of_person(con, pid)


# --- words ---------------------------------------------------------------------------


def test_words_and_letters_tell_the_languages_apart():
    assert languages.detect("oi, tudo bem? você vem amanhã? não esquece, beijos") == "pt"
    assert languages.detect("nao sei se voce vem, mas estou aqui") == "pt"        # typed without accents
    assert languages.detect("thanks for the talk, what are you working on these days?") == "en"
    assert languages.detect("ciao, grazie per tutto, sono molto contento anche io") == "it"
    assert languages.detect("hola, muchas gracias por todo, nos vemos mañana") == "es"
    assert languages.detect("merci pour tout, je suis très content, c'est vraiment bien avec vous") == "fr"
    assert languages.detect("danke für alles, ich bin sehr froh und wir sehen uns") == "de"
    # Letters only one language uses: "ã", "ção".
    assert languages.marks("a informação da reunião")[1][PT] == 2
    # Too short, or mixed: no language.
    assert languages.detect("ok") is None
    assert languages.detect("thanks, obrigado, valeu, you") is None
    # Links and addresses are not words: "exemplo.com.br" is not Portuguese.
    assert languages.marks("see https://exemplo.com.br and www.exemplo.com, write to ana@exemplo.com")[1][PT] == 0


def mail_marks(body: str, seen: Counter) -> tuple[int, list[int]]:
    """The marks of one more mail, with the paragraphs seen in more than BOILER_SEEN mails left out."""
    read = languages.read_mail(None, body) or [[0] * 7]
    seen.update({key for key, *_ in read[1:]})
    return languages.mail_marks(read, {key for key, n in seen.items() if n > languages.BOILER_SEEN})


def test_a_legal_notice_and_a_repeated_footer_are_not_read():
    seen = Counter()
    words, hits = mail_marks("Oi, tudo bem? Segue o arquivo.\n\n" + NOTICE, seen)
    assert hits[EN] == 0 and hits[PT] >= 2 and words < 10
    footer = "We are a small team that works with you and for you, all the time, here and there."
    body = "Oi, tudo bem? Segue o arquivo de novo.\n\n" + footer
    first = mail_marks(body, seen)
    mail_marks(body, seen)
    third = mail_marks(body, seen)
    assert first[1][EN] > first[1][PT]                 # the first times, it is read
    assert third[1][EN] == 0 and third[1][PT] == first[1][PT]   # then it is a footer
    # The first paragraph is what the sender came to say: repeated, it is still read.
    for _ in range(4):
        _, hits = mail_marks("Oi, tudo bem com você? Segue o arquivo de novo, obrigado.", seen)
    assert hits[PT] >= 4


DISCLAIMER = ("This email and any files transmitted with it are confidential and intended solely for the use of the "
              "individual or entity to whom they are addressed.")      # two notice cues only
TAGLINE = "Leo Teste | Gerente | Acme\nWe build the tools that help your team do more with less, every day of the year."
TEAMS = ("_" * 40 + "\nMicrosoft Teams meeting\nJoin on your computer, mobile app or room device\nClick here to join the "
         "meeting\nMeeting ID: {id}\nPasscode: {code}\nDownload Teams | Join on the web\nLearn More | Meeting options\n"
         + "_" * 40)
SHORT_PT = ["Segue o arquivo.", "Obrigado, abs!", "Tudo certo, valeu.", "Combinado, até amanhã.", "Segue em anexo.",
            "Beleza, obrigado."]


def test_a_repeated_footer_under_a_short_note_is_boilerplate_too():
    # The note is under BOILER_WORDS: the disclaimer or tagline after it still counts as seen.
    for footer in (DISCLAIMER, TAGLINE):
        seen, votes = Counter(), []
        for note in SHORT_PT:
            votes.append(languages.vote(mail_marks(f"{note}\n\nAbs,\nLeo\n\n{footer}", seen)[1]))
        assert votes[BOILER_SEEN:].count(EN) == 0, (footer[:20], votes)         # once seen, never read again
        assert votes.count(PT) > votes.count(EN), (footer[:20], votes)


BOILER_SEEN = languages.BOILER_SEEN


def test_meeting_invitations_and_client_footers_are_the_programs_not_the_person():
    seen = Counter()
    for n in range(4):     # a new passcode each time: never the same paragraph, still the program's
        _, hits = mail_marks("Oi pessoal, segue o convite.\n\n" + TEAMS.format(id=f"{n}23 456", code=f"x{n}k9q"),
                                       seen)
        assert hits[EN] == 0 and hits[PT] >= 2
    _, hits = mail_marks("Lia Teste is inviting you to a scheduled Zoom meeting.\n\nJoin Zoom Meeting\n"
                                   "https://zoom.us/j/123\n\nMeeting ID: 123 456\nPasscode: 9x8y", Counter())
    assert hits[EN] == 0
    for footer in ("Sent from Mail for Windows", "Sent from Outlook", "Enviado do Email para Windows"):
        _, hits = mail_marks("Ok, obrigado!\n\n" + footer, Counter())
        assert hits[EN] == 0, footer
        assert languages.detect(text.strip_quotes("Ok, obrigado!\n\n" + footer)) is None, footer
    machine = languages.MACHINE_SUBJECT.search
    assert machine("Canceled event: Sync @ Wed Mar 3, 2021 10am - 11am (BRT) (eu@exemplo.example)")
    assert machine("Canceled event with note: Sync @ Wed Mar 3, 2021 10am - 11am (BRT)")
    assert machine("Evento cancelado: Almoço @ qua 3 de mar de 2021 12:00 - 13:00 (BRT)")
    assert not machine("Evento cancelado: a festa da Ana")       # a person's own words


def test_brazilian_chat_typed_fast_never_votes_english():
    days = [["oi", "to chegando", "to no transito"], ["vc vem hj?", "to saindo agora", "beleza"],
            ["to em casa", "manda a foto", "kkkk"], ["to de boa", "to cansado hj"], ["valeu, to indo"]]
    for lines in days:
        hits = [0] * len(languages.LANGS)
        for line in lines:
            hits = [a + b for a, b in zip(hits, languages.marks(line)[1])]
        assert languages.vote(hits) != EN, lines
    assert languages.detect("I want to go to the beach with you, thanks") == "en"     # English keeps its words


def test_people_with_footers_invitations_and_fast_chat_stay_portuguese(tmp_path):
    con = build(tmp_path / "contacts.db")
    mid = con.execute("SELECT MAX(id) FROM messages").fetchone()[0]

    def mail(who, ts, body, subject="Assunto"):
        nonlocal mid
        mid += 1
        con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (mid, str(9000 + mid), f"t{mid}", ts, subject, body, text.strip_quotes(body)))
        con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, NULL)", [(mid, who, "from"), (mid, ME, "to")])

    for n, note in enumerate(SHORT_PT):        # Dora: short notes over a 2-cue English disclaimer
        mail(DORA, T(2026, 1 + n, 5), f"{note}\n\nAbs,\nDora\n\n{DISCLAIMER}")
    for n, note in enumerate(PT_NOTES[:3]):    # Gus: Portuguese, then Teams invitations sent from his address
        mail(GUS, T(2026, 7 + n, 3), note)
    for n in range(4):
        mail(GUS, T(2026, 7 + n, 10), "Oi pessoal, segue o convite.\n\n" + TEAMS.format(id=f"{n}11 222", code=f"q{n}w7"),
             subject=f"Revisão {n}")
    identity._derive(con)
    con.commit()
    languages.build(con, quiet=True, now=NOW)
    assert row(con, PID["pdora00001"])["lang"] == "pt"
    gus = row(con, PID["pgus000001"])    # his two English days of 2026, and seven Portuguese ones: the invitations too
    assert gus["lang"] == "pt" and gus["recent"] is True and gus["share"] == pytest.approx(7 / 9, abs=0.01)
    con.close()


def test_a_day_votes_only_for_a_clear_language():
    assert languages.vote([4, 1, 0, 0, 0, 0]) == PT
    assert languages.vote([2, 2, 0, 0, 0, 0]) is None    # mixed
    assert languages.vote([0, 1, 0, 0, 0, 0]) is None    # too little
    assert languages.vote([0, 0, 5, 0, 0, 2]) == IT


# --- people --------------------------------------------------------------------------


def test_a_portuguese_exchange_with_one_long_english_text_stays_portuguese(con):
    ana_text = " ".join(PT_NOTES[:5]) + " Olha isso que recebi hoje: " + LONG_EN
    _, counted = languages.marks(ana_text)
    assert counted[EN] > 2 * counted[PT]                 # one count of all the words would say English
    r = row(con, PID["pana000001"])
    assert r["lang"] == "pt" and r["share"] == pytest.approx(5 / 6, abs=0.01)
    assert r["second"] == "en" and r["n_votes"] == 6 and r["recent"] is True and r["n_words"] > 50


def test_notices_invitations_and_automatic_replies_do_not_make_it_english(con):
    r = row(con, PID["pbia000001"])
    assert r["lang"] == "pt" and r["share"] == 1.0 and r["second"] is None and r["n_votes"] == 4


def test_subjects_of_mail_a_program_wrote():
    machine = languages.MACHINE_SUBJECT.search
    assert machine("Invitation: Reunião @ Wed Mar 3, 2021 10am - 11am (BRT) (eu@exemplo.example)")
    assert machine("Convite atualizado: Almoço @ qua 3 de mar de 2021 12:00 - 13:00 (BRT)")
    assert machine("Accepted: Revisão @ Thu Mar 4, 2021")
    assert machine("Resposta automática: Viagem") and machine("Automatic reply: Draft")
    assert not machine("Convite: aniversário da Ana")      # a person's own invitation
    assert not machine("Re: Invitation to speak in May")


def test_an_english_exchange_is_english(con):
    r = row(con, PID["pben000001"])
    assert r["lang"] == "en" and r["share"] == 1.0


def test_the_recent_years_decide_when_they_have_enough(con):
    caio = row(con, PID["pcaio00001"])            # Portuguese in 2014-2016, English since 2025
    assert caio["lang"] == "en" and caio["recent"] is True and caio["share"] == 1.0
    gus = row(con, PID["pgus000001"])             # only two English days lately: all the years decide
    assert gus["lang"] == "pt" and gus["recent"] is False
    assert gus["share"] == pytest.approx(0.75) and gus["second"] == "en"


def test_little_text_gives_a_likely_language_and_real_text_a_sure_one(con):
    # Dora: two short Portuguese messages on two days. Not enough to write to her in it...
    assert row(con, PID["pdora00001"]) is None
    # ... but enough to find her among the people the owner talks to in Portuguese, and to say it as likely.
    likely = languages.of_person(con, PID["pdora00001"], likely=True)
    assert likely["lang"] == "pt" and likely["sure"] is False and 1 <= likely["n_votes"] < languages.MIN_VOTES
    assert languages.of_person(con, PID["pana000001"], likely=True)["sure"] is True
    # Hugo: one long conversation, all on one day. That says its language as well as three short days do.
    hugo = row(con, PID["phugo00001"])
    assert hugo["lang"] == "pt" and hugo["sure"] is True and hugo["n_votes"] == 1
    assert hugo["n_words"] >= languages.SURE_WORDS


def test_people_whose_days_are_all_too_short_vote_with_all_their_days_together():
    def day(pid, d, words=3, **found):
        return (pid, 1, d), (T(2020, 1, d), words, *[found.get(lang, 0) for lang in languages.LANGS])

    units = dict([
        day(1, 1, pt=1), day(1, 2, pt=1),            # one Portuguese word a day: the two days together vote
        day(2, 1, pt=1),                             # a lone word says nothing ("no", "ok", a name)
        day(3, 1, pt=1, en=1),                       # one of each: mixed
        day(4, 1, en=1), day(4, 2, en=3),            # a day that voted stands alone: the short day adds nothing
        day(5, 1),                                   # no typical word at all
        day(6, 1, 30, pt=1), day(6, 2, 30, pt=1),    # much text, but no day voted alone: likely, never sure
    ])
    votes, together = languages._votes(units)
    assert {pid: [(lang, words) for lang, _, words in own] for pid, own in votes.items()} == {
        1: [(PT, 6)], 4: [(EN, 3)], 6: [(PT, 60)]}
    assert together == {1, 6}
    answers = languages._answers(units, T(2024, 1, 1))
    assert {pid: (row[0], row[2], row[3]) for pid, row in answers.items()} == {
        1: ("pt", 6, 0), 4: ("en", 3, 1), 6: ("pt", 60, 0)}
    assert not any(languages.is_sure(row[3], row[2]) for row in answers.values())


def test_one_or_two_days_with_real_text_are_sure():
    sure = languages.is_sure
    assert sure(languages.MIN_VOTES, 5)                                  # three days, however short
    assert sure(1, languages.SURE_WORDS) and sure(2, languages.SURE_WORDS + 100)   # a long talk on one day
    assert not sure(1, languages.SURE_WORDS - 1) and not sure(2, 6)      # a greeting: likely
    assert not sure(0, 500) and not sure(None, None)                     # all the days together: likely


def test_how_many_days_make_a_language():
    since = T(2024, 1, 1)
    day = lambda lang, d: (lang, T(2020, 1, d), 12)
    assert languages.decide([], since) is None
    one = languages.decide([day(PT, 1)], since)
    assert one[0] == "pt" and one[1] == 1.0 and one[3] == 1 and one[4] is None      # likely: one day
    two = languages.decide([day(EN, 1), day(EN, 2)], since)
    assert two[0] == "en" and two[3] == 2
    assert languages.decide([day(PT, 1), day(EN, 2)], since) is None                # two days that disagree: never guessed
    three = languages.decide([day(PT, 1), day(EN, 2), day(PT, 3)], since)
    assert three[0] == "pt" and three[3] == 3 and three[4] == "en"                  # sure: the days vote


def test_one_to_one_chats_count_and_group_chats_do_not(con):
    eli = row(con, PID["peli000001"])
    assert eli["lang"] == "pt" and eli["share"] == 1.0 and eli["n_votes"] == 4
    assert row(con, PID["pfia000001"]) is None     # Italian only in a group


def test_the_owner_has_no_row(con):
    assert row(con, PID["pme0000000"]) is None
    assert con.execute("SELECT COUNT(*) FROM person_language pl JOIN people p ON p.id = pl.person_id"
                       " WHERE p.is_me = 1").fetchone()[0] == 0


def test_perguntar_finds_people_by_the_language_of_the_exchange(con):
    def uids(found):
        return {r["uid"] for r in found["rows"]}

    found = people_query.find(con, {"language": "pt", "limit": 50})
    assert found["missing"] == []
    # Dora's two short days are enough to find her, though not to say her language on her page.
    assert uids(found) == {"pana000001", "pbia000001", "pdora00001", "peli000001", "pgus000001", "phugo00001"}
    english = people_query.find(con, {"language": "en", "limit": 50})
    assert uids(english) == {"pben000001", "pcaio00001"}         # never the shop, an organisation
    assert people_query.find(con, {"language": "it", "limit": 50})["total"] == 0


def test_the_dossier_says_the_same_language(con):
    from contacts import dossier

    def said(pid):
        return [(f["value"], f["confidence"]) for f in dossier.build(con, pid, now=NOW)["facts"] if f["field"] == "language"]

    assert said(PID["pana000001"]) == [("pt", 0.83), ("en", 0.17)]
    assert said(PID["pbia000001"]) == [("pt", 1.0)]            # her English notice is not her language
    assert said(PID["pdora00001"]) == [("pt", languages.LIKELY_CONFIDENCE)]    # two short days: likely, and said so
    assert said(PID["pfia000001"]) == []                       # no text one to one: nothing is said


def test_the_table_is_redone_when_the_sources_change(con, capsys):
    assert languages.is_fresh(con) and languages.ensure(con) is False
    con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (1, ?, ?, 0, 'text', ?)",
                (T(2026, 6, 1), ELI_PHONE, "Oi, tudo bem com você?"))
    con.commit()
    assert not languages.is_fresh(con)
    assert languages.ensure(con) is True and languages.is_fresh(con)
    out = languages.build(con, now=NOW)
    printed = capsys.readouterr().out
    assert out == {"pt": 6, "en": 3} and "Línguas: 9 pessoas" in printed and ", 1 delas só provável" in printed
    assert not any(name.split()[0] in printed for _, name, *_ in PEOPLE.values())    # numbers, never names


def test_a_base_without_mail_or_people_still_gets_the_table(tmp_path):
    con = sqlite3.connect(tmp_path / "empty.db")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    assert languages.build(con, quiet=True) == {}
    assert con.execute("SELECT COUNT(*) FROM person_language").fetchone()[0] == 0
    con.close()


# --- on the demo base ----------------------------------------------------------------


@pytest.fixture(scope="module")
def demo_base(tmp_path_factory):
    import demo
    from contacts import paths

    keep = (db.DB, paths.DB)
    path = tmp_path_factory.mktemp("languages") / "demo.db"
    demo.generate(path, n_people=160, quiet=True)
    db.DB, paths.DB = keep
    return path


@pytest.fixture
def demo_con(demo_base, tmp_path):
    from contacts import paths

    keep = (db.DB, paths.DB)
    copy = tmp_path / "demo.db"
    shutil.copy(demo_base, copy)
    db.DB = paths.DB = copy
    c = db.connect()
    yield c
    c.close()
    db.DB, paths.DB = keep


def test_the_demo_people_get_the_language_they_write_in(demo_con):
    """The demo writes to each invented person in their own language (pt, it or en): the
    rebuild of people (which the demo runs) leaves that in person_language."""
    import random

    import demo

    people = demo.make_people(random.Random(7), 160)     # the same draw demo.generate made
    index = demo.person_of(demo_con, people)
    got = dict(demo_con.execute("SELECT person_id, lang FROM person_language"))
    tally = Counter()
    for p in people:
        if p["i"] in index and p["arch"] != "org":
            tally[(p["lang"], got.get(index[p["i"]][0]))] += 1
    for lang in ("pt", "en"):
        mine = {k: n for k, n in tally.items() if k[0] == lang}
        with_row = sum(n for (_, found), n in mine.items() if found)
        assert with_row >= 0.6 * sum(mine.values()), (lang, mine)            # most have enough text
        assert mine.get((lang, lang), 0) >= 0.95 * with_row, (lang, mine)   # and get their own language
    assert not any(found and found != lang for (lang, found) in tally), tally


def test_rebuilding_people_redoes_the_table_and_the_command_prints_numbers(demo_con, capsys):
    from contacts import cli, people

    demo_con.execute("INSERT INTO person_language(person_id, lang, share, n_words, n_votes, recent)"
                     " VALUES (999999, 'de', 1, 100, 9, 1)")
    demo_con.commit()
    people.build_people()
    assert demo_con.execute("SELECT COUNT(*) FROM person_language WHERE person_id = 999999").fetchone()[0] == 0
    assert demo_con.execute("SELECT COUNT(*) FROM person_language").fetchone()[0] > 50
    assert languages.is_fresh(demo_con)
    capsys.readouterr()
    cli.main(["linguas"])
    printed = capsys.readouterr().out
    assert printed.startswith("Línguas:") and "pt " in printed
    names = [r[0] for r in demo_con.execute("SELECT name FROM people WHERE name != ''")]
    assert not any(name in printed for name in names)


def test_two_pass_suppresses_repeated_footer_on_first_two_appearances(tmp_path):
    """Two-pass boilerplate detection finds repeated footers before counting votes, so a
    repeated English tagline under short Portuguese emails never votes English — not even
    on its first two appearances."""
    con = build(tmp_path / "contacts.db")
    mid = con.execute("SELECT MAX(id) FROM messages").fetchone()[0]

    def mail(who, ts, body):
        nonlocal mid
        mid += 1
        con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new)"
                    " VALUES (?, ?, ?, ?, 'Assunto', ?, ?)", (mid, str(9000 + mid), f"t{mid}", ts, body, body))
        con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, NULL)", [(mid, who, "from"), (mid, ME, "to")])

    # Three emails (just above BOILER_SEEN=2): single-pass would have voted EN on the first 2
    # and PT on the 3rd, calling Dora English; two-pass suppresses TAGLINE on all 3.
    for n, note in enumerate(PT_NOTES[:3]):
        mail(DORA, T(2026, 1 + n, 5), f"{note}\n\nAbs,\nDora\n\n{TAGLINE}")
    identity._derive(con)
    con.commit()
    languages.build(con, quiet=True, now=NOW)
    dora = row(con, PID["pdora00001"])
    assert dora is not None
    assert dora["lang"] == "pt" and dora["share"] == 1.0 and dora["second"] is None
    con.close()


def test_build_reuses_cache_when_only_people_ids_change_and_recomputes_only_changed(tmp_path, monkeypatch):
    """When people are rebuilt with new ids (dropping person_language) and sources did not
    change, `languages.build` maps unchanged people from the cache without scanning any
    message. Merging two people rescans only the merged person; adding a message invalidates
    the cache and runs a full two-pass scan."""
    con = build(tmp_path / "contacts.db")
    languages.build(con, quiet=True, now=NOW)
    before = {
        uid: row(con, pid) for pid, uid in con.execute("SELECT id, uid FROM people WHERE is_me = 0")
    }

    # Simulate `people.build_people`: drop person_language and renumber every person_id (+100).
    con.execute("DROP TABLE person_language")
    con.execute("UPDATE people SET id = id + 100")
    con.execute("UPDATE person_identities SET person_id = person_id + 100")
    con.commit()

    calls = []
    real_units = languages._units
    real_boiler = languages._find_boilerplate

    def fail_units(*a, **kw):
        raise AssertionError("_units must not be called when every person's identities match the cache")

    def fail_boiler(*a, **kw):
        raise AssertionError("_find_boilerplate must not be called when sources did not change")

    monkeypatch.setattr(languages, "_units", fail_units)
    monkeypatch.setattr(languages, "_find_boilerplate", fail_boiler)
    languages.build(con, quiet=True, now=NOW)
    after = {
        uid: row(con, pid) for pid, uid in con.execute("SELECT id, uid FROM people WHERE is_me = 0")
    }
    assert after == before and languages.is_fresh(con)

    # Partial rebuild: merge Dora (+100) into Ben (+100) -> only Ben's composition changed.
    ben_pid = con.execute("SELECT id FROM people WHERE uid = 'pben000001'").fetchone()[0]
    dora_pid = con.execute("SELECT id FROM people WHERE uid = 'pdora00001'").fetchone()[0]
    con.execute("UPDATE person_identities SET person_id = ? WHERE person_id = ?", (ben_pid, dora_pid))
    con.execute("DELETE FROM people WHERE id = ?", (dora_pid,))
    con.execute("DROP TABLE person_language")
    con.commit()

    def spy_units(c, params, *, boilerplate=None, only=None):
        calls.append(only)
        return real_units(c, params, boilerplate=boilerplate, only=only)

    monkeypatch.setattr(languages, "_units", spy_units)
    languages.build(con, quiet=True, now=NOW)
    assert calls == [{ben_pid}]              # only the merged person was scanned; _find_boilerplate still untouched
    assert row(con, ben_pid)["lang"] == "en"

    # Source change: adding a chat message invalidates the cache and triggers a full two-pass scan.
    boiler_calls = []

    def spy_boiler(c, params):
        boiler_calls.append(True)
        return real_boiler(c, params)

    monkeypatch.setattr(languages, "_find_boilerplate", spy_boiler)
    con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text)"
                " VALUES (1, ?, ?, 0, 'text', 'Oi, tudo bem com você?')", (T(2026, 7, 1), ELI_PHONE))
    con.commit()
    calls.clear()
    languages.build(con, quiet=True, now=NOW)
    assert boiler_calls == [True] and calls == [None]
    con.close()


def test_a_reimport_that_reuses_thread_ids_for_other_threads_invalidates_the_cache(tmp_path):
    con = build(tmp_path / "contacts.db")
    before = languages._sources_fingerprint(con, NOW)
    ext = [r for r in con.execute("SELECT id, ext_id FROM chat_threads ORDER BY id")]
    if len(ext) < 2:
        con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('signal', 'x-2', NULL, 0)")
        con.commit()
        before = languages._sources_fingerprint(con, NOW)
        ext = [r for r in con.execute("SELECT id, ext_id FROM chat_threads ORDER BY id")]
    (a, ea), (b, eb) = ext[0], ext[1]
    con.execute("UPDATE chat_threads SET ext_id = ? WHERE id = ?", (eb, a))     # same ids, swapped threads
    con.execute("UPDATE chat_threads SET ext_id = ? WHERE id = ?", (ea, b))
    con.commit()
    assert languages._sources_fingerprint(con, NOW) != before
    con.close()
