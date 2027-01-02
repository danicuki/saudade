"""What the mailbox says about its addresses, in small tables.

People are joined again after every import and many clicks, and each time the same questions
went to every message: under which names an address writes, which lists and long threads it is
in, who answers for whom, what people wrote in their mails. The answers change only when the
mail changes, so they are worked out once (`refresh`, called by the jobs that join people) and
read from here.

- `mail_lines`: one short row per message (date, thread, list, length of the new text), so that
  nobody walks over the texts to read a date. Triggers keep it right, message by message.
- `FACTS`: what is asked of the addresses. Triggers on the mail tables forget them (the
  `mail_facts` mark in `meta`) at the first change, and a table dropped and made again (an
  ingest, `identify`) takes its triggers along: `facts_ready` sees both.
- `mail_told`: what each of the `READERS` found in a text (contacts, languages, gender), so that
  a text is read once and not at every mail that arrives.

Where the tables are not ready (a base made by hand, a screen open right after an import),
the same questions go to the mail tables themselves. Only `told` commits.
"""

from __future__ import annotations

import json
import zlib

from . import db

VERSION = "1"        # bump when a table below changes, so they are made again
BIG_THREAD = 8       # a conversation with more addresses than this is a community (resolve.MAX_PARTIES)
BATCH = 2000         # texts read at a time, about a second of holding the base
# Who reads the texts, each a bit of `mail_lines.told`: resolve.mentions, languages, gender (what
# people say of themselves, how the owner greets them).
CONTACTS, LANGUAGES, GENDER_SELF, GENDER_GREETING = READERS = (1, 2, 4, 8)
MAIL_TABLES = ("messages", "message_addresses", "message_flags", "meta")

_LINE = "id, ts, gm_thrid, list_id, COALESCE(LENGTH(body_new), 0) AS chars"
LINES_SCHEMA = f"""
DROP TRIGGER IF EXISTS trg_mail_line_ai;
DROP TRIGGER IF EXISTS trg_mail_line_ad;
DROP TRIGGER IF EXISTS trg_mail_line_au;
DROP TABLE IF EXISTS mail_lines;
CREATE TABLE mail_lines (
    id INTEGER PRIMARY KEY,      -- messages.id
    ts INTEGER, gm_thrid TEXT, list_id TEXT,
    chars INTEGER NOT NULL,      -- length of body_new
    told INTEGER NOT NULL        -- the READERS that read its text
);
INSERT INTO mail_lines SELECT {_LINE}, 0 FROM messages;
DROP TABLE IF EXISTS mail_told;
CREATE TABLE mail_told (
    reader INTEGER NOT NULL, message_id INTEGER NOT NULL,
    said TEXT NOT NULL,          -- JSON; a text that says nothing has no row
    PRIMARY KEY (reader, message_id)
) WITHOUT ROWID;
"""
_DROP_LINE = ("DELETE FROM mail_lines WHERE id = {row}.id;"
              f" DELETE FROM mail_told WHERE reader IN {READERS} AND message_id = {{row}}.id;")
_OLD_LINE = _DROP_LINE.format(row="OLD")
_NEW_LINE = _DROP_LINE.format(row="NEW") + """ INSERT INTO mail_lines
    VALUES (NEW.id, NEW.ts, NEW.gm_thrid, NEW.list_id, COALESCE(LENGTH(NEW.body_new), 0), 0);"""
_LATE = "DELETE FROM meta WHERE key = 'interactions_until';"     # closeness must not read the old stream
_FORGET = "DELETE FROM meta WHERE key IN ('mail_facts', 'interactions_until');"
LINE_TRIGGERS = {
    "trg_mail_line_ai": f"AFTER INSERT ON messages BEGIN {_NEW_LINE} {_FORGET} END",
    "trg_mail_line_ad": f"AFTER DELETE ON messages BEGIN {_OLD_LINE} {_FORGET} END",
    "trg_mail_line_au": ("AFTER UPDATE OF id, ts, subject, gm_thrid, list_id, body, body_new ON messages"
                         f" BEGIN {_OLD_LINE} {_NEW_LINE} {_LATE} END"),
}
FACT_TRIGGERS = {"trg_mail_facts_msg": f"AFTER UPDATE OF id, gm_thrid, list_id ON messages BEGIN {_FORGET} END"} | {
    f"trg_mail_facts_{short}_{when.lower()}": f"AFTER {when} ON {table} BEGIN {_FORGET} END"
    for short, table in (("adr", "message_addresses"), ("flg", "message_flags"))
    for when in ("INSERT", "UPDATE", "DELETE")
}

