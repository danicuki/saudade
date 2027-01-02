"""Index the whole mbox (every Gmail account's) into SQLite, in parallel.

The mbox stays the source of truth; this rebuilds the raw tables from scratch
and is safe to re-run. The new mailbox is written beside the old one (db.stage_raw)
and takes its place in one transaction at the end (db.swap_raw): until then every
reader keeps the previous mailbox, and an interrupted run leaves it whole.
meta 'ingest_state' is 'running' from the start until that swap, then 'done'.
Console output is aggregate numbers only.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import mmap
import multiprocessing as mp
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from . import db, i18n, paths, surface
from .mbox import GMAIL_FROM, parse_message, scan_boundaries
from .paths import MBOX

TASK_BYTES = 8 * 1024 * 1024  # messages are grouped into tasks of about this size
RELAY_GMAIL_META = "relay:gmail_files"

_MBOX_AT_IMPORT = MBOX
_SOURCES_AT_IMPORT = paths.SOURCES
SOURCES = _SOURCES_AT_IMPORT

_file: BinaryIO | None = None
_mm: mmap.mmap | None = None
_langs: tuple[str, ...] | None = None
_PROGRESS: contextvars.ContextVar[Callable[[int, int, int], None] | None] = contextvars.ContextVar(
    "ingest_progress", default=None
)


@contextlib.contextmanager
def using_progress(on_progress: Callable[[int, int, int], None] | None):
    token = _PROGRESS.set(on_progress)
    try:
        yield
    finally:
        _PROGRESS.reset(token)


def _mbox_primary() -> Path:
    return Path(MBOX if MBOX != _MBOX_AT_IMPORT else paths.MBOX)


def _sources_dir() -> Path:
    if SOURCES != _SOURCES_AT_IMPORT:
        return Path(SOURCES)
    if paths.SOURCES != _SOURCES_AT_IMPORT:
        return Path(paths.SOURCES)
    if db.SOURCES != _SOURCES_AT_IMPORT:
        return Path(db.SOURCES)
    primary = _mbox_primary()
    if primary != _MBOX_AT_IMPORT:
        base = primary.parents[2] if primary.parent.name == "takeout" else primary.parent
        return base / "sources"
    return Path(paths.SOURCES)


def _close() -> None:
    """Let go of the mailbox. A worker process does it by ending; whoever opens one in a
    process that goes on (a test's in-process pool) must, or Windows keeps the file locked
    against the next extraction."""
    global _file, _mm
    if _mm is not None:
        with contextlib.suppress(OSError, ValueError):
            _mm.close()
        _mm = None
    if _file is not None:
        with contextlib.suppress(OSError):
            _file.close()
        _file = None


def _open(path: str, langs: tuple[str, ...] | None = None) -> None:
    global _file, _mm, _langs
    _close()
    _file = open(path, "rb")
    _mm = mmap.mmap(_file.fileno(), 0, access=mmap.ACCESS_READ)
    _langs = langs


def _parse_slice(buf, offset: int, length: int, langs: tuple[str, ...] | None) -> dict:
    raw = buf[offset : offset + length]
    try:
        row = parse_message(raw, langs)
    except Exception as exc:  # never let one broken message stop the run
        m = GMAIL_FROM.match(raw)
        row = {
            "gm_msgid": m.group(1).decode() if m else None,
            "size": length,
            "parse_error": type(exc).__name__,
        }
    row["mbox_offset"], row["mbox_length"] = offset, length
    return row


def _work(task: list[tuple[int, int]]) -> list[dict]:
    assert _mm is not None
    return [_parse_slice(_mm, offset, length, _langs) for offset, length in task]


def _tasks(offsets: list[int], total: int) -> list[list[tuple[int, int]]]:
    tasks, current, current_bytes = [], [], 0
    for i, offset in enumerate(offsets):
        length = (offsets[i + 1] if i + 1 < len(offsets) else total) - offset
        current.append((offset, length))
        current_bytes += length
        if current_bytes >= TASK_BYTES:
            tasks.append(current)
            current, current_bytes = [], 0
    if current:
        tasks.append(current)
    return tasks


MESSAGE_COLUMNS = (
    "id gm_msgid gm_thrid message_id in_reply_to ts tz_min internal_ts subject list_id has_unsub "
    "precedence auto_submitted body body_new body_kind n_att size mbox_offset mbox_length mbox_file parse_error"
).split()


def _archive_langs(langs: tuple[str, ...] | None = None) -> tuple[str, ...]:
    from . import lexicon

    return lexicon.langs("archive") if langs is None else tuple(langs)


def body_new_stale(con, langs: tuple[str, ...] | None = None) -> bool:
    """Whether `messages.body_new` was cut under different archive languages than `langs`."""
    from . import lexicon

    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "messages" not in tables:
        return False
    want = _archive_langs(langs)
    recorded = db.get_meta(con, "body_new_langs") if "meta" in tables else None
    if recorded is None:
        return want != lexicon.LANGS + lexicon.EXTRA
    return recorded != ",".join(want)


def recut_bodies(con, langs: tuple[str, ...] | None = None, *, force: bool = False) -> int:
    """Re-cut `messages.body_new` from the stored `messages.body` using `langs` (default:
    the archive's `data_languages`), without touching the mbox. No-op when already cut with
    the same languages unless `force=True`. Returns how many rows changed."""
    from .text import strip_quotes

    want = _archive_langs(langs)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "messages" not in tables:
        return 0
    if not force and not body_new_stale(con, want):
        return 0
    changed = 0
    last_id = -1
    alone = not con.in_transaction
    while True:
        rows = con.execute(
            "SELECT id, body, body_new FROM messages WHERE id > ? AND body IS NOT NULL ORDER BY id LIMIT 2000",
            (last_id,),
        ).fetchall()
        if not rows:
            break
        last_id = rows[-1][0]
        updates = [(fresh, mid) for mid, body, old_new in rows if (fresh := strip_quotes(body, want)) != old_new]
        if updates:
            con.executemany("UPDATE messages SET body_new = ? WHERE id = ?", updates)
            changed += len(updates)
            if alone:  # others may write meanwhile; if this stops halfway, the languages below still say "old"
                con.commit()
    if "meta" in tables:
        db.set_meta(con, "body_new_langs", ",".join(want))
    con.commit()
    if changed:
        from . import text_index

        text_index.sync_if_present(con, chat=False, email=True)
    return changed


def relay_mboxes(folder: Path | None = None) -> list[tuple[Path, str]]:
    """Incremental mboxes under `sources/relay/gmail/` -> [(path, 'relay/gmail/...')] sorted."""
    sources_dir = _sources_dir()
    base = Path(folder) if folder is not None else (sources_dir / "relay" / "gmail")
    if not base.is_dir():
        return []
    out: list[tuple[Path, str]] = []
    for path in base.rglob("*.mbox"):
        if not path.is_file() or path.name.startswith("."):
            continue
        try:
            rel = path.relative_to(sources_dir).as_posix()
        except ValueError:
            rel = "relay/gmail/" + path.relative_to(base).as_posix()
        out.append((path, rel))
    out.sort(key=lambda item: item[1])
    return out


def mbox_path(mbox_file: str | None, mbox: Path | None = None) -> Path | None:
    """Resolve `messages.mbox_file` back to its file on disk."""
    primary = Path(mbox) if mbox is not None else _mbox_primary()
    if not mbox_file:
        return primary
    if "/" in mbox_file:
        return _sources_dir() / mbox_file
    return primary.with_name(mbox_file)


def mboxes() -> list[Path]:
    """Every Gmail account's mbox: all-mail.mbox (the first account), the other accounts'
    (`<conta>.mbox` beside it, from `contacts extract`), and any incremental relay mboxes under
    `sources/relay/gmail/` so a full rebuild keeps messages that arrived after Takeout."""
    primary = _mbox_primary()
    others = sorted(p for p in primary.parent.glob("*.mbox") if p != primary) if primary.parent.exists() else []
    takeout = ([primary] if primary.exists() else []) + others
    return takeout + [p for p, _ in relay_mboxes()]


def _mbox_label(path: Path, relay_map: dict[Path, str]) -> str | None:
    if path == _mbox_primary():
        return None
    return relay_map.get(path, path.name)


def _write_rows(
    con,
    rows: list[dict],
    *,
    mbox_file: str | None,
    suffix: str,
    state: dict,
    dedupe_within_file: bool = False,
) -> tuple[int, list[int], list[int], set[int]]:
    """Build and insert rows for one parsed batch -> (done_bytes, new_mids, merged_mids, touched_aids)."""
    messages, new_addresses, links, labels, attachments, more_labels = [], [], [], [], [], []
    new_mids: list[int] = []
    merged_mids: list[int] = []
    touched_aids: set[int] = set()
    done_bytes = 0
    earlier_gm: dict[str, int] = state["earlier_gm"]
    earlier_msgid: dict[str, int] = state["earlier_msgid"]
    here_gm: dict[str, int] = state["here_gm"]
    here_msgid: dict[str, int] = state["here_msgid"]
    address_ids: dict[str, int] = state["address_ids"]
    errors: Counter[str] = state["errors"]

    for r in rows:
        done_bytes += r["mbox_length"]
        gm = r.get("gm_msgid") or ""
        msgid = r.get("message_id") or ""
        same = earlier_gm.get(gm) if gm else None
        if same is None and msgid:
            same = earlier_msgid.get(msgid)
        if same is not None:
            state["repeated"] += 1
            row_labels = r.get("labels", ())
            if row_labels:
                more_labels.extend((same, label, same, label) for label in row_labels)
                merged_mids.append(same)
            continue
        mid = state["next_id"]
        state["next_id"] = mid + 1
        if gm:
            (earlier_gm if dedupe_within_file else here_gm).setdefault(gm, mid)
        if msgid:
            (earlier_msgid if dedupe_within_file else here_msgid).setdefault(msgid, mid)
        if r.get("parse_error"):
            errors[r["parse_error"]] += 1
        r["id"] = mid
        r["mbox_file"] = mbox_file
        r["n_att"] = len(r.get("attachments", ()))
        messages.append(tuple(r.get(col) for col in MESSAGE_COLUMNS))
        new_mids.append(mid)
        for role, addr_name, addr in r.get("addrs", ()):
            aid = address_ids.get(addr)
            if aid is None:
                aid = address_ids[addr] = state["next_aid"]
                state["next_aid"] += 1
                new_addresses.append((aid, addr, addr.rsplit("@", 1)[1]))
            links.append((mid, aid, role, addr_name or None))
            touched_aids.add(aid)
        labels.extend((mid, label) for label in r.get("labels", ()))
        attachments.extend((mid, *att) for att in r.get("attachments", ()))

    if messages:
        con.executemany(
            f"INSERT INTO messages{suffix} ({', '.join(MESSAGE_COLUMNS)}) VALUES ({', '.join('?' * len(MESSAGE_COLUMNS))})",
            messages,
        )
    if new_addresses:
        con.executemany(f"INSERT INTO addresses{suffix} VALUES (?, ?, ?)", new_addresses)
    if links:
        con.executemany(f"INSERT INTO message_addresses{suffix} VALUES (?, ?, ?, ?)", links)
    if labels:
        con.executemany(f"INSERT INTO message_labels{suffix} VALUES (?, ?)", labels)
    if more_labels:
        con.executemany(
            f"INSERT INTO message_labels{suffix} SELECT ?, ? WHERE NOT EXISTS ("
            f"SELECT 1 FROM message_labels{suffix} WHERE message_id = ? AND label = ?)",
            more_labels,
        )
    if attachments:
        con.executemany(f"INSERT INTO attachments{suffix} VALUES (?, ?, ?, ?)", attachments)
    return done_bytes, new_mids, merged_mids, touched_aids


def ingest(
    workers: int = 8,
    *,
    on_progress: Callable[[int, int, int], None] | None = None,
    mp_context=None,
) -> None:
    cb = on_progress if on_progress is not None else _PROGRESS.get()
    relay_list = relay_mboxes()
    relay_map = dict(relay_list)
    files = mboxes()
    primary = _mbox_primary()
    if not files:
        raise SystemExit(surface.say(
            terminal=i18n.N_("{mbox} não existe; rode `contacts extract` primeiro"),
            screen=i18n.N_(
                "O arquivo de e-mail ainda não foi extraído: abra a tela Fontes e atualize a etapa Extrair e-mail primeiro."
            ),
            mbox=primary,
        ))
    started = time.monotonic()
    total = sum(f.stat().st_size for f in files)
    print(i18n.t("Procurando mensagens em {gb} GB ({accounts} conta(s) do Gmail)...",
                 gb=f"{total / 2**30:.1f}", accounts=len(files)), flush=True)
    if cb is not None:
        cb(0, total, 0)

    pool_factory = mp_context.Pool if mp_context is not None else mp.Pool
    con = db.connect()  # WAL with synchronous=NORMAL: this file also holds the owner's decisions
    try:
        db.set_meta(con, "ingest_state", "running")
        db.stage_raw(con)  # commits

        state = {
            "address_ids": {},
            "errors": Counter(),
            "next_id": 1,
            "next_aid": 1,
            "earlier_gm": {},
            "earlier_msgid": {},
            "here_gm": {},
            "here_msgid": {},
            "repeated": 0,
        }
        done_bytes, next_report = 0, 0.1

        langs = _archive_langs()
        for path in files:
            name = _mbox_label(path, relay_map)
            size = path.stat().st_size
            if size == 0:
                offsets, ignored = [], 0
            else:
                with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                    offsets, ignored = scan_boundaries(mm)
            print("  " + i18n.t(
                "{name}: {messages} mensagens; {ignored} linhas 'From ' ignoradas ({secs}s)",
                name=path.name, messages=i18n.fmt_num(len(offsets)),
                ignored=i18n.fmt_num(ignored), secs=f"{time.monotonic() - started:.0f}",
            ), flush=True)
            if not offsets:
                if len(files) == 1:
                    raise SystemExit(i18n.t("Nenhum separador de mensagem do Gmail encontrado; o formato é outro?"))
                done_bytes += size
                if cb is not None:
                    cb(min(done_bytes, total), total, state["next_id"] - 1)
                continue
            state["here_gm"] = {}
            state["here_msgid"] = {}
            with pool_factory(workers, initializer=_open, initargs=(str(path), langs)) as pool:
                for rows in pool.imap(_work, _tasks(offsets, size)):
                    batch_bytes, _, _, _ = _write_rows(con, rows, mbox_file=name, suffix=db.STAGED, state=state)
                    done_bytes += batch_bytes
                    con.commit()
                    if cb is not None:
                        cb(min(done_bytes, total), total, state["next_id"] - 1)
                    if total and done_bytes / total >= next_report:
                        print(
                            "  " + i18n.t(
                                "{pct}%  {messages} mensagens  {secs}s",
                                pct=f"{100 * done_bytes / total:3.0f}",
                                messages=i18n.fmt_num(state["next_id"] - 1),
                                secs=f"{time.monotonic() - started:.0f}",
                            ),
                            flush=True,
                        )
                        next_report += 0.1
            for key, mid in state["here_gm"].items():
                state["earlier_gm"].setdefault(key, mid)
            for key, mid in state["here_msgid"].items():
                state["earlier_msgid"].setdefault(key, mid)
        if state["repeated"]:
            print("  " + i18n.t(
                "{n} mensagem(ns) que já estavam em outra conta (contadas uma vez só)",
                n=i18n.fmt_num(state["repeated"]),
            ), flush=True)

        print(i18n.t("Criando índices..."), flush=True)
        extra_meta = {RELAY_GMAIL_META: json.dumps([rel for _, rel in relay_list])} if relay_list else {}
        db.swap_raw(
            con,
            ingested_messages=state["next_id"] - 1,
            ingested_at=int(time.time()),
            ingest_state="done",
            body_new_langs=",".join(langs),
            **extra_meta,
        )
        if not relay_list:
            con.execute("DELETE FROM meta WHERE key = ?", (RELAY_GMAIL_META,))
            con.commit()
        con.execute("PRAGMA optimize")
        if cb is not None:
            cb(total, total, state["next_id"] - 1)
    finally:
        con.close()  # an interrupted run: the open batch rolls back, the old mailbox stays

    errors = state["errors"]
    print(i18n.t(
        "Pronto: {messages} mensagens, {addresses} endereços distintos, {errors} com erro de leitura, {secs}s.",
        messages=i18n.fmt_num(state["next_id"] - 1),
        addresses=i18n.fmt_num(len(state["address_ids"])),
        errors=i18n.fmt_num(sum(errors.values())),
        secs=f"{time.monotonic() - started:.0f}",
    ))
    for kind, n in errors.most_common():
        print("  " + i18n.t("erro {kind}: {n}", kind=kind, n=i18n.fmt_num(n)))


def _existing_map(con, sql: str, keys: set[str]) -> dict[str, int]:
    if not keys:
        return {}
    return dict(con.execute(sql, (json.dumps(sorted(keys)),)).fetchall())


def ingest_incremental(con=None, *, folder: Path | None = None) -> dict:
    """Append not-yet-ingested mboxes under `sources/relay/gmail/` in one transaction.

    Reuses `mbox.parse_message` and `_write_rows`. Existing messages (matched by `gm_msgid` or
    `message_id`) are not added twice; any new labels on them merge into `message_labels`.
    """
    own_con = con is None
    con = con or db.connect()
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        raw_done = db.get_meta(con, RELAY_GMAIL_META) if "meta" in tables else None
        try:
            already = set(json.loads(raw_done)) if raw_done else set()
        except ValueError:
            already = set()

        pending = [(path, rel) for path, rel in relay_mboxes(folder) if rel not in already]
        if not pending:
            return {
                "files": 0,
                "messages": 0,
                "merged": 0,
                "errors": 0,
                "new_messages": [],
                "touched_messages": [],
                "touched_addresses": [],
            }

        langs = _archive_langs()
        parsed_files: list[tuple[str, list[dict]]] = []
        cand_gm: set[str] = set()
        cand_msgid: set[str] = set()
        cand_emails: set[str] = set()
        for path, rel in pending:
            buf = path.read_bytes()
            offsets, _ = scan_boundaries(buf) if buf else ([], 0)
            rows = [
                _parse_slice(buf, off, (offsets[i + 1] if i + 1 < len(offsets) else len(buf)) - off, langs)
                for i, off in enumerate(offsets)
            ]
            for r in rows:
                if r.get("gm_msgid"):
                    cand_gm.add(r["gm_msgid"])
                if r.get("message_id"):
                    cand_msgid.add(r["message_id"])
                for _, _, addr in r.get("addrs", ()):
                    cand_emails.add(addr)
            parsed_files.append((rel, rows))

        if not con.in_transaction:
            con.execute("BEGIN")
        try:
            db.invalidate_init_cache(con)
            db.ensure_seen_seeded(con)
            if "messages" not in tables:
                db.ddl(con, db.RAW_SCHEMA + db.RAW_INDEXES)
            else:
                con.execute("CREATE INDEX IF NOT EXISTS idx_msg_gm_msgid ON messages(gm_msgid)")

            earlier_gm = _existing_map(
                con,
                "SELECT gm_msgid, MIN(id) FROM messages WHERE gm_msgid IN (SELECT value FROM json_each(?)) GROUP BY gm_msgid",
                cand_gm,
            )
            earlier_msgid = _existing_map(
                con,
                "SELECT message_id, MIN(id) FROM messages WHERE message_id IN (SELECT value FROM json_each(?)) GROUP BY message_id",
                cand_msgid,
            )
            address_ids = _existing_map(
                con,
                "SELECT email, id FROM addresses WHERE email IN (SELECT value FROM json_each(?))",
                cand_emails,
            )
            next_id = (con.execute("SELECT MAX(id) FROM messages").fetchone()[0] or 0) + 1
            next_aid = (con.execute("SELECT MAX(id) FROM addresses").fetchone()[0] or 0) + 1

            state = {
                "address_ids": address_ids,
                "errors": Counter(),
                "next_id": next_id,
                "next_aid": next_aid,
                "earlier_gm": earlier_gm,
                "earlier_msgid": earlier_msgid,
                "here_gm": {},
                "here_msgid": {},
                "repeated": 0,
            }
            new_mids: list[int] = []
            merged_mids: list[int] = []
            touched_aids: set[int] = set()
            for rel, rows in parsed_files:
                _, n_ids, m_ids, t_aids = _write_rows(
                    con, rows, mbox_file=rel, suffix="", state=state, dedupe_within_file=True
                )
                new_mids.extend(n_ids)
                merged_mids.extend(m_ids)
                touched_aids.update(t_aids)

            already.update(rel for _, rel in pending)
            db.set_meta(con, RELAY_GMAIL_META, json.dumps(sorted(already)))
            touched_mids = sorted(set(new_mids) | set(merged_mids))
            if touched_mids:
                total_msgs = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                prev_raw = db.get_meta(con, "ingested_at")
                prev_at = int(prev_raw) if prev_raw and str(prev_raw).isdigit() else 0
                db.set_meta(con, "ingested_messages", total_msgs)
                db.set_meta(con, "ingested_at", max(int(time.time()), prev_at + 1))
                db.set_meta(con, "ingest_state", "done")
                if db.get_meta(con, "body_new_langs") is None:
                    db.set_meta(con, "body_new_langs", ",".join(langs))
            con.commit()
        except BaseException:
            con.rollback()
            raise

        return {
            "files": len(pending),
            "messages": len(new_mids),
            "merged": state["repeated"],
            "errors": sum(state["errors"].values()),
            "new_messages": new_mids,
            "touched_messages": touched_mids,
            "touched_addresses": sorted(touched_aids),
        }
    finally:
        if own_con:
            con.close()
