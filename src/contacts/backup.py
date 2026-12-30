"""A copy of the database, and a portable export of what only the owner can give back.

Most of contacts.db is recomputable from sources/ and the mbox. Some of it is not: the
owner's decisions (which addresses are his, who is or is not the same person, roles and
notes, "do not contact"), the campaigns with their consent and contact log, the stable
uids the interface and the campaigns point at, and the log of what left the machine.
`contacts backup` writes, in a backups/ folder next to the database (data/backups/),
files only the owner can read:

- contacts-<date>.db: an online copy of the whole database, consistent while other jobs
  write (sqlite's backup API, in one step);
- contacts-decisoes-<date>.json: those tables alone, with every identity id written as
  its (kind, value), since the ids exist only inside this database.

The last KEEP of each are kept; a second run on the same day replaces that day's files.
Updates started from the screen (`keep_today`) keep the day's first database copy instead,
so the state before the first click survives the later ones, and each click pays only for
the small decisions file. Nothing leaves the machine.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from datetime import date
from pathlib import Path

from . import db, i18n

KEEP = 3
# Tables no rebuild can bring back -> their columns that hold an identity id.
OWNER_TABLES = {
    "email_owner": (),
    "me": (),
    "me_identities": ("identity_id",),
    "identity_seen": ("identity_id",),
    "owner_identities": ("anchor",),
    "link_decisions": ("a", "b"),
    "profile_overrides": ("anchor",),
    "do_not_contact": ("identity_id",),
    "campaigns": (),
    "campaign_versions": (),
    "campaign_people": (),
    "campaign_identities": ("identity_id",),
    "campaign_people_absorbed": (),
    "campaign_groups": (),
    "owner_feedback": (),
    "system_feedback": (),
    "contact_log": (),
    "person_registry": ("identity_id",),
    "uid_alias": (),
    "uid_former": ("identity_id",),
    "outbound_log": (),
    "circle_overrides": (),
    "circle_member_overrides": ("anchor",),
    "owner_relations": ("ident_a", "ident_b", "holder"),
    "owner_kind": ("identity_id",),
    "owner_gender": ("identity_id",),
    "owner_place": ("identity_id",),
    "owner_lists": (),
    "owner_list_members": ("anchor",),
    "owner_list_addresses": (),
    "voice_transcripts": (),
}
ROOM = 1.2  # free space wanted for the copy, as a multiple of the database and its WAL


def folder(path: Path | None = None) -> Path:
    return (path or db.DB).parent / "backups"


def _private(path: Path) -> None:
    """Start an empty file only the owner can read and write."""
    path.unlink(missing_ok=True)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def _tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def export(con) -> dict:
    """The owner's tables as {table: {columns, identity_columns, rows}}; identity ids become [kind, value]."""
    present = _tables(con)
    tables = {t: cols for t, cols in OWNER_TABLES.items() if t in present}
    columns = {t: [r[1] for r in con.execute(f"PRAGMA table_info({t})")] for t in tables}
    refs = [f"SELECT {c} FROM {t}" for t, cols in tables.items() for c in cols if c in columns[t]]
    ident = {}
    if refs and "identities" in present:
        ident = {i: [kind, value] for i, kind, value in con.execute(
            f"SELECT id, kind, value FROM identities WHERE id IN ({' UNION '.join(refs)})")}
    out = {"version": 1, "created_at": int(time.time()), "tables": {}}
    for table, id_columns in tables.items():
        names = columns[table]
        at = [names.index(c) for c in id_columns if c in names]
        rows = []
        for row in con.execute(f"SELECT * FROM {table}"):
            row = list(row)
            for i in at:
                row[i] = ident.get(row[i])
            rows.append(row)
        out["tables"][table] = {"columns": names, "identity_columns": [names[i] for i in at], "rows": rows}
    return out


def restore(con: sqlite3.Connection, data: dict | Path | str) -> dict[str, int]:
    """Restore owner tables exported by `export()` into `con` (including older backups missing newer columns)."""
    if isinstance(data, (str, os.PathLike)):
        payload = json.loads(Path(data).read_text(encoding="utf-8"))
    elif isinstance(data, dict):
        payload = data
    else:
        raise TypeError("expected backup dict or JSON file path")
    tables_in = payload.get("tables")
    if not isinstance(tables_in, dict):
        raise ValueError("invalid backup payload")

    own_tx = not con.in_transaction
    if "voice_transcripts" in tables_in:
        from . import voice

        voice.ensure_schema(con)

    present = _tables(con)
    restored: dict[str, int] = {}
    for table, id_cols in OWNER_TABLES.items():
        spec = tables_in.get(table)
        if not isinstance(spec, dict) or table not in present:
            continue
        saved_cols = spec.get("columns")
        rows = spec.get("rows")
        if not isinstance(saved_cols, list) or not isinstance(rows, list):
            continue
        live_cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        kept = [(idx, str(col)) for idx, col in enumerate(saved_cols) if isinstance(col, str) and col in live_cols]
        if not kept:
            continue
        id_set = set(id_cols) | {str(c) for c in (spec.get("identity_columns") or ()) if isinstance(c, str)}
        col_sql = ", ".join(col for _, col in kept)
        marks = ", ".join("?" for _ in kept)
        to_insert: list[tuple] = []
        for raw_row in rows:
            if not isinstance(raw_row, (list, tuple)) or len(raw_row) < len(saved_cols):
                continue
            vals = []
            skip = False
            for idx, col in kept:
                val = raw_row[idx]
                if col in id_set and val is not None:
                    if (
                        isinstance(val, (list, tuple))
                        and len(val) == 2
                        and isinstance(val[0], str)
                        and isinstance(val[1], str)
                    ):
                        val = db.identity_id(con, val[0], val[1])
                    else:
                        skip = True
                        break
                vals.append(val)
            if not skip:
                to_insert.append(tuple(vals))
        if to_insert:
            con.executemany(f"INSERT OR REPLACE INTO {table} ({col_sql}) VALUES ({marks})", to_insert)
        restored[table] = len(to_insert)

    if "voice_transcripts" in restored:
        from . import voice

        voice.ensure_folded(con, commit=False)
    if own_tx and con.in_transaction:
        con.commit()
    return restored


