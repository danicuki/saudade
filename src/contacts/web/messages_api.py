"""Messages screen API: conversation list with source facets and paginated conversation reader.

Everything here is read-only and local to the SQLite database on this machine. Functions take
`con` directly so they can be tested without HTTP; `server.py` exposes them at
`GET /api/messages/threads` and `GET /api/messages/thread`. Never logs message text, search
queries, or personal names.
"""

from __future__ import annotations

import base64
import binascii
import calendar
import heapq
import json
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone

from .. import closeness, interactions, text_index, voice
from ..i18n import t
from ..people import own_text
from . import actions, context, data

SOURCES = ("email", "whatsapp", "signal", "telegram", "facebook", "linkedin", "twitter", "instagram", "icq")
CHAT_SOURCES = ("whatsapp", "signal", "telegram", "facebook", "linkedin", "twitter", "instagram", "icq")
DIRS = ("", "enviadas", "recebidas")
GROUPS = ("", "incluir", "excluir", "so")

UID_RE = re.compile(r"^[\w-]{1,40}$")
DATE_RE = re.compile(r"^(\d{4})(?:-(\d{2}))?$")
MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
CURSOR_RE = re.compile(r"^(-?\d+):(\d+)$")
RE_PREFIX = re.compile(r"^(?:(?:re|fwd|fw|enc|res)\s*:\s*)+", re.I)

MAX_PAGE_SIZE = 100
MAX_THREAD_LIMIT = 200
MAX_QUERY_LEN = 200
MAX_MATCHES = 500
SNIPPET_LEN = 160


# ---------------------------------------------------------------- validation & helpers

def clean_subject(subject: str | None) -> str:
    return " ".join((subject or "").split())[:140]


def norm_subject(subject: str | None) -> str:
    sub = clean_subject(subject)
    return RE_PREFIX.sub("", sub.lower()).strip()


def _encode_subject_key(nsub: str) -> str:
    b64 = base64.urlsafe_b64encode(nsub.encode("utf-8")).decode("ascii").rstrip("=")
    return f"email:s:{b64}"


def _decode_subject_key(b64: str) -> str:
    if not b64 or len(b64) > 300 or not re.fullmatch(r"[A-Za-z0-9_-]+", b64):
        raise actions.BadRequest(t("conversa inválida"), code="invalid_thread")
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        nsub = base64.urlsafe_b64decode(b64 + pad).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise actions.BadRequest(t("conversa inválida"), code="invalid_thread") from exc
    if not nsub or len(nsub) > 140:
        raise actions.BadRequest(t("conversa inválida"), code="invalid_thread")
    return nsub


def email_thread_id(gm_thrid: str | None, subject: str | None, msg_id: int) -> str:
    gm = (gm_thrid or "").strip()
    if gm:
        if gm.startswith(("s:", "m:", "g:")):
            return f"email:g:{gm}"
        return f"email:{gm}"
    nsub = norm_subject(subject)
    if nsub:
        return _encode_subject_key(nsub)
    return f"email:m:{msg_id}"


