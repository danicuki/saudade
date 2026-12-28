"""Group chats a campaign's piece may also go to, chosen so the owner is never taken for a spammer.

The owner sometimes posts a piece in a group he is part of (the family group, a group of
friends) instead of writing to each member. This module suggests, for each campaign, at
most `MAX_GROUPS` such groups, only when every one of these holds:

- he is an active participant: he wrote there at least `OWNER_MIN_MESSAGES` times in the
  last `OWNER_WINDOW_DAYS`, so a message from him is normal there;
- the group is alive (a message in the last `ALIVE_DAYS`), has `MIN_MEMBERS` to
  `MAX_MEMBERS` other members, and is a conversation, not a channel: at least
  `MIN_OTHER_SENDERS` other people wrote there in the same window (an announcement group,
  a community's notice board or a group where only admins post shows one voice);
- the piece fits: a good share of the members talked with him about its theme (the same
  person relevance the campaign computed), or, for a piece of his own (`PERSONAL_KINDS`),
  most members are family, friends or close to him today;
- nobody in it is someone he must not reach (`BLOCKING`: "do not contact", a block or mute,
  a past romance): then the group is left out, with the reason;
- he did not post another campaign there in the last `group_fatigue_days` (setting);
- the app is one the user still uses and allows for campaigns (settings `apps_left`,
  `campaign_channels`; Messenger groups follow `apps_left` only).

`max_groups` and `group_fatigue_days` are settings (settings.py); MAX_GROUPS and
GROUP_FATIGUE_DAYS are their defaults.

Groups he is active in but that fail a test are kept, with the reason, in
`campaign_group_left_out` (recomputed on each suggestion).

When he marks a group as sent, its members count as contacted (one `contact_log` entry each,
note "grupo:<key>", so the people's fatigue rules see it), and their own rows in the
campaign that still wait untouched ('sugerido', not edited, not added by him) are skipped
with the note "recebeu pelo grupo <title>" (`campaign_people.via_group`). Undoing the send
removes those log entries and brings the rows back, unless another group he sent covers
them. A row he changed himself is never touched.

Stable key. chat_threads ids are renumbered on every import, so a group is known by
`thread_key`: WhatsApp's group JID (…@g.us), the Facebook thread folder's name (the same
in inbox/, archived_threads/ or message_requests/), a hash of a Signal group's master key
(`sources.signal_group_ref`; the backup's chat ids are only valid inside one file) and the
Telegram chat id; without one of these, the source and the group's title (and without a
title, this import's id, which is not stable). A stored row
whose key no longer exists follows a group of the same source and title, when only one
has it (a Signal group imported before the key changed, a group without an id).

The draft for a group is written by the local model (same path as people's: `:cloud`
refused), short and light, in the language the group writes in, with one link and no
member's name or personal story. Titles and names stay on this machine and on the
owner's page; the command line prints counts only.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict

from . import campaigns as cmp
from . import closeness, db, i18n, settings

GROUP_SOURCES = ("whatsapp", "signal", "telegram", "facebook")   # the apps whose groups the owner may post in
OWNER_WINDOW_DAYS = 182      # "recently": the last six months
OWNER_MIN_MESSAGES = 5       # more than a token: posting there is normal for him
ALIVE_DAYS = 60              # someone wrote there in the last two months
MIN_MEMBERS = 3              # other people; with one or two, personal messages are the right thing
MAX_MEMBERS = 60             # beyond this a group is an audience
MIN_OTHER_SENDERS = 2        # distinct others who wrote in the window: a conversation, not a channel
THEME_SHARE = 0.3            # share of the members who talked with him about the theme ...
THEME_MIN = 2                # ... and at least this many
PERSONAL_SHARE = 0.5         # "most members" are family, friends or close today
PERSONAL_KINDS = ("artigo", "video", "livro", "evento")   # his own pieces: news a family group welcomes
GROUP_FATIGUE_DAYS = 60      # a group does not get another campaign sooner
MAX_GROUPS = 3
CLOSE_CIRCLES = ("proximos", "presentes")   # closeness.CIRCLES that count as close today
CLOSE_REASON = "estão perto de você hoje"   # family, a friend today, or one of CLOSE_CIRCLES
WEEK = 7 * 86400

STATUSES = ("sugerido", "enviado", "pulado")
GROUP_NOTE = cmp.GROUP_NOTE         # + the group's title, on the rows a send covered
LOG_NOTE = "grupo:"                  # + thread_key, on the contact_log entries of a send
APP_LABEL = {"whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram", "facebook": "Messenger"}

# Why a group he is active in was left out (canonical Portuguese strings kept in DB, localized on read).
SILENT = "parado: ninguém escreve há mais de {} dias"
TOO_BIG = "grande demais ({} membros)"
TOO_SMALL = "só {} outra(s) pessoa(s): melhor mensagem individual"
CHANNEL = i18n.N_("quase só uma pessoa escreve: parece grupo de avisos")
HAS_EXCLUDED = "tem alguém aqui que você não quer contatar ({})"
RESTING = "recebeu «{}» há {} dias"
NO_FIT = i18n.N_("o tema não combina com quem está no grupo")
OVER_CAP = f"pelo limite de {MAX_GROUPS} grupos por campanha"

_RE_G_FREQ = re.compile(r"^você escreve aqui com frequência \((\d+) semanas? nos últimos 6 meses\)$")
_RE_G_TIMES = re.compile(r"^você escreveu aqui (\d+) vezes nos últimos 6 meses$")
_RE_G_FAMILY = re.compile(r"^família \((\d+) de (\d+) membros\)$")
_RE_G_CLOSE = re.compile(r"^(\d+) de (\d+) membros estão perto de você hoje$")
_RE_G_THEME = re.compile(r"^(\d+) de (\d+) membros conversaram com você sobre esse tema$")
_RE_G_ALIVE = re.compile(r"^conversa viva: última mensagem há (\d+) dias?$")

_RE_L_SILENT = re.compile(r"^parado: ninguém escreve há mais de (\d+) dias?$")
_RE_L_TOO_BIG = re.compile(r"^grande demais \((\d+) membros?\)$")
_RE_L_TOO_SMALL = re.compile(r"^só (\d+) outra\(s\) pessoa\(s\): melhor mensagem individual$")
_RE_L_EXCLUDED = re.compile(r"^tem alguém aqui que você não quer contatar \((.+)\)$")
_RE_L_RESTING = re.compile(r"^recebeu «(.+)» há (\d+) dias?$")
_RE_L_OVER_CAP = re.compile(r"^pelo limite de (\d+) grupos? por campanha$")


def localize_reason(reason: str) -> str:
    """Translate a canonical stored group reason into the active interface language."""
    if not reason or i18n.current() == i18n.DEFAULT:
        return reason
    if reason == "você escreve aqui toda semana":
        return i18n.t("você escreve aqui toda semana")
    if m := _RE_G_FREQ.match(reason):
        return i18n.tn(
            int(m.group(1)),
            "você escreve aqui com frequência ({n} semana nos últimos 6 meses)",
            "você escreve aqui com frequência ({n} semanas nos últimos 6 meses)",
        )
    if m := _RE_G_TIMES.match(reason):
        return i18n.tn(
            int(m.group(1)),
            "você escreveu aqui {n} vez nos últimos 6 meses",
            "você escreveu aqui {n} vezes nos últimos 6 meses",
        )
    if m := _RE_G_FAMILY.match(reason):
        return i18n.t("família ({k} de {n} membros)", k=m.group(1), n=m.group(2))
    if m := _RE_G_CLOSE.match(reason):
        return i18n.t("{k} de {n} membros estão perto de você hoje", k=m.group(1), n=m.group(2))
    if m := _RE_G_THEME.match(reason):
        return i18n.t("{k} de {n} membros conversaram com você sobre esse tema", k=m.group(1), n=m.group(2))
    if reason == "conversa viva: mensagens hoje":
        return i18n.t("conversa viva: mensagens hoje")
    if m := _RE_G_ALIVE.match(reason):
        return i18n.tn(
            int(m.group(1)),
            "conversa viva: última mensagem há {n} dia",
            "conversa viva: última mensagem há {n} dias",
        )
    return reason


def localize_left_out(reason: str) -> str:
    """Translate a canonical stored group left-out reason into the active interface language."""
    if not reason or i18n.current() == i18n.DEFAULT:
        return reason
    if reason == CHANNEL:
        return i18n.t(CHANNEL)
    if reason == NO_FIT:
        return i18n.t(NO_FIT)
    if m := _RE_L_SILENT.match(reason):
        return i18n.tn(
            int(m.group(1)),
            "parado: ninguém escreve há mais de {n} dia",
            "parado: ninguém escreve há mais de {n} dias",
        )
    if m := _RE_L_TOO_BIG.match(reason):
        return i18n.tn(int(m.group(1)), "grande demais ({n} membro)", "grande demais ({n} membros)")
    if m := _RE_L_TOO_SMALL.match(reason):
        return i18n.tn(
            int(m.group(1)),
            "só {n} outra pessoa: melhor mensagem individual",
            "só {n} outras pessoas: melhor mensagem individual",
        )
    if m := _RE_L_EXCLUDED.match(reason):
        parts = [cmp.localize_left_out(part.strip()) for part in m.group(1).split(",")]
        return i18n.t("tem alguém aqui que você não quer contatar ({reasons})", reasons=", ".join(parts))
    if m := _RE_L_RESTING.match(reason):
        title = i18n.t("outra campanha") if m.group(1) == "outra campanha" else m.group(1)
        return i18n.tn(
            int(m.group(2)),
            "recebeu «{title}» há {n} dia",
            "recebeu «{title}» há {n} dias",
            title=title,
        )
    if m := _RE_L_OVER_CAP.match(reason):
        return i18n.tn(
            int(m.group(1)),
            "pelo limite de {n} grupo por campanha",
            "pelo limite de {n} grupos por campanha",
        )
    return reason


def max_groups() -> int:
    return settings.get("max_groups")


def group_fatigue_days() -> int:
    return settings.get("group_fatigue_days")


def allowed_sources() -> set[str]:
    """The group apps a campaign may suggest: not one the user left (`apps_left`), and, for an
    app that is also a campaign channel, one the user allows (`campaign_channels`)."""
    left, allowed = set(settings.get("apps_left")), set(settings.get("campaign_channels"))
    return {s for s in GROUP_SOURCES if s not in left and (s not in cmp.CHANNELS or s in allowed)}


def blocking_code(code: str | None) -> bool:
    """Whether a neutral exclusion code keeps the whole group out."""
    return code in ("dnc", "past_romance", "blocked")


def blocking(reason) -> bool:
    """Whether a member's exclusion keeps the whole group out: "do not contact", a block or
    mute, a past romance. A company account in a group does not."""
    if isinstance(reason, tuple):
        return blocking_code(reason[0])
    if reason in ("dnc", "past_romance", "blocked"):
        return True
    return bool(reason) and (reason in (cmp.DNC, cmp.PAST_ROMANCE) or reason.startswith(cmp.BLOCKED))


def _blocking_canonical(excl) -> str | None:
    """Canonical Portuguese exclusion label when `excl` blocks a group, else None."""
    if isinstance(excl, tuple):
        return cmp._exclusion_canonical(*excl) if blocking_code(excl[0]) else None
    if isinstance(excl, str) and blocking(excl):
        return excl
    return None


SCHEMA = """
CREATE TABLE IF NOT EXISTS campaign_groups (
    campaign_id INTEGER NOT NULL,
    thread_key TEXT NOT NULL,     -- stable across re-imports (module docstring)
    source TEXT NOT NULL,         -- whatsapp | signal | telegram | facebook
    title TEXT,
    n_members INTEGER,            -- other members, the owner left out
    n_relevant INTEGER,           -- members the piece fits (theme, or family/friends for his own pieces)
    reasons TEXT,                 -- JSON list of short reasons, in Portuguese
    status TEXT NOT NULL DEFAULT 'sugerido',   -- sugerido | enviado | pulado
    draft TEXT,
    updated_at INTEGER,
    score REAL,
    members TEXT,                 -- JSON list of the members' uids when suggested (who a send covers)
    edited INTEGER NOT NULL DEFAULT 0,   -- 1 = the owner wrote the draft: never overwritten
    draft_hash TEXT,
    draft_model TEXT,
    language TEXT,
    sent_at INTEGER,
    note TEXT,                    -- why he skipped it
    PRIMARY KEY (campaign_id, thread_key)
);
-- Groups he is active in that the last suggestion left out, and why (recomputed).
CREATE TABLE IF NOT EXISTS campaign_group_left_out (
    campaign_id INTEGER NOT NULL,
    thread_key TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT,
    n_members INTEGER,
    reason TEXT NOT NULL,
    PRIMARY KEY (campaign_id, thread_key)
);
"""


def ensure_schema(con) -> None:
    cmp.ensure_schema(con)   # campaign_people.via_group
    db.ddl(con, SCHEMA)
    con.commit()


def _title_key(title: str | None) -> str:
    return " ".join((title or "").lower().split())


def thread_key(source: str, ext_id: str | None, title: str | None) -> str:
    """A group's key that survives re-imports (see the module docstring)."""
    ext = (ext_id or "").strip()
    if source == "facebook" and ext:
        return f"facebook:{ext.rsplit('/', 1)[-1]}"
    if source == "signal" and ext.startswith("group:"):
        return f"signal:{ext}"
    if source in ("whatsapp", "telegram") and ext:
        return f"{source}:{ext}"
    if not _title_key(title):   # nothing stable at all: this import's id, rather than one key for every untitled group
        return f"{source}:id:{ext}"
    return f"{source}:title:{_title_key(title)}"