# Each fact in the order the question always gave its rows: where two answers are as good, the
# first one wins. {lines} and {mail_via} stand for the tables, or for the same question asked now.
_KEPT = "f.is_spam = 0 AND COALESCE(f.is_draft, 0) = 0"
_PERSONAL = "f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0"   # a mail someone wrote to the owner
_PARTY = "a.role IN ('from', 'to', 'cc', 'reply_to')"
# Messages behind "X via List" are kept one by one: whose Reply-To counts is decided by the reader.
_VIA_MESSAGE = "CASE WHEN m.id IN (SELECT message_id FROM {mail_via}) THEN %s END"
FACTS = {
    "mail_names": """
        SELECT address_id, name, SUM(role = 'from') AS n_from, COUNT(*) AS n FROM message_addresses
        WHERE name IS NOT NULL GROUP BY address_id, name""",
    "mail_writers": "SELECT DISTINCT address_id FROM message_addresses WHERE role = 'from'",
    "mail_senders": """
        SELECT t.address_id, COUNT(DISTINCT f.address_id) AS n FROM message_addresses t
        JOIN message_addresses f ON f.message_id = t.message_id AND f.role = 'from'
        JOIN message_flags fl ON fl.message_id = t.message_id
        WHERE t.role IN ('to', 'cc') AND fl.from_me = 0 GROUP BY 1 HAVING COUNT(DISTINCT f.address_id) >= 5""",
    "mail_listed": """
        SELECT ma.address_id, COUNT(DISTINCT ma.message_id) AS n FROM message_addresses ma
        JOIN {lines} m ON m.id = ma.message_id
        WHERE ma.role IN ('to', 'cc') AND m.list_id IS NOT NULL GROUP BY 1
        HAVING COUNT(DISTINCT ma.message_id) >= 5""",
    "mail_reply_names": """
        SELECT address_id, name FROM message_addresses WHERE role = 'reply_to' AND name IS NOT NULL
        GROUP BY address_id, name ORDER BY address_id, MAX(message_id), MAX(rowid)""",
    "mail_replies": f"""
        SELECT w.address_id AS from_id, r.address_id AS reply_id, COUNT(*) AS n FROM message_addresses w
        JOIN message_addresses r ON r.message_id = w.message_id AND r.role = 'reply_to'
        JOIN message_flags f ON f.message_id = w.message_id
        WHERE w.role = 'from' AND r.address_id != w.address_id AND {_PERSONAL}
        GROUP BY 1, 2 ORDER BY 1, MIN(w.message_id), 2""",
    "mail_relayed": """
        SELECT r.address_id, f.name, COUNT(*) AS n FROM message_addresses r
        JOIN message_addresses f ON f.message_id = r.message_id AND f.role = 'from'
        WHERE r.role = 'reply_to' AND f.name LIKE '% (via %' GROUP BY 1, 2""",
    "mail_via": f"""
        SELECT w.message_id, w.address_id AS from_id, w.name AS from_name, r.address_id AS reply_id, r.name AS reply_name
        FROM message_flags f
        CROSS JOIN message_addresses w ON w.message_id = f.message_id AND w.role = 'from'
        CROSS JOIN message_addresses r ON r.message_id = f.message_id AND r.role = 'reply_to'
        WHERE w.name LIKE '% via %' AND {_KEPT}""",
    "mail_list_people": f"""
        SELECT DISTINCT m.list_id, a.address_id, {_VIA_MESSAGE % "m.id"} AS via_id, {_VIA_MESSAGE % "a.role"} AS role
        FROM message_flags f CROSS JOIN {{lines}} m ON m.id = f.message_id
        CROSS JOIN message_addresses a ON a.message_id = m.id
        WHERE m.list_id IS NOT NULL AND m.list_id != '' AND {_KEPT} AND {_PARTY}""",
    "mail_thread_people": f"""
        WITH found AS (
            SELECT DISTINCT COALESCE(NULLIF(m.gm_thrid, ''), 'm' || m.id) AS thread, a.address_id,
                   {_VIA_MESSAGE % "m.id"} AS via_id, {_VIA_MESSAGE % "a.role"} AS role
            FROM message_flags f CROSS JOIN {{lines}} m ON m.id = f.message_id
            CROSS JOIN message_addresses a ON a.message_id = m.id
            WHERE (m.list_id IS NULL OR m.list_id = '') AND {_KEPT} AND {_PARTY}
        )
        SELECT * FROM found WHERE thread IN (
            SELECT thread FROM found GROUP BY thread HAVING COUNT(DISTINCT address_id) > {BIG_THREAD})""",
    "mail_parties": """
        SELECT DISTINCT addresses FROM (
            SELECT GROUP_CONCAT(address_id) AS addresses FROM (
                SELECT DISTINCT a.message_id, a.address_id FROM message_flags f
                CROSS JOIN message_addresses a ON a.message_id = f.message_id WHERE f.is_spam = 0 AND f.is_bulk = 0)
            GROUP BY message_id HAVING COUNT(*) > 1)""",
}


def _has_all(con, names, kind: str = "table") -> bool:
    found = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = ? AND name IN (SELECT value FROM json_each(?))",
                        (kind, json.dumps(list(names)))).fetchone()[0]
    return found == len(names)


def lines_ready(con) -> bool:
    return (_has_all(con, (*MAIL_TABLES, "mail_lines", "mail_told")) and _has_all(con, LINE_TRIGGERS, "trigger")
            and db.get_meta(con, "mail_lines") == VERSION)


