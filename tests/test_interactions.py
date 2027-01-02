"""The interaction stream, on a small invented mailbox and chat history.

`synthetic_db()` is also used by test_dossier.py. Every name, address and number
here is made up.
"""

import sqlite3
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timezone

import numpy as np
import pytest

from contacts import classify, closeness, db, identity, interactions, orgs, tags
from contacts.text import strip_quotes

NOW = int(datetime(2026, 11, 20, 12, tzinfo=timezone.utc).timestamp())
DAY = 86400

PT_TEXT = ("Oi, tudo bem? Não sei se você viu, mas a gente pode fazer isso amanhã. "
           "Obrigado pela ajuda, foi muito bom. Vou ver com a minha equipe e depois te falo. Beijos")
SIGNATURE = ("\n\n--\nAna Souza\nCTO, Acme | https://www.acme.com.br/\nwww.anasouza.com.br\n"
             "linkedin.com/in/Ana-Souza\nAntes de imprimir, pense no planeta: www.planetaverde.org\n")

# address ids
ME, ANA_WORK, ANA_HOME, BETO, LOJA, DORA, STRANGER = 1, 2, 3, 4, 5, 6, 7
ADDRESSES = {ME: "me@example.org", ANA_WORK: "ana@acme.com.br", ANA_HOME: "ana.souza@gmail.com",
             BETO: "beto@lima.dev", LOJA: "loja@lojax.com.br", DORA: "dora@gmail.com",
             STRANGER: "stranger@foo.com"}
# identity ids
I_ME, I_ANA_WORK, I_ANA_HOME, I_ANA_PHONE, I_ANA_SIGNAL, I_ANA_LINKEDIN = 1, 2, 3, 4, 5, 6
I_BETO, I_CARLA_PHONE, I_LOJA, I_BETO_TELEGRAM, I_DORA, I_ANA_FACEBOOK = 7, 8, 9, 10, 11, 12
IDENTITIES = [
    (I_ME, "email", "me@example.org"), (I_ANA_WORK, "email", "ana@acme.com.br"),
    (I_ANA_HOME, "email", "ana.souza@gmail.com"), (I_ANA_PHONE, "phone", "+5511987654321"),
    (I_ANA_SIGNAL, "signal", "0000-ana"), (I_ANA_LINKEDIN, "linkedin", "ana-souza"),
    (I_BETO, "email", "beto@lima.dev"), (I_CARLA_PHONE, "phone", "+5521998765432"),
    (I_LOJA, "email", "loja@lojax.com.br"), (I_BETO_TELEGRAM, "telegram", "777"),
    (I_DORA, "email", "dora@gmail.com"), (I_ANA_FACEBOOK, "facebook", "ana souza"),
]
# person id -> (uid, name, is_me, merged_by, identities)
PEOPLE = {
    1: ("pme0000000", "Eu Mesmo", 1, None, [I_ME]),
    2: ("pana000001", "Ana Souza", 0, "card",
        [I_ANA_WORK, I_ANA_HOME, I_ANA_PHONE, I_ANA_SIGNAL, I_ANA_LINKEDIN, I_ANA_FACEBOOK]),
    3: ("pbeto00001", "Beto Lima", 0, "name", [I_BETO, I_BETO_TELEGRAM]),
    4: ("pcarla0001", "Carla Dias", 0, None, [I_CARLA_PHONE]),
    5: ("ploja00001", "Loja X", 0, None, [I_LOJA]),
    6: ("pdora00001", "Dora", 0, None, [I_DORA]),
}

FLAGS_SCHEMA = "CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER);"


def _mail(con, mid, ts, sender, to=(), cc=(), labels=(), body="", thread=None, bulk=False, names=None):
    names = names or {}
    con.execute(
        "INSERT INTO messages(id, gm_thrid, ts, subject, has_unsub, body, body_new) VALUES (?, ?, ?, 's', ?, ?, ?)",
        (mid, thread or f"t{mid}", ts, int(bulk), body, strip_quotes(body)),
    )
    rows = [(mid, sender, "from", names.get(sender))]
    rows += [(mid, a, "to", names.get(a)) for a in to] + [(mid, a, "cc", names.get(a)) for a in cc]
    con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, ?)", rows)
    con.executemany("INSERT INTO message_labels VALUES (?, ?)", [(mid, label) for label in labels])


def _chat(con, thread, ts, from_me, text="oi", kind="text"):
    con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, NULL, ?, ?, ?)",
                (thread, ts, from_me, kind, text))


