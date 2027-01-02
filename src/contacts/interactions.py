"""One stream of every contact with each person, whatever the channel.

Each row is one message or call between the owner and one person: personal
email (theirs when not bulk; the owner's when sent to five people or fewer, as
in `closeness`), every one-to-one chat of every messenger (the channel is the
chat's source), and calls. Group chats are left out on purpose: being in the
same group of two hundred people is not talking to someone; the dossier lists
those groups apart. Each message counts once and for one person: an email that
reached two of someone's addresses is one contact, and a one-to-one chat on a
number two people share goes to one of them (see `chat_pairs`). `closeness`
reads the same pairs, so the ranking and the dossier agree.

`people.id` changes on every rebuild of people, so the stream is rebuilt in
full, with set-based SQL, whenever the people or the sources change (a cheap
fingerprint tells). It takes seconds; nothing here is expensive to redo.

Two summaries and one index are derived from the stream and live and die with
it (`derive`): `interaction_channels` (one row per person and channel),
`interaction_years` (one row per person and UTC year) and an index by month-day,
so "this date in earlier years" reads a few hundred rows, not the whole stream.
"""

from __future__ import annotations

import time

from . import db, i18n, mailfacts, markers

VERSION = "4"            # bump when the rows or what is derived from them change, so the stream is redone
MIN_TS = 631152000       # 1990-01-01: earlier dates are broken headers
FUTURE_SLACK = 2 * 86400  # clocks and time zones; anything beyond is a broken date too

SCHEMA = [
    """CREATE TABLE interactions (
        person_id INTEGER NOT NULL,   -- people.id of this build (see fingerprint)
        ts INTEGER NOT NULL,          -- UTC epoch seconds
        day TEXT NOT NULL,            -- YYYY-MM-DD (UTC)
        channel TEXT NOT NULL,        -- email | whatsapp | signal | telegram | linkedin | facebook | ...
        direction TEXT NOT NULL,      -- in (they wrote or called) | out (the owner did)
        chars INTEGER NOT NULL,       -- length of what was newly written or transcribed (0 for calls and untranscribed media)
        thread_ref TEXT,              -- 'email:<gmail thread>' or 'chat:<chat_threads.id>'
        kind TEXT NOT NULL            -- text | voice | media | sticker | call | contact | deleted | other
    )""",
    # Per person and channel, so the people list and the reach ranking need no scan.
    """CREATE TABLE interaction_channels (
        person_id INTEGER NOT NULL,
        channel TEXT NOT NULL,
        n_in INTEGER NOT NULL,        -- messages from them (calls apart)
        n_out INTEGER NOT NULL,       -- messages from the owner (calls apart)
        n_calls INTEGER NOT NULL,
        chars INTEGER NOT NULL,
        first_ts INTEGER, last_ts INTEGER,
        PRIMARY KEY (person_id, channel)
    )""",
    # Per person and year, so a year of someone's life is one row (Rewind counts from this and a slice of the stream).
    """CREATE TABLE interaction_years (
        person_id INTEGER NOT NULL,
        year INTEGER NOT NULL,        -- UTC year of `day`
        days INTEGER NOT NULL,        -- distinct days with contact
        n_in INTEGER NOT NULL,        -- messages from them (calls apart)
        n_out INTEGER NOT NULL,       -- messages from the owner (calls apart)
        n_calls INTEGER NOT NULL,
        first_ts INTEGER NOT NULL, last_ts INTEGER NOT NULL,
        PRIMARY KEY (person_id, year)
    ) WITHOUT ROWID""",
]
TABLES = ("interactions", "interaction_channels", "interaction_years")

