"""A basic dossier, from the shared tables alone, for when `contacts.dossier` is missing.

It fills the same contract (docs/ARCHITECTURE.md) with what plain SQL can tell:
identities and where each came from, address-book facts, the closeness numbers,
a per-year count by channel, roles, groups and people met in them. Topics, the
story and email status stay empty unless their tables exist. The result says
`"partial": true`, so the page can tell the owner the full dossier is not there yet.
"""

from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import quote, unquote

from .. import settings
from ..i18n import t
from . import data

TIMELINE_KEYS = ("email", "whatsapp", "signal", "telegram", "linkedin", "facebook", "twitter", "instagram", "icq", "calls")
MUTUAL_MAX = 30   # a group with more members is an audience, not a circle (dossier.MUTUAL_MAX_RCPT)


def _email_helpers():
    from .. import dossier

    return dossier.OWNER_EMAIL_REASONS, dossier._OWNER_EMAIL_REASON_SET, dossier._OWNER_EMAIL_STATUS, dossier.translate_email_reason


def _link(kind: str, value: str) -> str | None:
    digits = re.sub(r"\D", "", value)
    if kind == "email":
        return f"mailto:{value}"
    if kind == "phone":
        return f"tel:+{digits}"
    if kind == "signal" and value.startswith("+"):
        return f"https://signal.me/#p/+{digits}"
    if kind == "telegram" and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", value):
        return f"https://t.me/{value}"
    if kind == "linkedin":
        return f"https://www.linkedin.com/in/{quote(unquote(value), safe='')}"
    if kind == "twitter" and re.fullmatch(r"[A-Za-z0-9_]{1,15}", value):
        return f"https://x.com/{value}"
    if kind == "instagram" and not value.startswith("name:") and re.fullmatch(r"[A-Za-z0-9._]{1,30}", value.lstrip("@")):
        return f"https://www.instagram.com/{quote(value.lstrip('@'), safe='._')}/"
    return None


