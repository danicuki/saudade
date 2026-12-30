"""Shared rich-context loader for review cards (R6) and the dossier (F4).

Everything here is read-only and local to the SQLite database on this machine. External
URLs (such as "abrir no Gmail" or a LinkedIn profile) are plain links that only open if
the owner clicks them in their browser; the app never sends requests anywhere.
"""

from __future__ import annotations

import re
from collections import Counter
from urllib.parse import quote

from .. import settings, voice
from ..i18n import t
from . import data

_UNSET = object()

_YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}")
_LINKEDIN_SINCE_RE = re.compile(
    r"(?:conex[aã]o\s+no\s+linkedin\s+desde|linkedin\s+connection\s+since)\s+(.+)", re.I,
)
PREVIEW_GROUPS = 12
MAX_SUBJECTS = 6


def gmail_url(message_id: str | None = None, gm_thrid: str | None = None,
              subject: str | None = None, email: str | None = None) -> str | None:
    """A browser URL to open this email conversation in Gmail (nothing leaves the app)."""
    mid = (message_id or "").strip().strip("<>")
    if mid:
        return f"https://mail.google.com/mail/u/0/#search/{quote(f'rfc822msgid:{mid}', safe='')}"
    thrid = (gm_thrid or "").strip()
    if thrid.isdigit():
        return f"https://mail.google.com/mail/u/0/#all/{int(thrid):x}"
    parts = []
    if email:
        parts.append(email.strip())
    if subject:
        clean_sub = re.sub(r"^(?:(?:re|fwd|fw|enc|res)\s*:\s*)+", "", subject.strip(), flags=re.I).strip()
        if clean_sub:
            parts.append(f'"{clean_sub[:80]}"')
    if parts:
        return f"https://mail.google.com/mail/u/0/#search/{quote(' '.join(parts), safe='')}"
    return None


def _clip(text: str | None, limit: int = 240) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _clean_subject(subject: str | None) -> str:
    return " ".join((subject or "").split())[:140]


def _domain_company(con, tables: set[str], domain: str, own_orgs: list[str]) -> str | None:
    """Best known company name for a non-free email domain, using local cards/orgs only."""
    label = domain.split(".")[0].lower()
    for org in own_orgs:
        if label and len(label) >= 3 and label in re.sub(r"[^a-z0-9]", "", org.lower()):
            return org
    if "cards" in tables and "card_identities" in tables:
        row = con.execute(
            "SELECT c.org FROM cards c JOIN card_identities ci ON ci.card_id = c.id"
            " JOIN identities i ON i.id = ci.identity_id"
            " WHERE i.kind = 'email' AND i.value LIKE ? AND c.org IS NOT NULL AND TRIM(c.org) != ''"
            " GROUP BY c.org ORDER BY COUNT(*) DESC LIMIT 1",
            (f"%@{domain}",),
        ).fetchone()
        if row and row[0]:
            return row[0].strip()
    if "people" in tables:
        row = con.execute(
            "SELECT p.name FROM people p JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id"
            " WHERE i.kind = 'email' AND i.value LIKE ? AND p.kind = 'organizacao'"
            " AND p.name IS NOT NULL AND TRIM(p.name) != '' LIMIT 1",
            (f"%@{domain}",),
        ).fetchone()
        if row and row[0]:
            return row[0].strip()
    return None


def _card_photo_col(con, tables: set[str]) -> bool:
    if "cards" not in tables:
        return False
    return any(r[1] == "photo" for r in con.execute("PRAGMA table_info(cards)"))