# CROSS JOIN pins the order: the flags are read per message found, never scanned per address
# (left to the planner, a fresh archive took 20 minutes instead of a second).
# Personal email between the owner and each person -> (person_id, message_id), once per pair
# however many of the person's addresses, or roles (to and cc), the message carries.
# `closeness` reads the same pairs, so the ranking and the dossier count the same mail.
EMAIL_HITS = """
    SELECT DISTINCT pi.person_id, a.message_id
    FROM person_identities pi
    JOIN people p ON p.id = pi.person_id AND p.is_me = 0
    JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'
    JOIN addresses ad ON ad.email = i.value
    JOIN message_addresses a ON a.address_id = ad.id
    CROSS JOIN message_flags f ON f.message_id = a.message_id
    WHERE f.is_spam = 0 AND (
          (a.role = 'from' AND f.from_me = 0 AND f.is_bulk = 0)
       OR (a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.n_rcpt <= 5 AND f.is_draft = 0))
"""

EMAIL_SQL = f"""
INSERT INTO interactions
WITH hits AS ({EMAIL_HITS})
SELECT h.person_id, m.ts, date(m.ts, 'unixepoch'), 'email',
       CASE WHEN f.from_me THEN 'out' ELSE 'in' END,
       m.chars, 'email:' || COALESCE(m.gm_thrid, 'm' || m.id), 'text'
FROM hits h
JOIN {{lines}} m ON m.id = h.message_id
JOIN message_flags f ON f.message_id = h.message_id
WHERE m.ts BETWEEN :min_ts AND :max_ts
"""

CHAT_SQL = """
INSERT INTO interactions
WITH pairs AS ({pairs})
SELECT pr.person_id, m.ts, date(m.ts, 'unixepoch'), pr.source,
       CASE WHEN m.from_me THEN 'out' ELSE 'in' END,
       {length}, 'chat:' || pr.thread_id, m.kind
FROM pairs pr
JOIN chat_messages m ON m.thread_id = pr.thread_id{vt_join}
WHERE m.ts BETWEEN :min_ts AND :max_ts
"""


def voice_chars_sql(con, msg_alias: str = "m") -> tuple[str, str]:
    """(length_expr, join_sql) for a chat message's written or transcribed character length.
    Voice transcriptions (`voice_transcripts.text`, non-empty, linked via `chat_media.sha256`
    with `kind = 'voice'`) are summed once per message so multiple media rows never duplicate
    the message. Without either table or without a transcription, falls back to `m.text`."""
    base = f"COALESCE(LENGTH({msg_alias}.text), 0)"
    if not (_has(con, "chat_media") and _has(con, "voice_transcripts")):
        return base, ""
    join = f"""
LEFT JOIN (
    SELECT cm.message_id, SUM(LENGTH(vt.text)) AS chars
    FROM chat_media cm
    JOIN voice_transcripts vt ON vt.sha256 = cm.sha256
    WHERE cm.kind = 'voice' AND vt.text IS NOT NULL AND vt.text != ''
    GROUP BY cm.message_id
) _vt ON _vt.message_id = {msg_alias}.id"""
    return f"({base} + COALESCE(_vt.chars, 0))", join


def said_sql(con, msg_alias: str = "m", mark: bool = True) -> str:
    """SQL for what a chat message says: its typed text, and what was said in it when it is a
    transcribed voice message. NULL when it says nothing. With `mark`, the spoken part comes after
    `markers.TRANSCRIBED`, so whoever reads it knows a transcription can hold mistakes; topic
    vectors leave it out, or voice messages would look alike whatever their subject.
    A message without a transcription gives exactly its `text`, so nothing built from it changes."""
    typed = f"{msg_alias}.text"
    if not (_has(con, "chat_media") and _has(con, "voice_transcripts")):
        return typed
    spoken = ("(SELECT GROUP_CONCAT(TRIM(vt.text), ' ') FROM chat_media vm"
              " JOIN voice_transcripts vt ON vt.sha256 = vm.sha256"
              f" WHERE vm.message_id = {msg_alias}.id AND vm.kind = 'voice' AND TRIM(COALESCE(vt.text, '')) != '')")
    before = f"'{markers.TRANSCRIBED} ' || " if mark else ""
    return (f"CASE WHEN TRIM(COALESCE({typed}, '')) = '' THEN COALESCE({before}{spoken}, {typed})"
            f" ELSE {typed} || COALESCE(' ' || {before}{spoken}, '') END")


