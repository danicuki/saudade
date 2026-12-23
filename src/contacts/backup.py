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

from . import db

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
    "owner_lists": (),
    "owner_list_members": ("anchor",),
    "owner_list_addresses": (),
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
        raise SystemExit(f"Nada para copiar: {path.name} não existe.")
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
            print(f"Pouco espaço livre para copiar o banco inteiro ({size / 2**30:.1f} GB); "
                  "guardei só as suas decisões.")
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
    print(f"Cópia de segurança em {where}/: "
          + (f"{copied.name} (a primeira de hoje, mantida) e " if kept else
             f"{copied.name} ({copied.stat().st_size / 2**30:.2f} GB) e " if copied else "")
          + f"{decisions.name} ({n_rows:,} linhas de {len(data['tables'])} tabelas suas); "
          + (f"ficam as últimas {keep}" if keep > 1 else "fica só a mais recente")
          + (f", {removed} antiga(s) apagada(s)." if removed else "."))
    return {"copy": copied, "kept": kept, "decisions": decisions, "rows": n_rows, "tables": len(data["tables"]),
            "removed": removed}


def register(sub) -> list[str]:
    p = sub.add_parser("backup", help="cópia de segurança do banco e das suas decisões em data/backups/ "
                                      "(só você lê; nada sai da máquina)")
    p.add_argument("--manter", type=int, default=KEEP, help=f"quantas cópias guardar (padrão: {KEEP})")
    return ["backup"]


def run(args) -> None:
    backup(keep=max(1, args.manter))