# --- what the archive says about each group ----------------------------------------------

def _owner_identities(con) -> set[int]:
    if not cmp._has(con, "people"):
        return set()
    return {i for (i,) in con.execute("SELECT pi.identity_id FROM person_identities pi"
                                      " JOIN people p ON p.id = pi.person_id WHERE p.is_me = 1")}


def groups(con, now: int | None = None, keys=None) -> dict[str, dict]:
    """Every group chat of `GROUP_SOURCES` (or only those with these `keys`) -> {key:
    {thread_id, key, source, title, last_ts, owner_n, owner_weeks, other_senders,
    identities, people, n_members}}. `people` are the member persons (the owner left out);
    a member identity no person holds still counts in `n_members`. Two threads with one
    key (a group exported twice): the most recent."""
    now = int(now or time.time())
    since = now - OWNER_WINDOW_DAYS * 86400
    marks = ",".join("?" * len(GROUP_SOURCES))
    threads = [(tid, source, title, thread_key(source, ext_id, title)) for tid, source, ext_id, title in con.execute(
        f"SELECT id, source, ext_id, title FROM chat_threads WHERE is_group = 1 AND source IN ({marks})",
        GROUP_SOURCES)]
    if keys is not None:
        keys = set(keys)
        threads = [t for t in threads if t[3] in keys]
    if not threads:
        return {}
    # The thread ids as one JSON parameter: reading writes nothing (no temp table, no transaction).
    ids = json.dumps(sorted(t[0] for t in threads))
    wanted = "(SELECT value FROM json_each(?))"
    stats = {tid: rest for tid, *rest in con.execute(
        f"""SELECT m.thread_id, MAX(m.ts), COALESCE(SUM(m.from_me = 1 AND m.ts >= ?), 0),
              COUNT(DISTINCT CASE WHEN m.from_me = 1 AND m.ts >= ? THEN CAST(m.ts / {WEEK} AS INTEGER) END),
              COUNT(DISTINCT CASE WHEN m.from_me = 0 AND m.ts >= ? THEN m.sender_id END)
            FROM chat_messages m WHERE m.thread_id IN {wanted}
            GROUP BY m.thread_id""", (since, since, since, ids))}
    found: dict[str, dict] = {}
    for tid, source, title, key in threads:
        last_ts, owner_n, owner_weeks, others = stats.get(tid, (0, 0, 0, 0))
        group = {"thread_id": tid, "key": key, "source": source, "title": title, "last_ts": last_ts or 0,
                 "owner_n": owner_n, "owner_weeks": owner_weeks, "other_senders": others}
        if key not in found or group["last_ts"] > found[key]["last_ts"]:
            found[key] = group
    mine = _owner_identities(con)
    members: dict[int, set[int]] = defaultdict(set)
    for tid, iid in con.execute(f"SELECT thread_id, identity_id FROM chat_members WHERE thread_id IN {wanted}", (ids,)):
        if iid not in mine:
            members[tid].add(iid)
    holders: dict[int, set[int]] = defaultdict(set)
    if cmp._has(con, "person_identities"):
        for pid, iid in con.execute(
                "SELECT person_id, identity_id FROM person_identities WHERE identity_id IN (SELECT identity_id"
                f" FROM chat_members WHERE thread_id IN {wanted})", (ids,)):
            holders[iid].add(pid)
    me = {p for (p,) in con.execute("SELECT id FROM people WHERE is_me = 1")} if cmp._has(con, "people") else set()
    for group in found.values():
        idents = members.get(group["thread_id"], set())
        people = set().union(*(holders.get(i, set()) for i in idents)) - me if idents else set()
        group["identities"] = idents
        group["people"] = people
        group["n_members"] = len(people) + sum(1 for i in idents if not holders.get(i))
    return found