def _parse_thread_id(raw) -> tuple[str, str, str | int]:
    """Return ('chat', 'id', int_tid) or ('email', 'gm'|'sub'|'msg', value)."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 320:
        raise actions.BadRequest(t("conversa inválida"), code="invalid_thread")
    val = raw.strip()
    if val.startswith("chat:"):
        rest = val[5:]
        if not rest.isdigit() or int(rest) <= 0:
            raise actions.BadRequest(t("conversa inválida"), code="invalid_thread")
        return ("chat", "id", int(rest))
    if val.startswith("email:"):
        rest = val[6:]
        if not rest:
            raise actions.BadRequest(t("conversa inválida"), code="invalid_thread")
        if rest.startswith("s:"):
            return ("email", "sub", _decode_subject_key(rest[2:]))
        if rest.startswith("m:"):
            mid_s = rest[2:]
            if not mid_s.isdigit() or int(mid_s) <= 0:
                raise actions.BadRequest(t("conversa inválida"), code="invalid_thread")
            return ("email", "msg", int(mid_s))
        if rest.startswith("g:"):
            gm = rest[2:].strip()
            if not gm:
                raise actions.BadRequest(t("conversa inválida"), code="invalid_thread")
            return ("email", "gm", gm)
        return ("email", "gm", rest)
    raise actions.BadRequest(t("conversa inválida"), code="invalid_thread")


def _parse_sources(raw) -> tuple[str, ...]:
    if raw is None or raw == "":
        return ()
    if isinstance(raw, str):
        parts = [p.strip().lower() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, (list, tuple, set)):
        parts = []
        for item in raw:
            if not isinstance(item, str):
                raise actions.BadRequest(t("fonte inválida"), code="invalid_source")
            if item.strip():
                parts.append(item.strip().lower())
    else:
        raise actions.BadRequest(t("fonte inválida"), code="invalid_source")
    out: list[str] = []
    for p in parts:
        if p not in SOURCES:
            raise actions.BadRequest(t("fonte inválida"), code="invalid_source")
        if p not in out:
            out.append(p)
    return tuple(out)


def _parse_date_bound(raw, *, end: bool) -> int | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise actions.BadRequest(t("data inválida"), code="invalid_date")
    m = DATE_RE.match(raw.strip())
    if not m:
        raise actions.BadRequest(t("data inválida"), code="invalid_date")
    year = int(m.group(1))
    month = int(m.group(2)) if m.group(2) else None
    if not (1970 <= year <= 2100) or (month is not None and not (1 <= month <= 12)):
        raise actions.BadRequest(t("data inválida"), code="invalid_date")
    if not end:
        return int(datetime(year, month or 1, 1, tzinfo=timezone.utc).timestamp())
    if month is None or month == 12:
        return int(datetime(year + 1, 1, 1, tzinfo=timezone.utc).timestamp())
    return int(datetime(year, month + 1, 1, tzinfo=timezone.utc).timestamp())


def _parse_month(raw) -> tuple[int, int] | None:
    """Return (month_start_ts, next_month_start_ts) in UTC for 'AAAA-MM'."""
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise actions.BadRequest(t("mês inválido"), code="invalid_month")
    m = MONTH_RE.match(raw.strip())
    if not m:
        raise actions.BadRequest(t("mês inválido"), code="invalid_month")
    year, month = int(m.group(1)), int(m.group(2))
    if not (1970 <= year <= 2100) or not (1 <= month <= 12):
        raise actions.BadRequest(t("mês inválido"), code="invalid_month")
    start = int(datetime(year, month, 1, tzinfo=timezone.utc).timestamp())
    _, last_day = calendar.monthrange(year, month)
    end = start + last_day * 86400
    return (start, end)


def _parse_dir(raw) -> int | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or raw not in DIRS:
        raise actions.BadRequest(t("direção inválida"), code="invalid_dir")
    return 1 if raw == "enviadas" else 0


VOICE_MODES = ("1", "audio")


def _parse_voice(raw) -> str:
    """The voice filter: "" (off), "1" (voice messages only), "audio" (only those whose audio
    file is kept). Anything else is off."""
    val = str(raw or "").strip().lower()
    return val if val in VOICE_MODES else ""


def _parse_groups(raw) -> str:
    if raw is None or raw == "":
        return "incluir"
    if not isinstance(raw, str) or raw not in GROUPS:
        raise actions.BadRequest(t("filtro de grupos inválido"), code="invalid_groups")
    return raw or "incluir"


def _parse_int(raw, default: int, low: int, high: int) -> int:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise actions.BadRequest(t("tamanho inválido"), code="invalid_size")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise actions.BadRequest(t("tamanho inválido"), code="invalid_size") from exc
    if val < low or val > high:
        raise actions.BadRequest(t("tamanho inválido"), code="invalid_size")
    return val


def _parse_query(raw) -> str:
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str):
        raise actions.BadRequest(t("busca inválida"), code="invalid_query")
    q = raw.strip()
    if len(q) > MAX_QUERY_LEN:
        raise actions.BadRequest(t("busca longa demais"), code="query_too_long")
    return q


def _parse_cursor(raw) -> tuple[int, int] | None:
    if raw is None or raw == "":
        return None
    if (isinstance(raw, tuple) and len(raw) == 2
            and all(isinstance(x, int) and not isinstance(x, bool) for x in raw)):
        return (raw[0], raw[1])
    if isinstance(raw, str):
        m = CURSOR_RE.match(raw.strip())
        if m:
            return (int(m.group(1)), int(m.group(2)))
    raise actions.BadRequest(t("cursor inválido"), code="invalid_cursor")


def _parse_all(raw) -> bool:
    if raw is None or raw == "":
        return False
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, int):
        if raw in (0, 1):
            return bool(raw)
        raise actions.BadRequest(t("parâmetro inválido"), code="invalid_all")
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in ("0", "false"):
            return False
        if val in ("1", "true"):
            return True
    raise actions.BadRequest(t("parâmetro inválido"), code="invalid_all")


def _like_patterns(q: str) -> list[str]:
    """SQLite LIKE patterns with wildcards escaped; adds case variants when `q` carries non-ASCII letters."""
    esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    if any(ord(c) >= 128 and c.isalpha() for c in q):
        variants = list(dict.fromkeys([esc, esc.lower(), esc.upper(), esc.capitalize(), esc.title()]))[:4]
        return [f"%{v}%" for v in variants]
    return [f"%{esc}%"]


def _like_clause(col: str, patterns: list[str]) -> tuple[str, list[str]]:
    if len(patterns) == 1:
        return (f"{col} LIKE ? ESCAPE '\\'", [patterns[0]])
    or_sql = " OR ".join(f"{col} LIKE ? ESCAPE '\\'" for _ in patterns)
    return (f"({or_sql})", list(patterns))


def _email_like_clause(patterns: list[str]) -> tuple[str, list[str]]:
    """Search email only in `subject` and `body_new` (never raw `body`)."""
    sub_sql, sub_args = _like_clause("COALESCE(m.subject, '')", patterns)
    bn_sql, bn_args = _like_clause("COALESCE(m.body_new, '')", patterns)
    return (f"({sub_sql} OR {bn_sql})", sub_args + bn_args)


def make_snippet(text: str | None, q: str = "", limit: int = SNIPPET_LEN) -> str:
    """Single-line excerpt: centered around the first match of `q` when searching, else from the start."""
    clean = " ".join((text or "").split())
    if not clean:
        return ""
    if len(clean) <= limit:
        return clean
    if q:
        span = text_index.find_folded(clean, q) or text_index.find_folded(clean, " ".join(q.split()))
        if span is not None and span[0] > limit // 2:
            start = max(0, span[0] - limit // 3)
            window = clean[start : start + limit - 1]
            suffix = "…" if start + limit - 1 < len(clean) else ""
            return "…" + window.lstrip() + suffix
    return clean[: limit - 1] + "…"


def _resolve_person(con, raw_uid, have: set[str]) -> dict | None:
    if raw_uid is None or raw_uid == "":
        return None
    if not isinstance(raw_uid, str) or not UID_RE.fullmatch(raw_uid.strip()):
        raise actions.BadRequest(t("pessoa inválida"), code="invalid_person")
    uid = raw_uid.strip()
    pid = data.person_id(con, uid)
    if pid is None:
        raise actions.NotFound(uid)
    live_uid, name = con.execute("SELECT uid, name FROM people WHERE id = ?", (pid,)).fetchone()
    ident_rows = con.execute(
        "SELECT i.id, i.kind, i.value FROM person_identities pi"
        " JOIN identities i ON i.id = pi.identity_id WHERE pi.person_id = ?",
        (pid,),
    ).fetchall()
    ident_ids = [r[0] for r in ident_rows]
    emails = [r[2] for r in ident_rows if r[1] == "email"]
    addr_ids: list[int] = []
    if emails and "addresses" in have:
        marks = ",".join("?" * len(emails))
        addr_ids = [r[0] for r in con.execute(f"SELECT id FROM addresses WHERE email IN ({marks})", emails)]
    today = peak = None
    if "closeness" in have:
        crow = con.execute("SELECT today, peak FROM closeness WHERE person_id = ?", (pid,)).fetchone()
        if crow:
            today, peak = crow
    has_photo = pid in data.photos_of(con, [pid])
    return {
        "pid": pid,
        "uid": live_uid,
        "name": name or "",
        "circle": closeness.circle(today, peak),
        "has_photo": has_photo,
        "ident_ids": ident_ids,
        "addr_ids": addr_ids,
    }


# ---------------------------------------------------------------- identity & address lookups

def _people_for_identities(con, ident_ids: set[int], have: set[str]) -> dict[int, dict]:
    """identity_id -> {'uid', 'name', 'has_photo', 'circle'} or fallback card/raw value."""
    if not ident_ids or "identities" not in have:
        return {}
    ids_json = data._ids(ident_ids)
    raw_vals: dict[int, tuple[str, str]] = {
        iid: (kind, val)
        for iid, kind, val in con.execute(
            "SELECT id, kind, value FROM identities WHERE id IN (SELECT value FROM json_each(?))",
            (ids_json,),
        )
    }
    by_person: dict[int, tuple[int, str, str]] = {}
    pids: set[int] = set()
    if {"people", "person_identities"} <= have:
        for iid, pid, uid, name in con.execute(
            "SELECT pi.identity_id, p.id, p.uid, p.name"
            " FROM person_identities pi JOIN people p ON p.id = pi.person_id"
            " WHERE p.is_me = 0 AND pi.identity_id IN (SELECT value FROM json_each(?))"
            " ORDER BY p.in_agenda DESC, p.uid IS NULL, p.uid, p.id",
            (ids_json,),
        ):
            if iid not in by_person:
                by_person[iid] = (pid, uid, name or "")
                pids.add(pid)
    card_names: dict[int, str] = {}
    if {"cards", "card_identities"} <= have:
        missing = [iid for iid in ident_ids if iid not in by_person or not by_person[iid][2]]
        if missing:
            for iid, cname, nick, given, family in con.execute(
                "SELECT ci.identity_id, c.name, c.nickname, c.given, c.family"
                " FROM card_identities ci JOIN cards c ON c.id = ci.card_id"
                " WHERE ci.identity_id IN (SELECT value FROM json_each(?))"
                " ORDER BY (c.origin = 'agenda') DESC, c.id",
                (data._ids(missing),),
            ):
                if iid in card_names:
                    continue
                built = (cname or "").strip() or " ".join(x for x in ((given or "").strip(), (family or "").strip()) if x) or (nick or "").strip()
                if built:
                    card_names[iid] = built
    with_photo = data.photos_of(con, pids) if pids else set()
    circles_of: dict[int, str | None] = {}
    if pids and "closeness" in have:
        for pid, today, peak in con.execute(
            "SELECT person_id, today, peak FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))",
            (data._ids(pids),),
        ):
            circles_of[pid] = closeness.circle(today, peak)
    out: dict[int, dict] = {}
    for iid in ident_ids:
        _, val = raw_vals.get(iid, ("", ""))
        if iid in by_person:
            pid, uid, pname = by_person[iid]
            out[iid] = {
                "uid": uid,
                "name": pname or card_names.get(iid) or val,
                "hint": val,
                "has_photo": pid in with_photo,
                "circle": circles_of.get(pid),
            }
        else:
            out[iid] = {
                "uid": None,
                "name": card_names.get(iid) or val,
                "hint": val,
                "has_photo": False,
                "circle": None,
            }
    return out


def _chat_thread_partners(con, thread_ids: list[int], have: set[str]) -> dict[int, dict]:
    """For 1-to-1 chat thread ids, resolve the partner person (matching `interactions.chat_pairs`)."""
    if not thread_ids:
        return {}
    tids_json = data._ids(thread_ids)
    out: dict[int, dict] = {}
    pids: set[int] = set()
    rows: list[tuple[int, int, str, str]] = []
    if {"people", "person_identities", "chat_threads", "chat_members"} <= have:
        named = "0"
        if {"cards", "card_identities", "person_cards"} <= have:
            named = (
                "EXISTS (SELECT 1 FROM person_cards pc JOIN cards k ON k.id = pc.card_id AND k.origin = t.source"
                " JOIN card_identities ci ON ci.card_id = k.id AND ci.identity_id = cm.identity_id"
                " WHERE pc.person_id = pi.person_id)"
            )
        sql = f"""
        SELECT thread_id, person_id, uid, name FROM (
            SELECT c.thread_id, c.person_id, p.uid, p.name,
                   ROW_NUMBER() OVER (PARTITION BY c.thread_id
                                      ORDER BY c.named DESC, p.uid IS NULL, p.uid, c.person_id) AS rk
            FROM (
                SELECT pi.person_id, t.id AS thread_id, MAX({named}) AS named
                FROM chat_threads t
                JOIN chat_members cm ON cm.thread_id = t.id
                JOIN person_identities pi ON pi.identity_id = cm.identity_id
                WHERE t.is_group = 0 AND t.id IN (SELECT value FROM json_each(?))
                GROUP BY pi.person_id, t.id
            ) c
            JOIN people p ON p.id = c.person_id AND p.is_me = 0
        ) WHERE rk = 1
        """
        for tid, pid, uid, name in con.execute(sql, (tids_json,)):
            rows.append((tid, pid, uid, name or ""))
            pids.add(pid)
    with_photo = data.photos_of(con, pids) if pids else set()
    circles_of: dict[int, str | None] = {}
    if pids and "closeness" in have:
        for pid, today, peak in con.execute(
            "SELECT person_id, today, peak FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))",
            (data._ids(pids),),
        ):
            circles_of[pid] = closeness.circle(today, peak)
    for tid, pid, uid, name in rows:
        out[tid] = {
            "uid": uid,
            "name": name,
            "has_photo": pid in with_photo,
            "circle": circles_of.get(pid),
        }
    missing = [tid for tid in thread_ids if tid not in out or not out[tid]["name"]]
    if missing and {"chat_members", "identities"} <= have:
        mem_rows = con.execute(
            "SELECT cm.thread_id, cm.identity_id FROM chat_members cm"
            " WHERE cm.thread_id IN (SELECT value FROM json_each(?))",
            (data._ids(missing),),
        ).fetchall()
        ident_map = _people_for_identities(con, {r[1] for r in mem_rows}, have)
        for tid, iid in mem_rows:
            info = ident_map.get(iid)
            if not info:
                continue
            if tid not in out:
                out[tid] = info
            elif not out[tid]["name"]:
                out[tid]["name"] = info["name"]
    return out


def _owner_address_ids(con, have: set[str]) -> set[int]:
    if not {"addresses", "me"} <= have:
        return set()
    from ..identity import MINE

    return {r[0] for r in con.execute(f"SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email WHERE {MINE}")}


def _people_for_addresses(con, addr_ids: set[int], have: set[str]) -> dict[int, dict]:
    """address_id -> {'uid', 'name', 'email', 'has_photo', 'circle'}."""
    if not addr_ids or "addresses" not in have:
        return {}
    aids_json = data._ids(addr_ids)
    emails_by_aid: dict[int, str] = dict(
        con.execute("SELECT id, email FROM addresses WHERE id IN (SELECT value FROM json_each(?))", (aids_json,))
    )
    by_person: dict[int, tuple[int, str, str]] = {}
    pids: set[int] = set()
    if {"identities", "person_identities", "people"} <= have and emails_by_aid:
        em_to_aid = {em: aid for aid, em in emails_by_aid.items()}
        em_json = json_dumps_sorted(em_to_aid)
        for em, pid, uid, pname, is_me in con.execute(
            "SELECT i.value, p.id, p.uid, p.name, p.is_me"
            " FROM identities i JOIN person_identities pi ON pi.identity_id = i.id"
            " JOIN people p ON p.id = pi.person_id"
            " WHERE i.kind = 'email' AND i.value IN (SELECT value FROM json_each(?))"
            " ORDER BY p.is_me DESC, p.in_agenda DESC, p.uid IS NULL, p.uid, p.id",
            (em_json,),
        ):
            aid = em_to_aid.get(em)
            if aid is not None and aid not in by_person:
                by_person[aid] = (pid, None if is_me else uid, pname or "")
                if not is_me:
                    pids.add(pid)
    with_photo = data.photos_of(con, pids) if pids else set()
    circles_of: dict[int, str | None] = {}
    if pids and "closeness" in have:
        for pid, today, peak in con.execute(
            "SELECT person_id, today, peak FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))",
            (data._ids(pids),),
        ):
            circles_of[pid] = closeness.circle(today, peak)
    out: dict[int, dict] = {}
    for aid, em in emails_by_aid.items():
        if aid in by_person:
            pid, uid, pname = by_person[aid]
            out[aid] = {
                "uid": uid,
                "name": pname,
                "email": em,
                "has_photo": pid in with_photo if uid else False,
                "circle": circles_of.get(pid) if uid else None,
            }
        else:
            out[aid] = {"uid": None, "name": "", "email": em, "has_photo": False, "circle": None}
    return out


def json_dumps_sorted(items) -> str:
    return json.dumps(sorted(set(items)))


def _matching_transcript_shas(con, have: set[str], q: str) -> dict[str, str]:
    """Return `{sha256: transcript_text}` for `voice_transcripts` rows matching `q`
    (accent- and case-insensitive). The search runs in SQL over the `folded` column
    (`instr(folded, ?) > 0`); a row not folded yet, or a base opened before the column
    existed, is folded here. A search never changes the base."""
    if not q or not {"chat_media", "voice_transcripts"} <= have:
        return {}
    q_fold = text_index.fold_text(q)
    q_low = q.lower()

    def matches(txt: str) -> bool:
        return q_fold in text_index.fold_text(txt) if q_fold else q_low in txt.lower()

    base = "SELECT sha256, text FROM voice_transcripts WHERE sha256 IS NOT NULL AND sha256 != '' AND text IS NOT NULL AND text != ''"
    if q_fold and "folded" in {r[1] for r in con.execute("PRAGMA table_info(voice_transcripts)")}:
        out = dict(con.execute(base + " AND instr(folded, ?) > 0", (q_fold,)))
        out.update((sha, txt) for sha, txt in con.execute(base + " AND folded IS NULL") if matches(txt))
        return out
    return {sha: txt for sha, txt in con.execute(base) if matches(txt)}


def _merge_transcript_chat_groups(
    con,
    base_rows: list[tuple],
    *,
    tr_shas: dict[str, str],
    t_where: list[str],
    t_args: list,
    m_where: list[str],
    m_args: list,
    exclude_sql: str = "",
    exclude_args: list | None = None,
    q_fold: str = "",
) -> list[tuple]:
    """Merge voice messages matching via `voice_transcripts` into `(src, tid, is_grp, title, cnt, f_ts, l_ts)`."""
    if not tr_shas:
        return base_rows
    by_tid: dict[int, list] = {
        row[1]: [row[0], row[1], row[2], row[3], row[4], row[5], row[6]]
        for row in base_rows
    }
    where_parts = [
        "cm.kind = 'voice'",
        "cm.sha256 IN (SELECT value FROM json_each(?))",
        *m_where,
        *t_where,
    ]
    args: list = [json_dumps_sorted(tr_shas.keys()), *m_args, *t_args]
    if exclude_sql:
        where_parts.append(exclude_sql)
        if exclude_args:
            args.extend(exclude_args)
    sql = f"""
        SELECT t.source, m.thread_id, t.is_group, t.title, m.ts, m.text
        FROM chat_media cm
        JOIN chat_messages m ON m.id = cm.message_id
        JOIN chat_threads t ON t.id = m.thread_id
        WHERE {' AND '.join(where_parts)}
    """
    for src, tid, is_grp, raw_title, ts_val, msg_txt in con.execute(sql, args):
        if q_fold and msg_txt and q_fold in text_index.fold_text(msg_txt):
            continue
        entry = by_tid.get(tid)
        if entry is None:
            by_tid[tid] = [src, tid, is_grp, raw_title, 1, ts_val, ts_val]
        else:
            entry[4] += 1
            if ts_val < entry[5]:
                entry[5] = ts_val
            if ts_val > entry[6]:
                entry[6] = ts_val
    return [tuple(v) for v in by_tid.values()]


def _query_chat_groups(
    con,
    *,
    have: set[str],
    grp_mode: str,
    person_info: dict | None,
    dir_flag: int | None,
    ts_from: int | None,
    ts_to: int | None,
    patterns: list[str],
    fts_q: str | None,
    q: str = "",
    tr_shas: dict[str, str] | None = None,
) -> list[tuple]:
    t_where = [f"t.source IN ({','.join('?' * len(CHAT_SOURCES))})"]
    t_args: list = list(CHAT_SOURCES)
    if grp_mode == "excluir":
        t_where.append("t.is_group = 0")
    elif grp_mode == "so":
        t_where.append("t.is_group = 1")

    tids_json: str | None = None
    id_bounds: tuple[int, int] | None = None
    n_person_msgs: int | None = None
    if person_info is not None:
        if not person_info["ident_ids"] or "chat_members" not in have:
            return []
        person_tids = [
            r[0]
            for r in con.execute(
                "SELECT DISTINCT cm.thread_id FROM chat_members cm"
                " WHERE cm.identity_id IN (SELECT value FROM json_each(?))",
                (data._ids(person_info["ident_ids"]),),
            )
        ]
        if not person_tids:
            return []
        tids_json = data._ids(person_tids)
        t_where.append("t.id IN (SELECT value FROM json_each(?))")
        t_args.append(tids_json)
        if fts_q is not None:
            cnt_p, lo_p, hi_p = con.execute(
                "SELECT COUNT(*), MIN(id), MAX(id) FROM chat_messages"
                " WHERE thread_id IN (SELECT value FROM json_each(?))",
                (tids_json,),
            ).fetchone()
            if not cnt_p or lo_p is None:
                return []
            n_person_msgs = cnt_p
            id_bounds = (lo_p, hi_p)

    tr_map = tr_shas if tr_shas is not None else (_matching_transcript_shas(con, have, q) if q else {})

    # Fast path for person-filtered FTS queries when the person has very few messages
    # (< 1,000) scattered across a wide ID span: scan only those messages via idx_cm_thread.
    if (
        fts_q is not None
        and n_person_msgs is not None
        and id_bounds is not None
        and n_person_msgs <= 1_000
        and (id_bounds[1] - id_bounds[0]) > 100_000
    ):
        p_where = ["m.ts IS NOT NULL", "m.ts > 0", "m.text IS NOT NULL", *t_where]
        p_args: list = list(t_args)
        if dir_flag is not None:
            p_where.append("m.from_me = ?")
            p_args.append(dir_flag)
        if ts_from is not None:
            p_where.append("m.ts >= ?")
            p_args.append(ts_from)
        if ts_to is not None:
            p_where.append("m.ts < ?")
            p_args.append(ts_to)
        q_fold = text_index.fold_text(q)
        agg: dict[int, list] = {}
        for src, tid, is_grp, raw_title, ts_val, txt in con.execute(
            f"SELECT t.source, m.thread_id, t.is_group, t.title, m.ts, m.text"
            f" FROM chat_threads t JOIN chat_messages m ON m.thread_id = t.id"
            f" WHERE {' AND '.join(p_where)}",
            p_args,
        ):
            if q_fold not in text_index.fold_text(txt):
                continue
            item = agg.get(tid)
            if item is None:
                agg[tid] = [src, tid, is_grp, raw_title, 1, ts_val, ts_val]
            else:
                item[4] += 1
                if ts_val < item[5]:
                    item[5] = ts_val
                if ts_val > item[6]:
                    item[6] = ts_val
        base_fast = [tuple(v) for v in agg.values()]
        if not tr_map:
            return base_fast
        fast_m_where = ["m.ts IS NOT NULL", "m.ts > 0"]
        fast_m_args: list = []
        if dir_flag is not None:
            fast_m_where.append("m.from_me = ?")
            fast_m_args.append(dir_flag)
        if ts_from is not None:
            fast_m_where.append("m.ts >= ?")
            fast_m_args.append(ts_from)
        if ts_to is not None:
            fast_m_where.append("m.ts < ?")
            fast_m_args.append(ts_to)
        return _merge_transcript_chat_groups(
            con,
            base_fast,
            tr_shas=tr_map,
            t_where=t_where,
            t_args=t_args,
            m_where=fast_m_where,
            m_args=fast_m_args,
            q_fold=q_fold,
        )

    m_where = ["m.ts IS NOT NULL", "m.ts > 0"]
    m_args: list = []
    if dir_flag is not None:
        m_where.append("m.from_me = ?")
        m_args.append(dir_flag)
    if ts_from is not None:
        m_where.append("m.ts >= ?")
        m_args.append(ts_from)
    if ts_to is not None:
        m_where.append("m.ts < ?")
        m_args.append(ts_to)

    if fts_q is not None:
        inner_where = ["chat_text_fts MATCH ?"]
        inner_args: list = [fts_q]
        if id_bounds is not None:
            inner_where.append("fts.rowid BETWEEN ? AND ?")
            inner_args.extend(id_bounds)
        inner_where.extend(m_where)
        inner_args.extend(m_args)
        if tids_json is not None:
            inner_where.append("m.thread_id IN (SELECT value FROM json_each(?))")
            inner_args.append(tids_json)
        # Aggregate per thread_id before joining chat_threads so high-hit queries join once per thread.
        chat_sql = f"""
            SELECT t.source, g.thread_id, t.is_group, t.title, g.cnt, g.f_ts, g.l_ts
            FROM (
                SELECT m.thread_id, COUNT(*) AS cnt, MIN(m.ts) AS f_ts, MAX(m.ts) AS l_ts
                FROM chat_text_fts fts
                JOIN chat_messages m ON m.id = fts.rowid
                WHERE {' AND '.join(inner_where)}
                GROUP BY m.thread_id
            ) g
            JOIN chat_threads t ON t.id = g.thread_id
            WHERE {' AND '.join(t_where)}
        """
        fts_rows = con.execute(chat_sql, [*inner_args, *t_args]).fetchall()
        if not tr_map:
            return fts_rows
        return _merge_transcript_chat_groups(
            con,
            fts_rows,
            tr_shas=tr_map,
            t_where=t_where,
            t_args=t_args,
            m_where=m_where,
            m_args=m_args,
            exclude_sql=(
                "(m.text IS NULL OR m.text = '' OR NOT EXISTS ("
                "SELECT 1 FROM chat_text_fts fts WHERE chat_text_fts MATCH ? AND fts.rowid = m.id))"
            ),
            exclude_args=[fts_q],
        )

    c_where = [*m_where, *t_where]
    c_args = [*m_args, *t_args]
    excl_sql = ""
    excl_args: list[str] = []
    if patterns:
        like_sql, like_args = _like_clause("m.text", patterns)
        c_where.append("m.text IS NOT NULL")
        c_where.append(like_sql)
        c_args.extend(like_args)
        excl_sql = f"(m.text IS NULL OR NOT ({like_sql}))"
        excl_args = list(like_args)
    chat_sql = f"""
        SELECT t.source, m.thread_id, t.is_group, t.title, COUNT(*), MIN(m.ts), MAX(m.ts)
        FROM chat_messages m
        JOIN chat_threads t ON t.id = m.thread_id
        WHERE {' AND '.join(c_where)}
        GROUP BY m.thread_id
    """
    like_rows = con.execute(chat_sql, c_args).fetchall()
    if not tr_map or not patterns:
        return like_rows
    return _merge_transcript_chat_groups(
        con,
        like_rows,
        tr_shas=tr_map,
        t_where=t_where,
        t_args=t_args,
        m_where=m_where,
        m_args=m_args,
        exclude_sql=excl_sql,
        exclude_args=excl_args,
    )


def _query_email_groups(
    con,
    *,
    person_info: dict | None,
    dir_flag: int | None,
    ts_from: int | None,
    ts_to: int | None,
    patterns: list[str],
    fts_q: str | None,
    want_email: bool,
    keep: int,
) -> tuple[int, int, list[tuple]]:
    """-> (messages, conversations, candidates): the candidates are the `keep` latest
    conversations (and any as late as the last of them), all the page shown can need."""
    if person_info is not None and not person_info["addr_ids"]:
        return (0, 0, [])
    e_where = [
        "f.is_spam = 0",
        "f.is_bulk = 0",
        "f.is_draft = 0",
        "(f.from_me = 0 OR (f.from_me = 1 AND f.n_rcpt BETWEEN 1 AND 5))",
        "m.ts IS NOT NULL",
        "m.ts > 0",
    ]
    e_args: list = []
    if dir_flag is not None:
        e_where.append("f.from_me = ?")
        e_args.append(dir_flag)
    if ts_from is not None:
        e_where.append("m.ts >= ?")
        e_args.append(ts_from)
    if ts_to is not None:
        e_where.append("m.ts < ?")
        e_args.append(ts_to)
    if fts_q is None and patterns:
        el_sql, el_args = _email_like_clause(patterns)
        e_where.append(el_sql)
        e_args.extend(el_args)

    if person_info is not None:
        hit_cte, cte_args = _person_msgs_cte(person_info["addr_ids"])
        if fts_q is not None:
            from_sql = (
                "email_text_fts fts"
                " JOIN person_msgs pm ON pm.message_id = fts.rowid"
                " JOIN messages m ON m.id = pm.message_id"
                " JOIN message_flags f ON f.message_id = m.id"
            )
            e_where.insert(0, "email_text_fts MATCH ?")
            base_args = [*cte_args, fts_q, *e_args]
        else:
            from_sql = "person_msgs pm JOIN messages m ON m.id = pm.message_id JOIN message_flags f ON f.message_id = m.id"
            base_args = [*cte_args, *e_args]
    else:
        hit_cte = ""
        if fts_q is not None:
            from_sql = (
                "email_text_fts fts"
                " JOIN messages m ON m.id = fts.rowid"
                " JOIN message_flags f ON f.message_id = m.id"
            )
            e_where.insert(0, "email_text_fts MATCH ?")
            base_args = [fts_q, *e_args]
        else:
            from_sql = "message_flags f CROSS JOIN messages m ON m.id = f.message_id"
            base_args = e_args

    has_gm = "gm_thrid" in data.columns(con, "messages")
    email_count = 0
    groups = 0
    out_candidates: list[tuple] = []
    fallback_groups: dict[str, list] = {}

    if fts_q is not None:
        sel_gm = "m.gm_thrid" if has_gm else "NULL"
        grp_expr = (
            "CASE WHEN m.gm_thrid IS NOT NULL AND m.gm_thrid != '' THEN 'g:' || m.gm_thrid ELSE 'm:' || m.id END"
            if has_gm
            else "m.id"
        )
        one_sql = f"""
            {hit_cte}
            SELECT {sel_gm}, m.id, m.subject, COUNT(*), MIN(m.ts), MAX(m.ts)
            FROM {from_sql}
            WHERE {' AND '.join(e_where)}
            GROUP BY {grp_expr}
        """
        for gm_thrid, mid_row, subj, cnt, f_ts, l_ts in con.execute(one_sql, base_args):
            email_count += cnt
            if not want_email:
                continue
            if gm_thrid:
                ref = email_thread_id(gm_thrid, None, 0)
                out_candidates.append((l_ts, f_ts, cnt, "email", ref, "email", False, "", ("gm", gm_thrid)))
            else:
                ref = email_thread_id(None, subj, mid_row)
                nsub = norm_subject(subj)
                meta = ("sub", nsub) if nsub else ("msg", mid_row)
                entry = fallback_groups.get(ref)
                if entry is None:
                    fallback_groups[ref] = [f_ts, l_ts, cnt, meta]
                else:
                    if f_ts < entry[0]:
                        entry[0] = f_ts
                    if l_ts > entry[1]:
                        entry[1] = l_ts
                    entry[2] += cnt
        groups += len(out_candidates)
    else:
        some_without_gm = True
        if has_gm:
            gm_sql = f"""
                {hit_cte}
                SELECT m.gm_thrid, COUNT(*), MIN(m.ts), MAX(m.ts)
                FROM {from_sql}
                WHERE m.gm_thrid IS NOT NULL AND m.gm_thrid != '' AND {' AND '.join(e_where)}
                GROUP BY m.gm_thrid
            """
            by_gm = con.execute(gm_sql, base_args).fetchall()
            email_count += sum(cnt for _, cnt, _, _ in by_gm)
            if want_email:
                groups += len(by_gm)
                for gm_thrid, cnt, f_ts, l_ts in _latest(by_gm, keep, lambda row: (row[3], row[2])):
                    ref = email_thread_id(gm_thrid, None, 0)
                    out_candidates.append((l_ts, f_ts, cnt, "email", ref, "email", False, "", ("gm", gm_thrid)))
            # Two looks at an index, instead of a second walk over all the mail for nothing (with a
            # person, the query below already reads only their mail).
            some_without_gm = person_info is not None or any(con.execute(f"SELECT 1 FROM messages WHERE gm_thrid {none} LIMIT 1").fetchone()
                                  for none in ("IS NULL", "= ''"))
            no_gm_cond = "(m.gm_thrid IS NULL OR m.gm_thrid = '')"
        else:
            no_gm_cond = "1=1"

        no_gm_sql = f"""
            {hit_cte}
            SELECT m.id, m.subject, m.ts
            FROM {from_sql}
            WHERE {no_gm_cond} AND {' AND '.join(e_where)}
        """
        for mid_row, subj, ts_val in con.execute(no_gm_sql, base_args) if some_without_gm else ():
            email_count += 1
            if not want_email:
                continue
            ref = email_thread_id(None, subj, mid_row)
            nsub = norm_subject(subj)
            meta = ("sub", nsub) if nsub else ("msg", mid_row)
            entry = fallback_groups.get(ref)
            if entry is None:
                fallback_groups[ref] = [ts_val, ts_val, 1, meta]
            else:
                if ts_val < entry[0]:
                    entry[0] = ts_val
                if ts_val > entry[1]:
                    entry[1] = ts_val
                entry[2] += 1

    for ref, (f_ts, l_ts, cnt, meta) in fallback_groups.items():
        out_candidates.append((l_ts, f_ts, cnt, "email", ref, "email", False, "", meta))
    groups += len(fallback_groups)
    return (email_count, groups, _latest(out_candidates, keep, lambda row: row[:2]))


def _latest(rows: list[tuple], keep: int, when) -> list[tuple]:
    """The `keep` rows with the latest `when(row)`, and every other as late as the last of
    them: the order among equals is the caller's to settle. In the order they came."""
    if len(rows) <= keep:
        return rows
    edge = heapq.nlargest(keep, map(when, rows))[-1]
    return [row for row in rows if when(row) >= edge]