def synthetic_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(
        db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.SOCIAL_SCHEMA + db.REGISTRY_SCHEMA + db.CARD_SCHEMA
        + db.PEOPLE_SCHEMA + db.RAW_SCHEMA + FLAGS_SCHEMA + tags.SCHEMA + classify.PROFILE_SCHEMA
        + orgs.SCHEMA + closeness.SCHEMA
    )
    con.execute("INSERT INTO me(email, source, confirmed) VALUES ('me@example.org', 'seed', 1)")
    con.executemany("INSERT INTO label_kinds VALUES (?, ?, 0)", [("Sent", "sent"), ("Drafts", "draft"), ("Spam", "spam")])
    con.executemany("INSERT INTO addresses VALUES (?, ?, ?)",
                    [(i, e, e.split("@")[1]) for i, e in ADDRESSES.items()])
    con.executemany("INSERT INTO identities VALUES (?, ?, ?)", IDENTITIES)
    for pid, (uid, name, is_me, merged_by, idents) in PEOPLE.items():
        con.execute("INSERT INTO people(id, uid, name, is_me, merged_by) VALUES (?, ?, ?, ?, ?)",
                    (pid, uid, name, is_me, merged_by))
        con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(pid, i) for i in idents])

    # Email. Ana writes twice from work (signature with her site), the owner answers to
    # both her addresses at once (one interaction, not two); the rest must not count.
    _mail(con, 1, NOW - 10 * DAY, ANA_WORK, to=[ME], body=PT_TEXT + SIGNATURE, names={ANA_WORK: "Ana Souza"})
    _mail(con, 2, NOW - 400 * DAY, ANA_WORK, to=[ME], cc=[BETO, DORA], body=PT_TEXT + SIGNATURE,
          names={ANA_WORK: "Ana C. Souza"})
    _mail(con, 3, NOW - 5 * DAY, ME, to=[ANA_WORK, ANA_HOME], labels=["Sent"], body="Combinado, até amanhã!",
          names={ANA_HOME: "Aninha Souza"})
    _mail(con, 4, NOW - 6 * DAY, ME, to=[ANA_HOME, STRANGER, *range(100, 109)], labels=["Sent"],
          body="Convite para todos")                                         # ten recipients: an announcement
    _mail(con, 5, NOW - 7 * DAY, ANA_WORK, to=[ME], bulk=True, body="Newsletter da Acme")   # bulk
    _mail(con, 6, NOW - 8 * DAY, ANA_WORK, to=[ME], labels=["Spam"], body="spam")             # spam
    _mail(con, 7, NOW - 9 * DAY, ME, to=[ANA_HOME], labels=["Drafts"], body="rascunho")       # draft
    _mail(con, 8, NOW - 30 * DAY, LOJA, to=[ME], body="Seu pedido foi enviado")
    _mail(con, 9, NOW - 29 * DAY, ME, to=[LOJA], labels=["Sent"], body="Obrigado")
    _mail(con, 10, NOW - 3000 * DAY, BETO, to=[ME], body="Hi there, thanks for the help with the project")
    _mail(con, 11, 0, BETO, to=[ME], body="broken date")                                       # 1970: dropped
    con.executemany("INSERT INTO addresses VALUES (?, ?, 'x.com')", [(100 + i, f"x{i}@x.com") for i in range(9)])
    identity._derive(con)

    # Chats: Ana on WhatsApp (recent, with a call) and Signal (two years ago);
    # Beto on Telegram; a WhatsApp group and a Signal group shared by Ana and Carla.
    con.executemany("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (?, ?, NULL, ?, ?)",
                    [(1, "whatsapp", None, 0), (2, "signal", None, 0), (3, "whatsapp", "Turma", 1),
                     (4, "telegram", None, 0), (5, "signal", "Família", 1)])
    con.executemany("INSERT INTO chat_members VALUES (?, ?)",
                    [(1, I_ANA_PHONE), (2, I_ANA_SIGNAL), (3, I_ANA_PHONE), (3, I_CARLA_PHONE),
                     (4, I_BETO_TELEGRAM), (5, I_ANA_SIGNAL), (5, I_CARLA_PHONE)])
    for i in range(3):
        _chat(con, 1, NOW - (i + 1) * DAY, 0, "Oi! Você vem amanhã? Não esquece, a gente vai fazer tudo hoje")
    for i in range(2):
        _chat(con, 1, NOW - (i + 1) * DAY + 60, 1, "vou sim")
    _chat(con, 1, NOW - DAY + 120, 1, None, "call")
    _chat(con, 2, NOW - 800 * DAY, 0, "oi")
    _chat(con, 2, NOW - 800 * DAY + 60, 1, "oi!")
    for i in range(3):
        _chat(con, 3, NOW - (i + 2) * DAY, i % 2, "mensagem no grupo")
    _chat(con, 4, NOW - 100 * DAY, 0, "hello")
    _chat(con, 4, NOW - 100 * DAY + 60, 1, "hey")
    _chat(con, 5, NOW - 50 * DAY, 0, "oi família")

    # Cards: the owner's address book, the messengers' and LinkedIn's.
    cards = [
        (1, "agenda", "contacts.vcf", "Ana Souza", "", "Acme", "CTO", "Amiga da faculdade", "19800315",
         "São Paulo", "Brasil", [I_ANA_WORK, I_ANA_PHONE], 2),
        (2, "whatsapp", "ChatStorage.sqlite", "Ana Souza", "Aninha", None, None, None, None, None, None,
         [I_ANA_PHONE], 2),
        (3, "signal", "signal", "Ana S.", "Ana", None, None, None, None, None, None, [I_ANA_SIGNAL, I_ANA_PHONE], 2),
        (4, "linkedin", "Basic_LinkedInDataExport_11-20-2026.zip", "Ana Souza", "", "Acme Corp",
         "Chief Technology Officer", "Conexão no LinkedIn desde 01 Mar 2015", None, None, None, [I_ANA_LINKEDIN], 2),
        (5, "telegram", "chats", "Beto", "", None, None, None, None, None, None, [I_BETO_TELEGRAM], 3),
        (6, "whatsapp", "ChatStorage.sqlite", "Carla Dias", "", None, None, None, None, None, None,
         [I_CARLA_PHONE], 4),
    ]
    for cid, origin, src, name, nick, org, title, note, bday, city, country, idents, pid in cards:
        con.execute("INSERT INTO cards(id, origin, source, name, nickname, org, title, note, birthday, city, country)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (cid, origin, src, name, nick, org, title, note, bday, city, country))
        con.executemany("INSERT INTO card_identities VALUES (?, ?, '', '')", [(cid, i) for i in idents])
        con.execute("INSERT INTO person_cards VALUES (?, ?)", (pid, cid))

    # What the model and the owner said; closeness; social signals.
    con.executemany("INSERT INTO person_tags VALUES (?, ?, ?, ?, 'test', 'h', 0)",
                    [(I_ANA_WORK, "socio", 0.9, 0.1), (I_ANA_WORK, "romance", 0.6, 0.7),
                     (I_ANA_WORK, "familia", 0.2, None), (I_BETO, "academico", 0.8, 0.2)])
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, closeness, note)"
                " VALUES (?, 'amigo', NULL, 4, 'conheci na faculdade')", (I_ANA_WORK,))
    con.execute("INSERT INTO person_org VALUES (?, 0.95, 'test', 0)", (I_LOJA,))
    con.executemany("INSERT INTO closeness VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(2, 41.2, 77.0, "2013-04", "2015-04", "2004-03-01", "2026-11-19", 812),
                     (3, 5.0, 45.0, "2010-01", "2012-01", "2005-01-01", "2026-08-12", 40)])
    con.executemany("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated) VALUES (?, ?, ?, ?, ?, ?)",
                    [("facebook", "friend", NOW - 5000 * DAY, I_ANA_FACEBOOK, "mutual", 0),
                     ("facebook", "like", NOW - 300 * DAY, I_ANA_FACEBOOK, "in", 0),
                     ("facebook", "like", NOW - 200 * DAY, I_ANA_FACEBOOK, "in", 0),
                     ("facebook", "like", NOW - 100 * DAY, I_ANA_FACEBOOK, "out", 1)])   # made by an app
    con.commit()
    return con


