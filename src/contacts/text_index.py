"""Accent- and case-insensitive FTS5 trigram search index for personal messages.

Indexes `chat_messages.text` (`chat_text_fts`) and personal email `messages.subject` +
`messages.body_new` (`email_text_fts`) inside the main SQLite database using FTS5
`trigram remove_diacritics 1` with `content='', contentless_delete=1` (SQLite >= 3.45).

Freshness guarantee ("never stale"):
- Lightweight triggers on `chat_messages`, `messages`, and `message_flags` record any
  inserted, updated, or deleted row ID in `text_index_dirty` within the same transaction.
- Dropping and recreating `messages` (`db.swap_raw`) or `message_flags` (`identity._derive`)
  automatically drops those triggers, which `chat_ready` / `email_ready` also check.
- While building in chunked transactions, `meta['text_index:chat']` or `meta['text_index:email']`
  is set to `'building'`; queries see the index as not ready and fall back to `LIKE`.
- `sync(con)` applies `text_index_dirty` incrementally when triggers are intact and the dirty
  set is bounded, or rebuilds in chunked batches so the write lock is never held for long.
"""

from __future__ import annotations

import sqlite3
import time
import unicodedata

from . import db

META_CHAT = "text_index:chat"
META_EMAIL = "text_index:email"
STAMP_OK = "v1:ok"
STAMP_BUILDING = "building"

DEFAULT_BATCH = 50_000
MIN_TRIGRAM_LEN = 3

CHAT_TRIGGERS = ("trg_ti_chat_ai", "trg_ti_chat_ad", "trg_ti_chat_au")
EMAIL_TRIGGERS = (
    "trg_ti_msg_ai",
    "trg_ti_msg_ad",
    "trg_ti_msg_au",
    "trg_ti_flg_ai",
    "trg_ti_flg_ad",
    "trg_ti_flg_au",
)

PERSONAL_EMAIL_WHERE = (
    "f.is_spam = 0 AND f.is_bulk = 0 AND f.is_draft = 0"
    " AND (f.from_me = 0 OR (f.from_me = 1 AND f.n_rcpt BETWEEN 1 AND 5))"
    " AND m.ts IS NOT NULL AND m.ts > 0"
)

DIRTY_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS text_index_dirty (
    kind TEXT NOT NULL,
    row_id INTEGER NOT NULL,
    PRIMARY KEY (kind, row_id)
) WITHOUT ROWID;
"""

CHAT_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS chat_text_fts USING fts5(
    text,
    tokenize='trigram remove_diacritics 1',
    content='',
    contentless_delete=1
);
"""

EMAIL_FTS_DDL = """
CREATE VIRTUAL TABLE IF NOT EXISTS email_text_fts USING fts5(
    subject,
    body_new,
    tokenize='trigram remove_diacritics 1',
    content='',
    contentless_delete=1
);
"""

CHAT_TRIGGERS_DDL = """
CREATE TRIGGER IF NOT EXISTS trg_ti_chat_ai AFTER INSERT ON chat_messages
WHEN new.text IS NOT NULL AND new.text != ''
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('chat', new.id);
END;
CREATE TRIGGER IF NOT EXISTS trg_ti_chat_ad AFTER DELETE ON chat_messages
WHEN old.text IS NOT NULL AND old.text != ''
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('chat', old.id);
END;
CREATE TRIGGER IF NOT EXISTS trg_ti_chat_au AFTER UPDATE OF id, text, ts ON chat_messages
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('chat', old.id);
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('chat', new.id);
END;
"""

EMAIL_TRIGGERS_DDL = """
CREATE TRIGGER IF NOT EXISTS trg_ti_msg_ai AFTER INSERT ON messages
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('email', new.id);
END;
CREATE TRIGGER IF NOT EXISTS trg_ti_msg_ad AFTER DELETE ON messages
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('email', old.id);
END;
CREATE TRIGGER IF NOT EXISTS trg_ti_msg_au AFTER UPDATE OF id, subject, body_new, ts ON messages
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('email', old.id);
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('email', new.id);
END;
CREATE TRIGGER IF NOT EXISTS trg_ti_flg_ai AFTER INSERT ON message_flags
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('email', new.message_id);
END;
CREATE TRIGGER IF NOT EXISTS trg_ti_flg_ad AFTER DELETE ON message_flags
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('email', old.message_id);
END;
CREATE TRIGGER IF NOT EXISTS trg_ti_flg_au AFTER UPDATE ON message_flags
BEGIN
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('email', old.message_id);
    INSERT OR IGNORE INTO text_index_dirty(kind, row_id) VALUES ('email', new.message_id);
END;
"""

