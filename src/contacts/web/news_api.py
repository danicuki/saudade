"""What's new (#/novidades): people who appeared and conversations that moved.

Two lists over a chosen window ("visita" = since the owner's last visit, 30 days on the first
visit; or 7d, 30d, 90d), strictly real people (`kinds.PERSON_ONLY`, never companies, bots,
mailing lists, or bulk senders):

1. `new_people`: people who were not in the base before the window, with two distinct proofs:
   - `"conversa"`: the very first conversation of their life happened in the window;
   - `"importacao"`: every identity of theirs first entered the base (`identity_seen`) in an
     import during the window (e.g. address book, LinkedIn connection, or an old 2001 archive
     imported today, which brings new people without filling `conversations`).
   Pre-existing identities on the first run carry `first_seen = NULL` ("already there"), so
   upgrading never marks the existing archive as newly imported, and merging two old people
   never creates a new person.
2. `conversations`: people with personal email or one-to-one chat messages in the window,
   closest first (`closeness`), with per-channel counts, latest date, and a long-silence badge
   (`silence_years >= 1`) when the conversation resumed after a year or more of silence.
   Active group chats return separately in `groups` so the UI keeps them on a single collapsed
   line.

`last_seen` (`meta['news:last_seen']`) never advances on `GET /api/news` (reloading never
empties the screen); it advances only on `POST /api/news/seen` when the owner leaves the
screen or clicks "Marcar tudo como visto".
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict

from .. import closeness, db, interactions, kinds
from ..i18n import t
from . import actions, data
from .server import route

LAST_SEEN_KEY = "news:last_seen"
PERIOD_DAYS: dict[str, int | None] = {
    "visita": None,
    "7d": 7,
    "30d": 30,
    "90d": 90,
}
FIRST_VISIT_DAYS = 30
MAX_LIMIT = 50
MAX_OFFSET = 1_000_000
SILENCE_MIN_DAYS = 365
SILENCE_MIN_SECONDS = SILENCE_MIN_DAYS * 86400
FUTURE_TOLERANCE = 60

_ALLOWED_GET_PARAMS = frozenset({"period", "periodo", "limit", "people_offset", "conv_offset", "groups_offset"})
_ALLOWED_POST_KEYS = frozenset({"at", "restore"})
_UNSET = object()


# ---------------------------------------------------------------- validation


def _strict_int(raw, *, name: str, code: str, low: int, high: int) -> int:
    if isinstance(raw, bool) or raw is None:
        raise actions.BadRequest(name, code=code)
    if isinstance(raw, int):
        val = raw
    elif isinstance(raw, str):
        s = raw.strip()
        if not s or (s[0] in "+-" and not s[1:].isdigit()) or (s[0] not in "+-" and not s.isdigit()):
            raise actions.BadRequest(name, code=code)
        val = int(s)
    else:
        raise actions.BadRequest(name, code=code)
    if val < low or val > high:
        raise actions.BadRequest(name, code=code)
    return val


def _parse_period(raw) -> str:
    if raw is None or raw == "":
        return "visita"
    if not isinstance(raw, str) or raw not in PERIOD_DAYS:
        raise actions.BadRequest(t("período inválido"), code="invalid_period")
    return raw


# ---------------------------------------------------------------- seen tracking


def record_seen(con: sqlite3.Connection, now: int | None = None, *, allow_init: bool = False) -> int:
    """Record newly arrived identities in `identity_seen` and commit when outside a transaction."""
    own_tx = not con.in_transaction
    added = db.record_seen(con, now=now, allow_init=allow_init)
    if own_tx:
        con.commit()
    return added


def get_last_seen(con: sqlite3.Connection) -> int | None:
    if "meta" not in data.tables(con):
        return None
    raw = db.get_meta(con, LAST_SEEN_KEY)
    if raw is None:
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def mark_seen(
    con: sqlite3.Connection,
    *,
    at=_UNSET,
    restore=_UNSET,
    now: int | None = None,
) -> dict:
    """Advance `news:last_seen` (monotonic), or restore a previous value for Undo."""
    now_ts = int(time.time()) if now is None else int(now)
    if at is not _UNSET and restore is not _UNSET:
        raise actions.BadRequest(t("parâmetros incompatíveis"), code="invalid_params")

    db.ddl(con, "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);")
    prev = get_last_seen(con)

    if restore is not _UNSET:
        if restore is None:
            con.execute("DELETE FROM meta WHERE key = ?", (LAST_SEEN_KEY,))
            con.commit()
            return {"ok": True, "last_seen": None, "last_seen_day": None, "previous_seen": prev}
        restored = _strict_int(
            restore, name=t("data inválida"), code="invalid_timestamp", low=1, high=now_ts + FUTURE_TOLERANCE
        )
        db.set_meta(con, LAST_SEEN_KEY, restored)
        con.commit()
        return {"ok": True, "last_seen": restored, "last_seen_day": data.day(restored), "previous_seen": prev}

    if at is _UNSET or at is None:
        stamp = now_ts
    else:
        stamp = _strict_int(
            at, name=t("data inválida"), code="invalid_timestamp", low=1, high=now_ts + FUTURE_TOLERANCE
        )
    new_val = max(prev, stamp) if prev is not None else stamp
    db.set_meta(con, LAST_SEEN_KEY, new_val)
    con.commit()
    return {"ok": True, "last_seen": new_val, "last_seen_day": data.day(new_val), "previous_seen": prev}


# ---------------------------------------------------------------- helpers


def _ensure_ready(con: sqlite3.Connection, have: set[str], now_ts: int) -> set[str]:
    """Ensure `identity_seen` is seeded on an existing base and `interactions` exists when raw
    messages do, tolerating read-only connections."""
    if "people" not in have:
        return have
    if db.get_meta(con, db.SEEN_INIT_KEY) is None:
        try:
            own_tx = not con.in_transaction
            if con.execute("SELECT 1 FROM people LIMIT 1").fetchone():
                db.record_seen(con, now=now_ts, allow_init=False)
                if own_tx:
                    con.commit()
                have = data.tables(con)
        except sqlite3.OperationalError:
            pass
    if not ("interactions" in have and "interaction_channels" in have):
        try:
            interactions.ensure(con)
            have = data.tables(con)
        except sqlite3.OperationalError:
            pass
    return have


def _filter_real_people(con: sqlite3.Connection, have: set[str], pids: list[int]) -> set[int]:
    """Keep strictly real people: exclude companies, bots (`outro`), mailing lists, and
    machine/bulk-only addresses even if `kinds.apply` has not been re-run yet."""
    if not pids:
        return set()
    keep = set(pids)
    if {"person_org", "owner_kind", "profile_overrides"} & have:
        keep -= kinds.organisations(con, keep)
    if not keep or "person_identities" not in have or "identities" not in have:
        return keep
    has_lists = "email_lists" in have and "addresses" in have
    has_stats = "address_stats" in have and "addresses" in have
    if not (has_lists or has_stats):
        return keep

    pids_json = data._ids(keep)
    non_email: set[int] = set()
    emails_by_pid: dict[int, list[str]] = defaultdict(list)
    for pid, kind, val in con.execute(
        "SELECT pi.person_id, i.kind, i.value FROM json_each(?) j"
        " JOIN person_identities pi ON pi.person_id = j.value"
        " JOIN identities i ON i.id = pi.identity_id",
        (pids_json,),
    ):
        if kind == "email":
            emails_by_pid[pid].append(val)
        else:
            non_email.add(pid)

    email_only = [pid for pid in keep if pid in emails_by_pid and pid not in non_email]
    if not email_only:
        return keep

    all_emails = sorted({e for pid in email_only for e in emails_by_pid[pid]})
    emails_json = json.dumps(all_emails)
    bad_emails: set[str] = set()
    if has_lists:
        bad_emails |= {
            r[0]
            for r in con.execute(
                "SELECT ad.email FROM json_each(?) j"
                " JOIN addresses ad ON ad.email = j.value"
                " JOIN email_lists el ON el.address_id = ad.id",
                (emails_json,),
            )
        }
    if has_stats:
        bad_emails |= {
            r[0]
            for r in con.execute(
                "SELECT ad.email FROM json_each(?) j"
                " JOIN addresses ad ON ad.email = j.value"
                " JOIN address_stats s ON s.address_id = ad.id"
                " WHERE s.is_machine = 1 OR (COALESCE(s.n_in_personal, 0) = 0 AND COALESCE(s.n_out, 0) = 0)",
                (emails_json,),
            )
        }
    if not bad_emails:
        return keep

    card_or_chat = {
        r[0]
        for r in con.execute(
            "SELECT id FROM people WHERE id IN (SELECT value FROM json_each(?))"
            " AND (COALESCE(n_cards, 0) > 0 OR COALESCE(chat_in, 0) > 0"
            "      OR COALESCE(chat_out, 0) > 0 OR COALESCE(n_groups, 0) > 0)",
            (data._ids(email_only),),
        )
    }
    for pid in email_only:
        if pid not in card_or_chat and all(e in bad_emails for e in emails_by_pid[pid]):
            keep.discard(pid)
    return keep


def _person_meta(con: sqlite3.Connection, have: set[str], pids: list[int]) -> dict[int, dict]:
    """Batch-fetch display fields (roles, temperature circle, photo, DNC, hint) for `<= 100` rows."""
    if not pids:
        return {}
    pids_json = data._ids(pids)
    has_closeness = "closeness" in have
    c_join = "LEFT JOIN closeness c ON c.person_id = p.id" if has_closeness else (
        "LEFT JOIN (SELECT NULL AS person_id, NULL AS today, NULL AS peak) c ON 0"
    )
    base_rows = con.execute(
        f"SELECT p.id, p.uid, p.name, c.today, c.peak"
        f" FROM json_each(?) j JOIN people p ON p.id = j.value {c_join}",
        (pids_json,),
    ).fetchall()

    hints: dict[int, str] = {}
    if {"person_identities", "identities"} <= have:
        nameless = [pid for pid, _, name, *_ in base_rows if not name]
        if nameless:
            for pid, val in con.execute(
                "SELECT pi.person_id, i.value FROM json_each(?) j"
                " JOIN person_identities pi ON pi.person_id = j.value"
                " JOIN identities i ON i.id = pi.identity_id"
                " ORDER BY pi.person_id, i.kind != 'email', i.id",
                (data._ids(nameless),),
            ):
                hints.setdefault(pid, val or "")

    roles_map = data.roles_by_person(con, pids)
    owner_dnc, shut_map = data.kept_out_details(con, pids)
    with_photo = data.photos_of(con, pids)

    out: dict[int, dict] = {}
    for pid, uid, name, today, peak in base_rows:
        roles = roles_map.get(pid, [])
        reason = shut_map.get(pid)
        out[pid] = {
            "uid": uid,
            "name": name or "",
            "hint": "" if name else hints.get(pid, ""),
            "today": today,
            "peak": peak,
            "circle": closeness.circle(today, peak),
            "roles": roles,
            "main_role": data.main_role(roles),
            "dnc": pid in owner_dnc or reason is not None,
            "dnc_owner": pid in owner_dnc,
            "shut": reason is not None,
            "shut_reason": reason,
            "has_photo": pid in with_photo,
        }
    return out


def _rank_score(today: float | None, peak: float | None) -> float:
    return max(float(today or 0.0), float(peak or 0.0) * 0.6)


def _active_groups(
    con: sqlite3.Connection,
    have: set[str],
    since_ts: int,
    max_ts: int,
    *,
    limit: int,
    offset: int,
) -> dict:
    """Two-step covering-index seek over `idx_cm_thread(thread_id, ts)` so inactive historical
    groups are skipped in O(log M) without scanning past messages."""
    empty = {"total": 0, "total_messages": 0, "offset": offset, "limit": limit, "has_more": False, "items": []}
    if not {"chat_threads", "chat_messages"} <= have:
        return empty

    # Step 1: 1 reverse B-tree seek per group thread.
    active = con.execute(
        "SELECT t.id, t.source, t.title,"
        " (SELECT MAX(m.ts) FROM chat_messages m WHERE m.thread_id = t.id AND m.ts BETWEEN ? AND ?) AS last_ts"
        " FROM chat_threads t WHERE t.is_group = 1",
        (since_ts, max_ts),
    ).fetchall()
    hit_threads = [(tid, src, title or "", lts) for tid, src, title, lts in active if lts is not None]
    if not hit_threads:
        return empty

    # Step 2: count messages in [since_ts, max_ts] only for the active group threads.
    tids_json = data._ids([tid for tid, *_ in hit_threads])
    counts: dict[int, tuple[int, int, int]] = {}
    for tid, n_msgs, n_mine, lts in con.execute(
        "SELECT m.thread_id, COUNT(*), COALESCE(SUM(m.from_me = 1), 0), MAX(m.ts)"
        " FROM json_each(?) j JOIN chat_messages m ON m.thread_id = j.value"
        " WHERE m.ts BETWEEN ? AND ?"
        " GROUP BY m.thread_id",
        (tids_json, since_ts, max_ts),
    ):
        counts[tid] = (int(n_msgs), int(n_mine), int(lts))

    ranked = []
    total_messages = 0
    for tid, src, title, _ in hit_threads:
        if tid not in counts:
            continue
        n_msgs, n_mine, lts = counts[tid]
        total_messages += n_msgs
        ranked.append((tid, src, title, n_msgs, n_mine, lts))

    ranked.sort(key=lambda r: (-r[5], -r[3], r[0]))
    total = len(ranked)
    sliced = ranked[offset : offset + limit]
    items = [
        {
            "thread_id": f"chat:{tid}",
            "title": title,
            "channel": src,
            "messages": n_msgs,
            "from_me": n_mine,
            "last_ts": lts,
            "last_day": data.day(lts),
        }
        for tid, src, title, n_msgs, n_mine, lts in sliced
    ]
    return {
        "total": total,
        "total_messages": total_messages,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(items) < total,
        "items": items,
    }


def _sources_for_people(con: sqlite3.Connection, have: set[str], pids: list[int]) -> dict[int, list[str]]:
    """Origin/source codes (`agenda`, `linkedin`, `whatsapp`, `icq`, ...) for imported people."""
    if not pids:
        return {}
    pids_json = data._ids(pids)
    found: dict[int, list[str]] = defaultdict(list)

    def add(pid: int, src: str | None) -> None:
        if src and src not in found[pid]:
            found[pid].append(src)

    if {"person_cards", "cards"} <= have:
        for pid, origin in con.execute(
            "SELECT pc.person_id, c.origin FROM json_each(?) j"
            " JOIN person_cards pc ON pc.person_id = j.value"
            " JOIN cards c ON c.id = pc.card_id"
            " ORDER BY pc.person_id, c.id",
            (pids_json,),
        ):
            add(pid, origin)
    if {"person_identities", "chat_members", "chat_threads"} <= have:
        for pid, src in con.execute(
            "SELECT DISTINCT pi.person_id, t.source FROM json_each(?) j"
            " JOIN person_identities pi ON pi.person_id = j.value"
            " JOIN chat_members cm ON cm.identity_id = pi.identity_id"
            " JOIN chat_threads t ON t.id = cm.thread_id"
            " ORDER BY pi.person_id, t.id",
            (pids_json,),
        ):
            add(pid, src)
    if {"person_identities", "social_events"} <= have:
        for pid, src in con.execute(
            "SELECT DISTINCT pi.person_id, e.source FROM json_each(?) j"
            " JOIN person_identities pi ON pi.person_id = j.value"
            " JOIN social_events e ON e.identity_id = pi.identity_id"
            " ORDER BY pi.person_id, e.id",
            (pids_json,),
        ):
            add(pid, src)
    if {"person_identities", "identities"} <= have:
        missing = [pid for pid in pids if not found.get(pid)]
        if missing:
            for pid, kind in con.execute(
                "SELECT DISTINCT pi.person_id, i.kind FROM json_each(?) j"
                " JOIN person_identities pi ON pi.person_id = j.value"
                " JOIN identities i ON i.id = pi.identity_id"
                " ORDER BY pi.person_id, i.id",
                (data._ids(missing),),
            ):
                add(pid, kind)
    return found


# ---------------------------------------------------------------- main query


def get_news(
    con: sqlite3.Connection,
    *,
    period: str | None = "visita",
    limit: int = MAX_LIMIT,
    people_offset: int = 0,
    conv_offset: int = 0,
    groups_offset: int = 0,
    now: int | None = None,
) -> dict:
    """Compute `new_people`, `conversations`, and `groups` for `period` without advancing `last_seen`."""
    period_key = _parse_period(period)
    lim = _strict_int(
        limit, name=t("limite inválido (1 a 50)"), code="invalid_limit", low=1, high=MAX_LIMIT
    )
    p_off = _strict_int(
        people_offset, name=t("deslocamento inválido"), code="invalid_offset", low=0, high=MAX_OFFSET
    )
    c_off = _strict_int(
        conv_offset, name=t("deslocamento inválido"), code="invalid_offset", low=0, high=MAX_OFFSET
    )
    g_off = _strict_int(
        groups_offset, name=t("deslocamento inválido"), code="invalid_offset", low=0, high=MAX_OFFSET
    )

    now_ts = int(time.time()) if now is None else int(now)
    have = data.tables(con)
    have = _ensure_ready(con, have, now_ts)

    prev_seen = get_last_seen(con)
    first_visit = prev_seen is None
    days = PERIOD_DAYS[period_key]
    if days is None:
        since_ts = min(prev_seen, now_ts) if prev_seen is not None else (now_ts - FIRST_VISIT_DAYS * 86400)
    else:
        since_ts = now_ts - days * 86400
    max_ts = now_ts + interactions.FUTURE_SLACK

    base_out = {
        "period": period_key,
        "now": now_ts,
        "since_ts": since_ts,
        "since_day": data.day(since_ts),
        "last_seen": prev_seen,
        "last_seen_day": data.day(prev_seen),
        "first_visit": first_visit,
    }
    if "people" not in have:
        empty_list = {"total": 0, "offset": 0, "limit": lim, "has_more": False, "items": []}
        return {
            **base_out,
            "new_people": {**empty_list, "offset": p_off},
            "conversations": {**empty_list, "offset": c_off},
            "groups": {**empty_list, "total_messages": 0, "offset": g_off},
        }

    init_raw = db.get_meta(con, db.SEEN_INIT_KEY) if "meta" in have else None
    try:
        init_ts = int(init_raw) if init_raw is not None else now_ts
    except (TypeError, ValueError):
        init_ts = now_ts
    has_seen_table = "identity_seen" in have

    # --- 1. Active 1-to-1 / personal interactions in [since_ts, max_ts] ---
    active_by_pid: dict[int, list[dict]] = defaultdict(list)
    min_ever_by_pid: dict[int, int] = {}
    cand_pids: list[int] = []

    if {"interactions", "interaction_channels"} <= have:
        raw_cands = con.execute(
            f"SELECT ic.person_id, MIN(ic.first_ts)"
            f" FROM interaction_channels ic"
            f" JOIN people p ON p.id = ic.person_id"
            f" WHERE ic.last_ts >= ? AND ic.first_ts <= ?"
            f"   AND p.is_me = 0 AND {kinds.PERSON_ONLY}"
            f" GROUP BY ic.person_id",
            (since_ts, max_ts),
        ).fetchall()
        if raw_cands:
            real_cands = _filter_real_people(con, have, [r[0] for r in raw_cands])
            if real_cands:
                # Full lifetime MIN(first_ts) across all channels of each candidate (including channels inactive now).
                for pid, first_ever in con.execute(
                    "SELECT ic.person_id, MIN(ic.first_ts)"
                    " FROM json_each(?) j JOIN interaction_channels ic ON ic.person_id = j.value"
                    " WHERE ic.first_ts IS NOT NULL"
                    " GROUP BY ic.person_id",
                    (data._ids(real_cands),),
                ):
                    min_ever_by_pid[pid] = int(first_ever)
                cand_pids = sorted(real_cands)

                for pid, ch, n_msgs, lts, fts in con.execute(
                    "SELECT i.person_id, i.channel, COUNT(*), MAX(i.ts), MIN(i.ts)"
                    " FROM json_each(?) j JOIN interactions i ON i.person_id = j.value"
                    " WHERE i.ts BETWEEN ? AND ?"
                    " GROUP BY i.person_id, i.channel",
                    (data._ids(cand_pids), since_ts, max_ts),
                ):
                    active_by_pid[pid].append(
                        {"channel": ch, "messages": int(n_msgs), "last_ts": int(lts), "first_ts": int(fts)}
                    )

    active_pids = sorted(active_by_pid)
    has_closeness = "closeness" in have
    scores: dict[int, tuple[float | None, float | None]] = {}
    if active_pids:
        if has_closeness:
            for pid, today, peak in con.execute(
                "SELECT j.value, c.today, c.peak FROM json_each(?) j LEFT JOIN closeness c ON c.person_id = j.value",
                (data._ids(active_pids),),
            ):
                scores[pid] = (today, peak)
        else:
            for pid in active_pids:
                scores[pid] = (None, None)

    conv_summary: dict[int, dict] = {}
    for pid in active_pids:
        ch_list = active_by_pid[pid]
        ch_list.sort(key=lambda c: (-c["messages"], -c["last_ts"], c["channel"]))
        tot_msgs = sum(c["messages"] for c in ch_list)
        lts = max(c["last_ts"] for c in ch_list)
        fts = min(c["first_ts"] for c in ch_list)
        today, peak = scores.get(pid, (None, None))
        conv_summary[pid] = {
            "messages": tot_msgs,
            "channels": [{"channel": c["channel"], "messages": c["messages"], "last_ts": c["last_ts"]} for c in ch_list],
            "last_ts": lts,
            "first_ts": fts,
            "rank": _rank_score(today, peak),
            "today": today if today is not None else -1.0,
        }

    sorted_conv_pids = sorted(
        active_pids,
        key=lambda pid: (
            -conv_summary[pid]["rank"],
            -conv_summary[pid]["today"],
            -conv_summary[pid]["last_ts"],
            -conv_summary[pid]["messages"],
            pid,
        ),
    )
    conv_total = len(sorted_conv_pids)
    page_conv_pids = sorted_conv_pids[c_off : c_off + lim]

    # Silence check via single reverse index lookup per displayed active person.
    silence_by_pid: dict[int, tuple[int | None, int | None, int | None]] = {}
    if page_conv_pids and "interactions" in have:
        prev_map: dict[int, int | None] = {}
        for pid, prev_ts in con.execute(
            "SELECT j.value,"
            " (SELECT MAX(i.ts) FROM interactions i WHERE i.person_id = j.value AND i.ts >= ? AND i.ts < ?)"
            " FROM json_each(?) j",
            (interactions.MIN_TS, since_ts, data._ids(page_conv_pids)),
        ):
            prev_map[int(pid)] = int(prev_ts) if prev_ts is not None else None

        long_window = (now_ts - since_ts) >= SILENCE_MIN_SECONDS
        for pid in page_conv_pids:
            prev_ts = prev_map.get(pid)
            first_in = conv_summary[pid]["first_ts"]
            best_gap = (first_in - prev_ts) if prev_ts is not None else 0
            if long_window:
                pts = [r[0] for r in con.execute(
                    "SELECT ts FROM interactions WHERE person_id = ? AND ts BETWEEN ? AND ? ORDER BY ts",
                    (pid, since_ts, max_ts),
                )]
                seq = ([prev_ts] if prev_ts is not None else []) + pts
                for a, b in zip(seq, seq[1:]):
                    if b - a > best_gap:
                        best_gap = b - a
            if best_gap >= SILENCE_MIN_SECONDS:
                s_days = best_gap // 86400
                silence_by_pid[pid] = (prev_ts, s_days, max(1, s_days // 365))
            else:
                silence_by_pid[pid] = (prev_ts, None, None)

    # --- 2. New people (`new_people`): Proof 1 ("conversa") & Proof 2 ("importacao") ---
    new_entries: dict[int, dict] = {}

    # Proof 1 candidates: active people whose earliest interaction ever falls in [since_ts, max_ts].
    p1_cands = [
        pid
        for pid in active_pids
        if since_ts <= min_ever_by_pid.get(pid, 0) <= max_ts
    ]
    if p1_cands:
        # Check people.first_ts / chat_first_ts for any older mail/chat outside `interactions`.
        p1_ok: set[int] = set()
        for pid, f_mail, f_chat in con.execute(
            "SELECT p.id, p.first_ts, p.chat_first_ts FROM json_each(?) j JOIN people p ON p.id = j.value",
            (data._ids(p1_cands),),
        ):
            if f_mail is not None and f_mail >= interactions.MIN_TS and f_mail < since_ts:
                continue
            if f_chat is not None and f_chat >= interactions.MIN_TS and f_chat < since_ts:
                continue
            p1_ok.add(pid)

        # Check identity_seen: exclude anyone with an identity already in the base before since_ts.
        if p1_ok and "person_identities" in have:
            seen_join = "LEFT JOIN identity_seen s ON s.identity_id = pi.identity_id" if has_seen_table else (
                "LEFT JOIN (SELECT NULL AS identity_id, NULL AS first_seen) s ON 0"
            )
            by_p: dict[int, list[int | None]] = defaultdict(list)
            for pid, fseen in con.execute(
                f"SELECT pi.person_id, s.first_seen FROM json_each(?) j"
                f" JOIN person_identities pi ON pi.person_id = j.value {seen_join}",
                (data._ids(p1_ok),),
            ):
                by_p[pid].append(int(fseen) if fseen is not None else None)
            for pid in list(p1_ok):
                vals = by_p.get(pid, [])
                if any(v is not None and v < since_ts for v in vals):
                    p1_ok.discard(pid)
                elif init_ts < since_ts and any(v is None for v in vals):
                    # NULL means "already in the base at init_ts < since_ts".
                    p1_ok.discard(pid)
                elif any(v is None for v in vals) and any(v is not None for v in vals):
                    # A pre-existing NULL identity merged with a post-init identity: already in base.
                    p1_ok.discard(pid)

        # Check older dated social_events or group chat messages sent before since_ts.
        if p1_ok and "person_identities" in have:
            if "social_events" in have:
                older_soc = {
                    r[0]
                    for r in con.execute(
                        "SELECT DISTINCT pi.person_id FROM json_each(?) j"
                        " JOIN person_identities pi ON pi.person_id = j.value"
                        " JOIN social_events e ON e.identity_id = pi.identity_id"
                        " WHERE e.ts IS NOT NULL AND e.ts >= ? AND e.ts < ?",
                        (data._ids(p1_ok), interactions.MIN_TS, since_ts),
                    )
                }
                p1_ok -= older_soc
            if p1_ok and {"chat_messages", "chat_members"} <= have:
                older_grp = {
                    r[0]
                    for r in con.execute(
                        # Through the threads they are in: chat_messages has no index on its sender,
                        # and looking for it there reads every message of the archive.
                        "SELECT DISTINCT pi.person_id FROM json_each(?) j"
                        " CROSS JOIN person_identities pi ON pi.person_id = j.value"
                        " CROSS JOIN chat_members cm ON cm.identity_id = pi.identity_id"
                        " CROSS JOIN chat_messages m ON m.thread_id = cm.thread_id"
                        " WHERE m.ts >= ? AND m.ts < ? AND m.sender_id = pi.identity_id",
                        (data._ids(p1_ok), interactions.MIN_TS, since_ts),
                    )
                }
                p1_ok -= older_grp

        for pid in p1_ok:
            cs = conv_summary[pid]
            first_ts = min_ever_by_pid[pid]
            new_entries[pid] = {
                "proof": "conversa",
                "ts": first_ts,
                "day": data.day(first_ts),
                "last_ts": cs["last_ts"],
                "last_day": data.day(cs["last_ts"]),
                "messages": cs["messages"],
                "channels": [c["channel"] for c in cs["channels"]],
                "rank": cs["rank"],
            }

    # Proof 2 candidates: people with newly-seen identities in [since_ts, max_ts] via partial index.
    if has_seen_table and "person_identities" in have:
        p2_raw = [
            r[0]
            for r in con.execute(
                f"SELECT DISTINCT pi.person_id"
                f" FROM identity_seen s"
                f" JOIN person_identities pi ON pi.identity_id = s.identity_id"
                f" JOIN people p ON p.id = pi.person_id"
                f" WHERE s.first_seen BETWEEN ? AND ?"
                f"   AND p.is_me = 0 AND {kinds.PERSON_ONLY}",
                (since_ts, max_ts),
            )
            if r[0] not in new_entries
        ]
        if p2_raw:
            p2_real = _filter_real_people(con, have, p2_raw)
            if p2_real:
                idents_seen: dict[int, list[int | None]] = defaultdict(list)
                for pid, fseen in con.execute(
                    "SELECT pi.person_id, s.first_seen"
                    " FROM json_each(?) j"
                    " JOIN person_identities pi ON pi.person_id = j.value"
                    " LEFT JOIN identity_seen s ON s.identity_id = pi.identity_id",
                    (data._ids(p2_real),),
                ):
                    idents_seen[pid].append(int(fseen) if fseen is not None else None)

                p2_ok = [
                    pid
                    for pid in p2_real
                    if idents_seen.get(pid)
                    and all(v is not None and since_ts <= v <= max_ts for v in idents_seen[pid])
                ]
                if p2_ok:
                    p2_ranks: dict[int, float] = {}
                    if has_closeness:
                        for pid, today, peak in con.execute(
                            "SELECT j.value, c.today, c.peak FROM json_each(?) j"
                            " LEFT JOIN closeness c ON c.person_id = j.value",
                            (data._ids(p2_ok),),
                        ):
                            p2_ranks[pid] = _rank_score(today, peak)
                    for pid in p2_ok:
                        arrived = min(v for v in idents_seen[pid] if v is not None)
                        new_entries[pid] = {
                            "proof": "importacao",
                            "ts": arrived,
                            "day": data.day(arrived),
                            "last_ts": None,
                            "last_day": None,
                            "messages": 0,
                            "channels": [],
                            "rank": p2_ranks.get(pid, 0.0),
                        }

    sorted_new_pids = sorted(
        new_entries,
        key=lambda pid: (
            0 if new_entries[pid]["proof"] == "conversa" else 1,
            -new_entries[pid]["ts"],
            -new_entries[pid]["rank"],
            pid,
        ),
    )
    new_total = len(sorted_new_pids)
    page_new_pids = sorted_new_pids[p_off : p_off + lim]
    sources_map = _sources_for_people(con, have, page_new_pids)

    # --- 3. Assemble display items for the two paginated slices + groups ---
    needed_pids = sorted(set(page_conv_pids) | set(page_new_pids))
    meta_by_pid = _person_meta(con, have, needed_pids)

    new_items = []
    for pid in page_new_pids:
        base_p = meta_by_pid.get(pid)
        if not base_p:
            continue
        ne = new_entries[pid]
        new_items.append(
            {
                **base_p,
                "proof": ne["proof"],
                "sources": sources_map.get(pid, []),
                "channels": ne["channels"],
                "messages": ne["messages"],
                "ts": ne["ts"],
                "day": ne["day"],
            }
        )

    conv_items = []
    for pid in page_conv_pids:
        base_p = meta_by_pid.get(pid)
        if not base_p:
            continue
        cs = conv_summary[pid]
        prev_ts, s_days, s_years = silence_by_pid.get(pid, (None, None, None))
        conv_items.append(
            {
                **base_p,
                "messages": cs["messages"],
                "channels": cs["channels"],
                "last_ts": cs["last_ts"],
                "last_day": data.day(cs["last_ts"]),
                "prev_ts": prev_ts,
                "prev_day": data.day(prev_ts),
                "silence_days": s_days,
                "silence_years": s_years,
            }
        )

    groups_out = _active_groups(con, have, since_ts, max_ts, limit=lim, offset=g_off)

    return {
        **base_out,
        "new_people": {
            "total": new_total,
            "offset": p_off,
            "limit": lim,
            "has_more": p_off + len(new_items) < new_total,
            "items": new_items,
        },
        "conversations": {
            "total": conv_total,
            "offset": c_off,
            "limit": lim,
            "has_more": c_off + len(conv_items) < conv_total,
            "items": conv_items,
        },
        "groups": groups_out,
    }


# ---------------------------------------------------------------- HTTP routes


@route("GET", "/api/news")
def http_get_news(con, query, body):
    unknown = set(query) - _ALLOWED_GET_PARAMS
    if unknown:
        raise actions.BadRequest(t("parâmetro inválido"), code="invalid_param")
    if "period" in query and "periodo" in query and query["period"] != query["periodo"]:
        raise actions.BadRequest(t("período inválido"), code="invalid_period")
    raw_period = query.get("period") if "period" in query else query.get("periodo", "visita")
    return get_news(
        con,
        period=raw_period,
        limit=query.get("limit", MAX_LIMIT),
        people_offset=query.get("people_offset", 0),
        conv_offset=query.get("conv_offset", 0),
        groups_offset=query.get("groups_offset", 0),
    )


@route("POST", "/api/news/seen")
def http_post_news_seen(con, query, body):
    unknown = set(body) - _ALLOWED_POST_KEYS
    if unknown:
        raise actions.BadRequest(t("parâmetro inválido"), code="invalid_param")
    kwargs: dict = {}
    if "at" in body:
        kwargs["at"] = body["at"]
    if "restore" in body:
        kwargs["restore"] = body["restore"]
    return mark_seen(con, **kwargs)
