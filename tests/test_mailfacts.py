"""What the mailbox says of its addresses, kept in small tables (mailfacts): always the same as
asking the mail tables themselves. Every name, address and number here is made up."""

import random
import sqlite3
from datetime import date

import pytest

from contacts import closeness, db, gender, identity, interactions, kinds, languages, mailfacts, people, resolve, settings
from test_interactions import synthetic_db

NAMES = ["Ana Souza", "Beto Lima", "Carla Dias via Grupo Teste", "Dora Reis via Grupo Teste", "Davi (via Planilhas)",
         "Lia Prado", None]
TEXTS = ["Oi, tudo bem?", "Escreva para lia@exemplo.example ou beto@lima.dev", "Meu ICQ: 1234567",
         "Até logo\nx.com/anasouza\nlinkedin.com/in/ana-souza", "Em 1 de maio, Ana escreveu:\n> beto@lima.dev", None, "",
         "Querida Ana, tudo bem com você?\n\nEstou cansada, mas muito obrigada por tudo, viu?\n\nWe are all in this together",
         "Hi, how are you? I have not seen this before.\n\nThis is the tagline of all of our mails here\n\nbye",
         "Prezado Beto, estou cansado. Obrigado!"]
ORDERED = {"mail_names", "mail_reply_names", "mail_replies"}    # the first answer wins, or the last


def _add_mail(con, mid: int, rng) -> None:
    con.execute("INSERT INTO messages(id, gm_thrid, ts, list_id, body, body_new) VALUES (?, ?, ?, ?, ?, ?)",
                (mid, rng.choice([None, "", "t1", "t2", f"t{mid}"]), rng.choice([None, -5, 1_500_000_000 + mid * 9000]),
                 rng.choice([None, None, "", "<grupo.teste.example>", "Turma <turma.escola.example>"]),
                 text := rng.choice(TEXTS), text))
    con.execute("INSERT INTO message_flags(message_id, from_me, is_bulk, is_spam, is_draft, n_rcpt)"
                " VALUES (?, ?, ?, ?, ?, 1)", (mid, *(int(rng.random() < p) for p in (0.2, 0.2, 0.1, 0.1))))
    people_in = rng.sample(range(1, 41), rng.choice([1, 2, 3, 12]))
    if rng.random() < 0.5:                 # someone of the base, or the owner, writes or is written to
        people_in = [a for a in people_in if a > 6] + [rng.randint(1, 6)]
        rng.shuffle(people_in)
    rows = [(mid, people_in[0], "from", rng.choice(NAMES))]
    rows += [(mid, a, rng.choice(["to", "cc", "reply_to", "bcc"]), rng.choice(NAMES)) for a in people_in[1:]]
    con.executemany("INSERT INTO message_addresses VALUES (?, ?, ?, ?)", rows)


@pytest.fixture
def mailbox() -> sqlite3.Connection:
    con = synthetic_db()
    con.executescript(db.RAW_INDEXES)
    con.execute("CREATE TABLE IF NOT EXISTS message_flags (message_id INTEGER PRIMARY KEY, from_me INTEGER,"
                " is_bulk INTEGER, is_spam INTEGER, is_draft INTEGER, n_rcpt INTEGER)")
    for table in ("messages", "message_addresses", "message_flags"):
        con.execute(f"DELETE FROM {table}")
    con.executemany("INSERT OR IGNORE INTO addresses VALUES (?, ?, ?)",
                    [(i, f"p{i}@exemplo.example", "exemplo.example") for i in range(8, 41)])
    rng = random.Random(7)
    for mid in range(1, 301):
        _add_mail(con, mid, rng)
    con.commit()
    return con


def _answers(con) -> dict:
    out = {fact: (list if fact in ORDERED else lambda r: sorted(r, key=repr))(mailfacts.rows(con, fact))
           for fact in mailfacts.FACTS}
    out["lines"] = con.execute(f"SELECT id, ts, gm_thrid, list_id, chars FROM {mailfacts.lines(con)} ORDER BY id").fetchall()
    out["mentions"] = list(resolve.mentions(con).items())
    params = {"min_ts": interactions.MIN_TS, "max_ts": 1_700_000_000}
    boiler = languages._find_boilerplate(con, params)
    out["languages"] = boiler, languages._units(con, params, boilerplate=boiler)
    rules = gender._TextRules(("pt", "en"))
    out["a few people"] = gender._scan_messages(con, params, rules, only={2, 3})
    out["gender"] = gender._scan_messages(con, params, rules)
    out["lists"] = sorted(people.email_lists(con).items())
    out["communities"] = repr(people.email_communities(con))
    return out