_FOLD_EXTRA = str.maketrans({"\u00b5": "\u03bc", "\u017f": "s", "\u1e9b": "s"})
_SUPPORTED: bool | None = None


def supported() -> bool:
    """Whether Python's SQLite supports FTS5 `trigram remove_diacritics 1` and `contentless_delete=1`."""
    global _SUPPORTED
    if _SUPPORTED is not None:
        return _SUPPORTED
    probe = sqlite3.connect(":memory:")
    try:
        probe.execute(
            "CREATE VIRTUAL TABLE _probe USING fts5("
            "x, tokenize='trigram remove_diacritics 1', content='', contentless_delete=1)"
        )
        probe.execute("INSERT INTO _probe(rowid, x) VALUES (1, 'João')")
        hit = probe.execute('SELECT rowid FROM _probe WHERE _probe MATCH \'"joao"\'').fetchone()
        probe.execute("DELETE FROM _probe WHERE rowid = 1")
        _SUPPORTED = hit == (1,)
    except sqlite3.Error:
        _SUPPORTED = False
    finally:
        probe.close()
    return _SUPPORTED


# ---------------------------------------------------------------- text folding & query escaping


def fold_text(s: str) -> str:
    """Lowercase and strip diacritics the same way SQLite's `trigram remove_diacritics 1` folds text."""
    if not s:
        return ""
    if s.isascii():
        return s.lower()
    stripped = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    return stripped.lower().translate(_FOLD_EXTRA)


def fold_with_map(s: str) -> tuple[str, list[int]]:
    """Return `(folded, offsets)` where `offsets[k]` is the index in `s` of `folded[k]`
    and `offsets[len(folded)] == len(s)`. Combining marks stay attached to their base character."""
    if not s:
        return ("", [0])
    if s.isascii():
        return (s.lower(), list(range(len(s) + 1)))
    out: list[str] = []
    pos: list[int] = []
    for i, ch in enumerate(s):
        if unicodedata.category(ch) == "Mn":
            continue
        if ord(ch) < 128:
            base = ch.lower()
        else:
            base = "".join(
                c for c in unicodedata.normalize("NFD", ch) if unicodedata.category(c) != "Mn"
            ).lower().translate(_FOLD_EXTRA)
        for c in base:
            out.append(c)
            pos.append(i)
    pos.append(len(s))
    return ("".join(out), pos)


def find_folded(text: str, query: str, start: int = 0) -> tuple[int, int] | None:
    """First `(orig_start, orig_end)` span in `text` matching `query` ignoring case and diacritics."""
    if not text or not query:
        return None
    needle = fold_text(query)
    if not needle:
        return None
    folded, pos = fold_with_map(text)
    hit = folded.find(needle, start)
    if hit < 0:
        return None
    end_fold = min(len(pos) - 1, hit + len(needle))
    return (pos[hit], pos[end_fold])


def fts_phrase(query: str) -> str | None:
    """Escape `query` as a literal FTS5 phrase (`"..."`) when usable with trigram (>= 3 folded chars).
    Quotes, `*`, `-`, `:`, `AND`, `OR`, `NOT`, `NEAR`, parentheses, and backslashes stay literal text.
    Returns `None` when `query` has fewer than 3 folded characters or contains a NUL byte."""
    if not query or "\x00" in query:
        return None
    if len(fold_text(query)) < MIN_TRIGRAM_LEN:
        return None
    return '"' + query.replace('"', '""') + '"'


# ---------------------------------------------------------------- readiness & status


def _objects(con: sqlite3.Connection) -> tuple[set[str], set[str]]:
    tables: set[str] = set()
    triggers: set[str] = set()
    for kind, name in con.execute("SELECT type, name FROM sqlite_master WHERE type IN ('table', 'trigger')"):
        if kind == "table":
            tables.add(name)
        else:
            triggers.add(name)
    return tables, triggers


def _mail_flags_fresh(con: sqlite3.Connection) -> bool:
    """Whether `message_flags` matches the current `messages` table (after `contacts identify`)."""
    if db.get_meta(con, "ingest_state") not in (None, "done"):
        return False
    ing = db.get_meta(con, "ingested_at")
    ident = db.get_meta(con, "identified_at")
    if ing is not None and ident != ing:
        return False
    return True