# ---------------------------------------------------------------- GET /api/messages/threads

def _voice_presence(con, have: set[str]) -> dict:
    """Whether the archive holds any voice message, and any with its audio: the Messages page
    offers the voice filter only then."""
    if "chat_media" not in have:
        return {"messages": False, "audio": False}
    some = con.execute("SELECT 1 FROM chat_media WHERE kind = 'voice' LIMIT 1").fetchone() is not None
    audio = some and con.execute(
        "SELECT 1 FROM chat_media WHERE sha256 IS NOT NULL AND kind = 'voice' LIMIT 1").fetchone() is not None
    return {"messages": some, "audio": bool(audio)}


def _voice_where(mode: str, tr_shas: dict[str, str] | None) -> tuple[list[str], list]:
    """The conditions of the voice filter over `chat_media cm JOIN chat_messages m`. With a search
    text, only the voice messages whose transcript holds it (`tr_shas`)."""
    where = ["cm.kind = 'voice'", "m.kind = 'voice'", "m.ts IS NOT NULL", "m.ts > 0"]
    args: list = []
    if mode == "audio":
        where.append("cm.sha256 IS NOT NULL")
    if tr_shas is not None:
        where.append("cm.sha256 IN (SELECT value FROM json_each(?))")
        args.append(json_dumps_sorted(tr_shas.keys()))
    return where, args