def build(con, pid: int) -> dict | None:
    row = con.execute("SELECT uid, name, is_me, merged_by FROM people WHERE id = ?", (pid,)).fetchone()
    if not row:
        return None
    uid, name, is_me, merged_by = row
    have = data.tables(con)

    idents = con.execute(
        "SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id = ? ORDER BY i.kind, i.id", (pid,)).fetchall()
    origins: dict[int, set[str]] = defaultdict(set)
    facts, aliases = [], set()
    if "cards" in have:
        for iid, origin in con.execute(
            "SELECT ci.identity_id, k.origin FROM person_cards pc JOIN cards k ON k.id = pc.card_id"
            " JOIN card_identities ci ON ci.card_id = k.id WHERE pc.person_id = ?", (pid,)):
            origins[iid].add(origin)
        for origin, cname, nickname, org, title, city, country, birthday in con.execute(
            "SELECT k.origin, k.name, k.nickname, k.org, k.title, k.city, k.country, k.birthday"
            " FROM person_cards pc JOIN cards k ON k.id = pc.card_id WHERE pc.person_id = ?", (pid,)):
            aliases.update(x for x in (cname, nickname) if x)
            confidence = 0.9 if origin == "agenda" else 0.7
            for field, value in (("org", org), ("title", title), ("birthday", birthday),
                                 ("location", ", ".join(x for x in (city, country) if x))):
                if value and not any(f["field"] == field and f["value"] == value for f in facts):
                    facts.append({"field": field, "value": value, "source": origin, "confidence": confidence,
                                  "when": None, "url": None})
    stats = {}
    if {"address_stats", "addresses"} <= have:
        for email, n_in, n_out, first, last in con.execute(
            "SELECT ad.email, s.n_in_personal, s.n_out, s.first_ts, s.last_ts FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email' JOIN addresses ad ON ad.email = i.value"
            " JOIN address_stats s ON s.address_id = ad.id WHERE pi.person_id = ?", (pid,)):
            stats[email] = (n_in, n_out, first, last)
        aliases.update(r[0] for r in con.execute(
            "SELECT a.name FROM person_identities pi JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " JOIN addresses ad ON ad.email = i.value JOIN message_addresses a ON a.address_id = ad.id"
            " WHERE pi.person_id = ? AND a.name IS NOT NULL AND a.name != '' GROUP BY a.name"
            " ORDER BY COUNT(*) DESC LIMIT 6", (pid,)))
    chats = {}
    for iid, source, n_in, n_out, first, last in con.execute(
        "SELECT cm.identity_id, t.source, SUM(m.from_me = 0), SUM(m.from_me = 1), MIN(m.ts), MAX(m.ts)"
        " FROM person_identities pi JOIN chat_members cm ON cm.identity_id = pi.identity_id"
        " JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 0 JOIN chat_messages m ON m.thread_id = t.id"
        " WHERE pi.person_id = ? GROUP BY cm.identity_id, t.source", (pid,)):
        chats[iid] = (source, n_in, n_out, first, last)
    status = {}
    if "email_status" in have:
        cols = data.columns(con, "email_status")
        key = "identity_id" if "identity_id" in cols else "email" if "email" in cols else None
        reason = "reason" if "reason" in cols else "status_reason" if "status_reason" in cols else "NULL"
        rule = "rule" if "rule" in cols else "NULL"
        if key and "status" in cols:
            for k, s, r, rl in con.execute(f"SELECT {key}, status, {reason}, {rule} FROM email_status"
                                           f" WHERE {key} IN (SELECT value FROM json_each(?))",
                                           (data._ids(i[0] if key == "identity_id" else i[2] for i in idents),)):
                status[k] = (s, r, rl)
    owner_verdicts = {}
    emails_lower = [v.lower() for _, k, v in idents if k == "email"]
    if "email_owner" in have and emails_lower:
        owner_verdicts = {e.lower(): v for e, v in con.execute(
            "SELECT email, verdict FROM email_owner WHERE email IN (SELECT value FROM json_each(?))",
            (data._ids(emails_lower),))}
    owner_added: set[str] = set()
    if "owner_identities" in have and emails_lower:
        owner_added = {e.lower() for (e,) in con.execute(
            "SELECT value FROM owner_identities WHERE kind = 'email' AND value IN (SELECT value FROM json_each(?))",
            (data._ids(emails_lower),))}
    owner_reasons, owner_reason_set, owner_status, translate_reason = _email_helpers()
    identities, reach = [], []
    left = set(settings.get("apps_left"))   # apps the user no longer uses: never a way in
    for iid, kind, value in idents:
        sources = sorted(origins.get(iid, set()))
        n_in = n_out = 0
        first = last = None
        if kind == "email" and value in stats:
            sources = ["gmail", *sources]
            n_in, n_out, f, l = stats[value]
            first, last = data.day(f), data.day(l)
        if iid in chats:
            source, n_in, n_out, f, l = chats[iid]
            sources = sorted({source, *sources})
            first, last = data.day(f), data.day(l)
        by_owner = False
        added_by_owner = False
        if kind == "email":
            added_by_owner = value.lower() in owner_added
            ov = owner_verdicts.get(value.lower())
            if ov in owner_reasons:
                s, why, by_owner = owner_status[ov], t(owner_reasons[ov]), True
            elif (iid in status) or (value in status):
                s, raw_why, rl = status.get(iid) or status.get(value)
                by_owner = rl == "owner" or raw_why in owner_reason_set
                why = translate_reason(raw_why)
            elif added_by_owner:
                s, why = "unknown", t("adicionado por você")
            else:
                s, why = "unknown", None
        else:
            s, why = "unknown", None
        identities.append({"kind": kind, "value": value, "sources": sources, "first": first, "last": last,
                           "n_in": n_in or 0, "n_out": n_out or 0, "status": s if kind == "email" else None,
                           "status_reason": why, "status_by_owner": by_owner, "added_by_owner": added_by_owner})
        link = _link(kind, value)  # no Facebook links: an exported Facebook identity is a display name
        if link and s != "dead" and kind not in left:
            score = 0.2 + (0.4 if n_in and n_out else 0) + (0.3 if (last or "") >= "2022" else 0)
            reach.append({"channel": kind, "value": value, "score": round(score, 2),
                          "why": t("última troca em {year}", year=last[:4]) if last else t("contato salvo"), "link": link})
        # A number WhatsApp itself gave is a WhatsApp account (unless the user left WhatsApp).
        if kind == "phone" and "whatsapp" in sources and value.startswith("+") and "whatsapp" not in left:
            used = iid in chats and chats[iid][0] == "whatsapp"
            score = 0.2 + (0.4 if used and n_in and n_out else 0) + (0.3 if used and (last or "") >= "2022" else 0)
            reach.append({"channel": "whatsapp", "value": value, "score": round(score, 2),
                          "why": (t("WhatsApp, última troca em {year}", year=last[:4]) if used and last
                                  else t("conta no {channel} pelo telefone", channel="WhatsApp")),
                          "link": f"https://wa.me/{re.sub(r'[^0-9]', '', value)}"})
    reach.sort(key=lambda r: -r["score"])

    close = None
    if "closeness" in have:
        c = con.execute("SELECT today, peak, peak_from, peak_to, first_day, last_day, days FROM closeness"
                        " WHERE person_id = ?", (pid,)).fetchone()
        if c:
            close = dict(zip(("today", "peak", "peak_from", "peak_to", "first_day", "last_day", "days"), c))

    said = data.said_view(con, pid)
    groups = [{"source": s, "title": title or "", "n_members": n, "last": data.day(last)} for s, title, n, last in con.execute(
        "SELECT t.source, t.title, (SELECT COUNT(*) FROM chat_members x WHERE x.thread_id = t.id),"
        " (SELECT MAX(ts) FROM chat_messages m WHERE m.thread_id = t.id)"
        " FROM chat_threads t WHERE t.is_group = 1 AND t.id IN (SELECT cm.thread_id FROM chat_members cm"
        " JOIN person_identities pi ON pi.identity_id = cm.identity_id WHERE pi.person_id = ?)"
        " ORDER BY 4 DESC", (pid,))]
    mutual = _mutual(con, pid, have)
    social = [{"source": s, "kind": k, "n": n, "first": data.day(f)} for s, k, n, f in con.execute(
        "SELECT e.source, e.kind, COUNT(*), MIN(e.ts) FROM social_events e JOIN person_identities pi"
        " ON pi.identity_id = e.identity_id WHERE pi.person_id = ? AND e.automated = 0 GROUP BY e.source, e.kind"
        " ORDER BY 3 DESC", (pid,))]
    orgs = data.org_people(con, [pid])
    return {
        "uid": uid, "person_id": pid, "name": name or "", "aliases": sorted(a for a in aliases if a != name)[:8],
        "is_me": bool(is_me), "is_org": pid in orgs, "identities": identities, "facts": facts,
        "closeness": close, "timeline": timeline(con, pid, have), "rhythm": None, "roles": data.rule.effective_roles(con, pid),
        "owner_said": {"relation": said["relation"], "roles": said["roles"], "note": said["note"]} if said else None,
        "groups": groups, "mutual": mutual, "topics": [], "story": None, "social": social, "reach": reach,
        "merge": {"evidence": merged_by, "n_identities": len(idents)}, "partial": True,
    }