def _asked_directly(con) -> dict:
    """The same answers from a copy of the base without any of the small tables."""
    copy = sqlite3.connect(":memory:")
    con.commit()
    con.backup(copy)
    for name in (*mailfacts.LINE_TRIGGERS, *mailfacts.FACT_TRIGGERS):
        copy.execute(f"DROP TRIGGER IF EXISTS {name}")
    for name in (*mailfacts.FACTS, "mail_lines", "mail_told"):
        copy.execute(f"DROP TABLE IF EXISTS {name}")
    assert not mailfacts.lines_ready(copy) and not mailfacts.facts_ready(copy)
    return _answers(copy)


def test_the_small_tables_answer_as_the_mail_itself(mailbox):
    asked = _asked_directly(mailbox)
    assert asked["languages"][0] and len(asked["languages"][1]) > 9 and len(asked["gender"]) > 2 and asked["a few people"]
    assert asked["mentions"] and asked["mail_thread_people"] and asked["mail_via"] and asked["mail_relayed"]
    mailfacts.refresh(mailbox)
    assert mailfacts.facts_ready(mailbox)
    assert _answers(mailbox) == asked
    assert _answers(mailbox) == asked      # and again, with every text already read


CHANGES = {
    "a new mail": lambda con: _add_mail(con, 900, random.Random(1)),
    "a mail put again over the old one": lambda con: con.execute(
        "INSERT OR REPLACE INTO messages(id, ts, body, body_new) VALUES (4, 1600000000, 'ana@acme.com.br', 'oi')"),
    "a mail deleted": lambda con: con.execute("DELETE FROM messages WHERE id % 5 = 0"),
    "texts cut again": lambda con: con.execute("UPDATE messages SET body_new = 'curto' WHERE id % 3 = 0"),
    "accents put back in a text": lambda con: con.execute("UPDATE messages SET body = 'dora@gmail.com é meu' WHERE id % 4 = 0"),
    "another subject": lambda con: con.execute("UPDATE messages SET subject = 'Convite: almoço @ qui. 1 de maio'"),
    "another thread": lambda con: con.execute("UPDATE messages SET gm_thrid = 't9' WHERE id < 90"),
    "a name corrected": lambda con: con.execute("UPDATE message_addresses SET name = 'Lía Prado' WHERE name = 'Lia Prado'"),
    "an address taken out": lambda con: con.execute("DELETE FROM message_addresses WHERE address_id = 9"),
    "other flags": lambda con: con.execute("UPDATE message_flags SET is_bulk = 1 - is_bulk, from_me = 0"),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_change_in_the_mail_is_seen_at_once(mailbox, change):
    mailfacts.refresh(mailbox)
    before = _answers(mailbox)
    CHANGES[change](mailbox)
    asked = _asked_directly(mailbox)
    assert asked != before
    assert _answers(mailbox) == asked      # before anybody refreshes
    mailfacts.refresh(mailbox)
    assert mailfacts.facts_ready(mailbox)
    assert _answers(mailbox) == asked


def test_a_mailbox_read_again_forgets_all_that_was_known(mailbox):
    mailfacts.refresh(mailbox)
    _answers(mailbox)
    db.stage_raw(mailbox)
    for table in db.RAW_TABLES:            # another mailbox: half the messages, numbered otherwise
        cols = [r[1] for r in mailbox.execute(f"PRAGMA table_info({table})")]
        pick = ", ".join(f"{c} + 1000" if (table, c) in {("messages", "id"), ("message_addresses", "message_id")} else c
                         for c in cols)
        where = {"messages": "WHERE id % 2", "message_addresses": "WHERE message_id % 2"}.get(table, "")
        mailbox.execute(f"INSERT INTO {table}{db.STAGED} SELECT {pick} FROM {table} {where}")
    db.swap_raw(mailbox)
    mailbox.execute("UPDATE message_flags SET message_id = message_id + 1000")
    mailbox.commit()
    assert not mailfacts.lines_ready(mailbox)
    asked = _asked_directly(mailbox)
    mailfacts.refresh(mailbox)
    assert _answers(mailbox) == asked


def test_each_text_is_read_once(mailbox, monkeypatch):
    mailfacts.refresh(mailbox)
    first = resolve.mentions(mailbox)
    read = []
    real = resolve._told_in_mail
    monkeypatch.setattr(resolve, "_told_in_mail", lambda subject, body: read.append(body) or real(subject, body))
    assert resolve.mentions(mailbox) == first and read == []
    mailbox.execute("UPDATE messages SET body = 'beto@lima.dev' WHERE id = (SELECT MIN(message_id) FROM message_flags"
                    " WHERE from_me = 0 AND is_bulk = 0 AND is_spam = 0)")
    resolve.mentions(mailbox)
    assert read == ["beto@lima.dev"]


def test_two_jobs_reading_the_mail_at_once_keep_each_answer_once(mailbox, tmp_path):
    mailfacts.refresh(mailbox)
    mailbox.commit()
    path = tmp_path / "two.db"
    copy = sqlite3.connect(path)
    mailbox.backup(copy)
    copy.execute("PRAGMA journal_mode = WAL")      # as db.connect leaves every base
    copy.close()
    first = resolve.mentions(mailbox)

    other = sqlite3.connect(path)

    class Slow(sqlite3.Connection):
        def commit(self):                  # the other job goes first, after this one chose what to read
            super().commit()
            if not other.execute("SELECT 1 FROM mail_told").fetchone():
                resolve.mentions(other)
                other.commit()

    con = sqlite3.connect(path, factory=Slow)
    assert resolve.mentions(con) == first
    assert other.execute("SELECT COUNT(*) FROM mail_told").fetchone()[0] > 9
    con.close()
    other.close()


def _ranking(con) -> list:
    return con.execute("SELECT * FROM closeness ORDER BY person_id").fetchall()


def test_closeness_from_the_stream_is_closeness_from_the_messages():
    con = synthetic_db()
    identity._derive(con)
    con.execute("UPDATE people SET n_out = 1, n_in_personal = 1, chat_in = 1, chat_out = 1 WHERE is_me = 0")
    far = int(4e9)                         # a broken date, far in the future
    con.execute("UPDATE messages SET ts = ? WHERE id = 3", (far,))
    con.execute("UPDATE messages SET body_new = ? WHERE id = 1", ("palavra " * 900,))
    con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text)"
                " SELECT thread_id, ?, NULL, 1, 'text', 'do futuro' FROM chat_messages LIMIT 1", (far,))
    con.commit()
    interactions.build(con, quiet=True)
    closeness.build(con)
    assert not mailfacts.facts_ready(con)
    asked, whole = _ranking(con), sorted(closeness._day_sums(con))
    mailfacts.refresh(con)
    interactions.build(con, quiet=True)
    used = []
    con.set_trace_callback(used.append)
    closeness.build(con)
    con.set_trace_callback(None)
    assert any("FROM interactions UNION ALL" in sql for sql in used)
    assert asked and _ranking(con) == asked and sorted(closeness._day_sums(con)) == whole
    assert closeness.is_current(con)
    # A text cut again after the stream was built: the messages are read, not the stream.
    con.execute("UPDATE messages SET body_new = 'curto' WHERE id = 1")
    assert not closeness.is_current(con) and sorted(closeness._day_sums(con)) != whole