# --- tests ------------------------------------------------------------------------


def _count(con, sql, *args):
    return con.execute(sql, args).fetchone()[0]


def test_stream_counts_personal_mail_and_one_to_one_chats_only():
    con = synthetic_db()
    by_channel = interactions.build(con, quiet=True)
    assert by_channel == {"email": 6, "whatsapp": 6, "signal": 2, "telegram": 2}
    rows = con.execute("SELECT channel, direction, kind, COUNT(*) FROM interactions WHERE person_id = 2"
                       " GROUP BY 1, 2, 3 ORDER BY 1, 2, 3").fetchall()
    assert rows == [
        ("email", "in", "text", 2),         # bulk and spam left out
        ("email", "out", "text", 1),        # one mail to both her addresses counts once; draft and announcement out
        ("signal", "in", "text", 1), ("signal", "out", "text", 1),
        ("whatsapp", "in", "text", 3), ("whatsapp", "out", "call", 1), ("whatsapp", "out", "text", 2),
    ]
    # Group chats are not interactions; the owner is not a person to talk to; broken dates are dropped.
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE thread_ref IN ('chat:3', 'chat:5')") == 0
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE person_id = 1") == 0
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE ts < ?", interactions.MIN_TS) == 0
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE person_id = 4") == 0    # Carla: only groups
    # Email keeps the length of what was newly written and the Gmail thread.
    chars, ref, day = con.execute("SELECT chars, thread_ref, day FROM interactions WHERE person_id = 2"
                                  " AND channel = 'email' ORDER BY ts DESC LIMIT 1").fetchone()
    assert chars == len("Combinado, até amanhã!") and ref == "email:t3" and day == "2026-11-15"