def _query_voice_groups(
    con,
    *,
    have: set[str],
    mode: str,
    grp_mode: str,
    person_info: dict | None,
    dir_flag: int | None,
    ts_from: int | None,
    ts_to: int | None,
    tr_shas: dict[str, str] | None,
) -> list[tuple]:
    """Conversations that hold voice messages passing the filters, as `_query_chat_groups` gives
    them: `(source, thread id, is group, title, voice messages, first, last)`."""
    if "chat_media" not in have:
        return []
    where, args = _voice_where(mode, tr_shas)
    where.append(f"t.source IN ({','.join('?' * len(CHAT_SOURCES))})")
    args.extend(CHAT_SOURCES)
    if grp_mode == "excluir":
        where.append("t.is_group = 0")
    elif grp_mode == "so":
        where.append("t.is_group = 1")
    if person_info is not None:
        if not person_info["ident_ids"] or "chat_members" not in have:
            return []
        where.append(
            "m.thread_id IN (SELECT DISTINCT mb.thread_id FROM chat_members mb"
            " WHERE mb.identity_id IN (SELECT value FROM json_each(?)))"
        )
        args.append(data._ids(person_info["ident_ids"]))
    if dir_flag is not None:
        where.append("m.from_me = ?")
        args.append(dir_flag)
    if ts_from is not None:
        where.append("m.ts >= ?")
        args.append(ts_from)
    if ts_to is not None:
        where.append("m.ts < ?")
        args.append(ts_to)
    return con.execute(
        f"""
        SELECT t.source, m.thread_id, t.is_group, t.title, COUNT(*), MIN(m.ts), MAX(m.ts)
        FROM chat_media cm
        JOIN chat_messages m ON m.id = cm.message_id
        JOIN chat_threads t ON t.id = m.thread_id
        WHERE {' AND '.join(where)}
        GROUP BY m.thread_id
        """,
        args,
    ).fetchall()


def _voice_thread_snippet(
    con,
    tid: int,
    *,
    mode: str,
    dir_flag: int | None,
    ts_from: int | None,
    ts_to: int | None,
    q: str,
    tr_shas: dict[str, str] | None,
) -> tuple[str, str, bool, int | None]:
    """The latest voice message of a conversation passing the filters: its transcript's excerpt
    when a search text found it, and its length."""
    where, args = _voice_where(mode, tr_shas)
    where.append("m.thread_id = ?")
    args.append(tid)
    if dir_flag is not None:
        where.append("m.from_me = ?")
        args.append(dir_flag)
    if ts_from is not None:
        where.append("m.ts >= ?")
        args.append(ts_from)
    if ts_to is not None:
        where.append("m.ts < ?")
        args.append(ts_to)
    row = con.execute(
        f"SELECT m.from_me, cm.sha256, cm.seconds FROM chat_media cm"
        f" JOIN chat_messages m ON m.id = cm.message_id"
        f" WHERE {' AND '.join(where)} ORDER BY m.ts DESC, m.id DESC LIMIT 1",
        args,
    ).fetchone()
    if row is None:
        return ("", "voice", False, None)
    from_me, sha, secs = row
    text = make_snippet(tr_shas.get(sha, ""), q=q) if (tr_shas and sha) else ""
    return (text, "voice", bool(from_me), int(secs) if secs is not None else None)