def chat_ready(con: sqlite3.Connection) -> bool:
    """Whether `chat_text_fts` exists, is complete, has live triggers, and has zero unapplied edits."""
    if not supported():
        return False
    try:
        tables, triggers = _objects(con)
        if not {"meta", "chat_messages", "chat_text_fts", "text_index_dirty"} <= tables:
            return False
        if not set(CHAT_TRIGGERS) <= triggers:
            return False
        if db.get_meta(con, META_CHAT) != STAMP_OK:
            return False
        return con.execute("SELECT 1 FROM text_index_dirty WHERE kind = 'chat' LIMIT 1").fetchone() is None
    except sqlite3.DatabaseError:
        return False


def email_ready(con: sqlite3.Connection) -> bool:
    """Whether `email_text_fts` exists, is complete, matches `message_flags`, and has zero unapplied edits."""
    if not supported():
        return False
    try:
        tables, triggers = _objects(con)
        if not {"meta", "messages", "message_flags", "email_text_fts", "text_index_dirty"} <= tables:
            return False
        if not set(EMAIL_TRIGGERS) <= triggers:
            return False
        if not _mail_flags_fresh(con):
            return False
        if db.get_meta(con, META_EMAIL) != STAMP_OK:
            return False
        return con.execute("SELECT 1 FROM text_index_dirty WHERE kind = 'email' LIMIT 1").fetchone() is None
    except sqlite3.DatabaseError:
        return False


def is_present(con: sqlite3.Connection) -> bool:
    """Whether an FTS index was previously initialized in `con` (even if currently dirty)."""
    try:
        tables, _ = _objects(con)
        return "chat_text_fts" in tables or "email_text_fts" in tables
    except sqlite3.DatabaseError:
        return False


def status(con: sqlite3.Connection) -> dict:
    """Diagnostic state of the FTS5 message search index (aggregate flags and counts only)."""
    tables, triggers = _objects(con)
    has_dirty = "text_index_dirty" in tables
    chat_dirty = (
        con.execute("SELECT COUNT(*) FROM text_index_dirty WHERE kind = 'chat'").fetchone()[0]
        if has_dirty
        else 0
    )
    email_dirty = (
        con.execute("SELECT COUNT(*) FROM text_index_dirty WHERE kind = 'email'").fetchone()[0]
        if has_dirty
        else 0
    )
    return {
        "supported": supported(),
        "chat_ready": chat_ready(con),
        "email_ready": email_ready(con),
        "chat_stamp": db.get_meta(con, META_CHAT) if "meta" in tables else None,
        "email_stamp": db.get_meta(con, META_EMAIL) if "meta" in tables else None,
        "chat_triggers": set(CHAT_TRIGGERS) <= triggers,
        "email_triggers": set(EMAIL_TRIGGERS) <= triggers,
        "chat_dirty": chat_dirty,
        "email_dirty": email_dirty,
    }


# ---------------------------------------------------------------- build & incremental sync


def _begin_if_needed(con: sqlite3.Connection, outer_tx: bool) -> None:
    """IMMEDIATE: each batch reads before it writes, and SQLite refuses at once (no waiting) to
    turn a read into a write when another process has written in between."""
    if not outer_tx and not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")


def _commit_if_needed(con: sqlite3.Connection, outer_tx: bool) -> None:
    if not outer_tx and con.in_transaction:
        con.commit()


def _apply_chat_dirty(con: sqlite3.Connection, *, outer_tx: bool, batch_size: int) -> int:
    """Apply dirty chat row IDs incrementally into `chat_text_fts`. Returns touched row count."""
    dirty_total = con.execute("SELECT COUNT(*) FROM text_index_dirty WHERE kind = 'chat'").fetchone()[0]
    if dirty_total == 0:
        return 0
    multi = not outer_tx and dirty_total > batch_size
    if multi:
        _begin_if_needed(con, outer_tx)
        db.set_meta(con, META_CHAT, STAMP_BUILDING)
        _commit_if_needed(con, outer_tx)

    done = 0
    while True:
        _begin_if_needed(con, outer_tx)
        bound = con.execute(
            "SELECT MAX(row_id) FROM ("
            "  SELECT row_id FROM text_index_dirty WHERE kind = 'chat' ORDER BY row_id LIMIT ?"
            ")",
            (batch_size,),
        ).fetchone()
        if not bound or bound[0] is None:
            if multi:
                db.set_meta(con, META_CHAT, STAMP_OK)
            _commit_if_needed(con, outer_tx)
            break
        upper = bound[0]
        con.execute(
            "DELETE FROM chat_text_fts"
            " WHERE rowid IN (SELECT row_id FROM text_index_dirty WHERE kind = 'chat' AND row_id <= ?)",
            (upper,),
        )
        con.execute(
            "INSERT INTO chat_text_fts(rowid, text)"
            " SELECT m.id, m.text"
            " FROM text_index_dirty d"
            " JOIN chat_messages m ON m.id = d.row_id"
            " WHERE d.kind = 'chat' AND d.row_id <= ? AND m.text IS NOT NULL AND m.text != ''",
            (upper,),
        )
        cur = con.execute("DELETE FROM text_index_dirty WHERE kind = 'chat' AND row_id <= ?", (upper,))
        done += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        if not con.execute("SELECT 1 FROM text_index_dirty WHERE kind = 'chat' LIMIT 1").fetchone():
            if multi:
                db.set_meta(con, META_CHAT, STAMP_OK)
            _commit_if_needed(con, outer_tx)
            break
        _commit_if_needed(con, outer_tx)
    return done