STANDS_ON = {
    "the day": lambda con, monkeypatch: None,
    "an organisation": lambda con, _m: con.execute("INSERT INTO owner_kind VALUES (4, 'organizacao', 9)"),
    "a name": lambda con, _m: con.execute("UPDATE people SET name = 'Lima' WHERE id = 3"),
    "a chat message": lambda con, _m: con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text)"
                                                  " SELECT thread_id, ts, 1, 'text', 'oi' FROM chat_messages LIMIT 1"),
    "a preference": lambda con, m: m.setattr(settings, "values", lambda _v=settings.values: _v() | {"closeness_reply_days": 3}),
}


@pytest.mark.parametrize("what", STANDS_ON)
def test_the_ranking_is_current_until_something_it_stands_on_changes(monkeypatch, what):
    con = synthetic_db()
    identity._derive(con)
    kinds.ensure_schema(con)
    con.execute("UPDATE people SET n_out = 1, n_in_personal = 1 WHERE is_me = 0")
    mailfacts.refresh(con)
    con.commit()
    interactions.build(con, quiet=True)
    today = date(2026, 11, 20)
    assert not closeness.is_current(con, today)
    closeness.build(con, today)
    assert closeness.is_current(con, today)
    STANDS_ON[what](con, monkeypatch)
    assert not closeness.is_current(con, date(2026, 11, 21) if what == "the day" else today)