def chat_pairs(con, person: str | None = None) -> str:
    """SQL for each one-to-one chat and the one person it is with -> (person_id, thread_id, source).
    A number can sit in two people (a shared landline, a number that changed hands, two cards
    whose names did not match): its chat then goes to the one whose card from that same
    messenger carries the number (the name the messenger itself shows), else to the one with
    the smallest uid, never to both. `closeness` reads the same pairs, and so do the message
    snippets (`classify.snippets`) and the topics of each person.

    `person`, an SQL parameter such as ':person_id', ranks only the chats that person is in:
    the same pairs for them, without ranking every chat (about 1 ms instead of 20)."""
    named = "0"
    if all(_has(con, t) for t in ("cards", "card_identities", "person_cards")):
        named = ("EXISTS (SELECT 1 FROM person_cards pc JOIN cards k ON k.id = pc.card_id AND k.origin = t.source"
                 " JOIN card_identities ci ON ci.card_id = k.id AND ci.identity_id = cm.identity_id"
                 " WHERE pc.person_id = pi.person_id)")
    only = ""
    if person:
        only = (" AND t.id IN (SELECT cm2.thread_id FROM person_identities pi2 JOIN chat_members cm2"
                f" ON cm2.identity_id = pi2.identity_id WHERE pi2.person_id = {person})")
    return f"""
    SELECT person_id, thread_id, source FROM (
        SELECT c.person_id, c.thread_id, c.source,
               ROW_NUMBER() OVER (PARTITION BY c.thread_id
                                  ORDER BY c.named DESC, p.uid IS NULL, p.uid, c.person_id) AS rank
        FROM (SELECT pi.person_id, t.id AS thread_id, t.source, MAX({named}) AS named
              FROM chat_threads t
              JOIN chat_members cm ON cm.thread_id = t.id
              JOIN person_identities pi ON pi.identity_id = cm.identity_id
              WHERE t.is_group = 0{only}
              GROUP BY pi.person_id, t.id) c
        JOIN people p ON p.id = c.person_id AND p.is_me = 0)
    WHERE rank = 1
    """

CHANNELS_SQL = """
INSERT INTO interaction_channels
SELECT person_id, channel,
       SUM(direction = 'in' AND kind != 'call'), SUM(direction = 'out' AND kind != 'call'),
       SUM(kind = 'call'), SUM(chars), MIN(ts), MAX(ts)
FROM interactions GROUP BY person_id, channel
"""

YEARS_SQL = """
INSERT INTO interaction_years
SELECT person_id, CAST(substr(day, 1, 4) AS INTEGER), COUNT(DISTINCT day),
       SUM(direction = 'in' AND kind != 'call'), SUM(direction = 'out' AND kind != 'call'),
       SUM(kind = 'call'), MIN(ts), MAX(ts)
FROM interactions GROUP BY 1, 2
"""

# What `derive` adds to a filled stream. The month-day index is on an expression: a query uses
# it only when it writes the same `substr(day, 6)`.
DERIVED_INDEXES = (
    "CREATE INDEX idx_ic_last ON interaction_channels(last_ts, person_id)",
    "CREATE INDEX idx_iy_year ON interaction_years(year, days)",
    "CREATE INDEX idx_interactions_md ON interactions(substr(day, 6), person_id)",
)


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def fingerprint(con) -> str:
    """Changes whenever people are rebuilt or messages are imported (a few ms)."""
    parts = [VERSION]
    parts += con.execute("SELECT COUNT(*), TOTAL(person_id * identity_id) FROM person_identities").fetchone()
    parts += con.execute("SELECT COUNT(*), MAX(id) FROM chat_threads").fetchone()
    parts += con.execute("SELECT COUNT(*), MAX(id) FROM chat_messages").fetchone()
    if _has(con, "messages"):
        parts += con.execute("SELECT COUNT(*), MAX(id) FROM messages").fetchone()
    if _has(con, "message_flags"):  # redone by `identify`, which is always followed by a people rebuild
        parts += con.execute("SELECT COUNT(*) FROM message_flags").fetchone()
    if _has(con, "chat_media") and _has(con, "voice_transcripts"):
        parts += con.execute(
            "SELECT COUNT(*), TOTAL(LENGTH(vt.text))"
            " FROM chat_media cm JOIN voice_transcripts vt ON vt.sha256 = cm.sha256"
            " WHERE cm.kind = 'voice' AND vt.text IS NOT NULL AND vt.text != ''"
        ).fetchone()
    else:
        parts += (0, 0.0)
    return "|".join(str(p) for p in parts)