def test_channel_summary_matches_the_stream():
    con = synthetic_db()
    interactions.build(con, quiet=True)
    summary = {r[0]: r[1:] for r in con.execute(
        "SELECT channel, n_in, n_out, n_calls, first_ts, last_ts FROM interaction_channels WHERE person_id = 2")}
    assert summary["whatsapp"][:3] == (3, 2, 1)
    assert summary["email"][:3] == (2, 1, 0)
    assert summary["signal"][3] == NOW - 800 * DAY
    assert set(r[0] for r in con.execute("SELECT channel FROM interaction_channels WHERE person_id = 3")) == {
        "email", "telegram"}


def test_the_stream_keeps_one_row_per_person_and_year_and_an_index_by_month_day():
    con = synthetic_db()
    interactions.build(con, quiet=True)
    # One row per person and UTC year, counted here by hand from the stream.
    want = {}
    for pid, ts, day, direction, kind in con.execute("SELECT person_id, ts, day, direction, kind FROM interactions"):
        row = want.setdefault((pid, int(day[:4])), {"days": set(), "in": 0, "out": 0, "calls": 0, "ts": []})
        row["days"].add(day)
        row["calls" if kind == "call" else direction] += 1
        row["ts"].append(ts)
    got = {(pid, year): rest for pid, year, *rest in con.execute(
        "SELECT person_id, year, days, n_in, n_out, n_calls, first_ts, last_ts FROM interaction_years")}
    assert got == {key: [len(r["days"]), r["in"], r["out"], r["calls"], min(r["ts"]), max(r["ts"])]
                   for key, r in want.items()}
    assert len({year for _, year in got}) > 1 and got[(2, 2026)][3] == 1     # more than one year; Ana's call
    # The years add up to the channels: both are summaries of the same rows.
    assert con.execute("SELECT SUM(n_in), SUM(n_out), SUM(n_calls) FROM interaction_years").fetchone() == \
        con.execute("SELECT SUM(n_in), SUM(n_out), SUM(n_calls) FROM interaction_channels").fetchone()
    # A date in every year is read through the month-day index, and a year through its own.
    plan = " ".join(r[3] for r in con.execute(
        "EXPLAIN QUERY PLAN SELECT person_id, ts FROM interactions WHERE substr(day, 6) IN ('11-15', '11-16')"))
    assert "idx_interactions_md" in plan
    plan = " ".join(r[3] for r in con.execute(
        "EXPLAIN QUERY PLAN SELECT person_id FROM interaction_years WHERE year = 2026 ORDER BY days DESC"))
    assert "idx_iy_year" in plan
    md = _day(NOW - 5 * DAY)[5:]
    assert _count(con, "SELECT COUNT(*) FROM interactions INDEXED BY idx_interactions_md WHERE substr(day, 6) = ?",
                  md) == _count(con, "SELECT COUNT(*) FROM interactions WHERE day LIKE ?", "%-" + md)
    # A second build starts from nothing: no row twice.
    interactions.build(con, quiet=True)
    assert _count(con, "SELECT COUNT(*) FROM interaction_years") == len(want)


def test_a_stream_built_before_the_year_table_is_rebuilt_on_first_use():
    con = synthetic_db()
    interactions.build(con, quiet=True)
    assert interactions.is_fresh(con)
    # A base from the version before: the same people and sources, no year table, no month-day index.
    con.execute("DROP TABLE interaction_years")
    con.execute("DROP INDEX idx_interactions_md")
    old = "|".join(["2"] + interactions.fingerprint(con).split("|")[1:])
    db.set_meta(con, "interactions_fingerprint", old)
    con.commit()
    assert interactions.is_fresh(con) is False
    assert interactions.ensure(con) is True
    assert _count(con, "SELECT COUNT(*) FROM interaction_years") > 0
    assert _count(con, "SELECT COUNT(*) FROM sqlite_master WHERE name = 'idx_interactions_md'") == 1
    assert interactions.ensure(con) is False
    # The table alone missing is enough, whatever the stored fingerprint says.
    con.execute("DROP TABLE interaction_years")
    con.commit()
    assert interactions.is_fresh(con) is False and interactions.ensure(con) is True
    assert _count(con, "SELECT COUNT(*) FROM interaction_years") > 0


