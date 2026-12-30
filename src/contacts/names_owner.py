"""The owner's chosen display name for a person (`owner_name`).

Anchored to the person's own exclusive identity so it survives every rebuild of `people`,
follows splits, and lets the most recent decision win when two people are merged.
Applies immediately to `people.name` while preserving the computed automatic name in
`people.name_auto` so taking the decision back restores the original name on the spot.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
import unicodedata

from . import db, kinds
from .i18n import t

MAX_NAME = 200


class OwnerNameError(ValueError):
    """Validation or anchor error carrying a neutral machine `code`."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


SCHEMA = """
CREATE TABLE IF NOT EXISTS owner_name (
    identity_id INTEGER PRIMARY KEY,  -- exclusive anchor identity of the person when named
    name TEXT NOT NULL,               -- cleaned display name chosen by the owner
    created_at INTEGER NOT NULL
);
"""


def _has(con: sqlite3.Connection, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _people_columns(con: sqlite3.Connection) -> set[str]:
    return {r[1] for r in con.execute("PRAGMA table_info(people)")}


def clean_name(raw: str | None) -> str | None:
    """Clean a user-supplied name: strip control characters, collapse whitespace, cap at 200
    characters; empty or `None` means clear the decision."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise OwnerNameError(t("nome inválido"), "invalid_name")
    buf = [(" " if ch.isspace() else ch) for ch in raw if ch.isspace() or unicodedata.category(ch) != "Cc"]
    cleaned = " ".join("".join(buf).split())[:MAX_NAME].rstrip()
    return cleaned or None


def ensure_schema(con: sqlite3.Connection) -> None:
    db.ddl(con, SCHEMA)


def ensure_people_column(con: sqlite3.Connection) -> bool:
    """Add `name_auto` to an older `people` table if missing, initializing it from `name`."""
    if not _has(con, "people"):
        return False
    cols = _people_columns(con)
    if "name_auto" in cols:
        return False
    try:
        con.execute("ALTER TABLE people ADD COLUMN name_auto TEXT")
    except sqlite3.OperationalError as exc:
        if "duplicate column name" not in str(exc).lower():
            raise
        return False
    con.execute("UPDATE people SET name_auto = COALESCE(name, '') WHERE name_auto IS NULL")
    return True


def _invalidate_memory_names() -> None:
    """Clear `memoria._NAMES` in-process cache if `contacts.memoria` is loaded, so Ask sees
    the updated `people.name` immediately without editing `memoria.py`."""
    mem_mod = sys.modules.get("contacts.memoria")
    if mem_mod is not None:
        lock = getattr(mem_mod, "_NAMES_LOCK", None)
        cache = getattr(mem_mod, "_NAMES", None)
        if lock is not None and isinstance(cache, dict):
            with lock:
                cache.clear()


def verdicts(con: sqlite3.Connection, ids=None) -> dict[int, str]:
    """`person_id -> cleaned owner name` from `owner_name`, prioritizing exclusive identities
    and picking the newest `created_at` when a merge brings two decisions together."""
    if not (_has(con, "owner_name") and _has(con, "person_identities")):
        return {}
    by_pid = kinds._verdicts(con, "owner_name", "t.name, t.created_at, t.identity_id", ids)
    out: dict[int, str] = {}
    for pid, by_shared in by_pid.items():
        rows = kinds._theirs(by_shared)
        if not rows:
            continue
        raw_name = max(rows, key=lambda r: (int(r[1] or 0), int(r[2] or 0)))[0]
        if isinstance(raw_name, str) and (cleaned := clean_name(raw_name)):
            out[pid] = cleaned
    return out


def said(con: sqlite3.Connection, person_id: int) -> str | None:
    """The owner's chosen name for `person_id`, or `None` when none is set."""
    return verdicts(con, [person_id]).get(person_id)


def current_and_auto(con: sqlite3.Connection, person_id: int) -> tuple[str, str]:
    """Return `(current_name, auto_name)` for `person_id` (read-only safe)."""
    if not _has(con, "people"):
        return ("", "")
    cols = _people_columns(con)
    if "name_auto" in cols:
        row = con.execute("SELECT name, name_auto FROM people WHERE id = ?", (person_id,)).fetchone()
        if row is None:
            return ("", "")
        cur = row[0] or ""
        if row[1] is not None:
            return (cur, row[1])
        return (cur, "" if said(con, person_id) == cur and cur != "" else cur)
    row = con.execute("SELECT name FROM people WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        return ("", "")
    cur = row[0] or ""
    return (cur, "" if said(con, person_id) == cur and cur != "" else cur)


def apply(con: sqlite3.Connection, ids=None) -> int:
    """Apply `owner_name` overrides to `people.name` (preserving `people.name_auto`) for `ids`
    or everyone. Does not commit."""
    if not _has(con, "people"):
        return 0
    ensure_people_column(con)
    if ids is None:
        con.execute("UPDATE people SET name_auto = COALESCE(name, '') WHERE name_auto IS NULL")
        said_map = verdicts(con, None)
        con.execute("UPDATE people SET name = COALESCE(name_auto, '') WHERE name != COALESCE(name_auto, '')")
        if said_map:
            con.executemany(
                "UPDATE people SET name = ? WHERE id = ?",
                [(chosen, pid) for pid, chosen in said_map.items()],
            )
        _invalidate_memory_names()
        return len(said_map)

    pids = sorted({int(p) for p in ids if p is not None})
    if not pids:
        return 0
    ids_json = json.dumps(pids)
    con.execute(
        "UPDATE people SET name_auto = COALESCE(name, '') WHERE name_auto IS NULL"
        " AND id IN (SELECT value FROM json_each(?))",
        (ids_json,),
    )
    said_map = verdicts(con, pids)
    auto_of = dict(
        con.execute(
            "SELECT id, COALESCE(name_auto, '') FROM people WHERE id IN (SELECT value FROM json_each(?))",
            (ids_json,),
        )
    )
    updates = [(said_map.get(pid, auto_of.get(pid, "")), pid) for pid in pids if pid in auto_of]
    if updates:
        con.executemany("UPDATE people SET name = ? WHERE id = ?", updates)
    _invalidate_memory_names()
    return sum(1 for pid in pids if pid in said_map)


def say(con: sqlite3.Connection, person_id: int, name: str | None) -> str | None:
    """Record or clear (`None` / `""`) the owner's chosen name for `person_id`, anchored to
    their exclusive identity, and update `people.name` immediately. Commits and returns the
    cleaned name (or `None` when cleared)."""
    cleaned = clean_name(name)
    if not _has(con, "people"):
        raise LookupError(person_id)
    prow = con.execute("SELECT id FROM people WHERE id = ?", (person_id,)).fetchone()
    if prow is None:
        raise LookupError(person_id)

    ensure_people_column(con)
    # Snapshot automatic name before the first override on a hand-built `people` row where `name_auto` was NULL.
    if said(con, person_id) is None:
        con.execute(
            "UPDATE people SET name_auto = COALESCE(name, '') WHERE id = ? AND name_auto IS NULL",
            (person_id,),
        )

    has_pi = _has(con, "person_identities")
    has_any_ident = bool(
        has_pi and con.execute("SELECT 1 FROM person_identities WHERE person_id = ? LIMIT 1", (person_id,)).fetchone()
    )
    own = (
        [
            r[0]
            for r in con.execute(
                "SELECT pi.identity_id FROM person_identities pi WHERE pi.person_id = ? AND NOT EXISTS"
                " (SELECT 1 FROM person_identities o WHERE o.identity_id = pi.identity_id AND o.person_id != pi.person_id)"
                " ORDER BY pi.identity_id",
                (person_id,),
            )
        ]
        if has_pi
        else []
    )
    if cleaned is not None:
        if not has_any_ident:
            raise OwnerNameError(t("pessoa sem identidades"), "no_identities")
        if not own:
            raise OwnerNameError(t("identidade compartilhada: separe antes"), "shared_identity")

    ensure_schema(con)
    if own:
        con.execute("DELETE FROM owner_name WHERE identity_id IN (SELECT value FROM json_each(?))", (json.dumps(own),))
    if cleaned is not None:
        prev_max = con.execute("SELECT COALESCE(MAX(created_at), 0) FROM owner_name").fetchone()[0]
        ts = max(int(time.time()), int(prev_max or 0) + 1)
        con.execute(
            "INSERT OR REPLACE INTO owner_name(identity_id, name, created_at) VALUES (?, ?, ?)",
            (own[0], cleaned, ts),
        )

    apply(con, [person_id])

    if _has(con, "person_gender"):
        cols = _people_columns(con)
        kind_expr = "kind" if "kind" in cols else f"'{kinds.PESSOA}'"
        meta = con.execute(f"SELECT is_me, {kind_expr} FROM people WHERE id = ?", (person_id,)).fetchone()
        if meta and not meta[0] and meta[1] == kinds.PESSOA:
            from . import gender

            gender.refresh_people(con, [person_id])

    con.commit()
    return said(con, person_id)