def is_fresh(con) -> bool:
    return (_has(con, "interaction_channels") and _has(con, "interaction_years")
            and db.get_meta(con, "interactions_fingerprint") == fingerprint(con))


def derive(con) -> None:
    """Fill the two summaries from the stream and create their indexes. The stream is filled and
    the summaries are empty (as right after `SCHEMA`); `build` and hand-made test bases call it."""
    con.execute(CHANNELS_SQL)
    con.execute(YEARS_SQL)
    for statement in DERIVED_INDEXES:
        con.execute(statement)


def build(con, quiet: bool = False) -> dict[str, int]:
    """Rebuild the whole stream in one transaction (readers keep the old one meanwhile).
    Commits whatever the connection had pending first. Returns the number of rows per channel."""
    started = time.monotonic()
    con.commit()
    con.execute("BEGIN IMMEDIATE")
    try:
        for table in TABLES:
            con.execute(f"DROP TABLE IF EXISTS {table}")
        for statement in SCHEMA:
            con.execute(statement)
        params = {"min_ts": MIN_TS, "max_ts": int(time.time()) + FUTURE_SLACK}
        if all(_has(con, t) for t in ("messages", "message_addresses", "addresses", "message_flags")):
            con.execute(EMAIL_SQL.format(lines=mailfacts.lines(con)), params)
        chat_len, vt_join = voice_chars_sql(con, "m")
        con.execute(CHAT_SQL.format(pairs=chat_pairs(con), length=chat_len, vt_join=vt_join), params)
        con.execute("CREATE INDEX idx_interactions_person ON interactions(person_id, ts)")
        derive(con)
        db.set_meta(con, "interactions_fingerprint", fingerprint(con))
        db.set_meta(con, "interactions_until", params["max_ts"])
        con.commit()
    except BaseException:
        con.rollback()
        raise
    by_channel = dict(con.execute("SELECT channel, COUNT(*) FROM interactions GROUP BY channel ORDER BY 2 DESC"))
    if not quiet:
        n_people = con.execute("SELECT COUNT(DISTINCT person_id) FROM interaction_channels").fetchone()[0]
        n_calls = con.execute("SELECT TOTAL(n_calls) FROM interaction_channels").fetchone()[0]
        print(i18n.t(
            "Interações: {total} mensagens e ligações com {people} pessoas ({calls} ligações), em {sec} s.",
            total=i18n.fmt_num(sum(by_channel.values())),
            people=i18n.fmt_num(n_people),
            calls=i18n.fmt_num(int(n_calls)),
            sec=f"{time.monotonic() - started:.1f}",
        ))
        channels = ", ".join(f"{channel} {i18n.fmt_num(n)}" for channel, n in by_channel.items())
        print("  " + i18n.t("por canal: {channels}", channels=channels))
    return by_channel


def ensure(con) -> bool:
    """Rebuild the stream if people or sources changed since it was built. True if rebuilt."""
    if is_fresh(con):
        return False
    build(con, quiet=True)
    return True


# --- command line ------------------------------------------------------------------


def register(sub) -> list[str]:
    sub.add_parser("interactions", help="refaz o fluxo único de contatos (e-mail, mensageiros, ligações) por pessoa")
    return ["interactions"]


def run(args) -> None:
    con = db.connect()
    build(con)
    con.close()