def test_rebuilt_when_people_are_renumbered():
    con = synthetic_db()
    assert interactions.ensure(con) is True     # never built
    assert interactions.ensure(con) is False    # nothing changed
    # A people rebuild that swaps Beto's and Carla's ids must not leave Beto's stream on Carla.
    con.executescript("""
        UPDATE people SET id = 99 WHERE id = 3; UPDATE people SET id = 3 WHERE id = 4; UPDATE people SET id = 4 WHERE id = 99;
        UPDATE person_identities SET person_id = 99 WHERE person_id = 3;
        UPDATE person_identities SET person_id = 3 WHERE person_id = 4;
        UPDATE person_identities SET person_id = 4 WHERE person_id = 99;
    """)
    assert interactions.is_fresh(con) is False
    assert interactions.ensure(con) is True
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE person_id = 4 AND channel = 'telegram'") == 2
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE person_id = 3") == 0
    # New chat messages also make it stale.
    _chat(con, 1, NOW, 0, "nova")
    con.commit()
    assert interactions.ensure(con) is True
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE channel = 'whatsapp'") == 7
    # Deleting an older chat message (without changing MAX(id)) also invalidates the cache.
    oldest = con.execute("SELECT MIN(id) FROM chat_messages WHERE thread_id = 1").fetchone()[0]
    con.execute("DELETE FROM chat_messages WHERE id = ?", (oldest,))
    con.commit()
    assert interactions.is_fresh(con) is False
    assert interactions.ensure(con) is True
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE channel = 'whatsapp'") == 6


def test_works_without_a_mailbox():
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.PEOPLE_SCHEMA + """
        INSERT INTO people(id, uid, name) VALUES (1, 'pa', 'A');
        INSERT INTO identities VALUES (1, 'phone', '+1');
        INSERT INTO person_identities VALUES (1, 1);
        INSERT INTO chat_threads(id, source, is_group) VALUES (1, 'whatsapp', 0);
        INSERT INTO chat_members VALUES (1, 1);
    """)
    _chat(con, 1, NOW, 1, "oi")
    assert interactions.build(con, quiet=True) == {"whatsapp": 1}


def test_a_shared_number_chat_goes_to_one_person_only():
    con = synthetic_db()
    # Ana's number is also on a card of someone else whose name did not match (a shared line).
    con.execute("INSERT INTO people(id, uid, name) VALUES (7, 'paaa000007', 'Outra Pessoa')")
    con.execute("INSERT INTO person_identities VALUES (7, ?)", (I_ANA_PHONE,))
    interactions.build(con, quiet=True)
    # The WhatsApp chat goes to Ana, whose WhatsApp card carries the number; never to both.
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE person_id = 7") == 0
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE person_id = 2 AND channel = 'whatsapp'") == 6
    # No messenger card decides: still one person (the smallest uid), not both.
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (6, 'telegram', NULL, NULL, 0)")
    con.execute("INSERT INTO chat_members VALUES (6, ?)", (I_ANA_PHONE,))
    _chat(con, 6, NOW - DAY, 0, "oi")
    interactions.build(con, quiet=True)
    assert con.execute("SELECT DISTINCT person_id FROM interactions WHERE thread_ref = 'chat:6'").fetchall() == [(7,)]
    days = list(con.execute(closeness.days_sql(con)))       # closeness splits them the same way
    assert sum(1 for r in days if r[0] == 7) == 1
    assert sum(1 for r in days if r[0] == 2 and r[1] >= "1990") == _count(
        con, "SELECT COUNT(*) FROM interactions WHERE person_id = 2")


def test_a_shared_number_chat_feeds_one_person_snippets_and_topics():
    """The same rule for what the models read: the snippets behind tags, stories, drafts and
    orgs, and the units behind each person's topics."""
    from contacts import embed, topics

    con = synthetic_db()
    con.execute("INSERT INTO people(id, uid, name) VALUES (7, 'paaa000007', 'Outra Pessoa')")
    con.execute("INSERT INTO person_identities VALUES (7, ?)", (I_ANA_PHONE,))
    con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (6, 'telegram', NULL, NULL, 0)")
    con.execute("INSERT INTO chat_members VALUES (6, ?)", (I_ANA_PHONE,))
    _chat(con, 6, NOW - DAY, 0, "mensagem do telegram na linha compartilhada")

    def chats(pid):
        return sorted({line.split("]")[0].split()[-1] for _, line in classify.snippets(con, pid)} - {"e-mail"})

    # WhatsApp: Ana's card from WhatsApp carries the number. Telegram: no card decides, the smallest uid.
    assert chats(2) == ["signal", "whatsapp"] and chats(7) == ["telegram"]
    assert not any("linha compartilhada" in line for _, line in classify.snippets(con, 2))

    con.executescript(embed.SCHEMA)
    unit = np.ones(embed.DIM, dtype=np.float16).tobytes()
    con.executemany("INSERT INTO units(kind, key, thread_id, ts, n_chars, text_hash, vector)"
                    " VALUES ('chat_day', ?, ?, 0, 100, 'h', ?)",
                    [("chat:1:2026-11-19", 1, unit), ("chat:6:2026-11-19", 6, unit)])
    pairs = {(key, pid) for key, pid in con.execute(
        f"SELECT u.key, x.person_id FROM ({topics.unit_people_sql(con)}) x JOIN units u ON u.id = x.id")}
    assert pairs == {("chat:1:2026-11-19", 2), ("chat:6:2026-11-19", 7)}


