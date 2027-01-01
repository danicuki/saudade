"""SQLite schema.

Two kinds of tables, kept strictly apart:
- raw tables, rebuilt from the mbox by `contacts ingest` (safe to drop);
- curated tables, holding what the owner confirmed or corrected by hand.
  Nothing automatic ever overwrites those.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from pathlib import Path

from .paths import DATA, DB, SOURCES

WEB_WAIT = 120  # seconds a web request waits for a write lock held by a job
# The write-ahead log grows to the size of the largest transaction (an ingest, a rebuild) and
# SQLite then keeps that space: this is how much of it is left on the disk afterwards.
WAL_KEPT_BYTES = 64 * 2**20
WAL_HELD_BYTES = 500 * 2**20   # still this large after an update: another program is reading, and holds it
WAL_TRY_MS = 1000              # how long shrink_log waits for a reader or a writer before giving up

RAW_TABLES = ("messages", "addresses", "message_addresses", "message_labels", "attachments")
STAGED = "_new"  # suffix of the raw tables while `contacts ingest` fills them (see stage_raw)

RAW_SCHEMA = """
CREATE TABLE messages (
    id INTEGER PRIMARY KEY,
    gm_msgid TEXT,
    gm_thrid TEXT,
    message_id TEXT,
    in_reply_to TEXT,
    ts INTEGER,              -- UTC epoch: Date header, else Gmail's internal date
    tz_min INTEGER,          -- sender's UTC offset in minutes (a location hint)
    internal_ts INTEGER,
    subject TEXT,
    list_id TEXT,
    has_unsub INTEGER,
    precedence TEXT,
    auto_submitted INTEGER,
    body TEXT,               -- cleaned text, quotes included
    body_new TEXT,           -- only what the sender newly wrote
    body_kind TEXT,          -- plain | html | none
    n_att INTEGER,
    size INTEGER,
    mbox_offset INTEGER,
    mbox_length INTEGER,
    mbox_file TEXT,          -- which account's mbox (data/takeout/<conta>.mbox or relay/gmail/...); NULL: all-mail.mbox
    parse_error TEXT
);
CREATE TABLE addresses (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    domain TEXT NOT NULL
);
CREATE TABLE message_addresses (
    message_id INTEGER NOT NULL,
    address_id INTEGER NOT NULL,
    role TEXT NOT NULL,      -- from | to | cc | bcc | reply_to
    name TEXT
);
CREATE TABLE message_labels (
    message_id INTEGER NOT NULL,
    label TEXT NOT NULL
);
CREATE TABLE attachments (
    message_id INTEGER NOT NULL,
    filename TEXT,
    content_type TEXT,
    size INTEGER
);
"""

RAW_INDEXES = """
CREATE INDEX idx_msg_ts ON messages(ts);
CREATE INDEX idx_msg_thrid ON messages(gm_thrid);
CREATE INDEX idx_msg_gm_msgid ON messages(gm_msgid);
CREATE INDEX idx_msg_message_id ON messages(message_id);
CREATE INDEX idx_ma_address ON message_addresses(address_id, role, message_id);
CREATE INDEX idx_ma_message ON message_addresses(message_id, role, address_id);
CREATE INDEX idx_ml_label ON message_labels(label, message_id);
CREATE INDEX idx_ml_message ON message_labels(message_id);
CREATE INDEX idx_att_message ON attachments(message_id);
"""

CURATED_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
-- Addresses that belong to the mailbox owner. Keyed by email (not address id)
-- so the owner's confirmations survive a re-ingest.
CREATE TABLE IF NOT EXISTS me (
    email TEXT PRIMARY KEY,
    source TEXT NOT NULL,        -- seed | sent | name | owner
    n_sent INTEGER DEFAULT 0,
    confirmed INTEGER            -- NULL = not reviewed, 1 = mine, 0 = not mine
);
-- Non-email identities (phones, messengers, accounts) the owner claimed as his own ("Isto sou eu").
CREATE TABLE IF NOT EXISTS me_identities (
    identity_id INTEGER PRIMARY KEY,
    created_at INTEGER
);

-- One row per way of reaching someone: an email address, a phone number, a
-- profile on some platform. Never dropped, so identity ids stay stable.
CREATE TABLE IF NOT EXISTS identities (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,          -- email | phone | whatsapp | signal | telegram | linkedin | facebook | twitter
    value TEXT NOT NULL,         -- canonical: lowercased email, E.164 phone, username
    UNIQUE (kind, value)
);
-- When each identity first entered the base; NULL = already existed before tracking began.
CREATE TABLE IF NOT EXISTS identity_seen (
    identity_id INTEGER PRIMARY KEY,
    first_seen INTEGER
);
CREATE INDEX IF NOT EXISTS idx_identity_seen_ts ON identity_seen(first_seen) WHERE first_seen IS NOT NULL;
-- The owner's verdict on whether two identities are the same person.
-- Keyed by identity, so it survives any rebuild.
CREATE TABLE IF NOT EXISTS link_decisions (
    a INTEGER NOT NULL,
    b INTEGER NOT NULL,
    same INTEGER NOT NULL,       -- 1 = same person, 0 = different people
    PRIMARY KEY (a, b)
);
-- Identities added by hand by the owner (e.g. an email address for a phone-only person).
-- Anchored to an identity the person already held, so it survives rebuilds and follows splits.
CREATE TABLE IF NOT EXISTS owner_identities (
    kind TEXT NOT NULL,          -- email (phone in the future)
    value TEXT NOT NULL,         -- canonical value (same normalization as identities.value)
    anchor INTEGER NOT NULL,     -- identity id the person held when the owner added this
    created_at INTEGER NOT NULL,
    PRIMARY KEY (kind, value)
);
-- Local voice message transcriptions keyed by content sha256; survives source re-imports and rebuilds.
CREATE TABLE IF NOT EXISTS voice_transcripts (
    sha256 TEXT PRIMARY KEY,
    text TEXT,
    folded TEXT,
    language TEXT,
    engine TEXT,
    model TEXT,
    seconds INTEGER,
    created_ts INTEGER
);
-- The owner's verdict ("ok" or "errado") on answers given by Ask, with optional correction.
CREATE TABLE IF NOT EXISTS ask_verdict (
    id TEXT PRIMARY KEY,          -- stable 16-hex hash of (question, person_uid, groups)
    question TEXT NOT NULL,
    person_uid TEXT,
    groups INTEGER NOT NULL,
    route TEXT NOT NULL,
    answer TEXT NOT NULL,
    citations TEXT NOT NULL,      -- JSON array of cited passage keys
    verdict TEXT NOT NULL,        -- ok | errado
    expected TEXT,
    created_at INTEGER NOT NULL
);
"""