def _mutual(con, pid: int, have: set[str]) -> list[dict]:
    """People met in the same small groups (as the full dossier: at most MUTUAL_MAX members),
    without the owner or whoever holds his identities, organisations and people out of
    contact; ranked by groups shared weighted by how close each is today."""
    rows = con.execute(
        """WITH small AS (
               SELECT cm.thread_id FROM chat_members cm
               WHERE cm.thread_id IN (SELECT c1.thread_id FROM chat_members c1
                                      JOIN chat_threads t ON t.id = c1.thread_id AND t.is_group = 1
                                      JOIN person_identities pi ON pi.identity_id = c1.identity_id
                                      WHERE pi.person_id = ?)
               GROUP BY cm.thread_id HAVING COUNT(DISTINCT cm.identity_id) <= ?)
           SELECT p.id, p.uid, p.name, COUNT(DISTINCT cm.thread_id) FROM small
           JOIN chat_members cm ON cm.thread_id = small.thread_id
           JOIN person_identities pi ON pi.identity_id = cm.identity_id JOIN people p ON p.id = pi.person_id
           WHERE p.id != ? AND p.is_me = 0
             AND pi.person_id NOT IN (SELECT x.person_id FROM person_identities x WHERE x.identity_id IN
                 (SELECT o.identity_id FROM person_identities o JOIN people me ON me.id = o.person_id AND me.is_me = 1))
           GROUP BY p.id""", (pid, MUTUAL_MAX, pid)).fetchall()
    ids = [r[0] for r in rows]
    skip = data.org_people(con, ids) | data.kept_out(con, ids)   # kinds.py: the owner's word wins
    today = {}
    if "closeness" in have:
        today = dict(con.execute("SELECT person_id, today FROM closeness WHERE person_id IN"
                                 " (SELECT value FROM json_each(?))", (data._ids(ids),)))
    kept = [(p, u, n, k) for p, u, n, k in rows if p not in skip]
    kept.sort(key=lambda r: (-r[3] * (1 + (today.get(r[0]) or 0) / 50), -r[3], r[2] or ""))
    return [{"uid": u, "name": n or "", "n_shared": k, "today": today.get(p)} for p, u, n, k in kept[:12]]