def _thread_index(con) -> dict[str, dict]:
    """key -> {key, source, title} of every group chat, from the thread list alone (cheap)."""
    marks = ",".join("?" * len(GROUP_SOURCES))
    return {k: {"key": k, "source": source, "title": title} for source, title, k in (
        (source, title, thread_key(source, ext_id, title)) for source, ext_id, title in con.execute(
            f"SELECT source, ext_id, title FROM chat_threads WHERE is_group = 1 AND source IN ({marks})", GROUP_SOURCES))}


def _structural(group: dict, now: int) -> str | None:
    """Why a group he is active in is no place for a campaign whatever the piece, or None."""
    if group["last_ts"] < now - ALIVE_DAYS * 86400:
        return SILENT.format(ALIVE_DAYS)
    if group["n_members"] > MAX_MEMBERS:
        return TOO_BIG.format(group["n_members"])
    if group["n_members"] < MIN_MEMBERS:
        return TOO_SMALL.format(group["n_members"])
    if group["other_senders"] < min(MIN_OTHER_SENDERS, group["n_members"]):
        return CHANNEL
    return None


def active(group: dict) -> bool:
    return group["owner_n"] >= OWNER_MIN_MESSAGES


def funnel(con, now: int | None = None) -> dict[str, dict[str, int]]:
    """How many group chats pass each test, cumulatively, per source: counts only, to tune
    the thresholds (no titles, no names)."""
    now = int(now or time.time())
    steps = {"grupos": Counter(), "você ativo": Counter(), "vivos": Counter(), "tamanho": Counter(),
             "conversa": Counter()}
    for g in groups(con, now).values():
        steps["grupos"][g["source"]] += 1
        if not active(g):
            continue
        steps["você ativo"][g["source"]] += 1
        why = _structural(g, now)
        if why == SILENT.format(ALIVE_DAYS):
            continue
        steps["vivos"][g["source"]] += 1
        if why and why != CHANNEL:
            continue
        steps["tamanho"][g["source"]] += 1
        if why:
            continue
        steps["conversa"][g["source"]] += 1
    return {step: dict(counts) for step, counts in steps.items()}