def list_threads(
    con,
    *,
    fonte=None,
    pessoa: str | None = None,
    q: str | None = None,
    de: str | None = None,
    ate: str | None = None,
    dir: str | None = None,  # noqa: A002
    grupos: str | None = None,
    voz: str | None = None,
    page=1,
    size=50,
) -> dict:
    """Paginated conversation list + per-source message counts (facets with other filters applied).
    With the voice filter (`voz`), only conversations holding voice messages, counted by them;
    a search text then looks in their transcripts only."""
    have = data.tables(con)
    voice_mode = _parse_voice(voz)
    sources = _parse_sources(fonte)
    query_str = _parse_query(q)
    ts_from = _parse_date_bound(de, end=False)
    ts_to = _parse_date_bound(ate, end=True)
    if ts_from is not None and ts_to is not None and ts_from >= ts_to:
        raise actions.BadRequest(t("período inválido"), code="invalid_range")
    dir_flag = _parse_dir(dir)
    grp_mode = _parse_groups(grupos)
    page_num = _parse_int(page, 1, 1, 100_000)
    page_size = _parse_int(size, 50, 1, MAX_PAGE_SIZE)
    person_info = _resolve_person(con, pessoa, have)
    patterns = _like_patterns(query_str) if query_str else []
    fts_q = text_index.fts_phrase(query_str) if query_str else None
    use_chat_fts = bool(fts_q and text_index.chat_ready(con))
    use_email_fts = bool(fts_q and text_index.email_ready(con))

    facets: dict[str, int] = dict.fromkeys(SOURCES, 0)
    # Candidate tuple: (last_ts, first_ts, n_msgs, kind, ref_key, source, is_group, raw_title, extra)
    candidates: list[tuple] = []
    want_sources = set(sources) if sources else set(SOURCES)
    offset = (page_num - 1) * page_size
    total_threads = 0

    # 1. Chat threads (facets for all chat sources + candidate threads for selected chat sources)
    tr_shas = _matching_transcript_shas(con, have, query_str) if query_str else {}
    if {"chat_threads", "chat_messages"} <= have:
        chat_rows = None
        if voice_mode:
            chat_rows = _query_voice_groups(
                con,
                have=have,
                mode=voice_mode,
                grp_mode=grp_mode,
                person_info=person_info,
                dir_flag=dir_flag,
                ts_from=ts_from,
                ts_to=ts_to,
                tr_shas=tr_shas if query_str else None,
            )
        elif use_chat_fts:
            try:
                chat_rows = _query_chat_groups(
                    con,
                    have=have,
                    grp_mode=grp_mode,
                    person_info=person_info,
                    dir_flag=dir_flag,
                    ts_from=ts_from,
                    ts_to=ts_to,
                    patterns=patterns,
                    fts_q=fts_q,
                    q=query_str,
                    tr_shas=tr_shas,
                )
            except sqlite3.DatabaseError:
                use_chat_fts = False
                chat_rows = None
        if chat_rows is None:
            chat_rows = _query_chat_groups(
                con,
                have=have,
                grp_mode=grp_mode,
                person_info=person_info,
                dir_flag=dir_flag,
                ts_from=ts_from,
                ts_to=ts_to,
                patterns=patterns,
                fts_q=None,
                q=query_str,
                tr_shas=tr_shas,
            )
        for src, tid, is_grp, raw_title, cnt, f_ts, l_ts in chat_rows:
            facets[src] = facets.get(src, 0) + cnt
            if src in want_sources:
                candidates.append((l_ts, f_ts, cnt, "chat", f"chat:{tid}", src, bool(is_grp), raw_title or "", tid))

    total_threads += len(candidates)

    # 2. Email threads (personal mail only; excluded when grupos == 'so'; none are voice messages)
    if not voice_mode and grp_mode != "so" and {"messages", "addresses", "message_addresses", "message_flags"} <= have:
        want_email = "email" in want_sources
        email_res = None
        if use_email_fts:
            try:
                email_res = _query_email_groups(
                    con,
                    person_info=person_info,
                    dir_flag=dir_flag,
                    ts_from=ts_from,
                    ts_to=ts_to,
                    patterns=patterns,
                    fts_q=fts_q,
                    want_email=want_email,
                    keep=offset + page_size,
                )
            except sqlite3.DatabaseError:
                use_email_fts = False
                email_res = None
        if email_res is None:
            email_res = _query_email_groups(
                con,
                person_info=person_info,
                dir_flag=dir_flag,
                ts_from=ts_from,
                ts_to=ts_to,
                patterns=patterns,
                fts_q=None,
                want_email=want_email,
                keep=offset + page_size,
            )
        facets["email"] = email_res[0]
        total_threads += email_res[1]
        candidates.extend(email_res[2])

    # Sort newest conversation first (by the latest message passing the filter)
    candidates.sort(key=lambda r: (-r[0], -r[1], r[4]))
    page_slice = candidates[offset : offset + page_size]

    # 3. Hydrate only the current page (<= 100 conversations)
    one_to_one_tids = [item[8] for item in page_slice if item[3] == "chat" and not item[6]]
    chat_partners = _chat_thread_partners(con, one_to_one_tids, have)
    me_aids = _owner_address_ids(con, have) if any(item[3] == "email" for item in page_slice) else set()
    person_sub_map: dict[str, list[int]] | None = None
    if person_info is not None and any(item[3] == "email" and item[8][0] == "sub" for item in page_slice):
        person_sub_map = _person_sub_index(con, person_info["addr_ids"], have)

    threads_out: list[dict] = []
    for l_ts, f_ts, cnt, t_kind, ref, src, is_grp, raw_title, extra in page_slice:
        if t_kind == "chat":
            tid = extra
            if voice_mode:
                snip, snip_kind, snip_mine, snip_secs = _voice_thread_snippet(
                    con,
                    tid,
                    mode=voice_mode,
                    dir_flag=dir_flag,
                    ts_from=ts_from,
                    ts_to=ts_to,
                    q=query_str,
                    tr_shas=tr_shas if query_str else None,
                )
            else:
                snip, snip_kind, snip_mine, snip_secs = _chat_thread_snippet(
                    con,
                    tid,
                    have=have,
                    last_ts=l_ts,
                    dir_flag=dir_flag,
                    ts_from=ts_from,
                    ts_to=ts_to,
                    patterns=patterns,
                    q=query_str,
                    fts_q=fts_q if use_chat_fts else None,
                    tr_shas=tr_shas,
                )
            partner = None if is_grp else chat_partners.get(tid)
            title = raw_title if is_grp else ((partner and partner.get("name")) or raw_title or "")
            person_obj = None
            if partner and partner.get("uid"):
                person_obj = {
                    "uid": partner["uid"],
                    "name": partner["name"],
                    "has_photo": partner.get("has_photo", False),
                    "circle": partner.get("circle"),
                }
            threads_out.append({
                "id": ref,
                "source": src,
                "is_group": is_grp,
                "title": title,
                "subject": "",
                "person": person_obj,
                "participants": [person_obj] if person_obj else [],
                "count": cnt,
                "first_ts": f_ts,
                "last_ts": l_ts,
                "first_day": data.day(f_ts),
                "last_day": data.day(l_ts),
                "snippet": snip,
                "snippet_kind": snip_kind,
                "snippet_seconds": snip_secs,
                "snippet_from_me": snip_mine,
            })
        else:
            mode_key, mode_val = extra
            e_info = _email_thread_summary(
                con,
                mode_key,
                mode_val,
                have=have,
                me_aids=me_aids,
                person_info=person_info,
                dir_flag=dir_flag,
                ts_from=ts_from,
                ts_to=ts_to,
                patterns=patterns,
                q=query_str,
                fold=use_email_fts,
                person_sub_mids=person_sub_map.get(mode_val, []) if (person_sub_map is not None and mode_key == "sub") else None,
            )
            threads_out.append({
                "id": ref,
                "source": "email",
                "is_group": False,
                "title": e_info["title"],
                "subject": e_info["subject"],
                "person": e_info["person"],
                "participants": e_info["participants"],
                "count": cnt,
                "first_ts": f_ts,
                "last_ts": l_ts,
                "first_day": data.day(f_ts),
                "last_day": data.day(l_ts),
                "snippet": e_info["snippet"],
                "snippet_kind": "text",
                "snippet_seconds": None,
                "snippet_from_me": e_info["snippet_from_me"],
            })

    active_total_msgs = sum(facets[s] for s in want_sources)
    public_person = (
        {
            "uid": person_info["uid"],
            "name": person_info["name"],
            "circle": person_info["circle"],
            "has_photo": person_info["has_photo"],
        }
        if person_info
        else None
    )
    return {
        "total": total_threads,
        "total_messages": active_total_msgs,
        "page": page_num,
        "size": page_size,
        "facets": facets,
        "person": public_person,
        "threads": threads_out,
        "voice": _voice_presence(con, have),
    }


def _chat_thread_snippet(
    con,
    tid: int,
    *,
    have: set[str] | None = None,
    last_ts: int | None = None,
    dir_flag: int | None,
    ts_from: int | None,
    ts_to: int | None,
    patterns: list[str],
    q: str,
    fts_q: str | None = None,
    tr_shas: dict[str, str] | None = None,
) -> tuple[str, str, bool, int | None]:
    have_set = data.tables(con) if have is None else have
    has_cm = "chat_media" in have_set
    cm_join = "LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'" if has_cm else ""
    cm_cols = "cm.sha256, cm.seconds" if has_cm else "NULL, NULL"
    tr_map = tr_shas if tr_shas is not None else (_matching_transcript_shas(con, have_set, q) if q else {})

    def _sec_of(kind_val: str | None, raw_sec) -> int | None:
        return int(raw_sec) if (kind_val == "voice" and raw_sec is not None) else None

    if last_ts is not None:
        fast_where = ["m.thread_id = ?", "m.ts = ?"]
        fast_args: list = [tid, last_ts]
        if dir_flag is not None:
            fast_where.append("m.from_me = ?")
            fast_args.append(dir_flag)
        if fts_q is None and patterns and not tr_map:
            like_sql, like_args = _like_clause("m.text", patterns)
            fast_where.append("m.text IS NOT NULL")
            fast_where.append(like_sql)
            fast_args.extend(like_args)
        rows = con.execute(
            f"SELECT m.id, m.kind, m.text, m.from_me, {cm_cols}"
            f" FROM chat_messages m {cm_join}"
            f" WHERE {' AND '.join(fast_where)} ORDER BY m.id DESC",
            fast_args,
        ).fetchall()
        if q and rows:
            q_fold = text_index.fold_text(q)
            hit_ids: set[int] = set()
            if fts_q is not None:
                try:
                    hit_ids = {
                        r[0]
                        for r in con.execute(
                            "SELECT rowid FROM chat_text_fts"
                            " WHERE chat_text_fts MATCH ? AND rowid BETWEEN ? AND ?",
                            (fts_q, min(r[0] for r in rows), max(r[0] for r in rows)),
                        )
                    }
                except sqlite3.DatabaseError:
                    hit_ids = set()
            for mid_r, kind_r, txt_r, mine_r, sha_r, sec_r in rows:
                if txt_r and (
                    (q_fold and q_fold in text_index.fold_text(txt_r))
                    or mid_r in hit_ids
                    or (not q_fold and q.lower() in txt_r.lower())
                ):
                    return (make_snippet(txt_r, q=q), kind_r or "text", bool(mine_r), _sec_of(kind_r, sec_r))
                if sha_r and sha_r in tr_map:
                    return (make_snippet(tr_map[sha_r], q=q), "voice", bool(mine_r), _sec_of("voice", sec_r))
        elif rows:
            _, kind, text, from_me, _sha, secs = rows[0]
            return (make_snippet(text, q=q), kind or "text", bool(from_me), _sec_of(kind, secs))

    where = ["m.thread_id = ?", "m.ts IS NOT NULL", "m.ts > 0"]
    args: list = [tid]
    if dir_flag is not None:
        where.append("m.from_me = ?")
        args.append(dir_flag)
    if ts_from is not None:
        where.append("m.ts >= ?")
        args.append(ts_from)
    if ts_to is not None:
        where.append("m.ts < ?")
        args.append(ts_to)
    base_where = list(where)
    base_args = list(args)
    if patterns:
        like_sql, like_args = _like_clause("m.text", patterns)
        where.append("m.text IS NOT NULL")
        where.append(like_sql)
        args.extend(like_args)
    row = con.execute(
        f"SELECT m.ts, m.id, m.kind, m.text, m.from_me, {cm_cols}"
        f" FROM chat_messages m {cm_join}"
        f" WHERE {' AND '.join(where)} ORDER BY m.ts DESC, m.id DESC LIMIT 1",
        args,
    ).fetchone()
    tr_row = None
    if tr_map and has_cm:
        tr_where = [*base_where, "cm.kind = 'voice'", "cm.sha256 IN (SELECT value FROM json_each(?))"]
        tr_args = [*base_args, json_dumps_sorted(tr_shas.keys() if tr_shas is not None else tr_map.keys())]
        tr_row = con.execute(
            f"SELECT m.ts, m.id, m.from_me, cm.sha256, cm.seconds"
            f" FROM chat_media cm JOIN chat_messages m ON m.id = cm.message_id"
            f" WHERE {' AND '.join(tr_where)} ORDER BY m.ts DESC, m.id DESC LIMIT 1",
            tr_args,
        ).fetchone()
    if tr_row and (row is None or (tr_row[0], tr_row[1]) > (row[0], row[1])):
        _, _, from_me, sha_r, sec_r = tr_row
        return (make_snippet(tr_map.get(sha_r, ""), q=q), "voice", bool(from_me), _sec_of("voice", sec_r))
    if not row:
        return ("", "text", False, None)
    _, _, kind, text, from_me, _sha, secs = row
    return (make_snippet(text, q=q), kind or "text", bool(from_me), _sec_of(kind, secs))


def _person_msgs_cte(addr_ids: list[int]) -> tuple[str, list[int]]:
    amarks = ",".join("?" * len(addr_ids))
    cte = f"""
        WITH person_msgs AS (
            SELECT DISTINCT a.message_id
            FROM message_addresses a
            JOIN message_flags pf ON pf.message_id = a.message_id
            WHERE a.address_id IN ({amarks})
              AND pf.is_spam = 0 AND pf.is_bulk = 0 AND pf.is_draft = 0
              AND ((a.role = 'from' AND pf.from_me = 0)
                   OR (a.role IN ('to', 'cc', 'bcc') AND pf.n_rcpt <= 5))
        )
    """
    return (cte, list(addr_ids))


def _person_email_mids(con, mids: list[int], addr_ids: list[int]) -> set[int]:
    """Subset of `mids` involving any of `addr_ids` under the personal-mail `person_msgs` rule."""
    if not mids or not addr_ids:
        return set()
    return {
        r[0]
        for r in con.execute(
            "SELECT DISTINCT a.message_id"
            " FROM message_addresses a"
            " JOIN message_flags pf ON pf.message_id = a.message_id"
            " WHERE a.message_id IN (SELECT value FROM json_each(?))"
            "   AND a.address_id IN (SELECT value FROM json_each(?))"
            "   AND pf.is_spam = 0 AND pf.is_bulk = 0 AND pf.is_draft = 0"
            "   AND ((a.role = 'from' AND pf.from_me = 0)"
            "        OR (a.role IN ('to', 'cc', 'bcc') AND pf.n_rcpt <= 5))",
            (data._ids(mids), data._ids(addr_ids)),
        )
    }