# Filled by `contacts import`; each importer replaces only its own origin.
CARD_TABLES = ("cards", "card_identities")
CARD_SCHEMA = """
CREATE TABLE cards (
    id INTEGER PRIMARY KEY,
    origin TEXT NOT NULL,        -- agenda | signal | whatsapp | ...
    source TEXT NOT NULL,        -- which file the entry came from
    name TEXT, given TEXT, family TEXT, nickname TEXT,
    org TEXT, title TEXT, note TEXT, birthday TEXT,
    categories TEXT,             -- JSON array
    city TEXT, country TEXT
);
CREATE TABLE card_identities (
    card_id INTEGER NOT NULL,
    identity_id INTEGER NOT NULL,
    types TEXT,                  -- e.g. "cell", "home,work"
    raw TEXT                     -- as written in the address book
);
CREATE INDEX idx_ci_card ON card_identities(card_id);
CREATE INDEX idx_ci_identity ON card_identities(identity_id);
"""

# Conversations from messengers and social networks, one shape for every source.
# Each importer replaces only its own source's rows.
CHAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_threads (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,        -- signal | whatsapp | instagram | facebook
    ext_id TEXT,
    title TEXT,
    is_group INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_members (
    thread_id INTEGER NOT NULL,
    identity_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY,
    thread_id INTEGER NOT NULL,
    ts INTEGER,                  -- UTC epoch seconds
    sender_id INTEGER,           -- identity; NULL when written by the owner
    from_me INTEGER NOT NULL,
    kind TEXT NOT NULL,          -- text | voice | media | sticker | call | contact | deleted | other
    text TEXT,
    n_att INTEGER DEFAULT 0,
    n_reactions INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chat_media (
    message_id INTEGER NOT NULL,
    kind TEXT NOT NULL,          -- voice
    sha256 TEXT,                 -- NULL when the file did not come
    ext TEXT,
    mime TEXT,
    bytes INTEGER,
    seconds INTEGER,             -- NULL when the source does not say
    PRIMARY KEY (message_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_cm_thread ON chat_messages(thread_id, ts);
CREATE INDEX IF NOT EXISTS idx_chat_media_sha256 ON chat_media(sha256) WHERE sha256 IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cmem_thread ON chat_members(thread_id);
CREATE INDEX IF NOT EXISTS idx_cmem_identity ON chat_members(identity_id);
"""

# Weak signals of a relationship on social networks: likes, comments, mentions,
# follows, friendships, photo tags. Each importer replaces only its own source's rows.
SOCIAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS social_events (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,        -- facebook | twitter | linkedin | signal | whatsapp ...
    kind TEXT NOT NULL,          -- friend | follow | follower | like | comment | mention | reply |
                                 -- retweet | tag | event | poke | endorsement |
                                 -- block | mute (owner -> them) | not_registered (left Signal)
    ts INTEGER,                  -- UTC epoch; NULL when the export has no date
    identity_id INTEGER NOT NULL,-- the other person
    direction TEXT NOT NULL,     -- out (owner -> them) | in (them -> owner) | mutual
    automated INTEGER NOT NULL DEFAULT 0,  -- 1 = made by a bot or app, not by the owner
    ext_ref TEXT
);
CREATE INDEX IF NOT EXISTS idx_social_identity ON social_events(identity_id);
CREATE INDEX IF NOT EXISTS idx_social_source ON social_events(source, kind);
"""

# Which stable id each identity's person had: a rebuilt person inherits the uid most of
# its identities carried, so links, notes and campaign entries keep pointing at them.
REGISTRY_SCHEMA = """
CREATE TABLE IF NOT EXISTS person_registry (
    identity_id INTEGER PRIMARY KEY,
    uid TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_registry_uid ON person_registry(uid);
"""

# Rebuilt by `contacts people`.
PEOPLE_TABLES = ("people", "person_identities", "person_cards")
PEOPLE_SCHEMA = """
CREATE TABLE people (
    id INTEGER PRIMARY KEY,      -- valid within one build only; use uid across builds
    uid TEXT,                    -- stable across rebuilds (see person_registry)
    name TEXT,
    is_me INTEGER NOT NULL DEFAULT 0,
    n_emails INTEGER, n_phones INTEGER, n_cards INTEGER,
    in_agenda INTEGER NOT NULL DEFAULT 0,
    merged_by TEXT,              -- weakest evidence used: card | name | approx | NULL (single identity)
    n_in_personal INTEGER, n_out INTEGER, n_out_small INTEGER, n_out_direct INTEGER,
    first_ts INTEGER, last_ts INTEGER,
    chat_in INTEGER NOT NULL DEFAULT 0,      -- one-to-one chat messages they wrote
    chat_out INTEGER NOT NULL DEFAULT 0,     -- one-to-one chat messages the owner wrote
    chat_first_ts INTEGER, chat_last_ts INTEGER,
    n_groups INTEGER NOT NULL DEFAULT 0,     -- group chats shared with the owner
    kind TEXT NOT NULL DEFAULT 'pessoa',     -- pessoa | organizacao | outro (kinds.py decides)
    kind_by TEXT,                            -- who said so: dono | modelo | regra:... | NULL (default)
    name_auto TEXT                           -- automatic name computed before owner_name override
);
CREATE TABLE person_identities (
    person_id INTEGER NOT NULL,
    identity_id INTEGER NOT NULL
);
CREATE TABLE person_cards (
    person_id INTEGER NOT NULL,
    card_id INTEGER NOT NULL
);
CREATE UNIQUE INDEX idx_people_uid ON people(uid);
CREATE INDEX idx_pi_person ON person_identities(person_id);
CREATE INDEX idx_pi_identity ON person_identities(identity_id);
CREATE INDEX idx_pc_person ON person_cards(person_id);
"""


_CORE_SCHEMAS = (CURATED_SCHEMA, CHAT_SCHEMA, SOCIAL_SCHEMA, REGISTRY_SCHEMA)
_CORE_OBJECTS = frozenset(
    m.group(1)
    for schema in _CORE_SCHEMAS
    for m in re.finditer(r"CREATE\s+(?:TABLE|INDEX)\s+IF\s+NOT\s+EXISTS\s+(\w+)", schema)
)
_init_lock = threading.Lock()
_initialized: dict[str, tuple[int, int, int]] = {}  # resolved path -> (dev, ino, schema_version)


def _db_signature(db_path: Path, con: sqlite3.Connection) -> tuple[int, int, int] | None:
    try:
        st = db_path.stat()
    except OSError:
        return None
    sv = con.execute("PRAGMA schema_version").fetchone()[0]
    if not sv:
        return None
    return (st.st_dev, st.st_ino, sv)


def invalidate_init_cache(con: sqlite3.Connection | None = None) -> None:
    """Drop cached schema-initialization state for `con`'s database (or all databases)."""
    key = None
    if con is not None:
        try:
            for _, name, file in con.execute("PRAGMA database_list"):
                if name == "main" and file:
                    key = str(Path(file).resolve())
                    break
        except sqlite3.Error:
            key = None
    with _init_lock:
        if key is None:
            _initialized.clear()
        else:
            _initialized.pop(key, None)


def _init_schema(con: sqlite3.Connection) -> None:
    mode = (con.execute("PRAGMA journal_mode").fetchone() or ("",))[0].lower()
    if mode != "wal":
        con.execute("PRAGMA journal_mode=WAL")
    existing = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
    if not _CORE_OBJECTS <= existing:
        for schema in _CORE_SCHEMAS:
            ddl(con, schema)
        existing |= _CORE_OBJECTS
    if "people" in existing and not any(
            r[1] == "kind" for r in con.execute("PRAGMA table_info(people)")):
        from . import kinds  # people built before kinds existed: person or organisation, once

        kinds.ensure(con)
    if "voice_transcripts" in existing and "idx_voice_transcripts_unfolded" not in existing:
        from . import voice

        voice.ensure_folded(con)


def _owner_only(*folders) -> None:
    """chmod 0700 the private folders created before the umask (contacts/__init__.py) was
    set: data/ and sources/ hold the owner's whole history. Best effort: a folder that is
    not his, or a read-only file system, is left as it is."""
    for folder in folders:
        try:
            if folder.is_dir() and folder.stat().st_mode & 0o077:
                folder.chmod(0o700)
        except OSError:
            pass


def read_only(path) -> sqlite3.Connection:
    """Open another program's database (a messenger's, an export's) without ever writing to
    it. The address is built so that any name works: a folder with a space, an accent, `#`
    or `%` in it (a person's name in a Windows profile), on every system."""
    file = Path(path).resolve()
    try:
        address = file.as_uri()
    except ValueError:
        address = f"file:{file}"
    if address.startswith("file://") and not address.startswith("file:///"):   # a network share
        address = f"file:{file}"
    return sqlite3.connect(address + "?mode=ro", uri=True)


def connect(web: bool = False) -> sqlite3.Connection:
    db_path = Path(DB)
    DATA.mkdir(parents=True, exist_ok=True)
    is_memory = str(db_path) == ":memory:"
    if not is_memory:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    resolved = None if is_memory else db_path.resolve()
    if resolved is not None and resolved.parent == DATA.resolve():  # the real data, not a database elsewhere (a test, a copy)
        _owner_only(DATA, SOURCES)
    # Several jobs may write at once. The web waits less than a batch job, but long enough
    # for a click made during "Aplicar" (a rebuild holds the write lock about a minute) to
    # land when the rebuild commits, instead of failing as "base ocupada".
    con = sqlite3.connect(db_path, timeout=WEB_WAIT if web else 300)
    try:
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute(f"PRAGMA journal_size_limit={WAL_KEPT_BYTES}")
        con.execute(f"PRAGMA cache_size={-64000 if web else -1000000}")  # ~64 MB on web, ~1 GB for batch jobs
        con.execute("PRAGMA temp_store=MEMORY")
        key = str(resolved) if resolved is not None else None
        if key is not None:
            sig = _db_signature(resolved, con)
            if sig is not None:
                with _init_lock:
                    if _initialized.get(key) == sig:
                        return con
        with _init_lock:
            if key is not None:
                sig = _db_signature(resolved, con)
                if sig is not None and _initialized.get(key) == sig:
                    return con
            _init_schema(con)
            if key is not None:
                sig = _db_signature(resolved, con)
                if sig is not None:
                    _initialized[key] = sig
    except BaseException:
        con.close()
        raise
    return con


def stage_raw(con: sqlite3.Connection) -> None:
    """Empty staging copies of the raw tables (`messages_new`...) for an ingest to fill,
    dropping what an interrupted run left. The raw tables stay as they are, for every
    reader, until swap_raw replaces them."""
    invalidate_init_cache(con)
    ensure_seen_seeded(con)
    for table in RAW_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {table}{STAGED}")
    ddl(con, re.sub(r"CREATE TABLE (\w+) \(", rf"CREATE TABLE \1{STAGED} (", RAW_SCHEMA))
    con.commit()


def shrink_log(con: sqlite3.Connection) -> int:
    """At the end of a long write: copy the write-ahead log into the base and empty its file.
    Returns the bytes still in it. Gives up quietly when another program is reading or writing
    (one that keeps a read open stops every checkpoint, and the file only grows)."""
    path = next((file for _, name, file in con.execute("PRAGMA database_list") if name == "main"), "")
    log = Path(f"{path}-wal")

    def size() -> int:
        try:
            return log.stat().st_size if path else 0
        except OSError:
            return 0

    if size() <= WAL_KEPT_BYTES or con.in_transaction:
        return size()
    wait = con.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        con.execute(f"PRAGMA busy_timeout={WAL_TRY_MS}")
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.OperationalError:
        pass
    finally:
        con.execute(f"PRAGMA busy_timeout={wait}")
    return size()


def analyze(con: sqlite3.Connection, tables: tuple[str, ...] | None = None) -> None:
    """Fresh planner statistics. A table dropped and made again loses its own, and without
    them SQLite can pick a plan that walks every message once per address (minutes instead of
    a second). The whole tables, not a sample: a sample misled the planner on a real archive.
    With `tables` (the ones just made again), only those, and any other that has no statistics
    or has more than doubled since they were taken."""
    con.execute("PRAGMA analysis_limit = 0")
    if tables is None or not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_stat1'").fetchone():
        con.execute("ANALYZE")
        return
    known = dict(con.execute("SELECT tbl, MAX(CAST(stat AS INTEGER)) FROM sqlite_stat1 GROUP BY tbl"))
    for name, sql in con.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                                 " AND sql NOT LIKE 'CREATE VIRTUAL%'").fetchall():
        if name not in tables and name in known:
            rowid = "WITHOUT ROWID" not in sql.upper()
            if rowid and (con.execute(f'SELECT MAX(rowid) FROM "{name}"').fetchone()[0] or 0) <= 2 * known[name]:
                continue
            if con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] <= 2 * known[name]:
                continue
        con.execute(f'ANALYZE "{name}"')


def swap_raw(con: sqlite3.Connection, **meta) -> None:
    """Put the staged raw tables in place of the old ones, index them and set `meta`, in one
    transaction: readers see the old mailbox or the new one, never half of it."""
    invalidate_init_cache(con)
    if not con.in_transaction:  # sqlite3 opens transactions only before DML: DROP would autocommit
        con.execute("BEGIN")
    for table in RAW_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {table}")
    for table in RAW_TABLES:
        con.execute(f"ALTER TABLE {table}{STAGED} RENAME TO {table}")
    ddl(con, RAW_INDEXES)
    analyze(con, RAW_TABLES)   # the rest kept theirs
    for key, value in meta.items():
        set_meta(con, key, value)
    con.commit()


def reset(con: sqlite3.Connection, tables: tuple[str, ...], schema: str) -> None:
    """Drop and recreate tables inside the open transaction: readers keep seeing the old
    rows until the rebuild commits, and an interrupted rebuild rolls back to them."""
    invalidate_init_cache(con)
    if not con.in_transaction:  # sqlite3 opens transactions only before DML: DROP would autocommit
        con.execute("BEGIN")
    for table in tables:
        con.execute(f"DROP TABLE IF EXISTS {table}")
    ddl(con, schema)


def identity_id(con: sqlite3.Connection, kind: str, value: str) -> int:
    """The number of an identity, made if it is new. Nearly every one is there already, and
    reading it asks for no write lock."""
    asked = "SELECT id FROM identities WHERE kind = ? AND value = ?", (kind, value)
    if (row := con.execute(*asked).fetchone()) is None:
        con.execute("INSERT OR IGNORE INTO identities(kind, value) VALUES (?, ?)", (kind, value))
        row = con.execute(*asked).fetchone()
    return row[0]


def ddl(con: sqlite3.Connection, script: str) -> None:
    """Run a schema script one statement at a time, inside the open transaction.

    executescript() COMMITs first: an importer that had already deleted its old rows
    would make the deletion final before a single new row is in, and an interruption
    would leave the source empty. Run this way, the clear and the rebuild stay one
    transaction that either lands whole or rolls back to the previous import."""
    parts = script.split(";")
    stmt = ""
    for n, part in enumerate(parts):
        stmt += part + (";" if n < len(parts) - 1 else "")
        if sqlite3.complete_statement(stmt):  # a ';' inside a comment or a string does not end it
            con.execute(stmt)
            stmt = ""
    if stmt.strip():
        con.execute(stmt)  # a last statement without ';' (or only a trailing comment)


def clear_cards(con: sqlite3.Connection, origin: str) -> None:
    """Drop one origin's address-book entries, creating the tables on first use."""
    ensure_seen_seeded(con)
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'cards'").fetchone():
        ddl(con, CARD_SCHEMA)
    con.execute("DELETE FROM card_identities WHERE card_id IN (SELECT id FROM cards WHERE origin = ?)", (origin,))
    con.execute("DELETE FROM cards WHERE origin = ?", (origin,))


def clear_chats(con: sqlite3.Connection, source: str) -> None:
    ensure_seen_seeded(con)
    threads = "SELECT id FROM chat_threads WHERE source = ?"
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chat_media'").fetchone():
        con.execute(
            f"DELETE FROM chat_media WHERE message_id IN (SELECT id FROM chat_messages WHERE thread_id IN ({threads}))",
            (source,),
        )
        from . import voice as _voice_mod

        _voice_mod.bump_disk_epoch()
    con.execute(f"DELETE FROM chat_messages WHERE thread_id IN ({threads})", (source,))
    con.execute(f"DELETE FROM chat_members WHERE thread_id IN ({threads})", (source,))
    con.execute("DELETE FROM chat_threads WHERE source = ?", (source,))


def clear_social(con: sqlite3.Connection, source: str) -> None:
    ensure_seen_seeded(con)
    ddl(con, SOCIAL_SCHEMA)  # never executescript here: it would commit the clears before it
    con.execute("DELETE FROM social_events WHERE source = ?", (source,))


def add_card(con: sqlite3.Connection, origin: str, source: str, identities, **fields) -> int:
    """Insert an address-book-like entry: identities known to belong together.
    `identities` is an iterable of (kind, value, types, raw)."""
    columns = ["origin", "source", *fields]
    cur = con.execute(
        f"INSERT INTO cards({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
        (origin, source, *fields.values()),
    )
    seen = set()
    for kind, value, types, raw in identities:
        if (kind, value) not in seen:
            seen.add((kind, value))
            con.execute(
                "INSERT INTO card_identities VALUES (?, ?, ?, ?)",
                (cur.lastrowid, identity_id(con, kind, value), types, raw),
            )
    return cur.lastrowid


def set_meta(con: sqlite3.Connection, key: str, value) -> None:
    con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, str(value)))


