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
    "owner_name": ("identity_id",),
    "owner_life_fact": ("identity_id",),
    "owner_lists": (),
    "owner_list_members": ("anchor",),
    "owner_list_addresses": (),
    "voice_transcripts": (),
    "ask_verdict": (),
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


def _ensure_owner_tables(con: sqlite3.Connection, wanted: set[str]) -> None:
    """Ensure schema exists on `con` for any `OWNER_TABLES` entries present in `wanted`."""
    present = _tables(con)
    missing = wanted - present
    if not missing:
        return
    for schema in db._CORE_SCHEMAS:
        db.ddl(con, schema)
    present = _tables(con)
    missing = wanted - present
    if not missing:
        return
    if "email_owner" in missing:
        db.ddl(con, "CREATE TABLE IF NOT EXISTS email_owner (email TEXT PRIMARY KEY, verdict TEXT NOT NULL, created_at INTEGER NOT NULL);")
    if "profile_overrides" in missing:
        from . import classify

        classify.ensure_schema(con)
    if missing & {"campaigns", "campaign_versions", "campaign_people", "campaign_identities", "campaign_people_absorbed", "contact_log", "do_not_contact"}:
        from . import campaigns

        db.ddl(con, campaigns.SCHEMA)
    if "campaign_groups" in missing:
        from . import campaign_groups

        db.ddl(con, campaign_groups.SCHEMA)
    if missing & {"owner_feedback", "system_feedback"}:
        from . import feedback

        feedback.ensure_schema(con)
    if missing & {"uid_alias", "uid_former"}:
        from . import people

        db.ddl(con, people.UID_SCHEMA)
    if "outbound_log" in missing:
        from . import enrich

        enrich.ensure_schema(con)
    if missing & {"circle_overrides", "circle_member_overrides"}:
        from . import circles

        db.ddl(con, circles.OVERRIDES_SCHEMA)
        db.ddl(con, circles.MEMBER_OVERRIDES_SCHEMA)
    if "owner_relations" in missing:
        from . import relations

        db.ddl(con, relations.SCHEMA)
    if "owner_kind" in missing:
        from . import kinds

        kinds.ensure_schema(con)
    if "owner_gender" in missing:
        from . import gender

        gender.ensure_owner_schema(con)
    if "owner_place" in missing:
        from . import places

        places.ensure_owner_schema(con)
    if "owner_life_fact" in missing:
        from . import life_facts

        life_facts.ensure_schema(con)
    if "owner_name" in missing:
        from . import names_owner

        names_owner.ensure_schema(con)
    if missing & {"owner_lists", "owner_list_members", "owner_list_addresses"}:
        from . import lists

        db.ddl(con, lists.SCHEMA)


def restore(con: sqlite3.Connection, source: dict | Path | str) -> dict:
    """Restore exported `OWNER_TABLES` from a decisions JSON dict or file path into `con`.

    Resolves `[kind, value]` pairs back to integer identity IDs in `con`, skips tables absent
    from older exports without failing, and commits in one transaction.
    """
    payload = json.loads(Path(source).read_text(encoding="utf-8")) if isinstance(source, (Path, str)) else source
    if not isinstance(payload, dict) or not isinstance(payload.get("tables"), dict):
        raise ValueError("invalid decisions backup payload")
    tables_data: dict = payload["tables"]
    wanted = {tbl for tbl in OWNER_TABLES if tbl in tables_data}
    if not con.in_transaction:
        con.execute("BEGIN")
    try:
        if any(OWNER_TABLES[t] for t in wanted):
            db.ddl(con, db.CURATED_SCHEMA)
        _ensure_owner_tables(con, wanted)
        present = _tables(con)
        restored_tables = 0
        restored_rows = 0
        for table, default_id_cols in OWNER_TABLES.items():
            if table not in tables_data or table not in present:
                continue
            t_info = tables_data[table]
            if not isinstance(t_info, dict):
                continue
            raw_cols = t_info.get("columns") or []
            raw_rows = t_info.get("rows") or []
            table_cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            keep_idx = [i for i, c in enumerate(raw_cols) if isinstance(c, str) and c in table_cols]
            if not keep_idx:
                continue
            cols = [raw_cols[i] for i in keep_idx]
            id_cols = set(t_info.get("identity_columns") or default_id_cols)
            placeholders = ",".join("?" * len(cols))
            sql = f"INSERT OR REPLACE INTO {table}({', '.join(cols)}) VALUES ({placeholders})"
            for raw_row in raw_rows:
                if not isinstance(raw_row, (list, tuple)) or len(raw_row) <= keep_idx[-1]:
                    continue
                vals = []
                skipped_row = False
                for idx in keep_idx:
                    col = raw_cols[idx]
                    val = raw_row[idx]
                    if col in id_cols:
                        if isinstance(val, (list, tuple)) and len(val) == 2 and val[0] and val[1]:
                            vals.append(db.identity_id(con, str(val[0]), str(val[1])))
                        elif val is None:
                            vals.append(None)
                        else:
                            skipped_row = True
                            break
                    else:
                        vals.append(val)
                if not skipped_row:
                    con.execute(sql, vals)
                    restored_rows += 1
            restored_tables += 1
        if "voice_transcripts" in wanted and "voice_transcripts" in present:
            from . import voice

            voice.ensure_folded(con)
        con.commit()
    except BaseException:
        if con.in_transaction:
            con.rollback()
        raise
    return {"tables": restored_tables, "rows": restored_rows}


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