def _person_sub_index(con, addr_ids: list[int], have: set[str]) -> dict[str, list[int]]:
    """Map normalized subject -> person's matching message IDs without gm_thrid, queried via address_id first."""
    if not addr_ids:
        return {}
    cte, cte_args = _person_msgs_cte(addr_ids)
    clause, w_args, _ = _email_thread_where(con, "sub", "", have)
    by_nsub: dict[str, list[int]] = defaultdict(list)
    for mid, subj in con.execute(
        f"{cte} SELECT m.id, m.subject"
        f" FROM person_msgs pm"
        f" JOIN messages m ON m.id = pm.message_id"
        f" JOIN message_flags f ON f.message_id = m.id"
        f" WHERE {clause}",
        [*cte_args, *w_args],
    ):
        nsub = norm_subject(subj)
        if nsub:
            by_nsub[nsub].append(mid)
    return dict(by_nsub)


def _email_thread_where(con, mode_key: str, mode_val, have: set[str]) -> tuple[str, list, object]:
    """SQL clause + params selecting all personal messages belonging to one email thread,
    plus an optional Python post-filter for fallback normalized-subject threads."""
    base = (
        "f.is_spam = 0 AND f.is_bulk = 0 AND f.is_draft = 0"
        " AND (f.from_me = 0 OR (f.from_me = 1 AND f.n_rcpt BETWEEN 1 AND 5))"
        " AND m.ts IS NOT NULL AND m.ts > 0"
    )
    has_gm = "gm_thrid" in data.columns(con, "messages") if "messages" in have else False
    if mode_key == "gm":
        if not has_gm:
            return ("0", [], None)
        return (f"m.gm_thrid = ? AND {base}", [mode_val], None)
    if mode_key == "msg":
        cond = f"m.id = ? AND {base}"
        if has_gm:
            cond = f"(m.gm_thrid IS NULL OR m.gm_thrid = '') AND {cond}"
        return (cond, [mode_val], lambda subj: norm_subject(subj) == "")
    # mode_key == "sub"
    no_gm = "(m.gm_thrid IS NULL OR m.gm_thrid = '') AND " if has_gm else ""
    return (f"{no_gm}{base}", [], lambda subj: norm_subject(subj) == mode_val)


def _email_thread_summary(
    con,
    mode_key: str,
    mode_val,
    *,
    have: set[str],
    me_aids: set[int],
    person_info: dict | None,
    dir_flag: int | None,
    ts_from: int | None,
    ts_to: int | None,
    patterns: list[str],
    q: str,
    fold: bool = False,
    person_sub_mids: list[int] | None = None,
) -> dict:
    cols = "m.id, m.ts, m.subject, m.body_new, m.body, f.from_me, f.n_rcpt"
    if person_info is not None:
        if not person_info["addr_ids"]:
            rows = []
        elif mode_key == "sub":
            sub_mids = (
                person_sub_mids
                if person_sub_mids is not None
                else _person_sub_index(con, person_info["addr_ids"], have).get(mode_val, [])
            )
            rows = (
                con.execute(
                    f"SELECT {cols} FROM messages m JOIN message_flags f ON f.message_id = m.id"
                    " WHERE m.id IN (SELECT value FROM json_each(?)) ORDER BY m.ts DESC, m.id DESC",
                    (data._ids(sub_mids),),
                ).fetchall()
                if sub_mids
                else []
            )
        else:
            clause, args, py_sub_check = _email_thread_where(con, mode_key, mode_val, have)
            raw_rows = con.execute(
                f"SELECT {cols} FROM messages m JOIN message_flags f ON f.message_id = m.id"
                f" WHERE {clause} ORDER BY m.ts DESC, m.id DESC",
                args,
            ).fetchall()
            if py_sub_check is not None:
                raw_rows = [r for r in raw_rows if py_sub_check(r[2])]
            pmids = _person_email_mids(con, [r[0] for r in raw_rows], person_info["addr_ids"])
            rows = [r for r in raw_rows if r[0] in pmids]
    else:
        clause, args, py_sub_check = _email_thread_where(con, mode_key, mode_val, have)
        if mode_key == "sub":
            sub_heads = con.execute(
                "SELECT m.id, m.subject FROM messages m JOIN message_flags f ON f.message_id = m.id"
                f" WHERE {clause}",
                args,
            ).fetchall()
            match_mids = [mid for mid, subj in sub_heads if py_sub_check is None or py_sub_check(subj)]
            rows = (
                con.execute(
                    f"SELECT {cols} FROM messages m JOIN message_flags f ON f.message_id = m.id"
                    " WHERE m.id IN (SELECT value FROM json_each(?)) ORDER BY m.ts DESC, m.id DESC",
                    (data._ids(match_mids),),
                ).fetchall()
                if match_mids
                else []
            )
        else:
            rows = con.execute(
                f"SELECT {cols} FROM messages m JOIN message_flags f ON f.message_id = m.id"
                f" WHERE {clause} ORDER BY m.ts DESC, m.id DESC",
                args,
            ).fetchall()
            if py_sub_check is not None:
                rows = [r for r in rows if py_sub_check(r[2])]

    scoped_mids = [r[0] for r in rows]
    subject = next((clean_subject(r[2]) for r in reversed(rows) if clean_subject(r[2])), "")

    # Pick the latest message that also passes active filters for the snippet
    filtered = rows
    if dir_flag is not None:
        filtered = [r for r in filtered if int(bool(r[5])) == dir_flag]
    if ts_from is not None:
        filtered = [r for r in filtered if r[1] >= ts_from]
    if ts_to is not None:
        filtered = [r for r in filtered if r[1] < ts_to]
    q_needle = text_index.fold_text(q) if (q and fold) else (q.lower() if q else "")
    norm_fn = text_index.fold_text if fold else str.lower
    if q_needle:
        q_hits = [
            r for r in filtered
            if q_needle in norm_fn(r[2] or "") or q_needle in norm_fn(r[3] or "")
        ]
        if q_hits:
            filtered = q_hits

    picked = filtered[0] if filtered else (rows[0] if rows else None)
    snippet = ""
    snip_mine = False
    if picked is not None:
        _, _, p_subj, p_bnew, p_body, p_mine, _ = picked
        snip_mine = bool(p_mine)
        raw_text = p_bnew if (p_bnew and p_bnew.strip()) else ("" if q else own_text(p_body or ""))
        if q_needle and q_needle not in norm_fn(raw_text or "") and q_needle in norm_fn(p_subj or ""):
            snippet = make_snippet(p_subj, q=q)
        else:
            snippet = make_snippet(raw_text, q=q) or clean_subject(p_subj)

    # Resolve non-owner participants across the thread (scoped to the person's messages when filtered by person)
    participants = _email_participants(con, scoped_mids, me_aids, have)
    primary = participants[0] if participants else None
    if person_info is not None:
        match_p = next((p for p in participants if p.get("uid") == person_info["uid"]), None)
        if match_p is not None:
            primary = match_p
            participants = [primary, *[p for p in participants if p is not primary]]
    title = (primary and (primary["name"] or primary["email"])) or subject or ""
    if len(participants) > 1 and primary:
        others = [p["name"] or p["email"] for p in participants if p is not primary][:2]
        if others:
            extra_n = len(participants) - 1 - len(others)
            title = ", ".join([title, *others]) + (f" +{extra_n}" if extra_n > 0 else "")
    person_obj = (
        {
            "uid": primary["uid"],
            "name": primary["name"] or primary["email"],
            "has_photo": primary.get("has_photo", False),
            "circle": primary.get("circle"),
        }
        if primary and primary.get("uid")
        else None
    )
    return {
        "title": title,
        "subject": subject,
        "person": person_obj,
        "participants": participants[:6],
        "snippet": snippet,
        "snippet_from_me": snip_mine,
    }


def _email_participants(con, mids: list[int], me_aids: set[int], have: set[str]) -> list[dict]:
    if not mids or "message_addresses" not in have:
        return []
    addr_rows = con.execute(
        "SELECT message_id, address_id, role, name FROM message_addresses"
        " WHERE message_id IN (SELECT value FROM json_each(?)) AND role IN ('from', 'to', 'cc', 'bcc')",
        (data._ids(mids),),
    ).fetchall()
    other_aids = {aid for _, aid, _, _ in addr_rows if aid not in me_aids}
    if not other_aids:
        return []
    people_by_aid = _people_for_addresses(con, other_aids, have)
    header_names: dict[int, str] = {}
    counts: dict[int, int] = defaultdict(int)
    for _, aid, role, hname in addr_rows:
        if aid in me_aids:
            continue
        counts[aid] += 2 if role == "from" else 1
        cleaned = (hname or "").strip().strip("\"'")
        if cleaned and "@" not in cleaned and aid not in header_names:
            header_names[aid] = cleaned
    seen_keys: set[str] = set()
    out: list[dict] = []
    for aid in sorted(other_aids, key=lambda a: (-counts[a], a)):
        p = people_by_aid.get(aid, {})
        uid = p.get("uid")
        dedup_key = f"u:{uid}" if uid else f"e:{p.get('email', aid)}"
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        out.append({
            "uid": uid,
            "name": p.get("name") or header_names.get(aid) or "",
            "email": p.get("email") or "",
            "has_photo": p.get("has_photo", False),
            "circle": p.get("circle"),
        })
    return out


# ---------------------------------------------------------------- GET /api/messages/thread

def get_thread(
    con,
    thread_id: str,
    *,
    limit=100,
    before=None,
    after=None,
    around=None,
    month: str | None = None,
    q: str | None = None,
    person: str | None = None,
    all=None,  # noqa: A002
    voz: str | None = None,
) -> dict:
    """Messages of a single conversation around a cursor/month/search hit (chronological order).
    With the voice filter (`voz`), the hits of a chat are its voice messages."""
    have = data.tables(con)
    t_kind, mode_key, mode_val = _parse_thread_id(thread_id)
    win_limit = _parse_int(limit, 100, 1, MAX_THREAD_LIMIT)
    cur_before = _parse_cursor(before)
    cur_after = _parse_cursor(after)
    cur_around = _parse_cursor(around)
    month_bounds = _parse_month(month)
    query_str = _parse_query(q)
    person_info = _resolve_person(con, person, have)
    show_all = _parse_all(all)
    cursors_given = sum(x is not None for x in (cur_before, cur_after, cur_around, month_bounds))
    if cursors_given > 1:
        raise actions.BadRequest(t("use apenas um cursor por vez"), code="conflicting_cursors")

    if t_kind == "chat":
        return _get_chat_thread(
            con,
            int(mode_val),
            have=have,
            limit=win_limit,
            before=cur_before,
            after=cur_after,
            around=cur_around,
            month_bounds=month_bounds,
            q=query_str,
            voice_mode=_parse_voice(voz),
        )
    return _get_email_thread(
        con,
        thread_id.strip(),
        mode_key,
        mode_val,
        have=have,
        limit=win_limit,
        before=cur_before,
        after=cur_after,
        around=cur_around,
        month_bounds=month_bounds,
        q=query_str,
        person_info=person_info,
        show_all=show_all,
    )