def _day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def test_closeness_counts_the_same_messages_as_the_stream():
    con = synthetic_db()
    # The owner writes to Ana at one address twice over (to and cc), on top of mail 3 sent to both her addresses.
    _mail(con, 12, NOW - 2 * DAY, ME, to=[ANA_WORK], cc=[ANA_WORK], labels=["Sent"], body="Duas vezes no mesmo e-mail")
    identity._derive(con)
    interactions.build(con, quiet=True)
    days = [r for r in con.execute(closeness.days_sql(con)) if r[1] >= "1990-01-01"]
    for pid in (2, 3, 5):
        stream = _count(con, "SELECT COUNT(*) FROM interactions WHERE person_id = ?", pid)
        assert sum(1 for r in days if r[0] == pid) == stream
    assert [r[2] for r in days if r[0] == 2 and r[1] == _day(NOW - 5 * DAY)] == [len("Combinado, até amanhã!")]


def test_closeness_counts_each_message_alike_in_the_ranking_and_the_yearly_series():
    """The ranking reads the sources (days_sql), a dossier's yearly series reads the stream
    (person_days): the same days and the same weight per message, calls and media included."""
    con = synthetic_db()
    interactions.build(con, quiet=True)
    for pid in (2, 3):
        by_day, written = defaultdict(lambda: [0, 0]), [0, 0]
        for p, day, chars, from_me in con.execute(closeness.days_sql(con)):
            if p == pid and day >= "1990-01-01":
                side = 1 if from_me else 0
                by_day[date.fromisoformat(day).toordinal()][side] += chars
                written[side] += chars
        assert closeness.person_days(con, pid) == (dict(by_day), written)
    call_day = date.fromisoformat(_day(NOW - DAY)).toordinal()
    assert closeness.person_days(con, 2)[0][call_day][1] >= closeness.CALL_CHARS   # owner's call with Ana that day


def test_yearly_closeness_fades_to_today_after_the_last_contact():
    """A relationship that ended years ago: the series goes on to this year and ends at the
    score the ranking stored for today, by the same rule (closeness.yearly)."""
    con = synthetic_db()
    con.execute("DELETE FROM chat_messages WHERE thread_id = 4")         # Beto: no recent Telegram
    _mail(con, 13, NOW - 2990 * DAY, ME, to=[BETO], labels=["Sent"], body="Obrigado pela ajuda com o projeto, abraço")
    identity._derive(con)
    con.execute("UPDATE people SET n_out = 1, n_in_personal = 1, chat_in = 1, chat_out = 1 WHERE id IN (2, 3)")
    interactions.build(con, quiet=True)
    today = datetime.fromtimestamp(NOW, timezone.utc).date()
    closeness.build(con, today=today)
    stored_today, last_day = con.execute("SELECT today, last_day FROM closeness WHERE person_id = 3").fetchone()
    assert last_day < "2019"
    series = closeness.yearly(con, 3)
    assert [p["year"] for p in series] == list(range(2018, today.year + 1))
    assert series[-1]["score"] == stored_today
    scores = [p["score"] for p in series]
    assert scores == sorted(scores, reverse=True) and scores[0] > 3 * scores[-1]   # it cooled, and looks cooled
    # Ana, in touch this year: her series also ends at her score today.
    ana_today = con.execute("SELECT today FROM closeness WHERE person_id = 2").fetchone()[0]
    assert closeness.yearly(con, 2)[-1] == {"year": today.year, "score": ana_today}
    # Whoever the ranking leaves out (Loja X, a one-way stream) gets no series.
    assert not con.execute("SELECT 1 FROM closeness WHERE person_id = 5").fetchone()
    assert closeness.yearly(con, 5) == []
    # A ranking built before the scale was stored: no series rather than a guessed scale.
    con.execute("DELETE FROM meta WHERE key = 'closeness_reference'")
    assert closeness.yearly(con, 3) == []


def _ranked(con):
    closeness.build(con, today=datetime.fromtimestamp(NOW, timezone.utc).date())
    return {r[0] for r in con.execute("SELECT person_id FROM closeness")}


def test_closeness_follows_the_owners_word_on_who_is_a_person():
    import json

    con = synthetic_db()
    con.execute("UPDATE people SET n_out = 1, n_in_personal = 1, chat_in = 1, chat_out = 1 WHERE id IN (2, 3)")
    assert {2, 3} <= _ranked(con)
    con.execute("INSERT INTO person_org VALUES (?, 0.9, 'test', 0)", (I_BETO,))
    assert 3 not in _ranked(con)                                   # the model says it is a company
    con.execute("INSERT INTO profile_overrides(anchor, relation) VALUES (?, 'organizacao')", (I_BETO_TELEGRAM,))
    assert 3 not in _ranked(con)                                   # and so does the owner
    con.execute("DELETE FROM person_org WHERE anchor = ?", (I_BETO,))
    assert 3 not in _ranked(con)                                   # the owner alone is enough
    con.execute("UPDATE profile_overrides SET relation = NULL, roles = ? WHERE anchor = ?",
                (json.dumps({"nao_pessoa": "atual"}), I_BETO_TELEGRAM))   # the page's words
    assert 3 not in _ranked(con)
    con.execute("INSERT INTO person_org VALUES (?, 0.9, 'test', 0)", (I_BETO,))
    con.execute("UPDATE profile_overrides SET relation = 'amigo', roles = NULL WHERE anchor = ?", (I_BETO_TELEGRAM,))
    assert 3 in _ranked(con)                                       # a person the owner described stays