def _rebuild_chat(con: sqlite3.Connection, *, outer_tx: bool, batch_size: int) -> int:
    """Rebuild `chat_text_fts` in chunked batches so the write lock is released between chunks."""
    _begin_if_needed(con, outer_tx)
    db.invalidate_init_cache(con)
    db.ddl(con, DIRTY_DDL)
    db.set_meta(con, META_CHAT, STAMP_BUILDING)
    con.execute("DROP TABLE IF EXISTS chat_text_fts")
    db.ddl(con, CHAT_FTS_DDL + CHAT_TRIGGERS_DDL)
    con.execute("DELETE FROM text_index_dirty WHERE kind = 'chat'")
    max_id = con.execute("SELECT COALESCE(MAX(id), 0) FROM chat_messages").fetchone()[0]
    _commit_if_needed(con, outer_tx)

    indexed = 0
    cursor = 0
    while cursor < max_id:
        _begin_if_needed(con, outer_tx)
        bound = con.execute(
            "SELECT MAX(id) FROM ("
            "  SELECT id FROM chat_messages WHERE id > ? AND id <= ? ORDER BY id LIMIT ?"
            ")",
            (cursor, max_id, batch_size),
        ).fetchone()
        if not bound or bound[0] is None:
            _commit_if_needed(con, outer_tx)
            break
        upper = bound[0]
        cur = con.execute(
            "INSERT INTO chat_text_fts(rowid, text)"
            " SELECT id, text FROM chat_messages"
            " WHERE id > ? AND id <= ? AND text IS NOT NULL AND text != ''",
            (cursor, upper),
        )
        indexed += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        cursor = upper
        _commit_if_needed(con, outer_tx)

    _begin_if_needed(con, outer_tx)
    # Reconcile any concurrent writes recorded by triggers while chunks were committing.
    if con.execute("SELECT 1 FROM text_index_dirty WHERE kind = 'chat' LIMIT 1").fetchone():
        con.execute(
            "DELETE FROM chat_text_fts WHERE rowid IN (SELECT row_id FROM text_index_dirty WHERE kind = 'chat')"
        )
        con.execute(
            "INSERT INTO chat_text_fts(rowid, text)"
            " SELECT m.id, m.text"
            " FROM text_index_dirty d"
            " JOIN chat_messages m ON m.id = d.row_id"
            " WHERE d.kind = 'chat' AND m.text IS NOT NULL AND m.text != ''"
        )
        con.execute("DELETE FROM text_index_dirty WHERE kind = 'chat'")
    if indexed >= batch_size:
        con.execute("INSERT INTO chat_text_fts(chat_text_fts) VALUES ('optimize')")
    db.set_meta(con, META_CHAT, STAMP_OK)
    _commit_if_needed(con, outer_tx)
    return indexed