def person_work(con, pid: int, *, picked_photo=_UNSET) -> dict:
    """Work history (LinkedIn with 'conexão desde', address book, non-free email domains with
    company name), profile links, and unified local photo (`photos` table first, falling
    back to inline `data:` URI on `cards.photo` / `person_enrichment`)."""
    from .. import dossier

    tables = data.tables(con)
    show_photos = bool(settings.get("show_photos"))
    uid_row = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()
    uid = uid_row[0] if uid_row else None
    idents = con.execute(
        "SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id = ? ORDER BY i.kind, i.value",
        (pid,),
    ).fetchall()
    emails = [v for _, k, v in idents if k == "email"]

    work: list[dict] = []
    seen_work: set[tuple[str, str, str]] = set()
    linkedin_info: dict | None = None
    own_orgs: list[str] = []
    photo: dict | None = None

    if show_photos and uid:
        if picked_photo is _UNSET:
            photos_mod = data.optional("photos")
            chosen = photos_mod.pick_for_person(con, pid) if photos_mod is not None else None
        else:
            chosen = picked_photo
        if chosen is not None:
            photo = {"src": f"/api/people/{uid}/photo", "local": True,
                     "source": chosen["source"], "sha256": chosen["sha256"]}

    if "cards" in tables and "person_cards" in tables:
        has_photo = _card_photo_col(con, tables)
        sql = (
            "SELECT k.origin, k.source, k.org, k.title, k.note" + (", k.photo" if has_photo else ", NULL")
            + " FROM person_cards pc JOIN cards k ON k.id = pc.card_id WHERE pc.person_id = ?"
        )
        for origin, source, org, title, note, card_photo in con.execute(sql, (pid,)):
            org_s = (org or "").strip()
            title_s = (title or "").strip()
            note_s = (note or "").strip()
            if org_s:
                own_orgs.append(org_s)
            connected_on = None
            if origin == "linkedin" and note_s:
                m = _LINKEDIN_SINCE_RE.search(note_s)
                if m:
                    connected_on = m.group(1).strip()
            when = None
            if origin == "linkedin":
                years = _YEAR_RE.findall(source or "")
                when = years[-1] if years else None
            if origin == "linkedin" and (org_s or title_s or connected_on) and linkedin_info is None:
                linkedin_info = {"title": title_s, "org": org_s, "connected_on": connected_on, "when": when}
            if org_s or title_s:
                key = (origin, title_s.lower(), org_s.lower())
                if key not in seen_work:
                    seen_work.add(key)
                    work.append({
                        "origin": origin, "title": title_s, "org": org_s,
                        "when": when, "connected_on": connected_on,
                    })
            if show_photos and not photo and isinstance(card_photo, str) and card_photo.startswith("data:image/"):
                photo = {"src": card_photo, "local": True}

    # Non-free email domains with known company name and active years.
    mail_years: dict[str, tuple[int | None, int | None]] = {}
    if emails and "addresses" in tables and "address_stats" in tables:
        marks = ",".join("?" * len(emails))
        for em, first, last in con.execute(
            f"SELECT ad.email, s.first_ts, s.last_ts FROM addresses ad"
            f" JOIN address_stats s ON s.address_id = ad.id WHERE ad.email IN ({marks})",
            emails,
        ):
            mail_years[em] = (first, last)

    domains: list[dict] = []
    seen_domains: set[str] = set()
    for em in emails:
        dom = em.rpartition("@")[2].lower()
        if not dom or dom in seen_domains or dossier._free_mail(dom):
            continue
        seen_domains.add(dom)
        first, last = mail_years.get(em, (None, None))
        when = dossier._years(first, last)
        company = _domain_company(con, tables, dom, own_orgs)
        domains.append({"domain": dom, "company": company, "when": when})
        if company or when:
            key = ("email", "", (company or dom).lower())
            if key not in seen_work:
                seen_work.add(key)
                work.append({"origin": "email", "title": "", "org": company or dom,
                             "domain": dom, "when": when, "connected_on": None})

    # Profile links already on the person's identities or local enrichment.
    profiles: list[dict] = []
    seen_urls: set[str] = set()
    for _, kind, value in idents:
        url = dossier._social_link(kind, value)
        if url and url not in seen_urls:
            seen_urls.add(url)
            profiles.append({"kind": kind, "value": value, "url": url})
    if uid and "person_enrichment" in tables:
        for provider, field, value, url in con.execute(
            "SELECT provider, field, value, url FROM person_enrichment WHERE uid = ?", (uid,)
        ):
            if field in ("account", "website"):
                href = (url or value or "").strip()
                if href.startswith(("http://", "https://")) and href not in seen_urls:
                    seen_urls.add(href)
                    profiles.append({"kind": provider, "value": value or href, "url": href})
            elif show_photos and field == "photo" and not photo and value:
                if value.startswith("data:image/"):
                    photo = {"src": value, "local": True}
                elif value.startswith(("http://", "https://")):
                    photo = {"url": value, "local": False, "provider": provider}

    # Prefer LinkedIn first in work list, then address book, then email domain.
    rank = {"linkedin": 0, "agenda": 1, "email": 2}
    work.sort(key=lambda w: (rank.get(w["origin"], 3), not bool(w.get("when"))))
    return {
        "work": work[:6],
        "linkedin": linkedin_info,
        "domains": domains[:4],
        "profiles": profiles[:8],
        "photo": photo,
    }