def test_command_is_registered():
    import argparse

    sub = argparse.ArgumentParser().add_subparsers(dest="cmd")
    assert interactions.register(sub) == ["interactions"]


def test_transcribed_voice_messages_count_spoken_chars_once_without_duplicating():
    """Voice messages weigh MEDIA_CHARS without a transcript (or without voice_transcripts),
    add their transcript length (capped like text) when transcribed, and never duplicate a
    message that has multiple media rows."""
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.PEOPLE_SCHEMA + """
        INSERT INTO people(id, uid, name) VALUES (1, 'pme00001', 'Eu'), (2, 'pana0001', 'Ana');
        UPDATE people SET is_me = 1 WHERE id = 1;
        INSERT INTO identities VALUES (1, 'phone', '+5511999990001');
        INSERT INTO person_identities VALUES (2, 1);
        INSERT INTO chat_threads(id, source, is_group) VALUES (1, 'whatsapp', 0);
        INSERT INTO chat_members VALUES (1, 1);
    """)
    # Without voice_transcripts table at all (drop it to simulate an older schema): works as before.
    con.execute("DROP TABLE IF EXISTS voice_transcripts")
    con.execute(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text)"
        " VALUES (10, 1, ?, 1, 0, 'voice', NULL), (11, 1, ?, NULL, 1, 'voice', NULL)",
        (NOW - 4 * DAY, NOW - 3 * DAY),
    )
    con.execute("INSERT INTO chat_media(message_id, kind, sha256, seconds) VALUES (10, 'voice', 'a' || hex(zeroblob(31)), 25)")
    interactions.build(con, quiet=True)
    assert con.execute("SELECT chars FROM interactions ORDER BY ts").fetchall() == [(0,), (0,)]
    assert [r[2] for r in con.execute(closeness.days_sql(con))] == [closeness.MEDIA_CHARS, closeness.MEDIA_CHARS]

    # Now create voice_transcripts: empty / NULL transcripts still count as MEDIA_CHARS;
    # a 300-char transcript adds 300 (+ MEDIA_CHARS in chars_sql).
    from contacts import voice

    voice.ensure_schema(con)
    sha_300 = "1" * 64
    sha_empty = "2" * 64
    sha_other = "3" * 64
    con.execute("UPDATE chat_media SET sha256 = ? WHERE message_id = 10", (sha_300,))
    con.execute("INSERT INTO chat_media(message_id, kind, sha256, seconds) VALUES (11, 'voice', ?, 12)", (sha_empty,))
    # Second media row on message 10 (different kind) must not duplicate message 10.
    con.execute("INSERT INTO chat_media(message_id, kind, sha256, seconds) VALUES (10, 'photo', ?, NULL)", (sha_other,))
    con.executemany(
        "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
        " VALUES (?, ?, 'pt', 'test', 'tiny', 20, ?)",
        [(sha_empty, "", NOW), (sha_other, "texto de foto nao conta", NOW)],
    )
    con.commit()
    assert interactions.is_fresh(con) is True   # no non-empty voice transcript yet

    con.execute(
        "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
        " VALUES (?, ?, 'pt', 'test', 'tiny', 25, ?)",
        (sha_300, "x" * 300, NOW),
    )
    con.commit()
    assert interactions.is_fresh(con) is False
    assert interactions.ensure(con) is True
    assert con.execute("SELECT chars FROM interactions ORDER BY ts").fetchall() == [(300,), (0,)]
    day_rows = sorted(con.execute(closeness.days_sql(con)), key=lambda r: r[1])
    assert len(day_rows) == 2
    assert [r[2] for r in day_rows] == [300 + closeness.MEDIA_CHARS, closeness.MEDIA_CHARS]

    # Even if a custom/unconstrained chat_media table had two 'voice' rows on one message,
    # their transcripts sum once without duplicating the message row.
    con.executescript("""
        DROP TABLE chat_media;
        CREATE TABLE chat_media (message_id INTEGER, kind TEXT, sha256 TEXT, seconds INTEGER);
    """)
    sha_part2 = "4" * 64
    con.executemany("INSERT INTO chat_media VALUES (?, 'voice', ?, 10)", [(10, sha_300), (10, sha_part2)])
    con.execute(
        "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
        " VALUES (?, ?, 'pt', 'test', 'tiny', 10, ?)",
        (sha_part2, "y" * 120, NOW),
    )
    con.commit()
    assert interactions.ensure(con) is True
    assert con.execute("SELECT COUNT(*), SUM(chars) FROM interactions").fetchall() == [(2, 420)]
    day_rows2 = sorted(con.execute(closeness.days_sql(con)), key=lambda r: r[1])
    assert len(day_rows2) == 2
    assert [r[2] for r in day_rows2] == [420 + closeness.MEDIA_CHARS, closeness.MEDIA_CHARS]