def _rotate(where: Path, pattern: str, keep: int) -> int:
    old = sorted(where.glob(pattern))[:-keep] if keep > 0 else []
    for path in old:
        path.unlink()
    return len(old)


def backup(keep: int = KEEP, path: Path | None = None, today: date | None = None,
           keep_today: bool = False) -> dict:
    """Write the decisions export and, unless `keep_today` finds one already made today, the
    whole-database copy."""
    path = Path(path or db.DB)
    if not path.exists():
        raise SystemExit(i18n.t("Nada para copiar: {name} não existe.", name=path.name))
    where = folder(path)
    where.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(where, 0o700)
    stamp = (today or date.today()).isoformat()
    copy, decisions = where / f"{path.stem}-{stamp}.db", where / f"{path.stem}-decisoes-{stamp}.json"
    con = sqlite3.connect(path, timeout=300)
    try:
        # 1. The owner's tables, small and the part nothing else can bring back: always.
        data = export(con)
        part = decisions.with_name(decisions.name + ".part")
        _private(part)
        with open(part, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, default=lambda v: v.hex() if isinstance(v, bytes) else str(v))
        os.replace(part, decisions)
        n_rows = sum(len(t["rows"]) for t in data["tables"].values())

        # 2. The whole database, when the disk has room for it (or today's, when kept).
        wal = path.with_name(path.name + "-wal")
        size = path.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
        copied = None
        kept = keep_today and copy.exists()
        if kept:
            copied = copy
        elif shutil.disk_usage(where).free < size * ROOM:
            print(i18n.t(
                "Pouco espaço livre para copiar o banco inteiro ({gb} GB); guardei só as suas decisões.",
                gb=f"{size / 2**30:.1f}",
            ))
        else:
            part = copy.with_name(copy.name + ".part")
            _private(part)
            try:
                target = sqlite3.connect(part)
                try:
                    con.backup(target)  # one step: a consistent snapshot even while others write
                finally:
                    target.close()
                os.replace(part, copy)
            finally:
                part.unlink(missing_ok=True)
            copied = copy
    finally:
        con.close()
    removed = _rotate(where, f"{path.stem}-????-??-??.db", keep)
    removed += _rotate(where, f"{path.stem}-decisoes-????-??-??.json", keep)
    n_tables = len(data["tables"])
    rows_fmt = i18n.fmt_num(n_rows)
    if kept:
        what = i18n.t("{copy} (a primeira de hoje, mantida) e {decisions} ({rows} linhas de {tables} tabelas suas)",
                      copy=copied.name, decisions=decisions.name, rows=rows_fmt, tables=n_tables)
    elif copied:
        what = i18n.t("{copy} ({gb} GB) e {decisions} ({rows} linhas de {tables} tabelas suas)",
                      copy=copied.name, gb=f"{copied.stat().st_size / 2**30:.2f}",
                      decisions=decisions.name, rows=rows_fmt, tables=n_tables)
    else:
        what = i18n.t("{decisions} ({rows} linhas de {tables} tabelas suas)",
                      decisions=decisions.name, rows=rows_fmt, tables=n_tables)
    if keep > 1 and removed:
        policy = i18n.t("ficam as últimas {keep}, {removed} antiga(s) apagada(s).", keep=keep, removed=removed)
    elif keep > 1:
        policy = i18n.t("ficam as últimas {keep}.", keep=keep)
    elif removed:
        policy = i18n.t("fica só a mais recente, {removed} antiga(s) apagada(s).", removed=removed)
    else:
        policy = i18n.t("fica só a mais recente.")
    print(i18n.t("Cópia de segurança em {where}/: {what}; {policy}", where=where, what=what, policy=policy))
    return {"copy": copied, "kept": kept, "decisions": decisions, "rows": n_rows, "tables": len(data["tables"]),
            "removed": removed}


def register(sub) -> list[str]:
    p = sub.add_parser("backup", help="cópia de segurança do banco e das suas decisões em data/backups/ "
                                      "(só você lê; nada sai da máquina)")
    p.add_argument("--manter", type=int, default=KEEP, help=f"quantas cópias guardar (padrão: {KEEP})")
    return ["backup"]


def run(args) -> None:
    backup(keep=max(1, args.manter))