def timeline(con, pid: int, have: set[str]) -> list[dict]:
    years: dict[int, dict] = {}

    def add(year, key, n, chars=0):
        if not year:
            return
        entry = years.setdefault(int(year), {"year": int(year), **{k: 0 for k in TIMELINE_KEYS}, "words": 0})
        entry[key] = entry.get(key, 0) + (n or 0)
        entry["words"] += int((chars or 0) / 6)

    if "interactions" in have:
        for year, channel, n, chars in con.execute(
            "SELECT substr(day, 1, 4), channel, COUNT(*), SUM(chars) FROM interactions WHERE person_id = ?"
            " GROUP BY 1, 2", (pid,)):
            add(year, "calls" if channel in ("call", "calls") else channel, n, chars)
        return [years[y] for y in sorted(years)]
    if {"message_flags", "messages", "addresses"} <= have:
        for year, n, chars in con.execute(
            """
            SELECT strftime('%Y', m.ts, 'unixepoch'), COUNT(DISTINCT m.id), SUM(MIN(COALESCE(LENGTH(m.body_new), 0), 1800))
            FROM person_identities pi JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'
            JOIN addresses ad ON ad.email = i.value JOIN message_addresses a ON a.address_id = ad.id
            JOIN message_flags f ON f.message_id = a.message_id JOIN messages m ON m.id = a.message_id
            WHERE pi.person_id = ? AND f.is_spam = 0 AND m.ts IS NOT NULL AND (
                  (a.role = 'from' AND f.from_me = 0 AND f.is_bulk = 0)
               OR (a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.n_rcpt <= 5 AND f.is_draft = 0))
            GROUP BY 1
            """, (pid,)):
            add(year, "email", n, chars)
    for year, source, n, calls, chars in con.execute(
        "SELECT strftime('%Y', m.ts, 'unixepoch'), t.source, SUM(m.kind != 'call'), SUM(m.kind = 'call'),"
        " SUM(MIN(COALESCE(LENGTH(m.text), 0), 1800)) FROM person_identities pi"
        " JOIN chat_members cm ON cm.identity_id = pi.identity_id"
        " JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 0 JOIN chat_messages m ON m.thread_id = t.id"
        " WHERE pi.person_id = ? AND m.ts IS NOT NULL GROUP BY 1, 2", (pid,)):
        add(year, source, n, chars)
        add(year, "calls", calls)
    return [years[y] for y in sorted(years)]