# --- a page does not wait for the stream --------------------------------------------------

@pytest.fixture
def base(tmp_path):
    """The invented archive in a file, its stream made, as if it had taken long to make."""
    file = tmp_path / "contacts.db"
    con = sqlite3.connect(file)
    with synthetic_db() as memory:
        memory.backup(con)
    memory.close()
    con.execute("PRAGMA journal_mode=WAL")
    interactions.ensure(con)
    _took(con, 5)
    interactions._rested.clear()
    yield file, con
    interactions.settle()
    con.close()


def _took(con, seconds):
    db.set_meta(con, "interactions_seconds", seconds)
    con.commit()


def _whatsapp(con) -> int:
    return _count(con, "SELECT COUNT(*) FROM interactions WHERE channel = 'whatsapp'")


def _arrives(con):
    _chat(con, 1, NOW, 0, "nova")
    con.commit()


def test_a_page_reads_the_stream_of_a_moment_ago_and_the_new_one_is_made_behind(base):
    _, con = base
    before = _whatsapp(con)
    _arrives(con)
    with interactions.for_a_page():
        assert interactions.ensure(con) is False
    interactions.settle()
    assert interactions.is_fresh(con) and _whatsapp(con) == before + 1


def test_a_page_never_waits_for_a_job_that_is_writing(base):
    file, con = base
    before = _whatsapp(con)
    for took in (5, 0.01):          # a big archive and a small one
        _arrives(con)
        _took(con, took)
        job = sqlite3.connect(file)
        job.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        with interactions.for_a_page():
            assert interactions.ensure(con) is False
        assert time.monotonic() - started < 3 and _whatsapp(con) == before
        job.rollback()
        job.close()
        interactions.settle()
        before += 1
        assert interactions.is_fresh(con) and _whatsapp(con) == before
        interactions._rested.clear()


def test_a_small_stream_is_made_before_the_page_is_answered(base):
    _, con = base
    before = _whatsapp(con)
    _arrives(con)
    _took(con, 0.01)
    with interactions.for_a_page():
        assert interactions.ensure(con) is True
    assert _whatsapp(con) == before + 1


def test_a_page_waits_when_the_people_are_others(base):
    """Their numbers changed: the old stream would show one person's messages on another's page."""
    _, con = base
    con.executescript("""
        UPDATE people SET id = 99 WHERE id = 3; UPDATE people SET id = 3 WHERE id = 4; UPDATE people SET id = 4 WHERE id = 99;
        UPDATE person_identities SET person_id = 99 WHERE person_id = 3;
        UPDATE person_identities SET person_id = 3 WHERE person_id = 4;
        UPDATE person_identities SET person_id = 4 WHERE person_id = 99;
    """)
    with interactions.for_a_page():
        assert interactions.ensure(con) is True
    assert _count(con, "SELECT COUNT(*) FROM interactions WHERE person_id = 4 AND channel = 'telegram'") == 2


def test_pages_do_not_ask_for_one_rebuild_after_another(base, monkeypatch):
    _, con = base
    asked = []
    real = interactions.build
    monkeypatch.setattr(interactions, "build", lambda *a, **k: asked.append(1) or real(*a, **k))
    for _ in range(3):              # messages arriving one by one, a page opened at each
        _arrives(con)
        _took(con, 5)
        with interactions.for_a_page():
            interactions.ensure(con)
        interactions.settle()
    assert len(asked) == 1
    assert interactions.ensure(con) is True      # a job always has all of them


def test_only_the_thread_of_the_page_is_a_page(base):
    _, con = base
    _arrives(con)
    seen = []
    with interactions.for_a_page():
        job = threading.Thread(target=lambda: seen.append(getattr(interactions._page, "on", False)))
        job.start()
        job.join()
    assert seen == [False] and interactions.ensure(con) is True


def test_the_stream_is_not_made_twice_when_two_programs_wanted_it(base):
    _, con = base
    _arrives(con)
    interactions.build(con, quiet=True)
    _took(con, 77)
    assert interactions.build(con, quiet=True, only_if_old=True) == {}
    assert db.get_meta(con, "interactions_seconds") in (77, "77") and not con.in_transaction