def _window_around_query(
    fetch_before_or_eq,
    fetch_after,
    center: tuple[int, int],
    limit: int,
) -> tuple[list, bool, bool]:
    """Load `limit` rows centered around `center = (ts, id)`, returning (rows_asc, has_before, has_after)."""
    before_quota = max(1, limit // 3)
    left_desc = fetch_before_or_eq(center, before_quota + 1)
    has_before = len(left_desc) > before_quota
    left = list(reversed(left_desc[:before_quota]))

    after_quota = max(0, limit - len(left))
    right = fetch_after(center, after_quota + 1)
    has_after = len(right) > after_quota
    right = right[:after_quota]

    # If near the end of the thread, backfill earlier context up to `limit`
    if len(left) + len(right) < limit and has_before:
        need = limit - len(right)
        left_desc = fetch_before_or_eq(center, need + 1)
        has_before = len(left_desc) > need
        left = list(reversed(left_desc[:need]))

    return (left + right, has_before, has_after)


def _get_chat_thread(
    con,
    tid: int,
    *,
    have: set[str],
    limit: int,
    before: tuple[int, int] | None,
    after: tuple[int, int] | None,
    around: tuple[int, int] | None,
    month_bounds: tuple[int, int] | None,
    q: str,
    voice_mode: str = "",
) -> dict:
    if not {"chat_threads", "chat_messages"} <= have:
        raise actions.NotFound(f"chat:{tid}")
    trow = con.execute("SELECT source, title, is_group FROM chat_threads WHERE id = ?", (tid,)).fetchone()
    if trow is None:
        raise actions.NotFound(f"chat:{tid}")
    source, raw_title, is_grp_num = trow
    is_group = bool(is_grp_num)

    total, min_mid, max_mid = con.execute(
        "SELECT COUNT(*), MIN(id), MAX(id) FROM chat_messages WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0",
        (tid,),
    ).fetchone()
    months = [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT strftime('%Y-%m', ts, 'unixepoch') AS ym FROM chat_messages"
            " WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0 ORDER BY ym",
            (tid,),
        )
        if r[0]
    ]

    matches: list[dict] = []
    total_matches = 0
    if voice_mode:
        # The hits are the conversation's voice messages (with a search text, those whose
        # transcript holds it).
        mrows = []
        if "chat_media" in have:
            v_where, v_args = _voice_where(voice_mode, _matching_transcript_shas(con, have, q) if q else None)
            mrows = con.execute(
                f"SELECT m.ts, m.id FROM chat_media cm JOIN chat_messages m ON m.id = cm.message_id"
                f" WHERE {' AND '.join(v_where)} AND m.thread_id = ? ORDER BY m.ts ASC, m.id ASC",
                [*v_args, tid],
            ).fetchall()
        total_matches = len(mrows)
        matches = [{"ts": r[0], "id": r[1]} for r in mrows[:MAX_MATCHES]]
    elif q:
        fts_q = text_index.fts_phrase(q)
        mrows = None
        if fts_q is not None and total > 0 and text_index.chat_ready(con):
            if total <= 1_000 and (max_mid - min_mid) > 100_000:
                q_fold = text_index.fold_text(q)
                mrows = [
                    (ts_v, id_v)
                    for ts_v, id_v, txt_v in con.execute(
                        "SELECT ts, id, text FROM chat_messages"
                        " WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0 AND text IS NOT NULL"
                        " ORDER BY ts ASC, id ASC",
                        (tid,),
                    )
                    if q_fold in text_index.fold_text(txt_v)
                ]
            else:
                try:
                    mrows = con.execute(
                        "SELECT m.ts, m.id"
                        " FROM chat_text_fts fts"
                        " JOIN chat_messages m ON m.id = fts.rowid"
                        " WHERE chat_text_fts MATCH ? AND fts.rowid BETWEEN ? AND ?"
                        "   AND m.thread_id = ? AND m.ts IS NOT NULL AND m.ts > 0"
                        " ORDER BY m.ts ASC, m.id ASC",
                        (fts_q, min_mid, max_mid, tid),
                    ).fetchall()
                except sqlite3.DatabaseError:
                    mrows = None
        if mrows is None:
            patterns = _like_patterns(q)
            like_sql, like_args = _like_clause("text", patterns)
            mrows = con.execute(
                f"SELECT ts, id FROM chat_messages"
                f" WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0 AND text IS NOT NULL AND {like_sql}"
                f" ORDER BY ts ASC, id ASC",
                [tid, *like_args],
            ).fetchall()
        tr_shas = _matching_transcript_shas(con, have, q)
        if tr_shas:
            tr_mrows = con.execute(
                "SELECT m.ts, m.id FROM chat_media cm"
                " JOIN chat_messages m ON m.id = cm.message_id"
                " WHERE cm.kind = 'voice' AND m.thread_id = ?"
                "   AND m.ts IS NOT NULL AND m.ts > 0"
                "   AND cm.sha256 IN (SELECT value FROM json_each(?))",
                (tid, json_dumps_sorted(tr_shas.keys())),
            ).fetchall()
            if tr_mrows:
                mrows = sorted(set(mrows) | set(tr_mrows))
        total_matches = len(mrows)
        matches = [{"ts": r[0], "id": r[1]} for r in mrows[:MAX_MATCHES]]

    cols = "id, ts, sender_id, from_me, kind, text, n_att"

    def fetch_before_strict(cur: tuple[int, int], n: int):
        return con.execute(
            f"SELECT {cols} FROM chat_messages"
            " WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0 AND (ts < ? OR (ts = ? AND id < ?))"
            " ORDER BY ts DESC, id DESC LIMIT ?",
            (tid, cur[0], cur[0], cur[1], n),
        ).fetchall()

    def fetch_before_or_eq(cur: tuple[int, int], n: int):
        return con.execute(
            f"SELECT {cols} FROM chat_messages"
            " WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0 AND (ts < ? OR (ts = ? AND id <= ?))"
            " ORDER BY ts DESC, id DESC LIMIT ?",
            (tid, cur[0], cur[0], cur[1], n),
        ).fetchall()

    def fetch_after_strict(cur: tuple[int, int], n: int):
        return con.execute(
            f"SELECT {cols} FROM chat_messages"
            " WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0 AND (ts > ? OR (ts = ? AND id > ?))"
            " ORDER BY ts ASC, id ASC LIMIT ?",
            (tid, cur[0], cur[0], cur[1], n),
        ).fetchall()

    focus_id: int | None = None
    if before is not None:
        desc_rows = fetch_before_strict(before, limit + 1)
        has_before = len(desc_rows) > limit
        raw_msgs = list(reversed(desc_rows[:limit]))
        has_after = bool(raw_msgs and fetch_after_strict((raw_msgs[-1][1], raw_msgs[-1][0]), 1))
    elif after is not None:
        asc_rows = fetch_after_strict(after, limit + 1)
        has_after = len(asc_rows) > limit
        raw_msgs = asc_rows[:limit]
        has_before = bool(raw_msgs and fetch_before_strict((raw_msgs[0][1], raw_msgs[0][0]), 1))
    elif around is not None:
        raw_msgs, has_before, has_after = _window_around_query(fetch_before_or_eq, fetch_after_strict, around, limit)
        focus_id = around[1]
    elif month_bounds is not None:
        m_start, _ = month_bounds
        first_in_month = con.execute(
            "SELECT ts, id FROM chat_messages WHERE thread_id = ? AND ts >= ? ORDER BY ts ASC, id ASC LIMIT 1",
            (tid, m_start),
        ).fetchone()
        if first_in_month:
            anchor = (first_in_month[0], first_in_month[1])
            focus_id = anchor[1]
            asc_rows = con.execute(
                f"SELECT {cols} FROM chat_messages"
                " WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0 AND (ts > ? OR (ts = ? AND id >= ?))"
                " ORDER BY ts ASC, id ASC LIMIT ?",
                (tid, anchor[0], anchor[0], anchor[1], limit + 1),
            ).fetchall()
            has_after = len(asc_rows) > limit
            raw_msgs = asc_rows[:limit]
            has_before = bool(raw_msgs and fetch_before_strict((raw_msgs[0][1], raw_msgs[0][0]), 1))
        else:
            desc_rows = con.execute(
                f"SELECT {cols} FROM chat_messages WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0"
                " ORDER BY ts DESC, id DESC LIMIT ?",
                (tid, limit + 1),
            ).fetchall()
            has_before = len(desc_rows) > limit
            raw_msgs = list(reversed(desc_rows[:limit]))
            has_after = False
    elif matches:
        first_hit = (matches[0]["ts"], matches[0]["id"])
        raw_msgs, has_before, has_after = _window_around_query(fetch_before_or_eq, fetch_after_strict, first_hit, limit)
        focus_id = first_hit[1]
    else:
        desc_rows = con.execute(
            f"SELECT {cols} FROM chat_messages WHERE thread_id = ? AND ts IS NOT NULL AND ts > 0"
            " ORDER BY ts DESC, id DESC LIMIT ?",
            (tid, limit + 1),
        ).fetchall()
        has_before = len(desc_rows) > limit
        raw_msgs = list(reversed(desc_rows[:limit]))
        has_after = False

    sender_ids = {r[2] for r in raw_msgs if r[2] is not None and not r[3]}
    sender_map = _people_for_identities(con, sender_ids, have)

    n_members = 0
    participants: list[dict] = []
    person_obj = None
    if is_group:
        if "chat_members" in have:
            n_members = con.execute("SELECT COUNT(DISTINCT identity_id) FROM chat_members WHERE thread_id = ?", (tid,)).fetchone()[0]
        title = raw_title or ""
    else:
        partner = _chat_thread_partners(con, [tid], have).get(tid)
        title = (partner and partner.get("name")) or raw_title or ""
        if partner:
            if partner.get("uid"):
                person_obj = {
                    "uid": partner["uid"],
                    "name": partner["name"],
                    "has_photo": partner.get("has_photo", False),
                    "circle": partner.get("circle"),
                }
            participants = [partner]

    voice_mids = [r[0] for r in raw_msgs if r[4] == "voice"]
    voice_by_mid: dict[int, dict] = {}
    if voice_mids and "chat_media" in have:
        has_vt = "voice_transcripts" in have
        vt_join = "LEFT JOIN voice_transcripts vt ON vt.sha256 = cm.sha256" if has_vt else ""
        vt_sel = "vt.text" if has_vt else "NULL"
        vroot = None
        try:
            vroot = voice.voice_dir().resolve()
        except OSError:
            vroot = None
        for v_mid, v_sha, v_ext, v_mime, v_secs, v_tr in con.execute(
            f"SELECT cm.message_id, cm.sha256, cm.ext, cm.mime, cm.seconds, {vt_sel}"
            f" FROM chat_media cm {vt_join}"
            " WHERE cm.kind = 'voice' AND cm.message_id IN (SELECT value FROM json_each(?))",
            (data._ids(voice_mids),),
        ):
            clean_sha = v_sha if (isinstance(v_sha, str) and voice.is_sha256(v_sha)) else None
            clean_ext = v_ext if (isinstance(v_ext, str) and v_ext in voice.ALLOWED_EXTS) else None
            has_file = False
            if clean_sha and clean_ext and vroot is not None:
                try:
                    fp = voice.path(clean_sha, clean_ext).resolve()
                    has_file = vroot in fp.parents and fp.is_file()
                except (OSError, ValueError):
                    has_file = False
            voice_by_mid[int(v_mid)] = {
                "seconds": int(v_secs) if v_secs is not None else None,
                "has_file": has_file,
                "sha256": clean_sha,
                "ext": clean_ext or None,
                "mime": v_mime or (voice.MIME_BY_EXT.get(clean_ext) if clean_ext else None),
                "transcript": v_tr.strip() if (isinstance(v_tr, str) and v_tr.strip()) else None,
            }

    messages_out = []
    for mid, ts_val, sender_id, from_me, kind, text, n_att in raw_msgs:
        s_info = sender_map.get(sender_id) if (is_group and not from_me and sender_id is not None) else None
        msg_kind = kind or "text"
        msg_obj = {
            "id": mid,
            "ts": ts_val,
            "from_me": bool(from_me),
            "kind": msg_kind,
            "text": text or "",
            "n_att": n_att or 0,
            "sender": {"uid": s_info["uid"], "name": s_info["name"]} if s_info else None,
        }
        if msg_kind == "voice":
            vmeta = voice_by_mid.get(mid)
            msg_obj["seconds"] = vmeta["seconds"] if vmeta else None
            msg_obj["has_file"] = vmeta["has_file"] if vmeta else False
            msg_obj["sha256"] = vmeta["sha256"] if vmeta else None
            msg_obj["ext"] = vmeta["ext"] if vmeta else None
            msg_obj["mime"] = vmeta["mime"] if vmeta else None
            msg_obj["transcript"] = vmeta["transcript"] if vmeta else None
        messages_out.append(msg_obj)

    return {
        "id": f"chat:{tid}",
        "source": source,
        "is_group": is_group,
        "title": title,
        "subject": "",
        "person": person_obj,
        "participants": participants,
        "n_members": n_members,
        "total": total,
        "hidden_other_people": 0,
        "months": months,
        "has_before": has_before,
        "has_after": has_after,
        "prev_cursor": f"{messages_out[0]['ts']}:{messages_out[0]['id']}" if (has_before and messages_out) else None,
        "next_cursor": f"{messages_out[-1]['ts']}:{messages_out[-1]['id']}" if (has_after and messages_out) else None,
        "focus_id": focus_id,
        "matches": matches,
        "total_matches": total_matches,
        "messages": messages_out,
    }