def _apply_email_dirty(con: sqlite3.Connection, *, outer_tx: bool, batch_size: int) -> int:
    """Apply dirty email row IDs incrementally into `email_text_fts`. Returns touched row count."""
    dirty_total = con.execute("SELECT COUNT(*) FROM text_index_dirty WHERE kind = 'email'").fetchone()[0]
    if dirty_total == 0:
        return 0
    multi = not outer_tx and dirty_total > batch_size
    if multi:
        _begin_if_needed(con, outer_tx)
        db.set_meta(con, META_EMAIL, STAMP_BUILDING)
        _commit_if_needed(con, outer_tx)

    done = 0
    while True:
        _begin_if_needed(con, outer_tx)
        bound = con.execute(
            "SELECT MAX(row_id) FROM ("
            "  SELECT row_id FROM text_index_dirty WHERE kind = 'email' ORDER BY row_id LIMIT ?"
            ")",
            (batch_size,),
        ).fetchone()
        if not bound or bound[0] is None:
            if multi:
                db.set_meta(con, META_EMAIL, STAMP_OK)
            _commit_if_needed(con, outer_tx)
            break
        upper = bound[0]
        con.execute(
            "DELETE FROM email_text_fts"
            " WHERE rowid IN (SELECT row_id FROM text_index_dirty WHERE kind = 'email' AND row_id <= ?)",
            (upper,),
        )
        con.execute(
            f"INSERT INTO email_text_fts(rowid, subject, body_new)"
            f" SELECT m.id, COALESCE(m.subject, ''), COALESCE(m.body_new, '')"
            f" FROM text_index_dirty d"
            f" JOIN messages m ON m.id = d.row_id"
            f" JOIN message_flags f ON f.message_id = m.id"
            f" WHERE d.kind = 'email' AND d.row_id <= ? AND {PERSONAL_EMAIL_WHERE}"
            f"   AND (COALESCE(m.subject, '') != '' OR COALESCE(m.body_new, '') != '')",
            (upper,),
        )
        cur = con.execute("DELETE FROM text_index_dirty WHERE kind = 'email' AND row_id <= ?", (upper,))
        done += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        if not con.execute("SELECT 1 FROM text_index_dirty WHERE kind = 'email' LIMIT 1").fetchone():
            if multi:
                db.set_meta(con, META_EMAIL, STAMP_OK)
            _commit_if_needed(con, outer_tx)
            break
        _commit_if_needed(con, outer_tx)
    return done


def _rebuild_email(con: sqlite3.Connection, *, outer_tx: bool, batch_size: int) -> int:
    """Rebuild `email_text_fts` over personal emails in chunked batches."""
    _begin_if_needed(con, outer_tx)
    db.invalidate_init_cache(con)
    db.ddl(con, DIRTY_DDL)
    db.set_meta(con, META_EMAIL, STAMP_BUILDING)
    con.execute("DROP TABLE IF EXISTS email_text_fts")
    db.ddl(con, EMAIL_FTS_DDL + EMAIL_TRIGGERS_DDL)
    con.execute("DELETE FROM text_index_dirty WHERE kind = 'email'")
    max_id = con.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]
    _commit_if_needed(con, outer_tx)

    indexed = 0
    cursor = 0
    while cursor < max_id:
        _begin_if_needed(con, outer_tx)
        bound = con.execute(
            "SELECT MAX(id) FROM ("
            "  SELECT id FROM messages WHERE id > ? AND id <= ? ORDER BY id LIMIT ?"
            ")",
            (cursor, max_id, batch_size),
        ).fetchone()
        if not bound or bound[0] is None:
            _commit_if_needed(con, outer_tx)
            break
        upper = bound[0]
        cur = con.execute(
            f"INSERT INTO email_text_fts(rowid, subject, body_new)"
            f" SELECT m.id, COALESCE(m.subject, ''), COALESCE(m.body_new, '')"
            f" FROM message_flags f"
            f" CROSS JOIN messages m ON m.id = f.message_id"
            f" WHERE f.message_id > ? AND f.message_id <= ? AND {PERSONAL_EMAIL_WHERE}"
            f"   AND (COALESCE(m.subject, '') != '' OR COALESCE(m.body_new, '') != '')",
            (cursor, upper),
        )
        indexed += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        cursor = upper
        _commit_if_needed(con, outer_tx)

    _begin_if_needed(con, outer_tx)
    if con.execute("SELECT 1 FROM text_index_dirty WHERE kind = 'email' LIMIT 1").fetchone():
        con.execute(
            "DELETE FROM email_text_fts WHERE rowid IN (SELECT row_id FROM text_index_dirty WHERE kind = 'email')"
        )
        con.execute(
            f"INSERT INTO email_text_fts(rowid, subject, body_new)"
            f" SELECT m.id, COALESCE(m.subject, ''), COALESCE(m.body_new, '')"
            f" FROM text_index_dirty d"
            f" JOIN messages m ON m.id = d.row_id"
            f" JOIN message_flags f ON f.message_id = m.id"
            f" WHERE d.kind = 'email' AND {PERSONAL_EMAIL_WHERE}"
            f"   AND (COALESCE(m.subject, '') != '' OR COALESCE(m.body_new, '') != '')"
        )
        con.execute("DELETE FROM text_index_dirty WHERE kind = 'email'")
    if indexed >= batch_size:
        con.execute("INSERT INTO email_text_fts(email_text_fts) VALUES ('optimize')")
    db.set_meta(con, META_EMAIL, STAMP_OK)
    _commit_if_needed(con, outer_tx)
    return indexed