def recent_conversations(con, pid: int, n: int = 8) -> dict:
    """Latest personal emails (with subject, snippet, and Gmail link) and 1-to-1 chat
    messages for `pid`, newest first, plus recent distinct email subjects."""
    from .. import interactions
    from ..people import own_text

    tables = data.tables(con)
    idents = con.execute(
        "SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id = ?",
        (pid,),
    ).fetchall()
    ids = [i for i, _, _ in idents]
    emails = [v for _, k, v in idents if k == "email"]

    entries: list[tuple[int, dict]] = []
    email_subjects: list[dict] = []
    seen_threads: set[str] = set()
    first_ts: int | None = None
    total = 0

    if emails and {"messages", "addresses", "message_addresses", "message_flags"} <= tables:
        marks = ",".join("?" * len(emails))
        addr_rows = con.execute(f"SELECT id, email FROM addresses WHERE email IN ({marks})", emails).fetchall()
        if addr_rows:
            addr_ids = [r[0] for r in addr_rows]
            addr_email = dict(addr_rows)
            amarks = ",".join("?" * len(addr_ids))
            has_gm = any(r[1] == "gm_thrid" for r in con.execute("PRAGMA table_info(messages)"))
            has_mid = any(r[1] == "message_id" for r in con.execute("PRAGMA table_info(messages)"))
            sel_thrid = "m.gm_thrid" if has_gm else "NULL"
            sel_mid = "m.message_id" if has_mid else "NULL"
            rows = con.execute(
                f"""
                SELECT m.id, m.ts, m.subject, m.body_new, m.body, f.from_me, {sel_thrid}, {sel_mid},
                       MIN(a.address_id)
                FROM message_addresses a
                JOIN message_flags f ON f.message_id = a.message_id
                JOIN messages m ON m.id = a.message_id
                WHERE a.address_id IN ({amarks})
                  AND f.is_spam = 0 AND f.is_bulk = 0 AND f.is_draft = 0
                  AND ((a.role = 'from' AND f.from_me = 0)
                       OR (a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.n_rcpt <= 5))
                GROUP BY m.id
                ORDER BY m.ts DESC
                LIMIT 60
                """,
                addr_ids,
            ).fetchall()
            # Count and first date over personal emails.
            stats_row = con.execute(
                f"""
                SELECT COUNT(DISTINCT a.message_id), MIN(m.ts)
                FROM message_addresses a
                JOIN message_flags f ON f.message_id = a.message_id
                JOIN messages m ON m.id = a.message_id
                WHERE a.address_id IN ({amarks})
                  AND f.is_spam = 0 AND f.is_bulk = 0 AND f.is_draft = 0
                  AND ((a.role = 'from' AND f.from_me = 0)
                       OR (a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.n_rcpt <= 5))
                """,
                addr_ids,
            ).fetchone()
            if stats_row:
                total += stats_row[0] or 0
                if stats_row[1] and (first_ts is None or stats_row[1] < first_ts):
                    first_ts = stats_row[1]
            for mid_row, ts, subj, body_new, body, from_me, gm_thrid, msg_id, aid in rows:
                if not ts:
                    continue
                em = addr_email.get(aid)
                sub = _clean_subject(subj)
                tkey = gm_thrid or re.sub(r"^(?:(?:re|fwd|fw|enc|res)\s*:\s*)+", "", sub.lower()) or f"m:{mid_row}"
                link = gmail_url(msg_id, gm_thrid, sub, em)
                if sub and tkey not in seen_threads and len(email_subjects) < MAX_SUBJECTS:
                    seen_threads.add(tkey)
                    email_subjects.append({
                        "day": data.day(ts), "subject": sub, "from_me": bool(from_me), "gmail": link,
                    })
                raw_text = body_new if (body_new and body_new.strip()) else own_text(body or "")
                snippet = _clip(raw_text, 240)
                if snippet or sub:
                    entries.append((ts, {
                        "day": data.day(ts), "channel": "email", "from_me": bool(from_me),
                        "subject": sub, "text": snippet or sub, "gmail": link,
                    }))

    if ids and {"chat_threads", "chat_members", "chat_messages"} <= tables:
        try:
            own_tids = [r[0] for r in con.execute(
                f"SELECT thread_id FROM ({interactions.chat_pairs(con, person=':pid')}) WHERE person_id = :pid",
                {"pid": pid},
            )]
        except Exception:
            imarks = ",".join("?" * len(ids))
            own_tids = [r[0] for r in con.execute(
                f"SELECT DISTINCT t.id FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id"
                f" WHERE t.is_group = 0 AND cm.identity_id IN ({imarks})",
                ids,
            )]
        if own_tids:
            tmarks = ",".join("?" * len(own_tids))
            cstats = con.execute(
                f"SELECT COUNT(*), MIN(ts) FROM chat_messages WHERE thread_id IN ({tmarks})"
                " AND ((kind = 'text' AND text IS NOT NULL AND TRIM(text) != '') OR kind = 'voice')",
                own_tids,
            ).fetchone()
            if cstats:
                total += cstats[0] or 0
                if cstats[1] and (first_ts is None or cstats[1] < first_ts):
                    first_ts = cstats[1]
            has_cm = "chat_media" in tables
            cm_join = "LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'" if has_cm else ""
            sec_sel = "cm.seconds" if has_cm else "NULL"
            for ts, source, from_me, kind, text, seconds in con.execute(
                f"SELECT m.ts, t.source, m.from_me, m.kind, m.text, {sec_sel} FROM chat_messages m"
                f" JOIN chat_threads t ON t.id = m.thread_id {cm_join}"
                f" WHERE m.thread_id IN ({tmarks})"
                f"   AND ((m.kind = 'text' AND m.text IS NOT NULL AND TRIM(text) != '') OR m.kind = 'voice')"
                f" ORDER BY m.ts DESC LIMIT 40",
                own_tids,
            ):
                if ts:
                    is_voice = kind == "voice"
                    secs = int(seconds) if (is_voice and seconds is not None) else None
                    if is_voice:
                        dur = voice.format_duration(secs)
                        voice_label = (
                            t("mensagem de voz · {duration}", duration=dur)
                            if dur
                            else t("mensagem de voz")
                        )
                        body_text = _clip(text, 240) or voice_label
                    else:
                        body_text = _clip(text, 240)
                    item: dict = {
                        "day": data.day(ts), "channel": source, "from_me": bool(from_me),
                        "kind": "voice" if is_voice else "text",
                        "subject": "", "text": body_text, "gmail": None,
                    }
                    if is_voice:
                        item["seconds"] = secs
                    entries.append((ts, item))

    entries.sort(key=lambda r: -r[0])
    # Also guarantee channel diversity when a single chat app dominates recent items:
    # keep newest overall, preserving at least one recent item from each other active channel if space allows.
    items = [item for _, item in entries[:n]]
    if len(entries) > n and n >= 4:
        seen_ch = {x["channel"] for x in items}
        extras = []
        for _, item in entries[n:]:
            if item["channel"] not in seen_ch:
                seen_ch.add(item["channel"])
                extras.append(item)
                if len(extras) >= 2:
                    break
        if extras:
            items = items[: n - len(extras)] + extras
            items.sort(key=lambda x: x["day"] or "", reverse=True)

    return {
        "total": total,
        "first": data.day(first_ts) if first_ts else None,
        "items": items,
        "email_subjects": email_subjects,
        "by_channel": dict(Counter(item["channel"] for _, item in entries)),
    }


def preview(con, pid: int, n: int = 8) -> dict:
    """Full local preview for one person: work/LinkedIn/domains/photo/profiles + shared groups
    + recent email subjects and messages with Gmail links."""
    from .. import dossier

    groups = dossier.shared_groups(con, pid)
    conv = recent_conversations(con, pid, n=n)
    work = person_work(con, pid)
    return {
        **conv,
        **work,
        "n_groups": len(groups),
        "groups": [
            {"source": g["source"], "title": (g["title"] or "").strip(),
             "n_members": g["n_members"], "last": g["last"]}
            for g in groups[:PREVIEW_GROUPS]
        ],
    }