def _get_email_thread(
    con,
    canonical_id: str,
    mode_key: str,
    mode_val,
    *,
    have: set[str],
    limit: int,
    before: tuple[int, int] | None,
    after: tuple[int, int] | None,
    around: tuple[int, int] | None,
    month_bounds: tuple[int, int] | None,
    q: str,
    person_info: dict | None = None,
    show_all: bool = False,
) -> dict:
    if not {"messages", "addresses", "message_addresses", "message_flags"} <= have:
        raise actions.NotFound(canonical_id)
    clause, args, py_sub_check = _email_thread_where(con, mode_key, mode_val, have)
    mcols = data.columns(con, "messages")
    sel_gm = "m.gm_thrid" if "gm_thrid" in mcols else "NULL"
    sel_mid = "m.message_id" if "message_id" in mcols else "NULL"
    cols = f"m.id, m.ts, m.subject, m.body_new, m.body, f.from_me, {sel_gm}, {sel_mid}, m.n_att"

    scoped_person = person_info if (person_info is not None and not show_all) else None
    fallback_subject = ""
    if mode_key == "sub":
        all_heads = con.execute(
            "SELECT m.id, m.subject FROM messages m JOIN message_flags f ON f.message_id = m.id"
            f" WHERE {clause} ORDER BY m.ts ASC, m.id ASC",
            args,
        ).fetchall()
        matching_heads = [(mid, subj) for mid, subj in all_heads if py_sub_check is None or py_sub_check(subj)]
        if not matching_heads:
            raise actions.NotFound(canonical_id)
        fallback_subject = next((clean_subject(subj) for _, subj in matching_heads if clean_subject(subj)), "")
        all_thread_mids = [mid for mid, _ in matching_heads]
        if scoped_person is not None:
            p_mids = _person_sub_index(con, scoped_person["addr_ids"], have).get(mode_val, [])
            p_set = set(p_mids)
            hidden_other_people = sum(1 for mid in all_thread_mids if mid not in p_set)
            load_mids = [mid for mid in all_thread_mids if mid in p_set]
        else:
            hidden_other_people = 0
            load_mids = all_thread_mids
        visible_rows = (
            con.execute(
                f"SELECT {cols} FROM messages m JOIN message_flags f ON f.message_id = m.id"
                " WHERE m.id IN (SELECT value FROM json_each(?)) ORDER BY m.ts ASC, m.id ASC",
                (data._ids(load_mids),),
            ).fetchall()
            if load_mids
            else []
        )
    else:
        all_rows = con.execute(
            f"SELECT {cols} FROM messages m JOIN message_flags f ON f.message_id = m.id"
            f" WHERE {clause} ORDER BY m.ts ASC, m.id ASC",
            args,
        ).fetchall()
        if py_sub_check is not None:
            all_rows = [r for r in all_rows if py_sub_check(r[2])]
        if not all_rows:
            raise actions.NotFound(canonical_id)
        fallback_subject = next((clean_subject(r[2]) for r in all_rows if clean_subject(r[2])), "")
        if scoped_person is not None:
            pmids = _person_email_mids(con, [r[0] for r in all_rows], scoped_person["addr_ids"])
            visible_rows = [r for r in all_rows if r[0] in pmids]
            hidden_other_people = len(all_rows) - len(visible_rows)
        else:
            visible_rows = all_rows
            hidden_other_people = 0

    total = len(visible_rows)
    months = sorted({datetime.fromtimestamp(r[1], timezone.utc).strftime("%Y-%m") for r in visible_rows})

    matches: list[dict] = []
    total_matches = 0
    if q and visible_rows:
        use_fts = bool(text_index.fts_phrase(q) and text_index.email_ready(con))
        q_needle = text_index.fold_text(q) if use_fts else q.lower()
        norm_fn = text_index.fold_text if use_fts else str.lower
        hit_rows = [
            r for r in visible_rows
            if q_needle in norm_fn(r[2] or "") or q_needle in norm_fn(r[3] or "")
        ]
        total_matches = len(hit_rows)
        matches = [{"ts": r[1], "id": r[0]} for r in hit_rows[:MAX_MATCHES]]

    def key_of(r) -> tuple[int, int]:
        return (r[1], r[0])

    focus_id: int | None = None
    if total == 0:
        sliced = []
        has_before = False
        has_after = False
    elif before is not None:
        idx_end = next((i for i, r in enumerate(visible_rows) if key_of(r) >= before), total)
        start = max(0, idx_end - limit)
        sliced = visible_rows[start:idx_end]
        has_before = start > 0
        has_after = idx_end < total
    elif after is not None:
        idx_start = next((i for i, r in enumerate(visible_rows) if key_of(r) > after), total)
        end = min(total, idx_start + limit)
        sliced = visible_rows[idx_start:end]
        has_before = idx_start > 0
        has_after = end < total
    elif around is not None or (month_bounds is None and matches):
        target = around if around is not None else (matches[0]["ts"], matches[0]["id"])
        focus_id = target[1]
        center_idx = next((i for i, r in enumerate(visible_rows) if key_of(r) >= target), total - 1)
        start = max(0, center_idx - max(1, limit // 3))
        end = min(total, start + limit)
        start = max(0, end - limit)
        sliced = visible_rows[start:end]
        has_before = start > 0
        has_after = end < total
    elif month_bounds is not None:
        m_start, _ = month_bounds
        idx_start = next((i for i, r in enumerate(visible_rows) if r[1] >= m_start), max(0, total - limit))
        focus_id = visible_rows[idx_start][0]
        end = min(total, idx_start + limit)
        sliced = visible_rows[idx_start:end]
        has_before = idx_start > 0
        has_after = end < total
    else:
        # Email threads are typically short; for >limit threads, show the latest `limit` messages chronologically.
        start = max(0, total - limit)
        sliced = visible_rows[start:]
        has_before = start > 0
        has_after = False

    me_aids = _owner_address_ids(con, have)
    visible_mids = [r[0] for r in visible_rows]
    participants = _email_participants(con, visible_mids, me_aids, have)
    primary = participants[0] if participants else None
    if scoped_person is not None:
        match_p = next((p for p in participants if p.get("uid") == scoped_person["uid"]), None)
        if match_p is not None:
            primary = match_p
            participants = [primary, *[p for p in participants if p is not primary]]
    subject = next((clean_subject(r[2]) for r in visible_rows if clean_subject(r[2])), "") or fallback_subject
    if primary is None and scoped_person is not None:
        person_obj = {
            "uid": scoped_person["uid"],
            "name": scoped_person["name"],
            "has_photo": scoped_person["has_photo"],
            "circle": scoped_person["circle"],
        }
        title = scoped_person["name"] or subject or ""
    else:
        title = (primary and (primary["name"] or primary["email"])) or subject or ""
        if len(participants) > 1 and primary:
            others = [p["name"] or p["email"] for p in participants if p is not primary][:2]
            if others:
                extra_n = len(participants) - 1 - len(others)
                title = ", ".join([title, *others]) + (f" +{extra_n}" if extra_n > 0 else "")
        person_obj = (
            {
                "uid": primary["uid"],
                "name": primary["name"] or primary["email"],
                "has_photo": primary.get("has_photo", False),
                "circle": primary.get("circle"),
            }
            if primary and primary.get("uid")
            else None
        )

    # Fetch From / To / Cc / Bcc addresses for the sliced messages
    sliced_mids = [r[0] for r in sliced]
    addr_rows = con.execute(
        "SELECT message_id, address_id, role, name FROM message_addresses"
        " WHERE message_id IN (SELECT value FROM json_each(?)) AND role IN ('from', 'to', 'cc', 'bcc')"
        " ORDER BY CASE role WHEN 'from' THEN 0 WHEN 'to' THEN 1 WHEN 'cc' THEN 2 ELSE 3 END, rowid",
        (data._ids(sliced_mids),),
    ).fetchall() if sliced_mids else []
    people_by_aid = _people_for_addresses(con, {aid for _, aid, _, _ in addr_rows}, have)
    by_msg_from: dict[int, dict] = {}
    by_msg_to: dict[int, list[dict]] = defaultdict(list)
    seen_rcpt: dict[int, set[int]] = defaultdict(set)
    for mid, aid, role, hname in addr_rows:
        p = people_by_aid.get(aid, {})
        cleaned = (hname or "").strip().strip("\"'")
        disp_name = p.get("name") or (cleaned if "@" not in cleaned else "") or p.get("email") or ""
        entry = {
            "uid": p.get("uid"),
            "name": disp_name,
            "email": p.get("email") or "",
            "is_me": aid in me_aids,
        }
        if role == "from" and mid not in by_msg_from:
            by_msg_from[mid] = entry
        elif role in ("to", "cc", "bcc") and aid not in seen_rcpt[mid]:
            seen_rcpt[mid].add(aid)
            by_msg_to[mid].append({**entry, "role": role})

    correspondent_email = primary["email"] if primary else None
    messages_out = []
    for mid, ts_val, subj, body_new, body, from_me, gm_thrid, rfc_mid, n_att in sliced:
        clean_sub = clean_subject(subj)
        raw_text = body_new if (body_new and body_new.strip()) else own_text(body or "")
        messages_out.append({
            "id": mid,
            "ts": ts_val,
            "from_me": bool(from_me),
            "kind": "text",
            "subject": clean_sub,
            "from": by_msg_from.get(mid),
            "to": by_msg_to.get(mid, []),
            "text": (raw_text or "").strip(),
            "n_att": n_att or 0,
            "gmail": context.gmail_url(rfc_mid, gm_thrid, clean_sub, correspondent_email),
        })

    return {
        "id": canonical_id,
        "source": "email",
        "is_group": False,
        "title": title,
        "subject": subject,
        "person": person_obj,
        "participants": participants[:8],
        "n_members": len(participants),
        "total": total,
        "hidden_other_people": hidden_other_people,
        "months": months,
        "has_before": has_before,
        "has_after": has_after,
        "prev_cursor": f"{messages_out[0]['ts']}:{messages_out[0]['id']}" if (has_before and messages_out) else None,
        "next_cursor": f"{messages_out[-1]['ts']}:{messages_out[-1]['id']}" if (has_after and messages_out) else None,
        "focus_id": focus_id,
        "matches": matches,
        "total_matches": total_matches,
        "messages": messages_out,
    }