# --- choosing groups -------------------------------------------------------------------

def _activity(weeks: int, n: int) -> str:
    share = weeks / (OWNER_WINDOW_DAYS / 7)
    if share >= 0.7:
        return "você escreve aqui toda semana"
    if share >= 0.3:
        return f"você escreve aqui com frequência ({weeks} semanas nos últimos 6 meses)"
    return f"você escreveu aqui {n} vezes nos últimos 6 meses"


def _rekey(con, campaign_id: int | None, found: dict[str, dict]) -> None:
    """Stored rows whose key no longer exists follow the one group of the same source and
    title (a Signal group imported before its key changed, a group without an id)."""
    where, args = ("WHERE campaign_id = ?", (campaign_id,)) if campaign_id is not None else ("", ())
    by_title: dict[tuple[str, str], list[str]] = defaultdict(list)
    for g in found.values():
        by_title[(g["source"], _title_key(g["title"]))].append(g["key"])
    moved = 0
    for cid, key, source, title in con.execute(
            f"SELECT campaign_id, thread_key, source, title FROM campaign_groups {where}", args).fetchall():
        if key in found:
            continue
        match = by_title.get((source, _title_key(title)), [])
        if len(match) == 1 and _title_key(title) and not con.execute(
                "SELECT 1 FROM campaign_groups WHERE campaign_id = ? AND thread_key = ?", (cid, match[0])).fetchone():
            con.execute("UPDATE campaign_groups SET thread_key = ? WHERE campaign_id = ? AND thread_key = ?",
                        (match[0], cid, key))
            con.execute("UPDATE campaign_people SET via_group = ? WHERE campaign_id = ? AND via_group = ?",
                        (match[0], cid, key))
            con.execute("UPDATE contact_log SET note = ? WHERE campaign_id = ? AND note = ?",
                        (LOG_NOTE + match[0], cid, LOG_NOTE + key))
            moved += 1
    if moved:
        con.commit()


def _recent_sends(con, campaign_id: int, now: int) -> tuple[dict, dict]:
    """Other campaigns sent to a group in the last GROUP_FATIGUE_DAYS -> ({key: (ts, title)},
    {(source, title): (ts, title)})."""
    by_key, by_title = {}, {}
    for key, source, gtitle, ts, title in con.execute(
            "SELECT g.thread_key, g.source, g.title, g.sent_at, c.title FROM campaign_groups g"
            " LEFT JOIN campaigns c ON c.id = g.campaign_id WHERE g.status = 'enviado' AND g.campaign_id != ?"
            " AND g.sent_at >= ? ORDER BY g.sent_at", (campaign_id, now - group_fatigue_days() * 86400)):
        by_key[key] = (ts, title)
        if _title_key(gtitle):
            by_title[(source, _title_key(gtitle))] = (ts, title)
    return by_key, by_title