def sync(
    con: sqlite3.Connection | None = None,
    *,
    chat: bool = True,
    email: bool = True,
    force: bool = False,
    batch_size: int = DEFAULT_BATCH,
) -> dict:
    """Build or incrementally update the FTS5 message search index.

    No-op (0 error) when SQLite lacks `trigram remove_diacritics 1` / `contentless_delete=1`.
    When `con` is not already inside a transaction, commits every `batch_size` rows so the
    write lock is never held for more than ~1–2 seconds on large archives.
    """
    if not supported():
        return {"supported": False, "chat_mode": "skip", "chat_rows": 0, "email_mode": "skip", "email_rows": 0}
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    own_con = con is None
    con = con or db.connect()
    started = time.monotonic()
    try:
        outer_tx = con.in_transaction
        tables, triggers = _objects(con)
        chat_mode = "noop"
        chat_rows = 0
        email_mode = "noop"
        email_rows = 0

        if chat and "chat_messages" in tables:
            can_inc = (
                not force
                and {"meta", "chat_text_fts", "text_index_dirty"} <= tables
                and set(CHAT_TRIGGERS) <= triggers
                and db.get_meta(con, META_CHAT) == STAMP_OK
            )
            if can_inc:
                n_dirty = con.execute("SELECT COUNT(*) FROM text_index_dirty WHERE kind = 'chat'").fetchone()[0]
                if n_dirty > 0:
                    n_total = con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
                    if n_dirty <= max(batch_size, n_total // 2):
                        chat_mode = "incremental"
                        chat_rows = _apply_chat_dirty(con, outer_tx=outer_tx, batch_size=batch_size)
                    else:
                        chat_mode = "rebuild"
                        chat_rows = _rebuild_chat(con, outer_tx=outer_tx, batch_size=batch_size)
            else:
                chat_mode = "rebuild"
                chat_rows = _rebuild_chat(con, outer_tx=outer_tx, batch_size=batch_size)

        tables, triggers = _objects(con)
        if email and {"messages", "message_flags"} <= tables and _mail_flags_fresh(con):
            can_inc = (
                not force
                and {"meta", "email_text_fts", "text_index_dirty"} <= tables
                and set(EMAIL_TRIGGERS) <= triggers
                and db.get_meta(con, META_EMAIL) == STAMP_OK
            )
            if can_inc:
                n_dirty = con.execute("SELECT COUNT(*) FROM text_index_dirty WHERE kind = 'email'").fetchone()[0]
                if n_dirty > 0:
                    n_total = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                    if n_dirty <= max(batch_size, n_total // 2):
                        email_mode = "incremental"
                        email_rows = _apply_email_dirty(con, outer_tx=outer_tx, batch_size=batch_size)
                    else:
                        email_mode = "rebuild"
                        email_rows = _rebuild_email(con, outer_tx=outer_tx, batch_size=batch_size)
            else:
                email_mode = "rebuild"
                email_rows = _rebuild_email(con, outer_tx=outer_tx, batch_size=batch_size)

        return {
            "supported": True,
            "chat_mode": chat_mode,
            "chat_rows": chat_rows,
            "email_mode": email_mode,
            "email_rows": email_rows,
            "seconds": round(time.monotonic() - started, 3),
        }
    finally:
        if own_con:
            con.close()


def sync_if_present(
    con: sqlite3.Connection,
    *,
    chat: bool = True,
    email: bool = True,
    batch_size: int = DEFAULT_BATCH,
) -> dict | None:
    """Keep an already-initialized FTS index in sync after an isolated mutation/import."""
    if not supported() or not is_present(con):
        return None
    return sync(con, chat=chat, email=email, batch_size=batch_size)


def rebuild(con: sqlite3.Connection | None = None, *, batch_size: int = DEFAULT_BATCH) -> dict:
    """Force a clean rebuild of both chat and email FTS5 tables."""
    return sync(con, chat=True, email=True, force=True, batch_size=batch_size)