def facts_ready(con) -> bool:
    return (lines_ready(con) and _has_all(con, FACTS) and _has_all(con, FACT_TRIGGERS, "trigger")
            and db.get_meta(con, "mail_facts") == VERSION)


def lines(con) -> str:
    """What to read FROM for a message's id, ts, gm_thrid, list_id and chars."""
    return "mail_lines" if lines_ready(con) else f"(SELECT {_LINE} FROM messages)"


def rows(con, fact: str, tail: str = "", args=()):
    """The rows of one of FACTS; `tail` is a WHERE or ORDER BY on its columns."""
    if facts_ready(con):
        return con.execute(f"SELECT * FROM {fact} {tail}", args)
    via = f"({FACTS['mail_via']})"
    return con.execute(f"SELECT * FROM ({FACTS[fact].format(lines=lines(con), mail_via=via)}) {tail}", args)


def refresh(con) -> None:
    """Make whatever is missing or was forgotten, in the caller's transaction."""
    if not _has_all(con, MAIL_TABLES) or facts_ready(con):
        return
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
        if facts_ready(con):      # another job made them while this one waited
            return
    if not lines_ready(con):
        db.ddl(con, LINES_SCHEMA)
        _watch(con, LINE_TRIGGERS)
        db.set_meta(con, "mail_lines", VERSION)
    for name, question in FACTS.items():
        con.execute(f"DROP TABLE IF EXISTS {name}")
        con.execute(f"CREATE TABLE {name} AS {question.format(lines='mail_lines', mail_via='mail_via')}")
    _watch(con, FACT_TRIGGERS)
    db.set_meta(con, "mail_facts", VERSION)


def _watch(con, triggers: dict[str, str]) -> None:
    for name, body in triggers.items():
        con.execute(f"DROP TRIGGER IF EXISTS {name}")
        con.execute(f"CREATE TRIGGER {name} {body}")


def told(con, reader: int, tell, *, of: str, where: str, cols: str, text: str, rule: str, worth: str = "1",
         args=(), keep: bool = True):
    """(*cols, what `tell(subject, text)` gave) for each row of `of` whose mail says something,
    by message. `of` names the mail's line `m` (see `lines`); `text` and `worth` (which texts are
    read at all) are SQL on `messages m`; `rule` changes when `tell` would answer otherwise.
    With `mail_lines` at hand each text is read once and the answer kept. With `keep`, the new
    texts are read first, a batch at a time, and each batch is committed: the first reading of a
    whole archive takes minutes and holds nobody. Without it nothing is written."""
    ready = lines_ready(con)
    mark = str(zlib.crc32(f"{VERSION}|{text}|{worth}|{rule}".encode()))
    if ready and keep:
        if db.get_meta(con, f"mail_told:{reader}") != mark:
            con.execute("DELETE FROM mail_told WHERE reader = ?", (reader,))
            con.execute("UPDATE mail_lines SET told = told - ? WHERE told & ?", (reader, reader))
            db.set_meta(con, f"mail_told:{reader}", mark)
        unread = [mid for (mid,) in con.execute(
            f"SELECT DISTINCT m.id FROM {of} WHERE {where} AND NOT m.told & {reader}", args)]
        for start in range(0, len(unread), BATCH):
            batch = (json.dumps(unread[start:start + BATCH]),)
            con.commit()
            con.execute("BEGIN IMMEDIATE")      # a text changed after it was read would keep the old answer
            found = [(reader, mid, json.dumps(said, ensure_ascii=False, separators=(",", ":"))) for mid, *read in con.execute(
                f"SELECT m.id, m.subject, {text} FROM messages m JOIN mail_lines l ON l.id = m.id"     # another job may have
                f" WHERE m.id IN (SELECT value FROM json_each(?)) AND NOT l.told & {reader} AND ({worth})",  # read it meanwhile
                batch) if (said := tell(*read)) is not None]
            con.executemany("INSERT INTO mail_told VALUES (?, ?, ?)", found)
            con.execute(f"UPDATE mail_lines SET told = told | {reader} WHERE id IN (SELECT value FROM json_each(?))", batch)
        con.commit()
    kept, answers = "0, NULL", ""
    if ready and db.get_meta(con, f"mail_told:{reader}") == mark:
        kept, answers = f"m.told & {reader}, t.said", f"LEFT JOIN mail_told t ON t.reader = {reader} AND t.message_id = m.id"
    last, said = None, None
    for mid, read, answer, *row in con.execute(
            f"SELECT m.id, {kept}, {cols} FROM {of} {answers} WHERE {where} ORDER BY m.id", args):
        if mid != last:
            last = mid
            if read:
                said = json.loads(answer) if answer else None
            else:
                found = con.execute(f"SELECT m.subject, {text} FROM messages m WHERE m.id = ? AND ({worth})", (mid,)).fetchone()
                said = tell(*found) if found else None
        if said is not None:
            yield (*row, said)