def suggest_groups(con, campaign_id: int, *, relevance: dict[int, float] | None = None, roles=None,
                   excluded: dict[int, str] | None = None, people: dict[int, dict] | None = None,
                   now: int | None = None) -> dict:
    """Fill campaign_groups with at most MAX_GROUPS groups for this campaign (see the module
    docstring), reusing what `campaigns.suggest` computed: the theme relevance of each
    person, their roles, who is excluded, closeness. Rows the owner acted on (sent,
    skipped, a draft of his) stay as they are and count toward the limit. -> counts."""
    ensure_schema(con)
    now = int(now or time.time())
    campaign = cmp._campaign(con, campaign_id)
    kind = campaign["kind"]
    relevance = relevance or {}
    roles = roles if roles is not None else cmp._Roles(con)
    excluded = excluded if excluded is not None else cmp.excluded_people_codes(con, roles=roles)
    people = people if people is not None else cmp._people(con)
    if kind not in PERSONAL_KINDS and kind != "substack":   # reconnecting is one person at a time
        con.execute("DELETE FROM campaign_groups WHERE campaign_id = ? AND status = 'sugerido' AND edited = 0",
                    (campaign_id,))
        con.execute("DELETE FROM campaign_group_left_out WHERE campaign_id = ?", (campaign_id,))
        con.commit()
        return {"picked": 0, "kept": 0, "active": 0, "left_out": {}}
    found = groups(con, now)
    _rekey(con, campaign_id, found)
    kept = {k: s for k, s in con.execute(
        "SELECT thread_key, status FROM campaign_groups WHERE campaign_id = ? AND (status != 'sugerido' OR edited = 1)",
        (campaign_id,))}
    by_key, by_title = _recent_sends(con, campaign_id, now)
    personal_kind = kind in PERSONAL_KINDS

    picked, left = [], []
    considered = 0
    sources = allowed_sources()
    for g in found.values():
        if not active(g) or g["key"] in kept or g["source"] not in sources:
            continue
        considered += 1
        why = _structural(g, now)
        if why is None and (bad := sorted({b for p in g["people"] if (b := _blocking_canonical(excluded.get(p)))})):
            why = HAS_EXCLUDED.format(", ".join(bad))
        if why is None and (sent := by_key.get(g["key"]) or by_title.get((g["source"], _title_key(g["title"])))):
            why = RESTING.format(sent[1] or "outra campanha", max(0, (now - sent[0]) // 86400))
        n = g["n_members"]
        theme = {p for p in g["people"] if relevance.get(p, 0.0) >= cmp.RECONNECT_TOPIC}
        family = {p for p in g["people"] if "familia" in roles.of.get(p, {})}
        close = {p for p in g["people"]
                 if p in family or roles.of.get(p, {}).get("amigo") == "hoje" or (roles.closeness.get(p) or 0) >= 4
                 or closeness.circle(people.get(p, {}).get("today") if people.get(p, {}).get("tied") else None,
                                     people.get(p, {}).get("peak")) in CLOSE_CIRCLES}
        fits_theme = len(theme) >= THEME_MIN and len(theme) >= THEME_SHARE * n
        fits_personal = personal_kind and len(close) >= PERSONAL_SHARE * n
        if why is None and not (fits_theme or fits_personal):
            why = NO_FIT
        if why:
            left.append((g, why))
            continue
        relevant = theme | (close if fits_personal else set())
        reasons = [_activity(g["owner_weeks"], g["owner_n"])]
        if fits_personal and len(family) >= PERSONAL_SHARE * n:
            reasons.append(f"família ({len(family)} de {n} membros)")
        elif fits_personal:
            reasons.append(f"{len(close)} de {n} membros {CLOSE_REASON}")
        if len(theme) >= THEME_MIN:
            reasons.append(f"{len(theme)} de {n} membros conversaram com você sobre esse tema")
        days = max(0, (now - g["last_ts"]) // 86400)
        reasons.append("conversa viva: " + ("mensagens hoje" if days == 0 else
                                            f"última mensagem há {days} dia{'' if days == 1 else 's'}"))
        score = round(len(relevant) * g["owner_weeks"] / (OWNER_WINDOW_DAYS / 7), 4)
        uids = sorted(people[p]["uid"] for p in g["people"] if p in people)
        picked.append((score, g, len(relevant), reasons, uids))

    picked.sort(key=lambda x: (-x[0], x[1]["key"]))
    cap = max_groups()
    room = max(0, cap - sum(1 for s in kept.values() if s != "pulado"))
    for _, g, *_ in picked[room:]:
        left.append((g, f"pelo limite de {cap} grupos por campanha"))
    picked = picked[:room]

    con.commit()
    con.execute("BEGIN IMMEDIATE")
    chosen = {g["key"] for _, g, *_ in picked}
    pending = {k for (k,) in con.execute("SELECT thread_key FROM campaign_groups WHERE campaign_id = ?"
                                         " AND status = 'sugerido' AND edited = 0", (campaign_id,))}
    con.executemany("DELETE FROM campaign_groups WHERE campaign_id = ? AND thread_key = ? AND status = 'sugerido'"
                    " AND edited = 0", [(campaign_id, k) for k in pending - chosen])
    con.executemany(
        "INSERT INTO campaign_groups(campaign_id, thread_key, source, title, n_members, n_relevant, reasons, status,"
        " updated_at, score, members) VALUES (?, ?, ?, ?, ?, ?, ?, 'sugerido', ?, ?, ?)"
        " ON CONFLICT(campaign_id, thread_key) DO UPDATE SET source = excluded.source, title = excluded.title,"
        " n_members = excluded.n_members, n_relevant = excluded.n_relevant, reasons = excluded.reasons,"
        " updated_at = excluded.updated_at, score = excluded.score, members = excluded.members"
        " WHERE campaign_groups.status = 'sugerido' AND campaign_groups.edited = 0",
        [(campaign_id, g["key"], g["source"], g["title"], g["n_members"], n_rel,
          json.dumps(reasons, ensure_ascii=False), now, score, json.dumps(uids))
         for score, g, n_rel, reasons, uids in picked])
    con.execute("DELETE FROM campaign_group_left_out WHERE campaign_id = ?", (campaign_id,))
    con.executemany("INSERT OR REPLACE INTO campaign_group_left_out VALUES (?, ?, ?, ?, ?, ?)",
                    [(campaign_id, g["key"], g["source"], g["title"], g["n_members"], why) for g, why in left])
    con.commit()
    return {"picked": len(picked), "kept": len(kept), "active": considered,
            "left_out": dict(Counter(_reason_kind(localize_left_out(why)) for _, why in left))}


def _reason_kind(why: str) -> str:
    """A left-out reason without its numbers or titles, for counting."""
    return re.sub(r"«[^»]*»", "«…»", re.sub(r"\d+", "N", why.split(" (")[0]))


# --- for the page ------------------------------------------------------------------------

def _members(row_members: str | None) -> list[str]:
    try:
        return [u for u in json.loads(row_members or "[]") if isinstance(u, str)]
    except ValueError:
        return []


def _live_members(con, uids: list[str]) -> dict[str, int]:
    """Member uids as they are now (a merge may have retired one) -> person id."""
    if not cmp._has(con, "people"):
        return {}
    out = {}
    for uid in uids:
        live = cmp._live_uid(con, uid)
        row = con.execute("SELECT id FROM people WHERE uid = ?", (live,)).fetchone()
        if row:
            out[live] = row[0]
    return out


def _current_members(con, key: str, stored: list[str]) -> dict[str, int]:
    """The group's member persons now, when the group is still in the archive; else the
    members it had when it was suggested."""
    found = groups(con, keys=[key]).get(key)
    if found is not None and cmp._has(con, "people"):
        return {uid: pid for pid, uid in con.execute(
            f"SELECT id, uid FROM people WHERE id IN ({','.join('?' * len(found['people']))})",
            sorted(found["people"]))} if found["people"] else {}
    return _live_members(con, stored)


def exclusion(con, key: str, stored: list[str]) -> str | None:
    """Why this group may no longer get the message (someone in it he must not reach), or None."""
    members = _current_members(con, key, stored)
    if not members:
        return None
    codes = cmp.excluded_people_codes(con, only=set(members.values()))
    bad = sorted({cmp.render_exclusion(code, app) for code, app in codes.values() if blocking_code(code)})
    if not bad:
        return None
    return i18n.t("tem alguém aqui que você não quer contatar ({reasons})", reasons=", ".join(bad))


def entries(con, campaign_id: int) -> list[dict]:
    """The campaign's groups for the owner's page: title, app, counts, reasons, draft,
    status, and whether someone in it may no longer be reached. Titles: his eyes only."""
    ensure_schema(con)
    stored = [k for (k,) in con.execute("SELECT thread_key FROM campaign_groups WHERE campaign_id = ?", (campaign_id,))]
    if not stored:
        return []
    index = _thread_index(con)
    if set(stored) - set(index):   # a key that changed: follow the title
        _rekey(con, campaign_id, index)
    rows = con.execute(
        "SELECT thread_key, source, title, n_members, n_relevant, reasons, status, draft, edited, language, note,"
        " sent_at, members, updated_at FROM campaign_groups WHERE campaign_id = ?"
        " ORDER BY CASE status WHEN 'sugerido' THEN 0 WHEN 'enviado' THEN 1 ELSE 2 END, score DESC", (campaign_id,))
    out = []
    for key, source, title, n, n_rel, reasons, status, draft, edited, language, note, sent_at, members, updated in rows:
        excl = exclusion(con, key, _members(members)) if status == "sugerido" else None
        out.append({"key": key, "source": source, "app": APP_LABEL.get(source, source), "title": title,
                    "n_members": n, "n_relevant": n_rel,
                    "reasons": [localize_reason(r) for r in json.loads(reasons or "[]")], "status": status,
                    "draft": draft, "edited": bool(edited), "language": language, "note": cmp.render_note(note),
                    "sent_at": sent_at, "updated_at": updated,
                    "link": None,   # no app opens a group from a link: copy and paste
                    "excluded": excl, "excluded_code": "has_excluded" if excl else None})
    return out


def left_out(con, campaign_id: int) -> list[dict]:
    """Groups he is active in that the last suggestion left out, and why."""
    ensure_schema(con)
    return [{"key": k, "source": s, "app": APP_LABEL.get(s, s), "title": t, "n_members": n,
             "reason": localize_left_out(r)}
            for k, s, t, n, r in con.execute(
                "SELECT thread_key, source, title, n_members, reason FROM campaign_group_left_out"
                " WHERE campaign_id = ? ORDER BY title COLLATE NOCASE", (campaign_id,))]


def member_groups(con, campaign_id: int) -> dict[str, list[dict]]:
    """uid -> the campaign's groups (suggested or sent) the person is in, for the note
    "também no grupo X" on their own card."""
    ensure_schema(con)
    out: dict[str, list[dict]] = defaultdict(list)
    for key, source, title, status, members in con.execute(
            "SELECT thread_key, source, title, status, members FROM campaign_groups WHERE campaign_id = ?"
            " AND status IN ('sugerido', 'enviado') ORDER BY score DESC", (campaign_id,)):
        for uid in _members(members):
            out[cmp._live_uid(con, uid)].append({"key": key, "title": title, "app": APP_LABEL.get(source, source),
                                                 "status": status})
    return dict(out)


# --- what the owner does -------------------------------------------------------------------

def _row(con, campaign_id: int, key: str):
    row = con.execute("SELECT source, title, status, members FROM campaign_groups WHERE campaign_id = ?"
                      " AND thread_key = ?", (campaign_id, key)).fetchone()
    if row is None:
        raise KeyError(f"grupo não está na campanha {campaign_id}")
    return row


def _cover(con, campaign_id: int, key: str, title: str | None, uids, now: int) -> int:
    """Members' own rows still waiting untouched -> skipped with neutral `code:group:<title>`."""
    uids = sorted(set(uids))
    if not uids:
        return 0
    cur = con.execute(
        "UPDATE campaign_people SET status = 'pulado', note = ?, via_group = ?, updated_at = ?"
        f" WHERE campaign_id = ? AND uid IN ({','.join('?' * len(uids))}) AND status = 'sugerido' AND edited = 0"
        " AND included = 0", (cmp.NOTE_GROUP_PREFIX + (title or ""), key, now, campaign_id, *uids))
    return cur.rowcount


def set_status(con, campaign_id: int, key: str, status: str, note: str | None = None) -> dict:
    """sugerido | enviado | pulado. Sent: refused (ValueError) while someone in the group may
    not be reached; each member gets one contact_log entry, and their own rows still
    waiting untouched are skipped as `code:group:<title>`. Leaving 'enviado' undoes both
    (a row another sent group covers stays covered by that one). -> counts."""
    if status not in STATUSES:
        raise ValueError(i18n.t("estado inválido: {status}. Opções: {options}",
                                status=status, options=", ".join(STATUSES)))
    ensure_schema(con)
    source, title, was, stored = _row(con, campaign_id, key)
    now = int(time.time())
    if status == "enviado" and was != "enviado" and (reason := exclusion(con, key, _members(stored))):
        raise ValueError(i18n.t("{reason}: este grupo não pode receber pelo sistema", reason=reason))
    covered = restored = 0
    con.execute("UPDATE campaign_groups SET status = ?, note = CASE WHEN ? = 'pulado' THEN ? END,"
                " sent_at = CASE WHEN ? = 'enviado' THEN COALESCE(sent_at, ?) END, updated_at = ?"
                " WHERE campaign_id = ? AND thread_key = ?",
                (status, status, note, status, now, now, campaign_id, key))
    if status == "enviado" and was != "enviado":
        members = _current_members(con, key, _members(stored))
        con.executemany("INSERT INTO contact_log(uid, ts, channel, campaign_id, note) VALUES (?, ?, ?, ?, ?)",
                        [(uid, now, source, campaign_id, LOG_NOTE + key) for uid in sorted(members)])
        covered = _cover(con, campaign_id, key, title, members, now)
        cmp._remember(con, members)
    elif was == "enviado" and status != "enviado":
        con.execute("DELETE FROM contact_log WHERE campaign_id = ? AND note = ?", (campaign_id, LOG_NOTE + key))
        back = [u for (u,) in con.execute("SELECT uid FROM campaign_people WHERE campaign_id = ? AND via_group = ?"
                                          " AND status = 'pulado'", (campaign_id, key))]
        restored = con.execute("UPDATE campaign_people SET status = 'sugerido', note = NULL, via_group = NULL,"
                               " updated_at = ? WHERE campaign_id = ? AND via_group = ? AND status = 'pulado'",
                               (now, campaign_id, key)).rowcount
        # Someone another sent group of this campaign also reached stays covered by it.
        for other, otitle, members in con.execute(
                "SELECT thread_key, title, members FROM campaign_groups WHERE campaign_id = ? AND status = 'enviado'"
                " AND thread_key != ?", (campaign_id, key)).fetchall():
            restored -= _cover(con, campaign_id, other, otitle, set(back) & set(_members(members)), now)
    con.commit()
    return {"covered": covered, "restored": restored}


def set_draft(con, campaign_id: int, key: str, text: str) -> None:
    """The owner's own text for the group: kept, never redrafted by the model."""
    ensure_schema(con)
    _row(con, campaign_id, key)
    con.execute("UPDATE campaign_groups SET draft = ?, edited = 1, updated_at = ? WHERE campaign_id = ?"
                " AND thread_key = ?", (text, int(time.time()), campaign_id, key))
    con.commit()


# --- the draft, by the local model ---------------------------------------------------------

GROUP_SYSTEM = (
    "Você escreve rascunhos de mensagens que EU (o dono) vou revisar e mandar, eu mesmo, num grupo de conversa "
    "de que participo e onde escrevo sempre. Escreva como o próprio EU, na primeira pessoa, no idioma pedido. "
    "Regras: de 2 a 4 frases curtas, leves, como quem conta uma novidade no grupo; não cite o nome de ninguém, "
    "não conte história pessoal com nenhum membro, não peça que todos leiam, curtam ou compartilhem; nada de "
    "bajulação, de tom de propaganda ou de newsletter, de exclamações em série, de emojis; não assine; não invente "
    "fatos sobre o conteúdo além do que está dito; um único link, exatamente o dado. Responda só com o JSON pedido."
)
GROUP_KIND_TASK = {
    "artigo": "Contar no grupo que escrevi um artigo.",
    "video": "Contar no grupo que fiz um vídeo.",
    "livro": "Contar no grupo sobre um livro que escrevi.",
    "evento": "Convidar o grupo para um evento.",
    "substack": "Contar no grupo que tenho uma newsletter no Substack, para quem quiser assinar pelo link.",
}
GROUP_NATURE = {
    "familia": "É um grupo de família: tom carinhoso e simples.",
    "proximos": "É um grupo de amigos próximos: tom informal.",
    "tema": "É um grupo de pessoas que conversam sobre o assunto do conteúdo: diga numa frase por que pode "
            "interessar ao grupo.",
}

GROUP_SYSTEM_EN = (
    "You write drafts of messages that I (the owner) will review and send myself in a group chat where I participate "
    "and write regularly. Write as me, in the first person, in the requested language. "
    "Rules: 2 to 4 short, light sentences, as someone sharing news with the group; do not mention anyone's name, "
    "do not tell a personal story about any member, do not ask everyone to read, like or share; no flattery, no "
    "promotional or newsletter tone, no strings of exclamation marks, no emojis; do not sign; do not invent facts "
    "about the piece beyond what is given; one single link, exactly as given. Respond only with the requested JSON."
)
GROUP_KIND_TASK_EN = {
    "artigo": "Tell the group I wrote an article.",
    "video": "Tell the group I made a video.",
    "livro": "Tell the group about a book I wrote.",
    "evento": "Invite the group to an event.",
    "substack": "Tell the group I have a Substack newsletter, for anyone who wants to subscribe via the link.",
}
GROUP_NATURE_EN = {
    "familia": "It is a family group: warm and simple tone.",
    "proximos": "It is a group of close friends: casual tone.",
    "tema": "It is a group of people who talk about this topic: say in one sentence why it might interest the group.",
}


def _thread_texts(con, key: str, limit: int = 200) -> list[str]:
    found = groups(con, keys=[key]).get(key)
    if found is None:
        return []
    return [text for (text,) in con.execute("SELECT text FROM chat_messages WHERE thread_id = ? AND text IS NOT NULL"
                                            " ORDER BY ts DESC LIMIT ?", (found["thread_id"], limit))]


def _member_names(con, uids: list[str]) -> set[str]:
    """First names of the members, to check the draft names nobody (never printed)."""
    names = set()
    for pid in _live_members(con, uids).values():
        row = con.execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()
        if row and row[0] and len(first := row[0].split()[0].strip("\"'").lower()) >= 3:
            names.add(first)
    return names


def _group_language(con, key: str, campaign: dict, members_uids: list[str] | None = None) -> str:
    """The language a group writes in: detected from its recent messages (using languages.WORDS),
    else majority of its members in `person_language`, else the piece's or owner's language."""
    if lang := cmp.detect_language(" ".join(_thread_texts(con, key))):
        return lang
    if members_uids:
        from . import languages

        tally: Counter[str] = Counter()
        for pid in _live_members(con, members_uids).values():
            known = languages.of_person(con, pid)
            if known and known["lang"] in cmp.LANGUAGE_NAME:
                tally[known["lang"]] += 1
        if tally:
            top, count = tally.most_common(1)[0]
            if count >= max(2, sum(tally.values()) / 2):
                return top
    return campaign["language"] or settings.get("language")


def _draft_input_full(con, campaign: dict, key: str, reasons: list[str],
                      members_uids: list[str] | None = None) -> tuple[str, str, str, str | None, dict | None]:
    """-> (system, prompt, language, link, fallback). Only the piece and the kind of group go in:
    no member's name, no message from the group."""
    requested = _group_language(con, key, campaign, members_uids)
    language, fallback_from = cmp.draft_language(requested)
    fallback = {"requested": fallback_from, "used": language} if fallback_from else None
    version, link = cmp._link_for(campaign, language)
    nature = ("familia" if any(r.startswith("família") for r in reasons)
              else "proximos" if any(CLOSE_REASON in r for r in reasons) else "tema")
    if language == "pt":
        lines = [f"TAREFA: {GROUP_KIND_TASK.get(campaign['kind'], GROUP_KIND_TASK['artigo'])}",
                 f"Título: {version['title']}"]
        if link:
            lines.append(f"Link (copie exatamente): {link}")
        if campaign["body"]:
            lines.append("Do que se trata: " + " ".join(campaign["body"].split())[:1200])
        prompt = "\n".join([*lines, "", f"COMO ESCREVER: {GROUP_NATURE[nature]}",
                            f"Idioma da mensagem: {cmp.LANGUAGE_NAME.get(language, language)} (o idioma do grupo).", "",
                            "Devolva o JSON: assunto (deixe vazio) e mensagem (de 2 a 4 frases)."])
        return GROUP_SYSTEM, prompt, language, link, fallback

    lines = [f"TASK: {GROUP_KIND_TASK_EN.get(campaign['kind'], GROUP_KIND_TASK_EN['artigo'])}",
             f"Title: {version['title']}"]
    if link:
        lines.append(f"Link (copy exactly): {link}")
    if campaign["body"]:
        lines.append("What it is about: " + " ".join(campaign["body"].split())[:1200])
    lang_label = cmp.LANGUAGE_NAME_EN.get(language, language)
    lang_line = (f"Message language: {lang_label} (the group's language)."
                 + (f" Write the message in {lang_label}." if language != "en" else ""))
    prompt = "\n".join([*lines, "", f"HOW TO WRITE: {GROUP_NATURE_EN[nature]}", lang_line, "",
                        "Return the JSON: assunto (leave empty) and mensagem (2 to 4 sentences)."])
    return GROUP_SYSTEM_EN, prompt, language, link, fallback


def _draft_input(con, campaign: dict, key: str, reasons: list[str]) -> tuple[str, str, str, str | None]:
    """-> (system, prompt, language, link). The language is the one the group writes in (its
    recent messages), else the piece's; only the piece and the kind of group go in: no
    member's name, no message from the group."""
    system, prompt, language, link, _ = _draft_input_full(con, campaign, key, reasons)
    return system, prompt, language, link


def _problem(message: str, names: set[str], language: str = "pt") -> str | None:
    flat = message.lower()
    if bad := next((w for w in cmp._FORBIDDEN if w in flat), None):
        return f"usou uma fórmula proibida ('{bad}')" if language == "pt" else f"used a forbidden phrase ('{bad}')"
    if cmp._EMOJI.search(message):
        return "usou emojis" if language == "pt" else "used emojis"
    if names & set(re.findall(r"[a-zà-ÿ]+", flat)):
        return "citou o nome de alguém do grupo" if language == "pt" else "named someone in the group"
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", message.strip()) if len(s) > 2]
    if len(sentences) > 5 or len(message) > 700:
        return "ficou longa demais (máximo 4 frases)" if language == "pt" else "was too long (at most 4 sentences)"
    if not sentences:
        return "ficou vazia" if language == "pt" else "was empty"
    return None


def draft_with_info(con, campaign_id: int, key: str, model: str = cmp.DRAFT_MODEL) -> tuple[str, dict | None]:
    """Like `draft`, also returning `{"requested", "used"}` when the group's language fell back
    to a safe language (else None)."""
    ensure_schema(con)
    campaign = cmp._campaign(con, campaign_id)
    row = con.execute("SELECT status, reasons, members FROM campaign_groups WHERE campaign_id = ? AND thread_key = ?",
                      (campaign_id, key)).fetchone()
    if row is None:
        raise KeyError(f"grupo não está na campanha {campaign_id}")
    if row[0] != "sugerido":
        raise ValueError(i18n.t("só grupos ainda sugeridos ganham rascunho"))
    member_uids = _members(row[2])
    if reason := exclusion(con, key, member_uids):
        raise ValueError(i18n.t("{reason}: este grupo não pode receber pelo sistema", reason=reason))
    system, prompt, language, link, fallback = _draft_input_full(
        con, campaign, key, json.loads(row[1] or "[]"), member_uids
    )
    from . import ollama

    names = _member_names(con, member_uids)
    with ollama.logged_step("campanha: rascunhos", con):
        answer = cmp._generate(model, system, prompt)   # refuses a model that runs off this machine
        message = (answer.get("mensagem") or "").strip().strip('"')
        if problem := _problem(message, names, language):
            retry = (f"{prompt}\n\nATENÇÃO: reescreva; a versão anterior {problem}." if language == "pt"
                     else f"{prompt}\n\nWARNING: rewrite; the previous version {problem}.")
            answer = cmp._generate(model, system, retry, 0.7)
            message = (answer.get("mensagem") or "").strip().strip('"')
    message = cmp._with_link(message, link, campaign)
    digest = cmp._digest(model, system, prompt, language)
    con.execute("UPDATE campaign_groups SET draft = ?, language = ?, draft_hash = ?, draft_model = ?, edited = 0,"
                " updated_at = ? WHERE campaign_id = ? AND thread_key = ? AND status = 'sugerido'"
                " AND (edited = 0 OR TRIM(COALESCE(draft, '')) = '')",
                (message, language, digest, model, int(time.time()), campaign_id, key))
    con.commit()
    stored = con.execute("SELECT draft FROM campaign_groups WHERE campaign_id = ? AND thread_key = ?",
                         (campaign_id, key)).fetchone()
    return ((stored[0] if stored else None) or ""), fallback


def draft(con, campaign_id: int, key: str, model: str = cmp.DRAFT_MODEL) -> str:
    """Write the group's draft with the local model and store it, unless the owner wrote his
    own meanwhile (his stays and is returned). Only for a group still suggested whose
    members may all be reached (ValueError otherwise)."""
    message, _ = draft_with_info(con, campaign_id, key, model)
    return message


def draft_all(con, campaign_id: int, model: str = cmp.DRAFT_MODEL) -> dict:
    """Draft every suggested group without a draft of its own (the owner's are never touched)."""
    ensure_schema(con)
    from . import ollama

    done = skipped = failed = 0
    fallbacks: Counter[tuple[str, str]] = Counter()
    with ollama.logged_step("campanha: rascunhos", con, lazy=True):
        for (key,) in con.execute("SELECT thread_key FROM campaign_groups WHERE campaign_id = ? AND status = 'sugerido'"
                                  " AND edited = 0 AND draft IS NULL", (campaign_id,)).fetchall():
            try:
                _, fallback = draft_with_info(con, campaign_id, key, model)
                if fallback:
                    fallbacks[(fallback["requested"], fallback["used"])] += 1
                done += 1
            except SystemExit:
                raise
            except ValueError:
                skipped += 1
            except Exception:
                failed += 1
    out: dict = {"done": done, "skipped": skipped, "failed": failed}
    if fallbacks:
        out["language_fallbacks"] = [
            {"requested": req, "used": used, "n": n} for (req, used), n in sorted(fallbacks.items())
        ]
    return out