def get_meta(con: sqlite3.Connection, key: str, default=None):
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


SEEN_INIT_KEY = "identity_seen_init"


def _ensure_seen_table(con: sqlite3.Connection) -> None:
    ddl(
        con,
        "CREATE TABLE IF NOT EXISTS identity_seen (identity_id INTEGER PRIMARY KEY, first_seen INTEGER);"
        " CREATE INDEX IF NOT EXISTS idx_identity_seen_ts ON identity_seen(first_seen) WHERE first_seen IS NOT NULL;",
    )


def ensure_seen_seeded(con: sqlite3.Connection, now: int | None = None) -> bool:
    """Before importing new files into an already-built base (`people` already populated),
    mark every pre-existing identity as 'already there' (`first_seen = NULL`) once so the
    first run after upgrading never flags the whole archive as newly arrived. Does not commit."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
        return False
    if get_meta(con, SEEN_INIT_KEY) is not None:
        return False
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'people'").fetchone():
        return False
    if not con.execute("SELECT 1 FROM people LIMIT 1").fetchone():
        return False
    import time as _time

    stamp = int(_time.time()) if now is None else int(now)
    _ensure_seen_table(con)
    if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'identities'").fetchone():
        con.execute("INSERT OR IGNORE INTO identity_seen(identity_id, first_seen) SELECT id, NULL FROM identities")
    set_meta(con, SEEN_INIT_KEY, stamp)
    return True


def record_seen(con: sqlite3.Connection, now: int | None = None, *, allow_init: bool = False) -> int:
    """Record newly arrived identities in `identity_seen` with `first_seen = now`.
    On the very first build (`SEEN_INIT_KEY` absent), once `people` exists (or `allow_init` is
    True), all existing identities enter with `first_seen = NULL` ('already there') and 0 is
    returned; before the first `people` build, waits so initial mail addresses enter as NULL too.
    Does not commit."""
    import time as _time

    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'identities'").fetchone():
        return 0
    ddl(con, "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);")
    _ensure_seen_table(con)
    stamp = int(_time.time()) if now is None else int(now)
    if get_meta(con, SEEN_INIT_KEY) is None:
        has_people = bool(
            con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'people'").fetchone()
            and con.execute("SELECT 1 FROM people LIMIT 1").fetchone()
        )
        if not (allow_init or has_people):
            return 0
        con.execute("INSERT OR IGNORE INTO identity_seen(identity_id, first_seen) SELECT id, NULL FROM identities")
        set_meta(con, SEEN_INIT_KEY, stamp)
        return 0
    cur = con.execute(
        "INSERT OR IGNORE INTO identity_seen(identity_id, first_seen)"
        " SELECT i.id, ? FROM identities i"
        " LEFT JOIN identity_seen s ON s.identity_id = i.id"
        " WHERE s.identity_id IS NULL",
        (stamp,),
    )
    return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
