"""People who match a question: "the e-mails of everyone I wrote more than 3 messages to and who
wrote me more than 3", "the 200 people closest to me today who speak Portuguese", "who is the
most important person in my life". One fixed tool for Ask (`find`) over typed filters,
never SQL from a model; a reading of such questions by rules (`parse`); and the typed filters a
local model's plan may carry (`from_plan`, used by memoria's planner), checked and clamped like
any other input (`normalize`).

What counts (the stream closeness and the dossier read, `interactions`):

- sent: messages the owner wrote to the person; received: messages the person wrote to him.
  Personal e-mail (his to five people or fewer, theirs when not bulk) and one-to-one chats of
  every messenger. Calls and group chats are not messages here.
- channel "todos" (the default) counts e-mail and chats together. A question that wants
  e-mails as the answer ("uma lista de 100 e-mails de pessoas que...") still counts every
  channel: only a count of e-mails ("mandei mais de 3 e-mails") or "por e-mail" narrows it.
- "mais de 3" is at least 4, "pelo menos 3" at least 3, "menos de 3" at most 2, "no máximo 3"
  at most 3; "trocamos mais de 10" is the sum of both sides, "em cada sentido" each side. A
  verb with no number ("quem me escreveu hoje", "a quem escrevi ontem") is at least 1.
- a period counts only the messages in it. A period or a channel with no count at all ("as
  pessoas de 2025", "as pessoas do WhatsApp") means at least one message there (`find` adds
  it, whoever wrote the filters, and says it).
- the last and the first contact (`last_before`, `last_after`, `first_after`, `first_before`)
  are of any kind, calls too, on the asked channel (any, by default): "com quem não falo há
  mais de 1 ano", "com quem falei nos últimos 30 dias", "quem conheci em 2015".
- language: the main language of the exchange with each person (table `person_language`,
  computed elsewhere); `exclude_language` keeps only people whose known language is another.
  When the table is missing the filter is reported as "missing", never dropped in silence.
- org: people at an organisation, as the Companies screen links them: the same organisation
  e-mail domain (webmail never counts), the organisation on their card, or the domains of an
  organisation of that name.
- role: the one rule (tags.effective_roles); `exclude_role` keeps the people without it
  ("quem não é da família").
- order: `proximidade` (closeness today, the default), `volume` (messages in the period, both
  sides), `recebidas` / `enviadas` (one side: "quem mais me escreve", "a quem mais escrevo"),
  `menos` (the fewest messages first), `recente` (last contact), `antigo` (first contact), `nome`.
- the e-mail shown is `deliverability.best_email`, the one campaigns write to: the best
  verdict, then the most recent mail; never a dead one. `has_email` keeps only people with one.
- never organisations (PERSON_ONLY, kinds.py), the owner, or mailing lists (not people at
  all). Whoever must not be contacted (`campaigns.excluded_people`: the owner's mark, a block
  or mute, a past romance by the setting) is listed and flagged, never silently dropped.

Reading a question (`parse`): each rule blanks the words it used; what is left and is not a
filler word is `unused`, and numbers no rule placed are `leftover`. Neither is ever dropped in
silence: memoria asks the local model for a plan, and says "Não usei: ..." for what nobody
could use ("mais" and "menos" are no filler: left over, they are an order nobody read). Words
are read accent-free and lowercase, with "vc", "q", "pra", "msg", "ql" and light typos of the
key words ("portuges", "proxmas", "pesoa") mended first, never a word into its own plural
("último" stays "último", so "no último ano" is the last 12 months). Readings the rules are
unsure of are listed in `weak` (a bare "hoje" read as a period, "há muito tempo"): the model
may replace or drop those, never the others. "hoje" with no count and no messaging verb ("as
pessoas mais próximas de mim hoje") is closeness today, not a period. `spans` keeps the
owner's words behind each reading, so what is dropped or not answered is said in them.

The answer names people: it is for the owner's own page and terminal.
"""

from __future__ import annotations

import contextlib
import difflib
import json
import re
import unicodedata
from datetime import date, datetime, timezone

from . import closeness, i18n, interactions, kinds, lexicon, settings, surface
from .closeness import circle
from .i18n import N_, NX_, fmt_num, label, msg, msgn, render, t, tn

MAX_LIMIT = 500
DEFAULT_LIMIT = 100
MAX_COUNT = 10_000_000
SINGULAR_CONTEXT = 5        # "a pessoa mais próxima": the one, and a few after it as context
ORDERS = ("proximidade", "volume", "recebidas", "enviadas", "menos", "recente", "antigo", "nome")
VOLUME_ORDERS = ("volume", "recebidas", "enviadas", "menos")     # by the messages counted
MESSENGERS = ("whatsapp", "signal", "telegram", "linkedin", "facebook", "twitter", "instagram")
MESSENGER_SAY = {"whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram", "linkedin": "LinkedIn",
                 "facebook": "Facebook", "twitter": "Twitter", "instagram": "Instagram"}
CHANNELS = ("todos", "email", "conversas", *MESSENGERS)
ROLES = ("familia", "amigo", "romance", "socio", "equipe", "colega", "academico", "negocios", "prestador", "conhecido")
# The main language of the exchange with each person (table `person_language`, languages.py).
LANGUAGES = ("pt", "en", "it", "es", "fr", "de")
GENDERS = ("f", "m", "none")
PLACE_SURES = ("sure", "likely")
COUNT_KEYS = ("min_sent", "max_sent", "min_received", "max_received", "min_total", "max_total")
TS_KEYS = ("start", "end", "last_before", "last_after", "first_after", "first_before")
DEFAULTS = {**{k: None for k in COUNT_KEYS}, "channel": "todos", "calls": False, "since_year": None, "until_year": None,
            "start": None, "end": None, "circle": None, "named_circle": None, "role": None, "exclude_role": None,
            "language": None, "exclude_language": None, "gender": None, "country": None, "city": None,
            "place_sure": None, "last_before": None, "last_after": None,
            "first_after": None,
            "first_before": None, "org": None, "place": None, "title": None, "birthday_from": None, "birthday_to": None,
            "has_email": False, "limit": DEFAULT_LIMIT, "order": "proximidade", "direction": None,
            "emails": None, "exclude_emails": None, "mentions": None, "subject_circles": False}
# Filters gathered as the rules and the planner name them ("read"): a group is read, or
# replaced by the model, as a whole.
GROUPS = {**{k: (k,) for k in COUNT_KEYS},
          "period": ("start", "end", "since_year", "until_year", "period_label", "period_label_en", "period_msg"),
          "last": ("last_before", "last_after"), "first": ("first_after", "first_before"),
          "language": ("language",), "exclude_language": ("exclude_language",), "gender": ("gender",),
          "country": ("country",), "city": ("city",), "place_sure": ("place_sure",),
          "channel": ("channel",),
          "calls": ("calls",), "circle": ("circle",), "named_circle": ("named_circle",),
          "role": ("role",), "exclude_role": ("exclude_role",), "has_email": ("has_email",),
          "limit": ("limit",), "order": ("order", "direction"), "org": ("org",), "place": ("place",),
          "title": ("title",), "emails": ("emails",), "exclude_emails": ("exclude_emails",),
          "mentions": ("mentions", "subject_circles"),
          "birthday": ("birthday_from", "birthday_to", "birthday_label", "birthday_label_en", "birthday_msg",
                       "birthday_month")}
# What narrows who is listed (a count, a period, a language...), as opposed to how the list is
# shown (order, limit, e-mails): a list with none of these is a list of everyone.
NARROWING = (*COUNT_KEYS, "period", "last", "first", "language", "exclude_language", "gender",
             "country", "city", "place_sure", "circle", "named_circle",
             "role", "exclude_role", "org", "place", "title", "birthday", "channel", "calls", "emails",
             "exclude_emails", "mentions")


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _plain(text: str | None) -> str:
    """Accent-free lowercase, as FTS5 sees words. Called on whole conversations: the accents are
    removed one kind at a time, not letter by letter in Python."""
    text = text or ""
    if not text.isascii():
        text = unicodedata.normalize("NFKD", text)
        for mark in [c for c in set(text) if unicodedata.combining(c)]:
            text = text.replace(mark, "")
    return text.lower()


def _int(value, low: int, high: int) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int):
        return None
    return max(low, min(high, value))


def _org_text(value) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(re.sub(r"[^\w&.\- ]", " ", value).split())[:60]
    return text if re.search(r"[^\W_]{2,}", text) else None


def _country_filter(value) -> str | list[str] | None:
    """One or more ISO-2 uppercase country codes (`'BR'`, `'PT'`) or `'none'` (no known place)."""
    from . import places

    items = [value] if isinstance(value, str) else list(value) if isinstance(value, (list, tuple)) else []
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if not s:
            continue
        code: str | None = None
        if s.lower() == "none":
            code = "none"
        elif len(s) == 2 and s.isascii() and s.isalpha():
            up = s.upper()
            if up in places._index().countries:
                code = up
        else:
            pl = places.resolve(s, allow_iso2=False)
            if pl is not None and pl.city is None and pl.region is None:
                code = pl.country
        if code and code not in out:
            out.append(code)
    if not out:
        return None
    return out[0] if len(out) == 1 else out


def _city_filter(value) -> str | None:
    """Clean city name filter (`'Lisbon'`, `'Lisboa'`, `'São Paulo'`, or `'none'`)."""
    if not isinstance(value, str):
        return None
    text = " ".join(re.sub(r"[^\w&.\-'/ ]", " ", value).split())[:80]
    if not text:
        return None
    if text.lower() == "none":
        return "none"
    return text if re.search(r"[^\W_]{2,}", text) else None


ADDRESS = re.compile(r"[\w.%+'-]+@[\w-]+(?:\.[\w-]+)+")
MAX_ADDRESSES = 5000


def _addresses(value) -> list[str] | None:
    """A list of e-mail addresses the owner pasted, lowercased, each once, in order."""
    if not isinstance(value, (list, tuple)):
        return None
    seen = dict.fromkeys(v.strip().lower() for v in value if isinstance(v, str) and ADDRESS.fullmatch(v.strip()))
    return list(seen)[:MAX_ADDRESSES] or None


def holders(con, addresses: list[str]) -> set[int]:
    """The people who hold any of these e-mail addresses."""
    out: set[int] = set()
    for i in range(0, len(addresses), 500):
        chunk = addresses[i:i + 500]
        out |= {r[0] for r in con.execute(
            "SELECT pi.person_id FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            f" WHERE i.kind = 'email' AND lower(i.value) IN ({','.join('?' * len(chunk))})", chunk)}
    return out


def mentioners(con, terms: list[str]) -> dict[int, int]:
    """{person_id: how many messages} of the conversations with the owner where every term
    appears, accents and case aside: personal e-mail either way, one-to-one chats either way,
    and what the person wrote in a group. A mention, not a fact about the person."""
    from .interactions import EMAIL_HITS, chat_pairs

    con.create_function("plain_text", 1, _plain, deterministic=True)
    # LIKE (fast, in C) with every letter an accent could sit on left open, then the exact test.
    rough = ["%" + re.sub(r"[aeiouc]", "_", term) + "%" for term in terms]
    exact = ["%" + term + "%" for term in terms]

    def where(col: str) -> tuple[str, list]:
        sql = " AND ".join(f"{col} LIKE ? AND plain_text({col}) LIKE ?" for _ in terms)
        return sql, [a for pair in zip(rough, exact) for a in pair]

    out: dict[int, int] = {}

    def add(sql: str, args: list) -> None:
        for pid, n in con.execute(sql, args):
            out[pid] = out.get(pid, 0) + n

    if all(_has(con, name) for name in ("messages", "message_addresses", "message_flags", "person_identities")):
        body, b_args = where("(COALESCE(m.subject, '') || ' ' || COALESCE(m.body_new, ''))")
        add(f"SELECT h.person_id, COUNT(*) FROM ({EMAIL_HITS}) h JOIN messages m ON m.id = h.message_id"
            f" WHERE {body} GROUP BY h.person_id", b_args)
    if _has(con, "chat_messages") and _has(con, "chat_threads"):
        text, t_args = where("cm.text")
        add(f"SELECT pr.person_id, COUNT(*) FROM ({chat_pairs(con)}) pr JOIN chat_messages cm"
            f" ON cm.thread_id = pr.thread_id WHERE {text} GROUP BY pr.person_id", t_args)
        add("SELECT pi.person_id, COUNT(*) FROM chat_messages cm JOIN chat_threads t ON t.id = cm.thread_id"
            " AND t.is_group = 1 JOIN person_identities pi ON pi.identity_id = cm.sender_id"
            f" WHERE cm.from_me = 0 AND {text} GROUP BY pi.person_id", t_args)
    return out


def subject_circles(con, terms: list[str]) -> tuple[set[int], int]:
    """The members of the circles whose shown name carries every term (a group, list or
    domain about the subject: "Vipassana BR", "Dhamma Sul") -> (person ids, how many circles)."""
    if not (_has(con, "circles") and _has(con, "circle_members")):
        return set(), 0
    shown = " LEFT JOIN circle_overrides o ON o.key = c.key WHERE COALESCE(o.hidden, 0) = 0" if _has(con, "circle_overrides") else ""
    keys = [cid for cid, name in con.execute(f"SELECT c.id, COALESCE(c.name, c.auto_name) FROM circles c{shown}")
            if all(term in _plain(name) for term in terms)]
    return _core_members(con, keys), len(keys)


# A member of a circle as the person they are now: by uid, since `contacts people` renumbers the
# people and the circles are only built again later. `m` is circle_members, `p` people.
MEMBER_NOW = "JOIN people p ON (m.uid IS NOT NULL AND p.uid = m.uid) OR (m.uid IS NULL AND p.id = m.person_id)"


def _core_members(con, circle_ids: list[int]) -> set[int]:
    """The core members of these circles, as they are now."""
    if not circle_ids:
        return set()
    return {r[0] for r in con.execute(
        f"SELECT DISTINCT p.id FROM circle_members m {MEMBER_NOW}"
        f" WHERE m.circle_id IN ({','.join('?' * len(circle_ids))}) AND m.core = 1", circle_ids)}


def _month_day(value) -> str | None:
    """'MM-DD' when it is a day of the year (29 February too), else None."""
    if not isinstance(value, str) or not re.fullmatch(r"\d\d-\d\d", value.strip()):
        return None
    try:
        date(2000, int(value[:2]), int(value[3:5]))
    except ValueError:
        return None
    return value.strip()


def _as_list(value) -> list[str]:
    if not value:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _multi(value, allowed: tuple[str, ...]) -> str | list[str] | None:
    """One allowed code or a list of distinct allowed codes (single value stays a string)."""
    items = [value] if isinstance(value, str) else list(value) if isinstance(value, (list, tuple)) else []
    out: list[str] = []
    for item in items:
        if isinstance(item, str) and item in allowed and item not in out:
            out.append(item)
    if not out:
        return None
    return out[0] if len(out) == 1 else out


def approx_range(n: int) -> tuple[int, int]:
    """Sensible range for an approximate count: 'umas 5 vezes' -> (3, 7), 'about 20' -> (15, 25)."""
    if n <= 1:
        return 1, 2
    margin = max(1, int(n * 0.25 + 0.75))
    return max(1, n - margin), n + margin


def _clean_comparators(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    out = {}
    for side in ("sent", "received", "total"):
        val = raw.get(side)
        if val in ("gt", "ge", "lt", "le", "eq"):
            out[side] = val
        elif isinstance(val, (list, tuple)) and len(val) == 2 and val[0] == "approx":
            n = _int(val[1], 1, MAX_COUNT)
            if n is not None:
                out[side] = ["approx", n]
    return out


def normalize(raw: dict | None) -> dict:
    """Typed, bounded filters from anything (the rules, the model, a route): unknown keys and
    wrong types are dropped, numbers clamped, the limit kept between 1 and MAX_LIMIT."""
    raw = raw or {}
    out = dict(DEFAULTS)
    for key in COUNT_KEYS:
        out[key] = _int(raw.get(key), 0, MAX_COUNT)
        if key.startswith("min_") and out[key] == 0:
            out[key] = None         # "at least 0" filters nothing
    for key in ("since_year", "until_year"):
        out[key] = _int(raw.get(key), 1970, 2100)
    for key in TS_KEYS:
        out[key] = _int(raw.get(key), 0, 2 ** 40)
    if raw.get("channel") in CHANNELS:
        out["channel"] = raw["channel"]
    out["calls"] = raw.get("calls") is True
    if raw.get("circle") in closeness.CIRCLE_KEYS:
        out["circle"] = raw["circle"]
    out["named_circle"] = _org_text(raw.get("named_circle"))
    for key in ("role", "exclude_role"):
        out[key] = _multi(raw.get(key), ROLES)
    if out["role"] and out["exclude_role"]:
        kept = [r for r in _as_list(out["exclude_role"]) if r not in _as_list(out["role"])]
        out["exclude_role"] = kept[0] if len(kept) == 1 else (kept or None)
    for key in ("language", "exclude_language"):
        out[key] = _multi(raw.get(key), LANGUAGES)
    if out["language"] and out["exclude_language"]:
        kept = [c for c in _as_list(out["exclude_language"]) if c not in _as_list(out["language"])]
        out["exclude_language"] = kept[0] if len(kept) == 1 else (kept or None)
    out["gender"] = _multi(raw.get("gender"), GENDERS)
    out["country"] = _country_filter(raw.get("country"))
    out["city"] = _city_filter(raw.get("city"))
    out["place_sure"] = raw.get("place_sure") if raw.get("place_sure") in PLACE_SURES else None
    out["org"] = _org_text(raw.get("org"))
    out["place"] = _org_text(raw.get("place"))
    out["title"] = _org_text(raw.get("title"))
    for key in ("emails", "exclude_emails"):
        out[key] = _addresses(raw.get(key))
    words = raw.get("mentions")
    if isinstance(words, str):
        words = [words]
    if isinstance(words, (list, tuple)):
        kept = list(dict.fromkeys(w for w in (_plain(str(x)).strip() for x in words) if 3 <= len(w) <= 40
                                  and re.fullmatch(r"[\w -]+", w)))[:5]
        out["mentions"] = kept or None
    out["subject_circles"] = bool(out["mentions"]) and raw.get("subject_circles") is not False
    for key in ("birthday_from", "birthday_to"):
        out[key] = _month_day(raw.get(key))
    if not (out["birthday_from"] and out["birthday_to"]):
        out["birthday_from"] = out["birthday_to"] = None
    for key in ("birthday_label", "birthday_label_en"):
        if out["birthday_from"] and isinstance(raw.get(key), str):
            out[key] = raw[key][:80]
    if out["birthday_from"] and isinstance(raw.get("birthday_msg"), dict) and "k" in raw["birthday_msg"]:
        out["birthday_msg"] = raw["birthday_msg"]
    if out["birthday_from"] and isinstance(raw.get("birthday_month"), int) and 1 <= raw["birthday_month"] <= 12:
        out["birthday_month"] = raw["birthday_month"]
    out["has_email"] = raw.get("has_email") is True
    out["limit"] = _int(raw.get("limit"), 1, MAX_LIMIT) or DEFAULT_LIMIT
    if raw.get("order") in ORDERS:
        out["order"] = raw["order"]
    if raw.get("direction") in ("in", "out"):
        out["direction"] = raw["direction"]
    for key in ("period_label", "period_label_en"):
        if isinstance(raw.get(key), str):
            out[key] = raw[key][:80]
    if isinstance(raw.get("period_msg"), dict) and "k" in raw["period_msg"]:
        out["period_msg"] = raw["period_msg"]
    comps = _clean_comparators(raw.get("comparators"))
    if comps:
        out["comparators"] = comps
    return out


def narrowed(f: dict) -> bool:
    """Whether the filters narrow who is listed at all (see NARROWING)."""
    for group in NARROWING:
        for key in GROUPS[group]:
            if key in DEFAULTS and f.get(key) != DEFAULTS[key]:
                return True
    return False


def _span(f: dict) -> tuple[int | None, int | None]:
    """The period in epoch seconds, end exclusive; (None, None) for all time."""
    start, end = f.get("start"), f.get("end")
    if f.get("since_year"):
        year_start = int(datetime(f["since_year"], 1, 1, tzinfo=timezone.utc).timestamp())
        start = max(start or 0, year_start)
    if f.get("until_year"):
        year_end = int(datetime(f["until_year"] + 1, 1, 1, tzinfo=timezone.utc).timestamp())
        end = min(end, year_end) if end else year_end
    return start, end


def gender_sql(value: str | list[str] | tuple[str, ...], alias: str = "p") -> tuple[str, list[str]]:
    """SQL condition and bound parameters for `gender` (`'f'`, `'m'`, `'none'`, or a list of them)
    over `person_gender`."""
    codes = [g for g in _as_list(value) if g in GENDERS]
    if not codes:
        return "0", []
    known = [g for g in codes if g in ("f", "m")]
    parts: list[str] = []
    args: list[str] = []
    if known:
        parts.append(f"{alias}.id IN (SELECT person_id FROM person_gender WHERE gender IN ({','.join('?' * len(known))}))")
        args.extend(known)
    if "none" in codes:
        parts.append(f"{alias}.id NOT IN (SELECT person_id FROM person_gender)")
    return ("(" + " OR ".join(parts) + ")" if len(parts) > 1 else parts[0]), args


def place_filter_sql(
    con,
    *,
    country=None,
    city: str | None = None,
    place_sure: str | None = None,
    alias: str = "p",
) -> tuple[str, list]:
    """SQL condition and bound parameters for `(country, city, place_sure)` over `person_place`."""
    from . import places

    norm_country = _country_filter(country) if country else None
    norm_city = _city_filter(city) if city else None
    norm_sure = place_sure if place_sure in PLACE_SURES else None

    if country and norm_country is None:
        return "0", []
    if city and norm_city is None:
        return "0", []
    if place_sure and norm_sure is None:
        return "0", []
    if not (norm_country or norm_city or norm_sure):
        return "1", []
    if not _has(con, "person_place"):
        return "0", []

    codes = _as_list(norm_country)
    want_none = "none" in codes
    iso_codes = [c for c in codes if c != "none"]

    # Someone with no row in `person_place` cannot simultaneously match a city or confidence tier.
    if want_none and not iso_codes and (norm_city or norm_sure):
        return "0", []

    branches: list[str] = []
    args: list = []

    if iso_codes or norm_city or norm_sure:
        sub: list[str] = []
        sub_args: list = []
        if iso_codes:
            sub.append(f"country IN ({','.join('?' * len(iso_codes))})")
            sub_args.extend(iso_codes)
        if norm_city == "none":
            sub.append("(city IS NULL OR city = '')")
        elif norm_city:
            cc_hint = iso_codes[0] if len(iso_codes) == 1 else None
            canon_set = set(places.canonical_cities_for(norm_city, cc_hint))
            want_plain = _plain(norm_city)
            canon_plains = {_plain(c) for c in canon_set} | {want_plain}
            db_cities = [
                r[0]
                for r in con.execute("SELECT DISTINCT city FROM person_place WHERE city IS NOT NULL AND city != ''")
                if r[0] in canon_set or _plain(r[0]) in canon_plains
            ]
            if not db_cities:
                sub = []
            else:
                sub.append(f"city IN ({','.join('?' * len(db_cities))})")
                sub_args.extend(db_cities)
        if norm_sure == "sure":
            sub.append("confidence >= ?")
            sub_args.append(places.SURE_CONFIDENCE)
        elif norm_sure == "likely":
            sub.append("confidence < ?")
            sub_args.append(places.SURE_CONFIDENCE)

        if norm_city and norm_city != "none" and not sub:
            if not want_none:
                return "0", []
        elif sub:
            branches.append(f"{alias}.id IN (SELECT person_id FROM person_place WHERE {' AND '.join(sub)})")
            args.extend(sub_args)

    if want_none and not (norm_city or norm_sure):
        branches.append(f"{alias}.id NOT IN (SELECT person_id FROM person_place)")

    if not branches:
        return "0", []
    return ("(" + " OR ".join(branches) + ")" if len(branches) > 1 else branches[0]), args


def _channel_sql(channel: str) -> tuple[str, list]:
    if channel == "email":
        return "channel = 'email'", []
    if channel == "conversas":
        return "channel != 'email'", []
    if channel in MESSENGERS:
        return "channel = ?", [channel]
    return "1", []


def _day(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d") if ts else None


ORDER_SQL = {   # over the matched rows, aliased c
    "proximidade": "COALESCE(c.today, -1) DESC, COALESCE(c.peak, -1) DESC, c.sent + c.received DESC, c.id",
    "volume": "c.sent + c.received DESC, COALESCE(c.today, -1) DESC, c.id",
    "recebidas": "c.received DESC, c.sent + c.received DESC, COALESCE(c.today, -1) DESC, c.id",
    "enviadas": "c.sent DESC, c.sent + c.received DESC, COALESCE(c.today, -1) DESC, c.id",
    "menos": "c.sent + c.received, COALESCE(c.today, -1) DESC, c.id",
    "recente": "COALESCE(c.last_ts, 0) DESC, c.id",
    "antigo": "COALESCE(c.first_ts, 9e18), c.id",
    "nome": "COALESCE(NULLIF(plain(c.name), ''), '~'), c.id",
}
BOUNDS = {"min_sent": "c.sent >= ?", "max_sent": "c.sent <= ?", "min_received": "c.received >= ?",
          "max_received": "c.received <= ?", "min_total": "c.sent + c.received >= ?",
          "max_total": "c.sent + c.received <= ?",
          "last_before": "c.last_ts IS NOT NULL AND c.last_ts < ?", "last_after": "c.last_ts >= ?",
          "first_after": "c.first_ts >= ?", "first_before": "c.first_ts IS NOT NULL AND c.first_ts < ?"}


def find(con, filters: dict | None = None, uids: list[str] | None = None) -> dict:
    """The fixed tool: people matching typed filters (see the module docstring) ->
    {"filters", "total", "rows": [{uid, name, email, email_status, sent, received, last, first,
    today, circle, dnc}], "flagged", "missing"} with at most `limit` rows, in the asked order.
    `total` counts everyone who matches. Contains names and addresses: for the owner's eyes only.
    "missing" lists the filters that could not be applied (their data was never computed):
    the answer must say so, never drop the filter in silence. A period or a channel with no
    count is someone with a message there (min_total 1, in the returned filters, so the answer
    says it). `uids` keeps only those people, in that order and with no limit (`subject_people`).
    `archive_end`, when nobody matched a window that reaches past the last message
    imported, is the day of that message: the owner learns why the list is empty."""
    f = normalize(filters)
    missing = []
    if (f["language"] or f["exclude_language"]) and not _has(con, "person_language"):
        missing.append("language")
    if f["gender"] and (not settings.get("estimate_gender") or not _has(con, "person_gender")):
        missing.append("gender")
    if (f["country"] or f["city"] or f["place_sure"]) and not _has(con, "person_place"):
        missing.append("place")
    if f["named_circle"] and not (_has(con, "circles") and _has(con, "circle_members")):
        missing.append("circles")
    empty = {"filters": f, "total": 0, "rows": [], "flagged": 0, "missing": missing}
    if missing or not _has(con, "people"):
        return empty
    interactions.ensure(con)
    if not _has(con, "interaction_channels"):
        return empty
    chan, chan_args = _channel_sql(f["channel"])
    start, end = _span(f)
    if all(f[k] is None for k in (*COUNT_KEYS, "last_before", "last_after", "first_after", "first_before")) \
            and (f["channel"] != "todos" or f["calls"] or start is not None or end is not None):
        f["min_total"] = 1      # "as pessoas do WhatsApp", "as pessoas de 2025", "por telefone": at least 1 there
    # (A first or last contact is already on the asked channel: "quem conheci pelo WhatsApp".)
    args = list(chan_args)
    if f["calls"]:
        span_sql = " AND ts >= ? AND ts < ?" if (start is not None or end is not None) else ""
        counts = (f"SELECT person_id, SUM(direction = 'out') AS sent, SUM(direction = 'in') AS received"
                  f" FROM interactions WHERE kind = 'call' AND {chan}{span_sql} GROUP BY person_id")
        if span_sql:
            args = [*args, start or 0, end or 2 ** 40]
    elif start is None and end is None:
        counts = (f"SELECT person_id, SUM(n_out) AS sent, SUM(n_in) AS received FROM interaction_channels"
                  f" WHERE {chan} GROUP BY person_id")
    else:
        counts = ("SELECT person_id, SUM(direction = 'out' AND kind != 'call') AS sent,"
                  " SUM(direction = 'in' AND kind != 'call') AS received FROM interactions"
                  f" WHERE {chan} AND ts >= ? AND ts < ? GROUP BY person_id")
        args = [*args, start or 0, end or 2 ** 40]
    if f["calls"] or f["direction"]:
        l_where = [chan]
        l_args = list(chan_args)
        if f["calls"]:
            l_where.append("kind = 'call'")
        elif f["direction"]:
            l_where.append("kind != 'call'")
        if f["direction"]:
            l_where.append("direction = ?")
            l_args.append(f["direction"])
        if f["direction"] and (start is not None or end is not None):
            l_where.append("ts >= ? AND ts < ?")
            l_args.extend([start or 0, end or 2 ** 40])
        last_sql = (f"SELECT person_id, MIN(ts) AS first_ts, MAX(ts) AS last_ts FROM interactions"
                    f" WHERE {' AND '.join(l_where)} GROUP BY person_id")
        args += l_args
    else:
        last_sql = (f"SELECT person_id, MIN(first_ts) AS first_ts, MAX(last_ts) AS last_ts"
                    f" FROM interaction_channels WHERE {chan} GROUP BY person_id")
        args += chan_args       # the first and last contact, on the same channel
    close = "LEFT JOIN closeness c ON c.person_id = p.id" if _has(con, "closeness") else \
        "LEFT JOIN (SELECT NULL AS person_id, NULL AS today, NULL AS peak) c ON 0"
    having = [BOUNDS[key] for key in (*COUNT_KEYS, "last_before", "last_after", "first_after", "first_before")
              if f[key] is not None]
    args += [f[key] for key in (*COUNT_KEYS, "last_before", "last_after", "first_after", "first_before")
             if f[key] is not None]
    if f["circle"]:
        having.append(closeness.circles_sql()[f["circle"]])   # over closeness' columns, which the rows carry as c.today, c.peak
    if langs := _as_list(f["language"]):
        having.append(f"c.id IN (SELECT person_id FROM person_language WHERE lang IN ({','.join('?' * len(langs))}))")
        args.extend(langs)
    if ex_langs := _as_list(f["exclude_language"]):
        having.append(f"c.id IN (SELECT person_id FROM person_language WHERE lang NOT IN ({','.join('?' * len(ex_langs))}))")
        args.extend(ex_langs)
    if f["gender"]:
        g_sql, g_args = gender_sql(f["gender"], alias="c")
        having.append(g_sql)
        args.extend(g_args)
    if f["country"] or f["city"] or f["place_sure"]:
        pl_sql, pl_args = place_filter_sql(
            con, country=f["country"], city=f["city"], place_sure=f["place_sure"], alias="c",
        )
        having.append(pl_sql)
        args.extend(pl_args)
    if f["org"]:
        having.append("c.id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(sorted(org_people(con, f["org"]))))
    if f["place"]:
        having.append("c.id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(sorted(place_people(con, f["place"]))))
    if f["title"]:
        having.append("c.id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(sorted(title_people(con, f["title"]))))
    if f["named_circle"]:
        having.append("c.id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(sorted(circle_people(con, f["named_circle"]))))
    if f["birthday_from"]:
        having.append("c.id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(sorted(birthday_people(con, f["birthday_from"], f["birthday_to"]))))
    con.create_function("plain", 1, _plain, deterministic=True)
    rows = con.execute(
        f"""WITH k AS ({counts}),
                 l AS ({last_sql})
            SELECT id, uid, name, sent, received, first_ts, last_ts, today, peak FROM (
                SELECT p.id, p.uid, p.name, COALESCE(k.sent, 0) AS sent, COALESCE(k.received, 0) AS received,
                       l.first_ts, l.last_ts, c.today, c.peak
                FROM people p LEFT JOIN k ON k.person_id = p.id LEFT JOIN l ON l.person_id = p.id {close}
                WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}) c
            WHERE {' AND '.join(having) or '1'}
            ORDER BY {ORDER_SQL[f['order']]}""", args).fetchall()
    if f["role"] or f["exclude_role"]:
        from .web import data as page   # the one rule (tags.effective_roles), shaped for many people
        roles_map = page.roles_by_person(con, [r[0] for r in rows])

        def holds(wanted: set[str]):
            return {pid for pid, roles in roles_map.items()
                    if any(page.role_name(r["tag"]) in wanted for r in roles)}

        if want_roles := set(_as_list(f["role"])):
            held = holds(want_roles)
            rows = [r for r in rows if r[0] in held]
        if excl_roles := set(_as_list(f["exclude_role"])):
            held = holds(excl_roles)
            rows = [r for r in rows if r[0] not in held]
    if rows:    # an organisation by a verdict newer than people.kind: out before counting
        not_people = kinds.organisations(con, [r[0] for r in rows])
        rows = [r for r in rows if r[0] not in not_people]
    if f["emails"]:
        held = holders(con, f["emails"])
        rows = [r for r in rows if r[0] in held]
    if f["exclude_emails"]:
        held = holders(con, f["exclude_emails"])
        rows = [r for r in rows if r[0] not in held]
    mentioned: dict[int, int] = {}
    in_circles: set[int] = set()
    if f["mentions"]:
        mentioned = mentioners(con, f["mentions"])
        if f["subject_circles"]:
            in_circles, f["n_subject_circles"] = subject_circles(con, f["mentions"])
        # Who mentioned it most first, then the circles' members; else the order asked (stable sort).
        rows = sorted((r for r in rows if r[0] in mentioned or r[0] in in_circles),
                      key=lambda r: (-mentioned.get(r[0], 0), r[0] not in in_circles))
    limit = f["limit"]
    if uids is not None:
        place = {uid: n for n, uid in enumerate(uids)}
        rows, limit = sorted((r for r in rows if r[1] in place), key=lambda r: place[r[1]]), max(1, len(uids))
    best = _best_emails(con, [r[0] for r in rows] if f["has_email"] else [r[0] for r in rows[:limit * 2]])
    if f["has_email"]:
        rows = [r for r in rows if best.get(r[0])]
    total, out, flagged, at = len(rows), [], 0, 0
    while len(out) < limit and at < len(rows):
        window = rows[at:at + limit - len(out) + 20]
        at += len(window)
        excluded = _excluded(con, {r[0] for r in window})
        no_email_yet = [r[0] for r in window if r[0] not in best]
        if no_email_yet:
            best.update(_best_emails(con, no_email_yet))
        for pid, uid, name, sent, received, first_ts, last_ts, today, peak in window:
            if len(out) >= limit:
                break
            reason = excluded.get(pid)
            found = best.get(pid)
            flagged += bool(reason)
            out.append({"uid": uid, "name": name or "", "email": found[0] if found else None,
                        "email_status": found[1] if found else "none", "sent": sent, "received": received,
                        "last": _day(last_ts), "first": _day(first_ts),
                        "today": round(today) if today is not None else None,
                        "circle": circle(today, peak), "dnc": reason, "dnc_msg": dnc_msg(reason)})
    result = {"filters": f, "total": total, "rows": out, "flagged": flagged, "missing": missing}
    if not total and (until := archive_end(con, f, start, end)):
        result["archive_end"] = until
    return result


def archive_end(con, f: dict, start: int | None = None, end: int | None = None) -> str | None:
    """The day of the last message imported, when the time the filters ask about reaches past
    it ("quem me escreveu esta semana" on an archive that ends last month); else None."""
    if start is None and end is None:
        start, end = _span(f)
    asked = [ts for ts in (start, f.get("last_after"), f.get("first_after")) if ts is not None]
    ends = [ts for ts in (end, f.get("first_before")) if ts is not None]
    end = min(ends) if ends else None
    if not asked and end is None or not _has(con, "interactions"):
        return None
    kind_sql = "kind = 'call'" if f.get("calls") else "kind != 'call'"
    last = con.execute(f"SELECT MAX(ts) FROM interactions WHERE {kind_sql}").fetchone()[0]
    if last is None:
        return None
    # The window ends after the archive's last day (an open window runs until today).
    return _day(last) if end is None or end > last + 86400 else None


def _card_rows(con, column: str):
    """(person, value) for a column of the address-book cards linked to people."""
    if not (_has(con, "cards") and _has(con, "person_cards")):
        return []
    return con.execute(f"SELECT DISTINCT pc.person_id, c.{column} FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
                       f" WHERE c.{column} IS NOT NULL AND c.{column} != ''").fetchall()


_PLACE_GROUPS = (
    ("brasil", "brazil"),
    ("lisboa", "lisbon"),
    ("londres", "london"),
    ("nova york", "nova iorque", "new york"),
    ("estados unidos", "united states", "eua", "usa"),
    ("reino unido", "united kingdom", "uk"),
    ("italia", "italy"),
    ("espanha", "espana", "spain"),
    ("franca", "france"),
    ("alemanha", "germany", "germania", "alemania"),
    ("suica", "switzerland", "svizzera", "suiza"),
    ("japao", "japan"),
    ("roma", "rome"),
    ("milao", "milan", "milano"),
    ("florenca", "florence", "firenze"),
    ("veneza", "venice", "venezia"),
    ("madri", "madrid"),
    ("berlim", "berlin"),
    ("munique", "munich"),
    ("viena", "vienna"),
    ("atenas", "athens"),
    ("bruxelas", "brussels"),
    ("genebra", "geneva"),
    ("zurique", "zurich"),
)
_PLACE_ALIASES = {alias: group for group in _PLACE_GROUPS for alias in group}


def place_people(con, place: str) -> set[int]:
    """The people whose card says they live in `place` (its city or its country), accents and
    case aside: "Lisboa" finds "Lisboa" and "Lisboa, Portugal", never "Lisboagem"; common
    PT/EN/IT/ES exonyms (Lisboa/Lisbon, Brasil/Brazil) match each other."""
    key = " ".join(re.findall(r"[a-z0-9]+", _plain(place)))
    if not key:
        return set()
    keys = _PLACE_ALIASES.get(key, (key,))
    found = set()
    for column in ("city", "country"):
        for pid, value in _card_rows(con, column):
            said = " ".join(re.findall(r"[a-z0-9]+", _plain(value)))
            if any(said == k or f" {k} " in f" {said} " for k in keys):
                found.add(pid)
    return found


_PROFESSION_GROUPS = (
    ("medico", "medica", "doctor", "physician", "dottore", "dottoressa"),
    ("advogado", "advogada", "lawyer", "attorney", "avvocato", "avvocata", "abogado", "abogada"),
    ("engenheiro", "engenheira", "engineer", "ingegnere", "ingeniero", "ingeniera"),
    ("arquiteto", "arquiteta", "architect", "architetto", "arquitecto", "arquitecta"),
    ("dentista", "dentist", "odontologo", "odontologa"),
    ("psicologo", "psicologa", "psychologist", "psicologo"),
    ("jornalista", "journalist", "giornalista", "periodista"),
    ("enfermeiro", "enfermeira", "nurse", "infermiere", "infermiera", "enfermero", "enfermera"),
    ("desenvolvedor", "desenvolvedora", "developer", "programador", "programadora", "programmer"),
    ("contador", "contadora", "accountant", "commercialista"),
    ("economista", "economist"),
    ("nutricionista", "nutritionist"),
    ("fisioterapeuta", "physiotherapist"),
    ("veterinario", "veterinaria", "veterinarian", "vet"),
    ("terapeuta", "therapist"),
    ("fotografo", "fotografa", "photographer"),
    ("escritor", "escritora", "writer", "author", "autor", "autora"),
    ("musico", "musica", "musician"),
    ("artista", "artist"),
    ("juiz", "juiza", "judge", "giudice", "juez", "jueza"),
    ("promotor", "promotora", "prosecutor"),
    ("tradutor", "tradutora", "translator"),
    ("gerente", "manager"),
    ("diretor", "diretora", "director"),
    ("consultor", "consultora", "consultant"),
    ("corretor", "corretora", "broker", "realtor"),
    ("farmaceutico", "farmaceutica", "pharmacist"),
    ("biologo", "biologa", "biologist"),
    ("quimico", "quimica", "chemist"),
    ("fisico", "fisica", "physicist"),
    ("historiador", "historiadora", "historian"),
    ("sociologo", "sociologa", "sociologist"),
    ("designer",),
    ("chef", "cozinheiro", "cozinheira"),
    ("piloto", "pilot"),
)
_PROFESSION_ALIASES = {word: group for group in _PROFESSION_GROUPS for word in group}


def _title_variants(term: str) -> tuple[str, ...]:
    """Accent-free variants for a job title / profession (plural, gender, PT/EN equivalents)."""
    key = " ".join(re.findall(r"[a-z0-9]+", _plain(term)))
    if not key:
        return ()
    out = [key]
    if " " not in key:
        stems = [key]
        if len(key) > 4 and key.endswith("es"):
            stems.append(key[:-2])
        if len(key) > 3 and key.endswith("s"):
            stems.append(key[:-1])
        for stem in list(stems):
            if stem in _PROFESSION_ALIASES:
                stems.extend(_PROFESSION_ALIASES[stem])
            elif len(stem) > 4 and stem[-1] in ("o", "a"):
                stems.append(stem[:-1] + ("a" if stem[-1] == "o" else "o"))
        for stem in stems:
            if stem not in out:
                out.append(stem)
    return tuple(out)


def title_people(con, title: str) -> set[int]:
    """The people whose address-book card says a profession or job title matching `title`
    (accent-free, case-free, whole-word, with plural/gender/PT-EN profession equivalents)."""
    keys = _title_variants(title)
    if not keys:
        return set()
    found = set()
    for pid, value in _card_rows(con, "title"):
        said = " ".join(re.findall(r"[a-z0-9]+", _plain(value)))
        tokens = set(said.split())
        expanded = set(tokens)
        for tok in tokens:
            if len(tok) > 4 and tok.endswith("es"):
                expanded.add(tok[:-2])
            if len(tok) > 3 and tok.endswith("s"):
                expanded.add(tok[:-1])
        if any(said == k or f" {k} " in f" {said} " or (" " not in k and k in expanded) for k in keys):
            found.add(pid)
    return found


def circle_people(con, name: str) -> set[int]:
    """The core members of a circle from circles.py (`circles` / `circle_members`) whose
    display name (override, model name or automatic name) matches `name`."""
    if not (_has(con, "circles") and _has(con, "circle_members")):
        return set()
    key = " ".join(re.findall(r"[a-z0-9]+", _plain(name)))
    if not key:
        return set()
    bare = re.sub(r"^(?:a|o|os|as|the|la|le|il|el|los|las)\s+", "", key).strip() or key
    if _has(con, "circle_overrides"):
        rows = con.execute(
            "SELECT c.id, c.name, c.auto_name, c.model_name, o.name"
            " FROM circles c LEFT JOIN circle_overrides o ON o.key = c.key"
            " WHERE COALESCE(o.hidden, 0) = 0").fetchall()
    else:
        rows = con.execute("SELECT id, name, auto_name, model_name, NULL FROM circles").fetchall()
    circle_ids = []
    for cid, *names in rows:
        for candidate in names:
            if not candidate:
                continue
            said = " ".join(re.findall(r"[a-z0-9]+", _plain(candidate)))
            said_bare = re.sub(r"^(?:a|o|os|as|the|la|le|il|el|los|las)\s+", "", said).strip() or said
            if said in (key, bare) or said_bare in (key, bare) \
                    or f" {key} " in f" {said} " or f" {bare} " in f" {said_bare} ":
                circle_ids.append(cid)
                break
    return _core_members(con, circle_ids)


def birthday_people(con, start: str, end: str) -> set[int]:
    """The people whose card birthday ('YYYY-MM-DD' or '--MM-DD', as the dossier reads it) falls
    between two days of the year, 'MM-DD', both included; a window may cross the new year."""
    from .dossier import _birthday

    found = set()
    for pid, raw in _card_rows(con, "birthday"):
        day = (_birthday(raw) or "")[-5:]
        if not re.fullmatch(r"\d\d-\d\d", day):
            continue
        if (start <= day <= end) if start <= end else (day >= start or day <= end):
            found.add(pid)
    return found


def org_people(con, org: str) -> set[int]:
    """The people at an organisation named `org`, as the Companies screen links them: an
    organisation e-mail domain whose name is the organisation's (acme.example for "Acme"), the
    organisation on their card, or a domain of an organisation (kinds.py) of that name.
    Webmail never counts."""
    from .circles import base_domain, org_key
    from .dossier import _free_mail

    key = org_key(org or "")
    if not key or not _has(con, "people"):
        return set()
    squashed = key.replace(" ", "")

    def same(name) -> bool:
        """'Acme' is 'Acme', 'Acme S.A.' and 'Atendimento Acme'; 'Banco Alfa' is never 'Banco Beta'."""
        got = org_key(name or "")
        return bool(got) and (got == key or f" {key} " in f" {got} " or got.replace(" ", "") == squashed)

    found: set[int] = set()
    if _has(con, "cards") and _has(con, "person_cards"):
        for pid, card_org in con.execute(
                "SELECT DISTINCT pc.person_id, c.org FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
                " WHERE c.org IS NOT NULL AND c.org != ''"):
            if same(card_org):
                found.add(pid)
    # Organisations named "Atendimento Acme" or "Acme S.A." give their domains: only those whose
    # own name carries the whole asked one.
    domains = {d for name, d in con.execute(
        "SELECT DISTINCT p.name, lower(substr(i.value, instr(i.value, '@') + 1)) FROM people p"
        " JOIN person_identities pi ON pi.person_id = p.id JOIN identities i ON i.id = pi.identity_id"
        f" WHERE p.kind != '{kinds.PESSOA}' AND p.is_me = 0 AND i.kind = 'email'"
        " AND instr(i.value, '@') > 0 AND p.name IS NOT NULL AND p.name != ''")
        if d and not _free_mail(d) and same(name)}
    bases = {base_domain(d) for d in domains}
    for pid, domain in con.execute(
            "SELECT DISTINCT pi.person_id, lower(substr(i.value, instr(i.value, '@') + 1)) FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email' JOIN people p ON p.id = pi.person_id"
            f" WHERE p.is_me = 0 AND {kinds.PERSON_ONLY} AND instr(i.value, '@') > 0"):
        if not domain or _free_mail(domain):
            continue
        base = base_domain(domain)
        if base in bases or base.split(".")[0] == squashed:
            found.add(pid)
    return found


def _excluded(con, pids: set[int]) -> dict[int, str]:
    """{person: why not to contact them} (campaigns' one rule), or {} when it cannot say."""
    if not pids:
        return {}
    try:
        from . import campaigns

        return campaigns.excluded_people(con, only=pids)
    except Exception:   # a module being changed elsewhere must not break the list
        return {}


def _best_emails(con, pids: list[int]) -> dict[int, tuple[str, str] | None]:
    if not pids:
        return {}
    try:
        from . import deliverability

        return deliverability.best_emails(con, pids)
    except Exception:
        return {p: None for p in pids}


# --- reading a question ---------------------------------------------------------------------------

NUMBER_WORDS = {
    # Portuguese
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8,
    "nove": 9, "dez": 10, "onze": 11, "doze": 12, "quinze": 15, "vinte": 20, "trinta": 30, "quarenta": 40,
    "cinquenta": 50, "cem": 100, "duzentas": 200, "duzentos": 200, "trezentas": 300, "trezentos": 300,
    "quinhentas": 500, "quinhentos": 500,
    # English
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
    # Italian & Spanish starter (not "dos" or "sei": "e-mails dos amigos", "não sei" are Portuguese)
    "uno": 1, "una": 1, "due": 2, "tre": 3, "quattro": 4, "cuatro": 4, "cinque": 5, "sette": 7,
    "siete": 7, "otto": 8, "ocho": 8, "nueve": 9, "dieci": 10, "diez": 10, "venti": 20, "veinte": 20,
    "trenta": 30, "treinta": 30, "cinquanta": 50, "cincuenta": 50, "cento": 100, "cien": 100, "ciento": 100,
}
ARTICLES = {"um", "uma", "one", "uno", "una"}     # never a stray number: "uma lista", "cada um"
NUM = r"(\d{1,7}|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + ")"
COUNTED = (r"(mensagens|mensagem|msgs?|e mails?|emails?|mails?|vezes|vez|textos?|ligacoes|ligacao|telefonemas?"
           r"|chamadas?|messages?|message|texts?|chats?|times?|phone calls?|calls?|messaggi|messaggio|volte|volta"
           r"|chiamat[ae]|mensajes|mensaje|correos?|veces|llamadas?)")
EMAIL_NOUN = re.compile(r"^(e mails?|emails?|mails?|correos?)$")
CALL_NOUN = re.compile(r"^(ligacoes|ligacao|telefonemas?|chamadas?|phone calls?|calls?|chiamat[ae]|llamadas?)$")
APPROX_CUE = re.compile(r"\b(?:umas?|uns|cerca de|por volta de|em torno de|aproximadamente|mais ou menos"
                        r"|about|around|roughly|approximately|circa|unos|unas|alrededor de)\b")
BETWEEN_RE = re.compile(rf"\b(?:entre|between|tra|fra)\s+{NUM}\s+(?:e|a|and|to|y)\s+{NUM}(?:\s+{COUNTED})?")
# (pattern, how the number becomes a bound): min/max inclusive, eq, or approx (range around n)
COMPARATORS = (
    (rf"\b(?:mais de|acima de|more than|greater than|over|above|piu di|mas de)\s+{NUM}(?:\s+{COUNTED})?", "min", 1),
    (rf"\b(?:pelo menos|ao menos|no minimo|minimo de|at least|no fewer than|no less than|minimum of|almeno"
     rf"|al menos|por lo menos)\s+{NUM}(?:\s+{COUNTED})?", "min", 0),
    (rf"\b(?:menos de|abaixo de|fewer than|less than|under|below|meno di)\s+{NUM}(?:\s+{COUNTED})?", "max", -1),
    (rf"\b(?:no maximo|maximo de|ate|at most|up to|no more than|maximum of|al massimo|como maximo|a lo sumo)"
     rf"\s+{NUM}(?:\s+{COUNTED})?", "max", 0),
    (rf"\b(?:exatamente|exactly|esattamente|exactamente)\s+{NUM}(?:\s+{COUNTED})?", "eq", 0),
    (rf"\b(?:umas?|uns|cerca de|por volta de|em torno de|aproximadamente|mais ou menos|about|around|roughly"
     rf"|approximately|circa|unos|unas|alrededor de)\s+{NUM}(?:\s+{COUNTED})?", "approx", 0),
    (rf"\b{NUM}\s+(?:ou mais|or more|o piu|o mas)(?:\s+{COUNTED})?", "min", 0),
    (rf"\b{NUM}\s+{COUNTED}\s+(?:ou mais|or more|o piu|o mas)", "min", 0),
    (rf"\b{NUM}\s+(?:ou menos|or fewer|or less|o meno|o menos)(?:\s+{COUNTED})?", "max", 0),
    (rf"\b{NUM}\s+{COUNTED}\s+(?:ou menos|or fewer|or less|o meno|o menos)", "max", 0),
)
CALL_RECEIVED = re.compile(
    r"\b(?:que\s+)?(?:me\s+lig(?:a|am|ou|aram|ava|avam)|lig(?:a|am|ou|aram)\s+(?:para|pra)\s+mim)\b"
    r"|\b(?:called|calls|phoned|phones|rang)\s+me\b")
CALL_SENT = re.compile(
    r"\b(?:(?:a|para|pra)\s+quem\s+(?:eu\s+)?)?(?:liguei|ligo|ligava)\b"
    r"|\b(?:(?:did|do|have)\s+)?(?:i|we)\s+(?:ever\s+)?(?:called|call|phoned|phone|rang)\b(?!\s+me\b)")
CALL_ANY = re.compile(
    r"\b(?:por|pelo|ao|no|via)\s+telefone\b|\b(?:by|on the|over the|via)\s+phone\b"
    r"|\b(?:ligacoes|ligacao|telefonemas?|chamadas?|phone calls?|calls)\b")
SENT = re.compile(
    r"\b(?:mandei|enviei|escrevi|respondi|mando|envio|escrevo|respondo|sent|wrote|emailed|messaged|texted"
    r"|replied|written|answered|responded|ho scritto|ho mandato|escribi|envie|mande)\b(?!\s+(?:to\s+)?me\b)"
    r"|\bi\s+(?:write|send|email|message|text|reply|respond)\b(?!\s+(?:to\s+)?me\b)")
RECEIVED = re.compile(
    r"\b(?:mandou|mandaram|enviou|enviaram|escreveu|escreveram|respondeu|responderam|manda|mandam"
    r"|envia|enviam|escreve|escrevem|responde|respondem|recebi|received|heard from)\b"
    r"|\bme\s+(?:mand|envi|escrev|respond|escrib)\w*"
    r"|\bmi\s+(?:ha|hanno)\s+(?:scritto|mandato|inviato|risposto)\b"
    r"|\b(?:sent|wrote|written|writes|emailed|emails|messaged|messages|texted|texts|replied|replies|answered"
    r"|responded|reached out)\s+(?:back\s+)?(?:to\s+)?me\b")
EXCHANGED = re.compile(
    r"\b(?:troquei|trocamos|trocaram|trocou|trocadas|trocados|trocar|exchanged|conversei|conversamos"
    r"|falei|falamos|no total|ao todo|in total|in all|altogether|corresponded|communicated|scambiato|intercambi\w*)\b")
# Contact of any kind, no side and no count: "com quem falei", "quem falou comigo".
CONTACT = re.compile(
    r"\b(?:troc\w* ideias?|falei|falamos|falo|falava|falavamos|conversei|conversamos|converso"
    r"|conversava|conversavamos|trocava|trocavamos|troco|tive contato|tenho contato"
    r"|tivemos contato|me comuniquei|me comunico|nos falamos|falou comigo|falaram comigo"
    r"|talked|talk|spoke|spoken|chatted|chat|been in touch|was in touch|in touch|keep in touch|kept in touch"
    r"|had contact|communicated|communicate|corresponded|correspond|heard from|reached out)\b")
PRESENT = re.compile(
    r"\b(?:falo|converso|troco|escrevo|mando|envio|respondo|me comunico|tenho contato|escreve|escrevem"
    r"|manda|mandam|envia|enviam|talk|chat|text|texts|write|writes|message|messages|email|emails|speak|speaks"
    r"|reply|replies|send|sends|respond|responds|communicate|correspond|keep in touch)\b")
EACH_SIDE = re.compile(
    r"\b(?:em cada (?:sentido|direcao|lado)|nos dois sentidos|de cada lado|de ambos os lados"
    r"|dos dois lados|ida e volta|in each direction|in both directions|both directions|each direction"
    r"|both ways|each way|on both sides|on each side|per side|back and forth)\b")
# "mandei e recebi mais de 3": both verbs, joined, before one count: the count is of each side.
BOTH_VERBS = re.compile(
    r"\b(?:mandei|enviei|escrevi|troquei)\s+e\s+(?:tambem\s+)?recebi\b"
    r"|\brecebi\s+e\s+(?:tambem\s+)?(?:mandei|enviei|escrevi)\b"
    r"|\b(?:sent|wrote|emailed|messaged)\s+(?:to\s+)?and\s+(?:also\s+)?received\b"
    r"|\breceived\s+(?:from\s+)?and\s+(?:also\s+)?(?:sent|wrote|emailed|messaged)\b")
NEVER_RECEIVED = re.compile(
    r"\b(?:nunca|jamais|nao)\s+me\s+(?:mand|envi|escrev|respond|lig)\w*"
    r"|\bnever\s+(?:wrote|written|replied|sent|answered|emailed|messaged|texted|responded|called|phoned)(?:\s+back)?(?:\s+to)?\s+me\b"
    r"|\bnever\s+(?:replied|answered|responded)(?:\s+back)?\b"
    r"|\b(?:didn t|didnt|did not|haven t|havent|have not|hasn t|has not)\s+"
    r"(?:reply|replied|answer|answered|respond|responded|write|written|email|emailed|message|messaged|text|texted|call|called|phone|phoned)"
    r"(?:\s+back)?(?:\s+to)?\s+me\b")
NEVER_SENT = re.compile(
    r"\b(?:eu\s+)?(?:nunca|jamais)\s+(?:lhe\s+|lhes\s+)?(?:mandei|enviei|escrevi|respondi|liguei)\b"
    r"|\bi\s+(?:have\s+)?never\s+(?:wrote|written|replied|sent|answered|emailed|messaged|texted|responded|called|phoned)\b(?!\s+(?:to\s+)?me\b)"
    r"|\bi\s+(?:haven t|havent|have not|didn t|didnt|did not)\s+"
    r"(?:write|written|reply|replied|send|sent|answer|answered|email|emailed|message|messaged|text|texted|call|called|phone|phoned)\b(?!\s+(?:to\s+)?me\b)")
NEVER_TOTAL = re.compile(
    r"\b(?:eu\s+)?(?:nunca|jamais)\s+(?:troquei|trocamos|conversei|conversamos|falei|falamos)"
    r"(?:\s+(?:uma\s+|nenhuma\s+)?(?:mensagens?|ligacoes|ligacao|nada))?\b"
    r"|\b(?:i\s+|we\s+)?(?:have\s+)?never\s+(?:exchanged|talked|spoken|spoke|chatted|communicated|corresponded|messaged)\b"
    r"(?:\s+(?:any\s+|a\s+)?(?:messages?|e ?mails?|emails?|calls?))?")
LIMITS = (
    rf"\b(?:lista|list)\s+(?:de|com|of|with|di)\s+(?:os\s+|as\s+|the\s+|i\s+|le\s+|los\s+|las\s+)?{NUM}\b",
    rf"\b(?:top|primeiros|primeiras|first|primi|prime|primeros|primeras)\s+{NUM}\b",
    rf"\b{NUM}\s+(?:e mails?|emails?|enderecos|pessoas|contatos|nomes|people|addresses|names|contacts|amig[oa]s|friends"
    rf"|colleagues|coworkers|relatives|partners|clients|closest|most|persone|contatti|amici|amiche|personas|contactos)\b",
    rf"\b(?:so|apenas|somente|only|just|solo)\s+(?:os\s+|as\s+|the\s+|i\s+|le\s+|los\s+|las\s+)?{NUM}\b",
    rf"\b(?:os|as|the|meus|minhas|my|i|le|los|las|miei|mie|mis)\s+{NUM}\b",
)
ALL_OF_THEM = re.compile(r"\b(?:todos|todas|all of them|everyone|everybody|tutti|tutte)\b")
WANTS_EMAIL = re.compile(r"\b(?:e ?mail addresses?|e mails?|emails?|enderecos de e mail|enderecos|addresses"
                         r"|indirizzi e ?mail|correos?)\b")
BY_EMAIL = re.compile(r"\b(?:por|via|pelo|so de|by|over|through|on|in)\s+(?:e mail|email|gmail)\b")
BY_CHAT = re.compile(r"\b(?:por|nas|em|pelas?|pelos?|nos|via|by|in|over|on)\s+"
                     r"(?:conversas?|chats?|mensageiros?|messaging apps?|apps?)\b")
MESSENGER_WORDS = {"whatsapp": ("whatsapp", "zap", "wpp"), "signal": ("signal",), "telegram": ("telegram",),
                   "linkedin": ("linkedin",), "facebook": ("facebook", "messenger"), "twitter": ("twitter",),
                   "instagram": ("instagram",)}
CIRCLE_WORDS = (
    (r"\b(?:ja foram|foram|eram|used to be|were(?: once)?)\s+(?:muito\s+|very\s+)?(?:proxim|close)\w*", "passado"),
    (r"\b(?:do|no) passado\b|\bcirculo passado\b|\bpast circle\b|\bonce close\b|\bin the past\b", "passado"),
    (r"\b(?:que\s+)?(?:esfri\w+|perdi (?:o )?contato|nos afastamos|se afastaram|me afastei|sumiu|sumiram|sumid[oa]s"
     r"|(?:deixei|parei|deixamos|paramos) de (?:nos\s+)?(?:falar|conversar|escrever)"
     r"|(?:nao|nunca) (?:falo|converso|nos falamos|nos vemos) mais|nunca mais (?:falei|conversei|nos falamos)"
     r"|lost touch|lost contact|drifted apart|grew apart|fell out of touch|stop(?:ped)? (?:talking|speaking|chatting|writing)"
     r"|don t talk(?: to| with)? anymore|no longer talk|disappeared|cooled off|faded away|pers[oi] i contatti"
     r"|perdi el contacto|perdimos el contacto)\b",
     "passado"),
    (r"(?<!mais )(?<!most )(?<!piu )(?<!mas )\b(?:proxim[oa]s?|close|inner circle|vicin[ie]|cercan[oa]s)\b"
     r"(?!\s+(?:de|do|da|semana|mes|ano|dias?|semanas|meses|anos|aniversarios?|week|month|year|days?|weeks|months|years"
     r"|birthdays?|\d+)\b)", "proximos"),
    (r"\b(?:presentes|in regular contact|regular contact)\b|\bpresent\s+(?:today|contacts?|people|circle)\b", "presentes"),
    (r"\b(?:distantes|afastad[oa]s|distant|lontan[ie]|lejan[oa]s)\b", "distantes"),
)
ROLE_WORDS = (
    (r"\bamig[oa]s?\b|\bfriends?\b|\bbuddies\b|\bpals?\b|\bamic[io]\b|\bamich[ea]\b", "amigo"),
    (r"\bfamilia\b|\bfamiliares\b|\bparentes\b|\bfamily\b|\brelatives?\b|\bfamiglia\b|\bparenti\b|\bparientes\b",
     "familia"),
    (r"\bcolegas?\b|\bcolleagues?\b|\b(?:trabalh|tramp)\w* comigo\b|\b(?:do|no) (?:trabalho|trampo)\b"
     r"|\bwork(?:ed)? with me\b|\b(?:from|at) work\b|\bcoworkers?\b|\bco workers?\b|\bcollegh[ie]\b|\bcollega\b"
     r"|\bcompaner[oa]s?\b", "colega"),
    (r"\bsoci[oa]s?\b|\bbusiness partners?\b|\bco ?founders?\b|\bpartners?\b|\bsocie\b", "socio"),
    (r"\bclientes?\b|\bnegocios\b|\bclients?\b|\bcustomers?\b|\bbusiness contacts?\b|\bclient[ei]\b", "negocios"),
    (r"\bequipe\b|\bfuncionari[oa]s?\b|\bteam members?\b|\bteam\b|\bstaff\b|\bemployees?\b|\bsquadra\b|\bequipo\b"
     r"|\bempleados?\b", "equipe"),
    (r"\bprestador\w*(?:\s+de\s+servicos?)?|\bfornecedor\w*|\bservice providers?\b|\bproviders?\b|\bvendors?\b"
     r"|\bcontractors?\b|\bsuppliers?\b|\bfornitor[ei]\b|\bproveedores?\b", "prestador"),
    (r"\bacademic[oa]s?\b|\bprofessor\w*|\balun[oa]s?\b|\borientador\w*|\bstudents?\b|\badvis[eo]rs?\b"
     r"|\bclassmates?\b|\bschoolmates?\b|\baccademic[io]\b|\bstudenti\b|\bestudiantes?\b|\balumnos?\b", "academico"),
    (r"\bconhecid[oa]s\b|\bacquaintances?\b|\bconoscent[ei]\b|\bconocid[oa]s\b", "conhecido"),
    (r"\bnamorad[oa]s?\b|\bromances?\b|\bex namorad\w*|\bex partners?\b|\bgirlfriends?\b|\bboyfriends?\b"
     r"|\bspouses?\b|\bexes\b", "romance"),
)
# "quem não é da família", "que não são meus amigos": the role said with "não" before it.
NOT_ROLE = re.compile(
    r"\b(?:nao|not|aren t|arent|isn t|isnt)\s+(?:(?:e|eh|sao|for|seja|sejam|is|are|esta|estao)\s+)?"
    r"(?:(?:d[aoe]s?|of|in|among|part of)\s+)?(?:(?:minha|meu|meus|minhas|my|the|a|an)\s+)?$")
ORDER_WORDS = (
    (r"\b(?:mais recentes?|mais recentemente|recentemente|por ultimo|ultimo contato|contato mais recente"
     r"|most recent(?:ly)?|recently|last contact|recent contact|latest"
     r"|(?:a|o)\s+ultim[oa]\s+(?:pessoa|contato|amig[oa])\s+(?:que|a quem|para quem|pra quem|com quem)"
     r"|(?:the\s+)?last\s+(?:person|contact|friend|colleague|one)\s+(?:who|that|to|i)"
     r"|who\s+(?:wrote|emailed|messaged|texted|sent|called|phoned)\s+(?:to\s+)?me\s+last(?!\s+(?:day|week|month|year|night|time|\d+))"
     r"|who\s+(?:did\s+i|i)\s+last\s+(?:write|email|message|text|talk|speak|contact|call|phone)"
     r"|who\s+(?:did\s+i|i)\s+(?:write|email|message|text|call|phone)\s+(?:to\s+)?last(?!\s+(?:day|week|month|year|night|time|\d+)))\b", "recente"),
    (r"\bque mais (?:troquei|falei|conversei|escrevi|mandei)\b|\bmais mensagens\b|\bmais ativ[oa]s\b|\bmost messages\b"
     r"|\bmost active\b", "volume"),
    (r"\b(?:mais antig[oa]s?|conheco ha mais tempo|conheco faz mais tempo|primeiro contato mais antigo|oldest"
     r"|earliest|known (?:the )?longest|i have known (?:the )?longest|have i known (?:the )?longest)\b", "antigo"),
    (r"\b(?:ordem alfabetica|por nome|alphabetical(?:ly)?|by name|in alphabetical order)\b", "nome"),
    (r"\b(?:por|ordem de) proximidade\b|\bclosest first\b|\bby closeness\b|\bin order of closeness\b", "proximidade"),
)
# Superlatives of closeness: "a pessoa mais importante da minha vida", "as 10 mais próximas".
CLOSE_SUPER = re.compile(
    r"\b(?:mais|most)\s+(?:proxim\w*|importante?s?|important|querid[oa]s?|intim[oa]s?|chegad[oa]s?|amad[oa]s?"
    r"|ligad[oa]s?|presentes?|dear|close|intimate)\b"
    r"|\bpiu\s+(?:vicin[ieoa]|important[ei]|car[ieoa]|intim[ieoa])\b"
    r"|\bmas\s+(?:cercan[oa]s?|proxim[oa]s?|importantes?|querid[oa]s?|intim[oa]s?)\b"
    r"|\b(?:closest|dearest|nearest)\b|\bque mais importam\b|\bwho matters? (?:the )?most\b"
    r"|\bcom quem (?:eu\s+)?(?:sou|estou|tenho|tive)\s+mais\s+(?:proxim\w*|intimidade|ligad\w*|afinidade|contato)\b"
    r"|\bwho(?:m)?\s+am\s+i\s+closest\s+to\b"
    r"|\bwho(?:m)?\s+(?:do|did)\s+i\s+have\s+(?:the\s+)?most\s+contact\s+with\b")
BEST_FRIEND = re.compile(r"\b(?:melhor(?:es)?\s+amig[oa]s?|best\s+friends?|miglior[ei]?\s+amic[ioha]+|mejor(?:es)?\s+amig[oa]s?)\b")
# Words after a superlative that say nothing more: "de mim", "da minha vida", "hoje".
TRAIL = re.compile(r"\s*(?:(?:de|a|para|pra|to|in|na|da|em|of|pro|for)\s+(?:mim|voce|me|mi|minha vida|my life)\b"
                   r"|comigo\b|(?:as\s+|os\s+|the\s+)?(?:pessoas?|person|people|contatos?|contacts?|persone|personas)\b"
                   r"|hoje em dia\b|hoje\b|atualmente\b|agora\b|today\b|now\b|nowadays\b|these days\b|currently\b"
                   r"|oggi\b|hoy\b)")
# Superlatives of messages, each with its side: "com quem mais falo" (both sides), "quem mais
# me escreve" (theirs), "a quem mais escrevo" (the owner's), "com quem menos falo" (fewest).
_TALK = r"(?:falo|falei|converso|conversei|troco|troquei|me comunico|me comuniquei)"
_WRITE = r"(?:escrevo|escrevi|mando|mandei|envio|enviei|respondo|respondi|ligo|liguei)"
_WRITE_ME = r"(?:escrev|mand|envi|respond|lig)\w*"
_NOUN = r"(?:\s+(?:mensagens?|e mails?|emails?|ligacoes|ligacao|telefonemas?))?"
VOLUME_SUPER = (
    (rf"\bcom quem (?:eu\s+)?menos\s+(?:{_TALK}|{_WRITE}){_NOUN}\b|\b(?:eu\s+)?menos\s+{_TALK}{_NOUN}\b"
     rf"|(?<!nao )\b{_TALK}\s+menos\b(?!\s+de\b)|\bquem (?:menos\s+me|me\s+menos)\s+{_WRITE_ME}"
     rf"|\b(?:a|para|pra) quem (?:eu\s+)?menos\s+{_WRITE}\b"
     r"|\bwho (?:do|did|have) i (?:talk|write|message|chat|text|email|speak|call|phone)\w* (?:to |with )?(?:the )?least\b"
     r"|\bwho (?:writes|wrote|texts|texted|messages|messaged|emails|emailed|sends|sent|calls|called|phones|phoned)(?: to)? me (?:the )?least\b"
     r"|\bi (?:talk|write|message|chat|email|speak|call|phone)\w* (?:to |with )?(?:the )?least\b"
     r"|\b(?:the )?(?:fewest|least) (?:messages?|e ?mails?|emails?|calls?)\b", "menos"),
    (rf"\bquem (?:mais\s+me|me\s+mais)\s+{_WRITE_ME}|\b(?:que|q)\s+mais\s+me\s+{_WRITE_ME}"
     rf"|\bquem\s+me\s+{_WRITE_ME}\s+mais\b(?!\s+de\b)"
     r"|\bwho (?:writes|wrote|texts|texted|messages|messaged|emails|emailed|sends|sent|calls|called|phones|phoned"
     r"|has written|has messaged|has emailed|has sent|has called)(?: to)? me (?:the )?most\b"
     r"|\bwho sends me (?:the )?most (?:messages?|e ?mails?|emails?)\b"
     r"|\b(?:who|that) (?:write|writes|wrote|message|messages|messaged|email|emails|emailed|send|sends|sent|call|calls|called|phone|phones|phoned)"
     r"(?: to)? me (?:the )?most\b", "recebidas"),
    (rf"\b(?:a|para|pra) quem (?:eu\s+)?mais\s+{_WRITE}{_NOUN}\b|\bquem (?:eu\s+)?mais\s+{_WRITE}{_NOUN}\b"
     rf"|\b(?:que|q)\s+(?:eu\s+)?mais\s+{_WRITE}{_NOUN}\b|\bcom quem (?:eu\s+)?mais\s+{_WRITE}{_NOUN}\b"
     r"|\bwho (?:do|did|have) i (?:write|wrote|written|email|emailed|text|texted|send|sent|reply|replied|respond"
     r"|responded|call|called|phone|phoned)(?: to)? (?:the )?most\b"
     r"|\bto whom (?:do|did|have) i (?:write|send|email|reply)\w* (?:the )?most\b", "enviadas"),
    (rf"\bcom quem (?:eu\s+)?mais\s+{_TALK}{_NOUN}\b|\b(?:eu\s+)?mais\s+{_TALK}{_NOUN}\b"
     rf"|(?<!nao )(?<!nunca )\b{_TALK}\s+mais\b(?!\s+(?:de|que|do que|recente\w*|antig\w*|tempo|cedo|tarde)\b)"
     r"|\b(?:who\s+)?(?:do|did|have) i exchang\w* (?:the )?most (?:messages?|e ?mails?|emails?|calls?)(?:\s+with)?\b"
     r"|\b(?:who\s+)?(?:do|did|have) i (?:talk|talked|message|messaged|chat|chatted|speak|spoke|spoken|correspond"
     r"|corresponded)\w*(?:\s+(?:messages?|e ?mails?|emails?))? (?:to |with )?(?:the )?most\b"
     r"|\bwith whom (?:do|did|have) i (?:talk|speak|chat|correspond)\w* (?:the )?most\b"
     r"|\bmost (?:messages?|e ?mails?|emails?|calls?)\b", "volume"),
)
SINGULAR = re.compile(
    r"\b(?:a|o|the)\s+(?:pessoa|contato|person|contact|amig[oa]|friend|colleague)\s+"
    r"(?:(?:que|q|com quem|a quem|para quem|pra quem|who|whom|that)\s+)?(?:eu\s+|i\s+)?(?:mais|most|menos|least)\b"
    r"|\bwho (?:is|was) the (?:person|contact|friend|colleague)\b"
    r"|\bquem (?:e|eh|foi|sera)\s+(?:o|a|meu|minha|the|my)?\s*(?:pessoa\s+)?(?:mais|melhor)\b"
    r"|\b(?:meu|minha|my)\s+(?:melhor\s+amig[oa]|best friend|oldest|newest|most recent|closest)\b"
    r"|\bcom quem (?:eu\s+)?(?:sou|estou) mais\b|\bwho(?:m)? am i closest to\b"
    r"|\bqual (?:e\s+)?(?:a|o)\s+(?:pessoa|contato)\b"
    r"|\bwho (?:is|was) (?:the|my) (?:most|closest|best|dearest|oldest|newest|last|first)\b"
    r"|\bwhich (?:person|contact|friend|colleague)\b(?!s)"
    r"|\bqual\s+(?:e\s+)?(?:o\s+|a\s+)?(?:meu\s+|minha\s+)?(?:pessoa|contato|amig[oa]|colega)\b(?!s)"
    r"|\b(?:a|o)\s+ultim[oa]\s+(?:pessoa|contato|amig[oa])\s+(?:que|a quem|para quem|pra quem|com quem)\b"
    r"|\b(?:the\s+)?last\s+(?:person|contact|friend|colleague|one)\s+(?:who|that|to|i)\b"
    r"|\bwho\s+(?:wrote|emailed|messaged|texted|sent|called|phoned)\s+(?:to\s+)?me\s+last(?!\s+(?:day|week|month|year|night|time|\d+))\b"
    r"|\bwho\s+(?:did\s+i|i)\s+last\s+(?:write|email|message|text|talk|speak|contact|call|phone)\b"
    r"|\bwho\s+(?:did\s+i|i)\s+(?:write|email|message|text|call|phone)\s+(?:to\s+)?last(?!\s+(?:day|week|month|year|night|time|\d+))\b"
    r"|\bwho have i known (?:the )?longest\b"
    r"|\bquem (?:mais\s+me|me\s+mais|menos\s+me|me\s+menos)\b"
    r"|(?:^|[?.!,;:]\s*)who (?:writes|wrote|texts|texted|messages|messaged|emails|emailed|sends|sent|calls|called|phones|phoned)(?: to)? me (?:the )?(?:most|least)\b")
LANG_WORD = (r"(portugues|portuguese|portoghese|ingles|english|inglese|italiano|italian|espanhol|castelhano|spanish"
             r"|spagnolo|espanol|frances|french|francese|alemao|german|tedesco|aleman)")
LANG_CODE = {"portugues": "pt", "portuguese": "pt", "portoghese": "pt", "ingles": "en", "english": "en", "inglese": "en",
             "italiano": "it", "italian": "it", "espanhol": "es", "castelhano": "es", "spanish": "es", "spagnolo": "es",
             "espanol": "es", "frances": "fr", "french": "fr", "francese": "fr", "alemao": "de", "german": "de",
             "tedesco": "de", "aleman": "de"}
NOT_LANGUAGE = re.compile(
    rf"\b(?:que\s+|who\s+|che\s+)?(?:nao|don t|dont|do not|doesn t|does not|non|no)\s+"
    rf"(?:fala|falam|falo|speak|speaks|escreve|escrevem|conversa|conversam|converso|parla|parlano|habla|hablan)\s+"
    rf"(?:em\s+|in\s+|en\s+)?{LANG_WORD}\b"
    rf"|\b(?:lingua|idioma|language)(?:\s+principal|\s+main|\s+primary)?\s+(?:nao e|nao seja|is not|isn t|isnt)\s+"
    rf"(?:o\s+)?{LANG_WORD}\b")
LANGUAGE = (
    rf"\b(?:(?:cuja|cujo|que a|que o|com a|com o|de|a|e|whose)\s+)?(?:lingua|idioma|main language|primary language|language)"
    rf"(?:\s+principal)?(?:\s+(?:e|eh|seja|sao|for|is))?\s+(?:o\s+)?{LANG_WORD}\b",
    rf"\bcom quem (?:eu\s+)?(?:converso|falo|escrevo|troco mensagens|me comunico)\s+em\s+{LANG_WORD}\b",
    rf"\b(?:with whom|whom|who)?\s*i\s+(?:talk|speak|chat|write|message|correspond)\s+(?:to\s+|with\s+)?in\s+{LANG_WORD}\b",
    rf"\b(?:que\s+|who\s+|che\s+)?(?:fala|falam|speak|speaks|escreve|escrevem|conversa|conversam|parla|parlano"
    rf"|habla|hablan)\s+(?:em\s+|in\s+|en\s+)?{LANG_WORD}\b",
    rf"\b{LANG_WORD}\s+(?:speakers?|speaking|falantes?)\b|\bfalantes de {LANG_WORD}\b",
    rf"\b(?:em|in|en)\s+{LANG_WORD}\b",
)
LANG_MORE = re.compile(
    rf"(?:\s*(?:,|\be\b|\bou\b|\bnem\b|\band\b|\bor\b|\bnor\b|\bo\b|\by\b|\bed\b|\boppure\b)\s*"
    rf"(?:em\s+|in\s+|en\s+|o\s+)?{LANG_WORD}\b)+")
LANG_WORD_RE = re.compile(rf"\b{LANG_WORD}\b")
# "com quem não falo há mais de 1 ano", "que não vejo desde 2020", "haven't talked to in a year"
NO_CONTACT = (
    r"(?:\b(?:nao|nunca mais)\s+(?:me\s+|nos\s+)?(?:falo|falei|falamos|converso|conversei|conversamos|escrevo"
    r"|escrevi|troco|troquei|tenho|tive|comunico|comuniquei|vejo|vi|encontro|vemos|vimos|falo)\b"
    r"(?:\s+(?:contato|mensagens?|noticias))?"
    r"|\b(?:haven t|havent|have not|hasn t|has not|didn t|didnt|did not|not)\s+(?:i\s+|we\s+)?"
    r"(?:talk|talked|chat|chatted|speak|spoken|write|written|message|messaged|email|emailed|hear|heard|been in touch|see|seen)\b"
    r"(?:\s+(?:to|with|from))?"
    r"|\bno contact\b|\bnot in touch\b)")
SILENCE = re.compile(
    NO_CONTACT + r"(?:\s+[a-z]+){0,4}?\s+"
    r"(?:(?:ha|faz|in|for|da|hace)\s+(?:mais de\s+|uns\s+|umas\s+|over\s+|more than\s+|piu di\s+|mas de\s+)?" + NUM
    + r"\s+(dias?|semanas?|mes|meses|anos?|days?|weeks?|months?|years?|giorn[oi]|settiman[ae]|mes[ei]|ann[oi])\b"
    r"|(?:ha|faz|in|for|da|hace)\s+(?:mais de\s+|over\s+|more than\s+)?(?:um|uma|a|an|un|una)\s+"
    r"(dia|semana|mes|ano|day|week|month|year|giorno|settimana|mese|anno)\b"
    r"|(?:desde|since|dal|da)\s+(?:(?:o ano de|the year)\s+)?((?:19|20)\d\d)\b"
    r"|(?:desde|since)\s+(?:o\s+|the\s+)?(ano passado|mes passado|last year|last month)\b"
    r"|(?:ha|faz)\s+(muito tempo|um tempo|um tempao|tempos|tempo|anos)\b"
    r"|(?:in|for)\s+(ages|a long time|years|a while)\b)")
FIRST_MET = re.compile(
    r"\b(?:(?:eu\s+)?conheci|nos conhecemos|conheceram|(?:i\s+|we\s+)?(?:first\s+)?met|did\s+(?:i|we)\s+(?:first\s+)?meet"
    r"|primeiro contato|first contact|comecei a (?:falar|conversar)|comecamos a (?:falar|conversar)|started talking"
    r"|first (?:talked|spoke|contacted|messaged))\b")
NOWADAYS = re.compile(r"\b(?:hoje em dia|nos dias de hoje|atualmente|ultimamente|nowadays|these days|currently"
                      r"|lately|recently)\b")
BARE_TODAY = re.compile(r"\b(?:hoje|today|agora|now|right now|oggi|hoy)\b")
ORG = re.compile(
    r"\b(?:que\s+|who\s+)?(?:trabalh(?:a|am|ava|avam|ou|aram)|works?|worked|working)\s+"
    r"(?:na|no|em|para|pra|pela|pelo|at|for|in)\s+(?:a\s+|o\s+|the\s+)?"
    r"([a-z0-9][\w&.-]*(?:\s+[a-z0-9][\w&.-]*){0,3})"
    r"|\b(?:da|do|na|no|of|at|from)\s+(?:the\s+)?(?:empresa|company)\s+([a-z0-9][\w&.-]*(?:\s+[a-z0-9][\w&.-]*){0,3})")
# "quem faz aniversário este mês", "aniversariantes de março", "birthdays this week"
BIRTHDAY = re.compile(
    r"\b(?:faz(?:em)?\s+aniversario|faz(?:em)?\s+anos|aniversariantes?|aniversarios?|birthdays?"
    r"|(?:has|have)\s+(?:a\s+|their\s+|his\s+|her\s+)?birthday|compleann[io]|cumpleanos)\b")
# "quem me desejou feliz aniversário": a wish someone wrote, not a birthday on a card.
WISH = re.compile(r"\b(?:feliz|parabens|desej\w*|happy|wish\w*)(?:\s+(?:de|do|pelo|pelos|um|meu|seu|o|a|me|you|a))*\s*$")
PLACE = re.compile(
    r"\b(?:que\s+|who\s+|che\s+)?(?:mora|moram|morava|moravam|vive|vivem|viven|vivono|abita|abitano"
    r"|reside|residem|resides?|residen|lives?|living|based|located)\s+"
    r"(?:em|no|na|nos|nas|in|at|en|a)\s+([a-z0-9][\w.-]*(?:\s+[a-z0-9][\w.-]*){0,3})")
# Named circles from circles.py: "do círculo da Turma de Engenharia", "in the Engineering Class circle"
NAMED_CIRCLE_PATTERNS = (
    re.compile(r"\b(?:d[oa]s?|n[oa]s?|em|del|nel|nella)\s+(?:circulo|cerchio)\s+"
               r"(?:(?:d[aoe]s?|di|del|della)\s+)?([a-z0-9][\w&.-]*(?:\s+[a-z0-9][\w&.-]*){0,5})"),
    re.compile(r"\b(?:in|of|from)\s+(?:the\s+)?([a-z0-9][\w&.-]*(?:\s+[a-z0-9][\w&.-]*){0,5})\s+circle\b"),
    re.compile(r"\b(?:in|of|from)\s+(?:the\s+)?circle\s+(?:of\s+)?([a-z0-9][\w&.-]*(?:\s+[a-z0-9][\w&.-]*){0,5})"),
)
CIRCLE_STOP = {"e", "que", "and", "who", "com", "with", "desde", "since", "ha", "em", "no", "na", "hoje", "ainda",
               "atualmente", "agora", "today", "now", "mas", "but", "ou", "or", "che", "y", "mora", "moram", "vive",
               "vivem", "trabalha", "trabalham", "fala", "falam", "faz", "fazem", "lives", "live", "works", "work",
               "speaks", "speak", "has", "have", "wrote", "sent", "called", "emails", "email"}
_CLOSENESS_CIRCLE_WORDS = {"proximos", "proximas", "proximo", "proxima", "presentes", "presente", "passado",
                           "distantes", "distante", "close", "inner", "present", "past", "distant", "meu", "minha", "my"}
# Profession / title via cards.title: "quem é médico", "os advogados que conheço", "who is a doctor"
PROFESSION_EXPLICIT = re.compile(
    r"\b(?:(?:que\s+|who\s+)?(?:trabalh(?:a|am|ava|avam|ou|aram)\s+como|works?\s+as(?:\s+an?)?)"
    r"|(?:com\s+)?(?:o\s+)?cargo(?:\s+de)?|(?:com\s+)?(?:a\s+)?profissao(?:\s+de)?"
    r"|(?:whose\s+|with\s+(?:the\s+)?)?(?:job\s+)?title(?:\s+is)?|(?:whose\s+)?profession(?:\s+is)?)\s+"
    r"([a-z0-9][\w.-]*(?:\s+[a-z0-9][\w.-]*){0,2})")
PROFESSION_WORD = re.compile(
    r"\b(medic[oa]s?|advogad[oa]s?|engenheir[oa]s?|arquitet[oa]s?|dentistas?|psicolog[oa]s?|jornalistas?"
    r"|designers?|enfermeir[oa]s?|desenvolvedor(?:es|as|a)?|programador(?:es|as|a)?|contador(?:es|as|a)?"
    r"|economistas?|nutricionistas?|fisioterapeutas?|veterinari[oa]s?|terapeutas?|fotograf[oa]s?"
    r"|escritor(?:es|as|a)?|musicos?|artistas?|juiz(?:es|as|a)?|promotor(?:es|as|a)?|tradutor(?:es|as|a)?"
    r"|consultor(?:es|as|a)?|corretor(?:es|as|a)?|farmaceutic[oa]s?|biolog[oa]s?|historiador(?:es|as|a)?"
    r"|sociolog[oa]s?|doctors?|physicians?|lawyers?|attorneys?|engineers?|architects?|psychologists?"
    r"|journalists?|nurses?|developers?|programmers?|accountants?|economists?|nutritionists?|physiotherapists?"
    r"|veterinarians?|therapists?|photographers?|writers?|musicians?|artists?|judges?|prosecutors?|translators?"
    r"|consultants?|brokers?|pharmacists?|biologists?|historians?|sociologists?|chefs?|pilots?)\b")
# Full month names only: the three-letter abbreviations ("mar", "dez", "out", "set") are common words
# in a question ("perto do mar", "próximos dez dias", "coming out soon").
MONTH_NAMES = {name: n for name, n in lexicon.mapping("dates.months", ("pt", "en", "it", "es")).items()
               if len(name) > 3 or name == "may"}
# Between two roles that make a list: "amigos e família", "friends or colleagues" (not "amigos do trabalho").
ROLE_JOIN = re.compile(r"\s*(?:,|e|ou|and|or|y|o)\s*(?:(?:as|os|a|o|the|my|meus|minhas|i|le|gli|los|las)\s+)*")
ORG_STOP = {"e", "que", "and", "who", "com", "with", "desde", "since", "ha", "em", "no", "na", "hoje", "ainda",
            "atualmente", "agora", "today", "now", "mas", "but", "ou", "or", "che", "y"}
# A request about the format of the answer, not about who: never a filter, never "unused".
FORMAT = re.compile(r"\b(?:(?:me\s+)?(?:manda|mande|mandar|coloca|coloque|escreve|escreva|bota|ponha|put|give)\s+)?"
                    r"(?:um|uma|one)\s+(?:e mail\s+|email\s+|endereco\s+|nome\s+|pessoa\s+|address\s+|name\s+)?"
                    r"(?:por|per|each|on each)\s+(?:linha|line)\b|\bseparad[oa]s?\s+por\s+virgulas?\b"
                    r"|\bcomma separated\b|\bem qualquer (?:fonte|canal|lugar|app)\b|\bin any (?:channel|source|app)\b"
                    r"|\bpor favor\b|\bplease\b|\bpf\b|\bpfv\b")
PEOPLE_WORDS = re.compile(
    r"\b(?:pessoas?|contatos?|gente|quem|people|persons?|folks|contacts?|who|whose|everyone|everybody|amig[oa]s?|friends?"
    r"|persone|persona|contatt[io]|chi|amic[io]|amich[ea]|personas?|contactos?|quien|quienes)\b")
PLURAL_PEOPLE = re.compile(
    r"\b(?:pessoas|contatos|people|contacts|amig[oa]s|friends|colegas|colleagues|coworkers|members"
    r"|familiares|parentes|relatives|clientes|clients|customers|soci[oa]s|partners|conhecid[oa]s|acquaintances"
    r"|alun[oa]s|students|professor(?:es|as)|professors|namorad[oa]s|aniversariantes|aniversarios|birthdays"
    r"|providers|vendors|employees|persone|contatti|amici|amiche|colleghi|parenti|personas|contactos|parientes)\b")
LIST_WORDS = re.compile(
    r"\b(?:lista|liste|listar|list|quais|quem|todos|todas|mostre|mostra|me de|me da|quero"
    r"|show|give|which|quantas|quantos|how many|quali|chi|tutti|tutte|quante|quanti|mostra"
    r"|muestra|cuales|quien|quienes|cuantas|cuantos|dame)\b")
OPEN_HINTS = re.compile(
    r"\b(?:sobre|disse|disseram|contou|contaram|about|said|told|mencion\w*|coment\w*|mention\w*|comment\w*"
    r"|indic\w*|recomend\w*|recommend\w*|desej\w*|parabeniz\w*|parabens|congratulat\w*|wished|discussed)\b"
    r"|\b(?:falou|falaram)\s+(?:de|do|da|dos|das|que)\b"
    r"|\b(?:wrote|talked|spoke|chatted)\s+about\b")
# Shorthand and light typos, mended before any rule reads the words.
SHORTHAND = {"vc": "voce", "vcs": "voces", "q": "que", "pra": "para", "pro": "para o", "pros": "para os",
             "pras": "para as", "tb": "tambem", "tbm": "tambem", "msg": "mensagens", "msgs": "mensagens",
             "mto": "muito", "mt": "muito", "td": "todos", "tds": "todos", "n": "nao", "ñ": "nao", "eh": "e",
             "c": "com", "cmg": "comigo", "hj": "hoje", "qto": "quanto", "qts": "quantas", "qnt": "quantas",
             "qnts": "quantas", "qtas": "quantas", "qtos": "quantos", "ql": "qual", "qls": "quais", "ppl": "people",
             "u": "you", "ur": "your", "bday": "birthday", "bdays": "birthdays",
             "pessoas mais proxima": "pessoas mais proximas"}
TYPO_WORDS = ("pessoas", "pessoa", "proximas", "proximos", "proxima", "proximo", "importante", "importantes",
              "portugues", "ingles", "italiano", "espanhol", "frances", "alemao", "mensagens", "conversei",
              "conversamos", "escreveram", "escreveu", "mandaram", "lingua", "idioma", "principal", "ultimos", "ultimas",
              "conheci", "trabalham", "english", "portuguese", "italian", "spanish", "french", "german", "closest",
              "important", "people", "friends", "colleagues", "coworkers", "birthday", "birthdays", "messages",
              "amigos", "amigas", "familia", "colegas", "queridas", "queridos", "intimas", "intimos")
KNOWN_WORDS = set(TYPO_WORDS) | set("""
pessoal trabalho trabalha contratos contrato contato contatos conversa conversas mensagem pessoa conheco
conhecidos conhecido proximidade importancia principais escrevi escreve mandei mando ingleses portugal
amiga amigo colega familiar familiares inglesa ingleses italianos italiana ultimo ultima ultimamente
""".split())
# Words that say nothing about who: what is left of a question once the rules have read it.
FILLER = set("""
a o os as um uma uns umas de da do das dos em no na nos nas num numa nuns numas por pelo pela pelos pelas para
com sem nem que quem qual quais e ou mas eu me mim meu minha meus minhas comigo voce voces tu te ele ela eles elas
lhe lhes se ja ainda tambem so apenas galera turma somente todos todas todo toda tudo cada este esta estes estas esse essa
esses essas isso isto aquele aquela aqueles aquelas aquilo ser sou somos es era eram foi foram sao seja sejam
estao estou estava tem tenho tinha temos tenha ha havia onde como cujo cuja cujos cujas lista listas liste
listem listar listagem mostra mostre mostrem mostrar manda mande mandar diga dizer dize quero queria quer
gostaria preciso precisava poderia pode podes favor pessoas pessoa gente contato contatos nomes nome emails
email mail mails enderecos endereco respectivos respectivas respectivo seus suas seu sua deles delas dele
mensagens mensagem conversas conversa vez vezes linha linhas passa passe pessoal virou viraram ficou ficaram
dela existe existem algum alguma alguem alguns algumas aqui entao ver saber sabe conheco qualquer
muito muita muitos muitas bem quantas quantos quanto quanta numero total ai la ne assim tal tais vida dai
traga traz trazer busque busca buscar encontre ache veja tenho ainda hoje acha acho achas considera considero
diria faz fazem fez sei
the an of to in on at for from and or nor but with without my mine myself you your who whom whose which what
that this these those is are was were be been being am do does did done have has had list lists show give
tell please people person persons folks guys contacts contact names name emails email mail addresses address all
everyone everybody their them they there here any some how many much number total each every members member
just only also really ones one me i get find let messages message chats chat times think would say can could
want need still ever back out know known life very lot lots actually doesn don haven hasn didn isn aren
il lo la i gli le un una di del della dello dei degli delle da dal dalla al alla nel nella con per su tra fra
che chi quale quali io mi mio mia miei mie tu ti lui lei noi voi loro sono sei siamo siete ho hai ha abbiamo
hanno persone persona contatti contatto dimmi voglio vorrei
el los las unos unas sin quien quienes cual cuales pero yo mis soy son tengo tiene tenemos personas contactos
muestra dame quiero
""".split())
# Not filler: "mais", "menos", "more", "most", "less" left over mean an order no rule read.


def _mend(token: str) -> str:
    """A light typo of a key word, mended ("pesoas", "portuges"); never a word into its own
    plural or singular ("último" stays "último")."""
    if len(token) < 5 or token in KNOWN_WORDS or token in FILLER or token.isdigit():
        return token
    close = difflib.get_close_matches(token, TYPO_WORDS, n=1, cutoff=0.87 if len(token) >= 6 else 0.9)
    if not close or abs(len(close[0]) - len(token)) > 2 or close[0].rstrip("s") == token.rstrip("s"):
        return token
    return close[0]


# "1.000", "1,500": one number. Without this "mais de 1.000 mensagens" was read as more than 1.
_GROUPED = re.compile(r"(?<![\d.,])\d{1,3}(?:([.,])\d{3})(?:\1\d{3})*(?![.,]?\d)")
# "2 mil", "two thousand" and "mil mensagens"; not "dois mil e quinze", which is a year.
_THOUSANDS = re.compile(r"\b(?:(\d{1,4}|" + "|".join(sorted(set(NUMBER_WORDS) - {"thousand", "hundred"}, key=len, reverse=True))
                        + r")\s+(?:mil|thousand)\b(?!\s+(?:e|and)\b)|mil(?=\s+" + COUNTED + r"\b))")


def _words(question: str) -> str:
    """Accent-free lowercase, "e-mail" as "e mail", the punctuation that ends a clause kept,
    shorthand ("vc", "pra", "msg") spelled out and light typos of the key words mended. A number is
    one run of digits: "1.000" and "mil mensagens" too."""
    text = _GROUPED.sub(lambda m: re.sub(r"[.,]", "", m.group(0)), _plain(question))
    text = re.sub(r"[^\w\s?.!,;:]", " ", text).replace("_", " ")
    text = _THOUSANDS.sub(lambda m: str(1000 * _number(m.group(1) or "1")), text)
    text = re.sub(r"([?.!,;:])", r" \1 ", text)
    tokens = [SHORTHAND.get(tok, tok) for tok in text.split()]
    text = " ".join(_mend(tok) for tok in " ".join(tokens).split())
    return re.sub(r" ([?.!,;:])", r"\1", text)


def _number(word: str) -> int:
    return int(word) if word.isdigit() else NUMBER_WORDS[word]


def _blank(text: str, start: int, end: int) -> str:
    return text[:start] + " " * (end - start) + text[end:]


def _named(m: re.Match, group: int, stop: set[str]) -> tuple[list[str], int]:
    """The words of a name a pattern caught (an organisation, a city, a circle, a profession) up to the
    first `stop` word, without the filler that ends them -> (words, where they end in the text)."""
    said = m.group(group).split()
    said = said[:next((i for i, w in enumerate(said) if w in stop), len(said))]
    while said and said[-1] in FILLER:
        said.pop()
    used = re.match(r"\S+" + r"\s+\S+" * (len(said) - 1), m.group(group)) if said else None
    return said, m.start(group) + used.end() if used else m.start(group)


def _side(before: str, after: str) -> str | None:
    """Whose messages/calls a count is about, from the words around it: the nearest verb before it,
    else the first after it -> 'sent' | 'received' | 'total' | None."""
    pairs = ((RECEIVED, "received"), (CALL_RECEIVED, "received"), (SENT, "sent"), (CALL_SENT, "sent"),
             (EXCHANGED, "total"))

    def last(text):
        found = [(m.start(), side) for rx, side in pairs for m in rx.finditer(text)]
        return max(found)[1] if found else None

    def first(text):
        found = [(m.start(), side) for rx, side in pairs for m in rx.finditer(text)]
        return min(found)[1] if found else None

    return last(before) or first(after)


def _birthday_window(r: "_Reader") -> tuple[str, str, dict | int, bool]:
    """The days of the year a birthday question asks about, read from the words left (and
    blanked) -> ('MM-DD', 'MM-DD', i18n message or month 1..12, said). Days of the year have
    no year: February ends on the 29th. Nothing said (`said` False): the next 30 days."""
    import calendar
    from datetime import timedelta

    today = datetime.fromtimestamp(r.now, timezone.utc).date()
    md = lambda d: d.strftime("%m-%d")  # noqa: E731

    def month_window(year, month):
        return f"{month:02d}-01", f"{month:02d}-{calendar.monthrange(2000, month)[1]:02d}"   # 2000: a leap year

    month_re = "|".join(sorted(MONTH_NAMES, key=len, reverse=True))
    window = _birthday_said(r, today, md, month_window, month_re)
    if window:
        return (*window, True)
    return md(today), md(today + timedelta(days=30)), msg("nos próximos 30 dias"), False


def _birthday_said(r: "_Reader", today: date, md, month_window, month_re):
    from datetime import timedelta

    if r.take(r"\b(?:no |do |de )?natal\b|\b(?:on )?christmas\b|\ba natale\b|\ben navidad\b"):
        return "12-25", "12-25", msg("no Natal")
    if r.take(r"\b(?:no |do |de )?(?:ano novo|reveillon|primeiro dia do ano)\b|\b(?:on )?new year'?s day\b"):
        return "01-01", "01-01", msg("no Ano-Novo")
    if r.take(r"\b(?:hoje|today|oggi|hoy)\b"):
        return md(today), md(today), msg("hoje")
    if r.take(r"\b(?:amanha|tomorrow|domani|manana)\b"):
        day = today + timedelta(days=1)
        return md(day), md(day), msg("amanhã")
    if r.take(r"\b(?:n?(?:est|ess)a|d?(?:est|ess)a) semana\b|\bthis week\b|\bquesta settimana\b"):
        monday = today - timedelta(days=today.weekday())
        return md(monday), md(monday + timedelta(days=6)), msg("esta semana")
    if r.take(r"\b(?:(?:na )?semana que vem|(?:na )?proxima semana|next week|la prossima settimana|la proxima semana)\b"):
        monday = today - timedelta(days=today.weekday()) + timedelta(days=7)
        return md(monday), md(monday + timedelta(days=6)), msg("na semana que vem")
    if r.take(r"\b(?:(?:no )?mes que vem|(?:no )?proximo mes|next month|il prossimo mese|el proximo mes)\b"):
        year, month = (today.year, today.month + 1) if today.month < 12 else (today.year + 1, 1)
        return (*month_window(year, month), msg("no mês que vem"))
    if r.take(r"\b(?:n?(?:est|ess)e|d?(?:est|ess)e) mes\b|\bdo mes\b|\bthis month\b|\bquesto mese\b"):
        return (*month_window(today.year, today.month), msg("este mês"))
    if m := r.take(rf"\b(?:(?:em|de|in|en|a|no mes de|in the month of)\s+)?({month_re})\b"):
        month = MONTH_NAMES[m.group(1)]
        return (*month_window(today.year, month), month)
    if m := r.take(r"\b(?:nos\s+|in\s+the\s+)?(?:proximos|next|prossimi)\s+(\d{1,3})\s+(?:dias|days|giorni)\b"):
        n = int(m.group(1))
        if n >= 365:      # a whole year: every day, not a window that wraps onto itself
            return "01-01", "12-31", msg("nos próximos 12 meses")
        return md(today), md(today + timedelta(days=n)), msgn(n, "no próximo {n} dia", "nos próximos {n} dias")
    if r.take(r"\b(?:os\s+)?(?:proxim[oa]s|next|upcoming|prossimi)\b"):
        return md(today), md(today + timedelta(days=30)), msg("nos próximos 30 dias")
    return None


def _midnight(now: int) -> int:
    today = datetime.fromtimestamp(now, timezone.utc).date()
    return int(datetime(today.year, today.month, today.day, tzinfo=timezone.utc).timestamp())


def _year_ts(year: int) -> int:
    return int(datetime(year, 1, 1, tzinfo=timezone.utc).timestamp())


UNIT_DAYS = {"d": 1, "g": 1, "s": 7, "w": 7, "m": 30, "a": 365, "y": 365}


def _silence(m: re.Match, now: int) -> tuple[int, bool]:
    """The last-contact bound a "não falo há..." phrase sets -> (epoch, weak)."""
    midnight = _midnight(now)
    number, unit, unit1, year, named, vague_pt, vague_en = m.groups()
    if number and unit:
        days = _number(number) * UNIT_DAYS["m" if unit.startswith(("mes", "month")) else unit[0]]
        return midnight - days * 86400, False
    if unit1:
        return midnight - UNIT_DAYS["m" if unit1.startswith(("mes", "month")) else unit1[0]] * 86400, False
    this_year = datetime.fromtimestamp(now, timezone.utc).year
    if year:
        return _year_ts(int(year) + 1), False   # "não falo desde 2020": the last talk was in 2020
    if named:
        if named in ("ano passado", "last year"):
            return _year_ts(this_year), False
        today = datetime.fromtimestamp(now, timezone.utc).date()
        return int(datetime(today.year, today.month, 1, tzinfo=timezone.utc).timestamp()), False
    return midnight - 365 * 86400, True   # "há muito tempo": a year, said so, the model may say better


class _Reader:
    """One reading of a question: the text left (`rest`, consumed spans blanked) and what the
    rules have set."""

    def __init__(self, question: str, now: int):
        self.now = now
        self.q = " ".join(FORMAT.sub(" ", _words(question)).split())
        self.rest = self.q
        self.raw: dict = {}
        self.read: list[str] = []
        self.weak: set[str] = set()
        self.implied: list[str] = []      # counts set by a verb with no number ("quem me escreveu hoje")
        self.superlative: str | None = None
        self.present: bool | None = None  # the tense of a volume superlative
        self.spans: dict[str, str] = {}   # group -> the words that set it (accent-free)

    def set(self, group: str, said: str | None = None, **values) -> None:
        self.raw.update(values)
        if group not in self.read:
            self.read.append(group)
        if said and said.strip():
            self.spans.setdefault(group, " ".join(said.split()))

    def take(self, pattern) -> re.Match | None:
        m = re.search(pattern, self.rest)
        if m:
            self.rest = _blank(self.rest, m.start(), m.end())
        return m

    def take_all(self, pattern) -> list[re.Match]:
        found = list(re.finditer(pattern, self.rest))
        for m in found:
            self.rest = _blank(self.rest, m.start(), m.end())
        return found


def parse(question: str, now: int) -> dict:
    """What the rules read from a question about people -> {"filters" (typed, normalize),
    "read" (the filter groups a phrase set), "weak" (the groups read from a weak cue),
    "leftover" (numbers no rule placed), "unused" (words no rule used), "thresholds" (counts
    said with a number), "singular" ("a pessoa mais..."), "superlative" (the order it asked
    for), "org_said"}. Never guesses: what it cannot place is left for the model or for the
    owner to see."""
    from .memoria import parse_period, say_period   # memoria imports this module

    r = _Reader(question, now)
    q = r.q
    # The last contact first: "não falo há mais de 1 ano" is no count of messages.
    if m := r.take(SILENCE):
        bound, weak = _silence(m, now)
        r.set("last", said=m.group(0), last_before=bound)
        if weak:
            r.weak.add("last")
    comparators: dict = {}
    found = []
    for m in list(BETWEEN_RE.finditer(r.rest)):
        a, b = _number(m.group(1)), _number(m.group(2))
        noun = m.group(3)
        if noun is None and 1900 <= a <= 2100 and 1900 <= b <= 2100:
            continue          # "entre 2015 e 2020": years, not counts
        low, high = sorted((a, b))
        found.append((m.start(), m.end(), "between", (low, high), noun, None))
        r.rest = _blank(r.rest, m.start(), m.end())
    for pattern, kind, shift in COMPARATORS:
        for m in re.finditer(pattern, r.rest):
            n = _number(m.group(1))
            noun = next((g for g in m.groups()[1:] if g), None)
            if noun is None and 1900 <= n <= 2100:
                continue          # "até 2015" is a year, not a count
            if kind == "approx":
                style = ["approx", n]
                val = approx_range(n)
            else:
                style = ("gt" if shift == 1 else "ge") if kind == "min" else \
                    ("lt" if shift == -1 else "le") if kind == "max" else "eq"
                val = n + shift
            found.append((m.start(), m.end(), kind, val, noun, style))
            r.rest = _blank(r.rest, m.start(), m.end())
    found.sort()
    nouns = []
    for i, (start, end, kind, val, noun, style) in enumerate(found):
        before = q[found[i - 1][1] if i else 0:start]
        after = q[end:found[i + 1][0] if i + 1 < len(found) else len(q)][:60]
        if noun is None and not (SENT.search(before[-40:]) or RECEIVED.search(before[-40:])
                                 or EXCHANGED.search(before[-40:])
                                 or CALL_SENT.search(before[-40:]) or CALL_RECEIVED.search(before[-40:])):
            r.rest = r.rest[:start] + q[start:end] + r.rest[end:]   # "mais de 3 anos": not a count of messages
            continue
        side = _side(before, after) or "total"
        both = EACH_SIDE.search(q[max(0, start - 30):end + 40]) or BOTH_VERBS.search(before[-60:])
        for s in (("sent", "received") if both else (side,)):
            if kind in ("approx", "between"):
                low, high = val
                r.set(f"min_{s}", **{f"min_{s}": max(0, low)})
                r.set(f"max_{s}", **{f"max_{s}": max(0, high)})
            else:
                if kind in ("min", "eq"):
                    r.set(f"min_{s}", **{f"min_{s}": max(0, val)})
                if kind in ("max", "eq"):
                    r.set(f"max_{s}", **{f"max_{s}": max(0, val)})
            if style is not None:
                comparators[s] = style
        if noun:
            nouns.append(noun)
    if comparators:
        r.raw["comparators"] = comparators
    never_call = False
    for rx, key in ((NEVER_RECEIVED, "max_received"), (NEVER_SENT, "max_sent"), (NEVER_TOTAL, "max_total")):
        if key not in r.read and (m := r.take(rx)):
            r.set(key, **{key: 0})
            if re.search(r"\b(?:lig\w*|called|call|phoned|phone|calls?)\b", m.group(0)):
                never_call = True
    r.take_all(EACH_SIDE)
    r.take_all(BOTH_VERBS)
    thresholds = [k for k in r.read if k in COUNT_KEYS]
    # Superlatives: who is the most..., the N closest...
    singular = bool(SINGULAR.search(q))
    if m := r.take(BEST_FRIEND):
        r.set("role", role="amigo")
        r.superlative = "proximidade"
        singular = singular or not m.group(0).startswith(("melhores", "best friends", "migliori", "mejores"))
    if m := r.take(CLOSE_SUPER):
        r.superlative = "proximidade"
        end = m.end()
        for _ in range(4):        # "mais próximas de mim hoje", "most important person in my life"
            trail = TRAIL.match(r.rest, end)
            if not trail or not trail.group(0).strip():
                break
            r.rest = _blank(r.rest, trail.start(), trail.end())
            end = trail.end()
    email_counted = False
    call_super = False
    for pattern, value in VOLUME_SUPER:
        if m := r.take(pattern):
            r.superlative = value
            r.present = bool(PRESENT.search(m.group(0)))
            email_counted = bool(re.search(r"\be ?mails?\b|\bemail(?:ed)?\b", m.group(0)))   # "troquei e-mails"
            call_super = bool(re.search(r"\b(?:lig\w*|telefonema\w*|calls?|called|phones?|phoned)\b", m.group(0)))
            break
    if r.superlative:
        r.set("order", order=r.superlative)
        r.set("superlative")
        if singular:
            r.set("limit", limit=1)
    # Calls: "quem me ligou esta semana", "com quem mais falo por telefone", "who called me".
    is_calls = bool(call_super or never_call or any(CALL_NOUN.match(n) for n in nouns)
                    or CALL_RECEIVED.search(r.rest) or CALL_SENT.search(r.rest) or CALL_ANY.search(r.rest))
    if is_calls:
        r.set("calls", calls=True)
        r.take_all(CALL_ANY)
    # Channel: a messenger named, "por e-mail", or every count being of e-mails.
    channel = None
    words = f" {q} "
    for name, spoken in MESSENGER_WORDS.items():
        if any(re.search(rf"\b{w}\b", words) for w in spoken):     # "no WhatsApp?" too
            channel = name
            for w in spoken:
                r.take_all(rf"\b(?:(?:no|pelo|por|via|on|in|by)\s+)?{w}\b")
            break
    counted = [n for n in nouns if n not in ("vezes", "vez", "times", "volte", "volta", "veces")]
    if channel is None and not is_calls and (BY_EMAIL.search(q) or email_counted
                                             or (counted and all(EMAIL_NOUN.match(n) for n in counted))):
        channel = "email"
    if channel is None and not is_calls and BY_CHAT.search(q):
        channel = "conversas"
        r.take_all(BY_CHAT)
    if channel:
        r.set("channel", channel=channel)
    # How many, before "e-mails" is read as a wish: "30 e-mails das pessoas mais próximas".
    if "limit" not in r.read:
        for pattern in LIMITS:
            if m := re.search(pattern, r.rest):
                n = _number(m.group(1))
                if 1900 <= n <= 2100 and not re.search(r"pessoas|contatos|people|contacts|e mails?|emails?", m.group(0)):
                    continue      # "os 2015": a year
                r.set("limit", limit=n)
                r.rest = _blank(r.rest, m.start(), m.end(1))    # the noun stays: "10 amigos" is a role too
                break
        else:
            if ALL_OF_THEM.search(r.rest):
                r.raw["limit"] = MAX_LIMIT
    r.take_all(BY_EMAIL)
    if r.take_all(WANTS_EMAIL):
        r.set("has_email", has_email=True)
    # Language: "a língua principal é português", "que falam inglês ou italiano", "em italiano".
    def _more_langs(end: int, first: str) -> tuple[list[str], str]:
        codes = [first]
        extra_said = ""
        if extra := LANG_MORE.match(r.rest, end):
            extra_said = extra.group(0)
            for lm in LANG_WORD_RE.finditer(extra_said):
                code = LANG_CODE[lm.group(1)]
                if code not in codes:
                    codes.append(code)
            r.rest = _blank(r.rest, extra.start(), extra.end())
        return codes, extra_said

    if m := r.take(NOT_LANGUAGE):
        first = LANG_CODE[next(g for g in m.groups() if g)]
        codes, extra_said = _more_langs(m.end(), first)
        r.set("exclude_language", said=m.group(0) + extra_said,
              exclude_language=codes[0] if len(codes) == 1 else codes)
    for pattern in LANGUAGE:
        if m := r.take(pattern):
            first = LANG_CODE[m.group(1) or next(g for g in m.groups() if g)]
            codes, extra_said = _more_langs(m.end(), first)
            r.set("language", said=m.group(0) + extra_said,
                  language=codes[0] if len(codes) == 1 else codes)
            break
    org_said = None
    if m := ORG.search(r.rest):
        group = 1 if m.group(1) else 2
        said, end = _named(m, group, ORG_STOP)
        if said:
            r.rest = _blank(r.rest, m.start(), end)
            org_said = _original(question, said)
            r.set("org", said=m.group(0), org=org_said)
    if m := PLACE.search(r.rest):
        said, end = _named(m, 1, ORG_STOP)
        if said:
            r.rest = _blank(r.rest, m.start(), end)
            r.set("place", said=m.group(0), place=_original(question, said))
    # Named circles from circles.py (after place/org so "mora em Lisboa" is already blanked).
    for nc_pat in NAMED_CIRCLE_PATTERNS:
        if m := nc_pat.search(r.rest):
            said, end = _named(m, 1, CIRCLE_STOP)
            if said and not all(w in _CLOSENESS_CIRCLE_WORDS for w in said):
                r.rest = _blank(r.rest, m.start(), m.end() if nc_pat is NAMED_CIRCLE_PATTERNS[1] else end)
                r.set("named_circle", said=m.group(0), named_circle=_original(question, said))
                break
    # Profession / title via cards.title.
    if m := PROFESSION_EXPLICIT.search(r.rest):
        said, end = _named(m, 1, ORG_STOP)
        if said:
            r.rest = _blank(r.rest, m.start(), end)
            r.set("title", said=m.group(0), title=_original(question, said))
    elif m := PROFESSION_WORD.search(r.rest):
        r.rest = _blank(r.rest, m.start(), m.end())
        r.set("title", said=m.group(0), title=_original(question, [m.group(1)]))
    m = BIRTHDAY.search(r.rest)
    window_said = False     # no day said: maybe the birthday of someone named, not a window
    if m and not WISH.search(r.rest[:m.start()]):   # "feliz aniversário" is a wish, not a card's birthday
        r.rest = _blank(r.rest, m.start(), m.end())  # before the period: "este mês" here is the birthday's
        start, end, bday_said, window_said = _birthday_window(r)
        extra_bday = {"birthday_month": bday_said} if isinstance(bday_said, int) else {"birthday_msg": bday_said}
        r.set("birthday", said=m.group(0), birthday_from=start, birthday_to=end, **extra_bday)
    for pattern, value in CIRCLE_WORDS:
        if m := r.take(pattern):
            r.set("circle", said=m.group(0), circle=value)
            r.take_all(r"\b(?:proxim[oa]s?|close)\b")   # "amigos próximos e esfriou": said once
            break
    # Roles: collect all mentioned roles ("amigos e família", "friends and family", "nem amigo nem família").
    role_hits = []
    for pattern, value in ROLE_WORDS:
        for rm in re.finditer(pattern, r.rest):
            role_hits.append((rm.start(), rm.end(), rm.group(0), value))
    role_hits.sort()
    inc_roles = _as_list(r.raw.get("role"))
    exc_roles = _as_list(r.raw.get("exclude_role"))
    inc_spans, exc_spans = [], []
    prev_neg, prev_end = False, 0
    for start, end, text, value in role_hits:
        if not r.rest[start:end].strip():
            continue
        negated = NOT_ROLE.search(r.rest[:start])
        chained_neg = prev_neg and bool(re.fullmatch(
            r"\s*(?:,|e|ou|nem|and|or|nor)\s*(?:(?:d[aoe]s?|of|in|my|minha|meu|meus|minhas|the)\s+)*",
            r.rest[prev_end:start]))
        if not negated and not chained_neg and inc_spans and not ROLE_JOIN.fullmatch(r.rest[prev_end:start]):
            if value in inc_roles:      # "colegas do trabalho": the same role said twice
                r.rest = _blank(r.rest, start, end)
            continue    # "amigos do trabalho": one role and a word left for "Não usei", not a list
        r.rest = _blank(r.rest, start, end)
        if negated:
            r.rest = _blank(r.rest, negated.start(), negated.end())
            if value not in exc_roles:
                exc_roles.append(value)
                exc_spans.append(negated.group(0) + text)
            prev_neg = True
        elif chained_neg:
            if value not in exc_roles:
                exc_roles.append(value)
                exc_spans.append(text)
            prev_neg = True
        else:
            if value not in inc_roles:
                inc_roles.append(value)
                inc_spans.append(text)
            prev_neg = False
        prev_end = end
    if inc_roles and ("role" not in r.read or len(inc_roles) > 1):
        r.set("role", said=" ".join(inc_spans) or None, role=inc_roles[0] if len(inc_roles) == 1 else inc_roles)
    if exc_roles:
        r.set("exclude_role", said=" ".join(exc_spans) or None,
              exclude_role=exc_roles[0] if len(exc_roles) == 1 else exc_roles)
    order_match = None
    if "order" not in r.read:
        for pattern, value in ORDER_WORDS:
            if m := r.take(pattern):
                order_match = m.group(0)
                r.set("order", order=value)
                if singular or re.search(
                        r"\b(?:mais|most)\b|\bultim[oa] \w+ (?:que|a quem|para quem|pra quem|com quem)\b|\bthe last\b",
                        m.group(0)) or value == "antigo":
                    # "o contato mais recente", "os 3 contatos mais recentes", "os amigos mais antigos"
                    r.superlative = value
                    r.set("superlative")
                    if singular:
                        r.set("limit", limit=1)
                break
    # Directional sorting for "a última pessoa que me escreveu" / "the last person who wrote to me".
    if r.raw.get("order") == "recente":
        has_in = bool(RECEIVED.search(r.rest) or CALL_RECEIVED.search(r.rest)
                      or (order_match and re.search(
                          r"\bwho\s+(?:wrote|emailed|messaged|texted|sent|called|phoned)\s+(?:to\s+)?me\s+last\b",
                          order_match)))
        has_out = bool(SENT.search(r.rest) or CALL_SENT.search(r.rest)
                       or (order_match and re.search(
                           r"\bwho\s+(?:did\s+i|i)\s+(?:last\s+)?(?:write|email|message|text|call|phone)\b",
                           order_match)))
        if has_in and not has_out:
            r.raw["direction"] = "in"
        elif has_out and not has_in:
            r.raw["direction"] = "out"
    # "Today" and periods. A bare "hoje" with no count and no messaging verb is closeness
    # today (the default), not a period; "hoje em dia", "atualmente" are the last 12 months
    # when something is counted, else closeness today too.
    first_met = r.take(FIRST_MET)
    verbs = any(rx.search(r.rest) for rx in (SENT, RECEIVED, EXCHANGED, CONTACT, CALL_SENT, CALL_RECEIVED))
    by_volume = r.superlative in VOLUME_ORDERS
    counts_something = bool(thresholds) or verbs or by_volume or bool(first_met) or is_calls
    midnight = _midnight(now)
    tomorrow = midnight + 86400
    period = None
    if (m := r.take(NOWADAYS)) and counts_something and not first_met:
        period = {"start": midnight - 365 * 86400, "end": tomorrow,
                  "msg": msg("nos últimos 12 meses"), "said": m.group(0)}
        r.weak.add("period")
    if not period and (m := BARE_TODAY.search(r.rest)):
        present = r.present if by_volume else bool(PRESENT.search(r.rest))
        if counts_something and present and not first_met:
            period = {"start": midnight - 365 * 86400, "end": tomorrow,
                      "msg": msg("nos últimos 12 meses"), "said": m.group(0)}
            r.weak.add("period")
            r.rest = _blank(r.rest, m.start(), m.end())
        elif not counts_something or m.group(0) in ("agora", "now", "right now"):
            r.rest = _blank(r.rest, m.start(), m.end())      # closeness today
        else:
            r.weak.add("period")                            # "quem me escreveu hoje": today, literally
    if not period:
        if read := parse_period(r.rest, now):
            period = {"start": read["start"], "end": read["end"], "said": read["span"]}
            if read.get("msg"):
                period["msg"] = read["msg"]
            elif read.get("labels"):
                period["labels"] = read["labels"]
            at = r.rest.find(read["span"])
            if at >= 0:
                r.rest = _blank(r.rest, at, at + len(read["span"]))
    if period and first_met:
        r.set("first", said=f"{first_met.group(0)} {period.get('said', '')}", first_after=period["start"],
              first_before=min(period["end"], tomorrow))
        period = None
    if period:
        extra_period = {"period_msg": period["msg"]} if period.get("msg") else {}
        labels = period.get("labels") or (say_period(period, "pt"), say_period(period, "en"))
        r.set("period", said=period.get("said"), start=period["start"], end=period["end"], period_label=labels[0],
              period_label_en=labels[1], **extra_period)
        if r.superlative == "proximidade" and period["end"] <= midnight:
            r.set("order", order="volume")   # "as mais próximas em 2015": closeness is today's; the volume then
    # A verb with no number: at least one message/call (in the period, if any). A superlative of one
    # side says its verb too: "quem mais me escreveu" is among those who wrote.
    if not thresholds and not first_met:
        side = {"recebidas": "received", "enviadas": "sent"}.get(r.superlative)
        received = bool(RECEIVED.search(r.rest) or CALL_RECEIVED.search(r.rest) or side == "received"
                        or r.raw.get("direction") == "in")
        sent = bool(SENT.search(r.rest) or CALL_SENT.search(r.rest) or side == "sent"
                    or r.raw.get("direction") == "out")
        talk = bool(EXCHANGED.search(r.rest) or CONTACT.search(r.rest))
        if received:
            r.set("min_received", min_received=1)
            r.implied.append("min_received")
        if sent:
            r.set("min_sent", min_sent=1)
            r.implied.append("min_sent")
        if not (received or sent) and period:
            if talk and period["end"] >= midnight and not by_volume and not is_calls:
                r.set("last", last_after=period["start"])    # any contact since: calls count
            elif "last" not in r.read:
                r.set("min_total", min_total=1)              # someone of that period: a message/call in it
                r.implied.append("min_total")
                if not talk and not by_volume and not is_calls:
                    r.weak.add("period")                     # "este mês" with no verb: maybe not about messages
        elif not (received or sent) and r.superlative == "menos" and "max_total" not in r.read:
            r.set("min_total", min_total=1)                  # "com quem menos falo": someone you do talk to
            r.implied.append("min_total")
    for rx in (SENT, RECEIVED, EXCHANGED, CONTACT, PRESENT, CALL_RECEIVED, CALL_SENT, CALL_ANY):
        r.take_all(rx)
    leftover = [w for w in re.findall(NUM, r.rest) if w not in ARTICLES and not re.fullmatch(r"(?:19|20)\d\d", w)]
    leftover = [w for w in leftover if re.search(rf"(?<![\w]){w}(?![\w])", r.rest)]
    unused = []
    as_written = {_words(tok): tok for tok in re.findall(r"[^\W\d_]+", question)}
    for w in re.findall(r"[a-z]+", r.rest):
        said = as_written.get(w, w)
        if len(w) >= 3 and w not in FILLER and w not in NUMBER_WORDS and said not in unused:
            unused.append(said)
    spans = {g: _original(question, said.split()) for g, said in r.spans.items()}
    return {"filters": normalize(r.raw), "read": r.read, "weak": sorted(r.weak), "leftover": leftover,
            "unused": unused, "thresholds": [k for k in r.read if k in COUNT_KEYS and k not in r.implied],
            "implied": r.implied, "singular": singular and bool(r.superlative), "superlative": r.superlative,
            "org_said": org_said, "words": q, "rest": " ".join(r.rest.split()), "spans": spans,
            "birthday_said": window_said}


def _original(question: str, words: list[str]) -> str:
    """The words as the owner wrote them (case and accents), for a name like an organisation's."""
    tokens = re.findall(r"[\w&.-]+", question)
    plain = [_words(tok) for tok in tokens]
    for i in range(len(tokens) - len(words) + 1):
        if plain[i:i + len(words)] == words:
            return " ".join(tokens[i:i + len(words)])
    return " ".join(words)


EXTRAS = {"circle", "named_circle", "role", "exclude_role", "language", "exclude_language", "last", "first",
          "org", "place", "title", "birthday", "calls", "has_email", "limit"}


def recognises(question: str, now: int = 0, parsed: dict | None = None) -> str | None:
    """Whether this tool answers the question -> "counts" (a count of messages/calls per person:
    "mais de 3 mensagens", "nunca me respondeu", or a count the rules leave to the model:
    "quase 5 vezes"), "list" (people or their e-mails by circle, role, language, profession,
    calls, last or first contact, organisation, or a superlative: "a pessoa mais próxima"), or None."""
    parsed = parsed or parse(question, now or int(datetime.now(timezone.utc).timestamp()))
    q = parsed["words"]
    about_people = PEOPLE_WORDS.search(q) or LIST_WORDS.search(q) or WANTS_EMAIL.search(q) or PLURAL_PEOPLE.search(q)
    if parsed["thresholds"] and about_people:
        return "counts"
    verb = SENT.search(q) or RECEIVED.search(q) or EXCHANGED.search(q) or CALL_SENT.search(q) or CALL_RECEIVED.search(q)
    if parsed["leftover"] and verb and PEOPLE_WORDS.search(q) and re.search(rf"\b{NUM}\s+{COUNTED}\b", q):
        return "counts"
    if OPEN_HINTS.search(q):
        return None       # "quais pessoas me falaram sobre o retiro": read the messages
    read = set(parsed["read"])
    if about_people and (read & (EXTRAS - {"has_email", "limit"}) or "superlative" in read):
        return "list"
    if read <= {"role", "title", "named_circle"} and read and not parsed["unused"]:
        return "list"     # "família", "amigos e família", "advogados que conheço", "lawyers I know"
    if "birthday" in read and parsed.get("birthday_said"):
        return "list"     # "aniversários da semana que vem", "whose birthday is in December"
    if PEOPLE_WORDS.search(q) and parsed["implied"]:
        return "list"     # "quem me escreveu hoje", "a quem escrevi ontem"
    listing = LIST_WORDS.search(q) and (PEOPLE_WORDS.search(q) or WANTS_EMAIL.search(q))
    if listing and PLURAL_PEOPLE.search(q):
        return "list"
    return None


# --- the typed filters of a model's plan (memoria's planner) ------------------------------------------

PLAN_PROPERTIES = {
    "ordem": {"type": "string", "enum": ["", *ORDERS]},
    "limite": {"type": "integer"},
    "min_enviadas": {"type": "integer"}, "max_enviadas": {"type": "integer"},
    "min_recebidas": {"type": "integer"}, "max_recebidas": {"type": "integer"},
    "min_total": {"type": "integer"}, "max_total": {"type": "integer"},
    "inicio": {"type": "string"}, "fim": {"type": "string"},
    "lingua": {"type": "string", "enum": ["", *LANGUAGES]},
    "linguas": {"type": "array", "items": {"type": "string", "enum": list(LANGUAGES)}},
    "lingua_excluir": {"type": "string", "enum": ["", *LANGUAGES]},
    "sem_contato_ha_dias": {"type": "integer"}, "contato_nos_ultimos_dias": {"type": "integer"},
    "conheceu_inicio": {"type": "string"}, "conheceu_fim": {"type": "string"},
    "empresa": {"type": "string"},
    "cidade": {"type": "string"},
    "profissao": {"type": "string"},
    "aniversario_inicio": {"type": "string"}, "aniversario_fim": {"type": "string"},
    "circulo": {"type": "string", "enum": ["", *closeness.CIRCLE_KEYS]},
    "circulo_nome": {"type": "string"},
    "papel": {"type": "string", "enum": ["", *ROLES]},
    "papeis": {"type": "array", "items": {"type": "string", "enum": list(ROLES)}},
    "papel_excluir": {"type": "string", "enum": ["", *ROLES]},
    "ligacoes": {"type": "boolean"},
    "so_com_email": {"type": "boolean"},
    "canal": {"type": "string", "enum": ["", *CHANNELS]},
}
PLAN_KEYS = {"min_enviadas": "min_sent", "max_enviadas": "max_sent", "min_recebidas": "min_received",
             "max_recebidas": "max_received", "min_total": "min_total", "max_total": "max_total",
             "lingua": "language", "lingua_excluir": "exclude_language", "circulo": "circle",
             "circulo_nome": "named_circle", "papel": "role", "papel_excluir": "exclude_role",
             "ligacoes": "calls", "so_com_email": "has_email", "limite": "limit", "ordem": "order",
             "canal": "channel", "empresa": "org", "cidade": "place", "profissao": "title"}


def _date(value) -> int | None:
    """An ISO day from the model -> epoch seconds (UTC midnight), or None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        day = date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None
    if not 1970 <= day.year <= 2100:
        return None
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def from_plan(reply: dict, now: int) -> tuple[dict, list[str]]:
    """The people filters of a model's plan, typed and clamped -> (filters, groups it set).
    Days are inclusive in the plan ("fim" is the last day) and exclusive here; a negative or
    absurd number, an unknown word or a broken date is no filter at all. A 0 is a number:
    "max_recebidas": 0 is "never wrote to me"."""
    from .memoria import say_period

    reply = reply if isinstance(reply, dict) else {}
    raw: dict = {}
    for key, ours in PLAN_KEYS.items():
        value = reply.get(key)
        if value is None or value is False or (isinstance(value, str) and not value.strip()) \
                or (isinstance(value, (int, float)) and not isinstance(value, bool) and value < 0):
            continue
        if ours == "channel" and value == "todos":
            continue
        if ours == "limit" and _int(value, 0, 10 ** 9) == 0:
            continue
        raw[ours] = value
    for arr_key, ours in (("linguas", "language"), ("papeis", "role")):
        arr = reply.get(arr_key)
        if isinstance(arr, list) and arr:
            raw[ours] = [*_as_list(raw.get(ours)), *[v for v in arr if isinstance(v, str)]]
    midnight = _midnight(now)
    tomorrow = midnight + 86400
    start, last = _date(reply.get("inicio")), _date(reply.get("fim"))
    if start is not None or last is not None:
        end = min(last + 86400, tomorrow) if last is not None else tomorrow
        start = start if start is not None else interactions.MIN_TS
        if start < end:
            span = {"start": start, "end": end}
            raw.update(start=start, end=end, period_label=say_period(span, "pt"), period_label_en=say_period(span, "en"))
    days = _int(reply.get("sem_contato_ha_dias"), 0, 365 * 100)
    if days:
        raw["last_before"] = midnight - days * 86400
    days = _int(reply.get("contato_nos_ultimos_dias"), 0, 365 * 100)
    if days:
        raw["last_after"] = midnight - days * 86400
    born = _month_day(reply.get("aniversario_inicio")), _month_day(reply.get("aniversario_fim"))
    if born[0] or born[1]:
        raw["birthday_from"], raw["birthday_to"] = born[0] or born[1], born[1] or born[0]
    met_start, met_last = _date(reply.get("conheceu_inicio")), _date(reply.get("conheceu_fim"))
    if met_start is not None:
        raw["first_after"] = met_start
    if met_last is not None:
        raw["first_before"] = min(met_last + 86400, tomorrow)
    out = normalize(raw)
    groups = []
    for group, keys in GROUPS.items():
        if any(k in raw and k in DEFAULTS and out[k] != DEFAULTS[k] for k in keys):
            groups.append(group)
    return out, groups


def merge(parsed: dict, said: dict, said_groups: list[str]) -> tuple[dict, list[str], list[str]]:
    """The rules' reading and a model's plan as one set of filters -> (filters, groups the
    model set, weak groups dropped). The policy: what the rules read with confidence stays
    theirs (a number with a comparator, a named period, a language, a channel...); the model
    may add what the rules did not read; it may replace a count a verb only implied ("me
    escreveram quase 5 vezes": at least 1 by the rules); and it may replace or drop the rules'
    weak readings (`parse`'s "weak": a bare "hoje" read as a period, "há muito tempo")."""
    weak = set(parsed["weak"])
    # A count a verb implied ("me escreveram" with no number: at least 1) may be replaced, not dropped.
    strong = {g for g in parsed["read"] if g in GROUPS} - weak - set(parsed.get("implied", []))
    merged = dict(parsed["filters"])
    comps = dict(merged.get("comparators") or {})
    said_comps = dict(said.get("comparators") or {})
    by_model, dropped = [], []
    for group in said_groups:
        if group in strong:
            continue
        for key in GROUPS[group]:
            merged[key] = said.get(key, DEFAULTS.get(key))
        if group in COUNT_KEYS:
            side = group.split("_", 1)[1]
            if side in said_comps:
                comps[side] = said_comps[side]
            else:
                comps.pop(side, None)
        by_model.append(group)
    for group in weak:
        if group not in said_groups and group in GROUPS:
            for key in GROUPS[group]:
                merged[key] = DEFAULTS.get(key)
            dropped.append(group)
    if "period" in dropped:     # a period dropped takes the counts it implied along
        for key in parsed.get("implied", []):
            merged[key] = None
    if comps:
        merged["comparators"] = comps
    else:
        merged.pop("comparators", None)
    return normalize(merged), by_model, dropped


# --- saying it ----------------------------------------------------------------------------------


def _in_lang(lang: str | None):
    return i18n.using(lang) if lang else contextlib.nullcontext()


def dnc_msg(reason):
    """A do-not-contact reason as a structured i18n message, or None."""
    if not reason:
        return None
    if isinstance(reason, dict) and "k" in reason:
        return reason
    text = str(reason)
    if text == "não contatar":
        return msg("não contatar")
    if text == "relacionamento passado":
        return msg("relacionamento passado")
    if text == "empresa ou não pessoa":
        return msg("empresa ou não pessoa")
    if text.startswith("bloqueado ou silenciado no "):
        return msg("bloqueado ou silenciado no {apps}", apps=text[len("bloqueado ou silenciado no "):])
    return text


_CIRCLE_KEYS = {
    "proximos": N_("próximas hoje"),
    "presentes": N_("presentes hoje"),
    "passado": N_("que já foram próximas"),
    "distantes": N_("distantes"),
}
_ORDER_KEYS = {
    "proximidade": N_("das mais próximas hoje"),
    "volume": N_("das com mais mensagens"),
    "recebidas": N_("das que mais escreveram para você"),
    "enviadas": N_("das a quem você mais escreveu"),
    "menos": N_("das com menos mensagens"),
    "recente": N_("do contato mais recente"),
    "antigo": N_("de quem você conhece há mais tempo"),
    "nome": N_("em ordem alfabética"),
}
_ONE_KEYS = {
    "proximidade": N_("a pessoa mais próxima de você hoje"),
    "volume": N_("a pessoa com quem você trocou mais mensagens"),
    "recebidas": N_("a pessoa que mais escreveu para você"),
    "enviadas": N_("a pessoa a quem você mais escreveu"),
    "menos": N_("a pessoa com quem você trocou menos mensagens"),
    "recente": N_("a pessoa do contato mais recente"),
    "antigo": N_("a pessoa que você conhece há mais tempo"),
    "nome": N_("a primeira pessoa em ordem alfabética"),
}
_ORDER_CALL_KEYS = {
    "volume": N_("das com mais ligações"),
    "recebidas": N_("das que mais ligaram para você"),
    "enviadas": N_("das para quem você mais ligou"),
    "menos": N_("das com menos ligações"),
    "recente": N_("da ligação mais recente"),
}
_ONE_CALL_KEYS = {
    "volume": N_("a pessoa com quem você mais falou por telefone"),
    "recebidas": N_("a pessoa que mais ligou para você"),
    "enviadas": N_("a pessoa para quem você mais ligou"),
    "menos": N_("a pessoa com quem você menos falou por telefone"),
    "recente": N_("a pessoa da ligação mais recente"),
}
_WHY_CLOSE_KEY = N_("pela proximidade de hoje: mensagens e ligações recentes, nos dois sentidos")
_CHANNEL_KEYS = {
    "todos": N_("e-mail e conversas um a um"),
    "email": N_("só e-mail"),
    "conversas": N_("só conversas"),
}
_GROUP_KEYS = {
    "language": N_("a língua"), "exclude_language": N_("a língua"), "gender": N_("o gênero"), "period": N_("o período"),
    "country": N_("o país"), "city": N_("a cidade"), "place_sure": N_("a confiança do lugar"),
    "limit": N_("quantas"), "order": N_("a ordem"), "role": N_("o papel"), "exclude_role": N_("o papel"),
    "circle": N_("o círculo"), "named_circle": N_("o círculo"), "has_email": N_("os e-mails"),
    "last": N_("o último contato"), "first": N_("quando conheceu"), "org": N_("a empresa"),
    "channel": N_("o canal"), "place": N_("a cidade"), "title": N_("a profissão"), "calls": N_("as ligações"),
    "mentions": N_("o assunto"), "emails": N_("a sua lista de e-mails"), "exclude_emails": N_("a sua lista de e-mails"),
    "birthday": N_("o aniversário"), "counts": N_("as contagens"), "tool": N_("o tipo de pergunta"),
    "person": NX_("filtro", "a pessoa"),
}


class _TranslatedMap:
    """Read-only view translating an N_() table on lookup, never at module load."""

    def __init__(self, keys: dict[str, str], lang: str):
        self._keys = keys
        self._lang = lang

    def __getitem__(self, key: str) -> str:
        with i18n.using(self._lang):
            return t(self._keys[key])

    def get(self, key: str, default=None):
        return self[key] if key in self._keys else default

    def __contains__(self, key: object) -> bool:
        return key in self._keys

    def __iter__(self):
        return iter(self._keys)

    def __len__(self) -> int:
        return len(self._keys)


class _LabelMap:
    """Read-only view translating i18n.LABELS codes on lookup, never at module load."""

    def __init__(self, domain: str, codes: tuple[str, ...], lang: str):
        self._domain = domain
        self._codes = codes
        self._lang = lang

    def __getitem__(self, key: str) -> str:
        if key not in self._codes:
            raise KeyError(key)
        with i18n.using(self._lang):
            return label(self._domain, key)

    def get(self, key: str, default=None):
        return self[key] if key in self._codes else default

    def __contains__(self, key: object) -> bool:
        return key in self._codes

    def __iter__(self):
        return iter(self._codes)

    def __len__(self) -> int:
        return len(self._codes)


ORDER_SAY = {code: _TranslatedMap(_ORDER_KEYS, code) for code in ("pt", "en")}
ONE_SAY = {code: _TranslatedMap(_ONE_KEYS, code) for code in ("pt", "en")}
GROUP_SAY = {code: _TranslatedMap(_GROUP_KEYS, code) for code in ("pt", "en")}
ROLE_SAY_EN = _LabelMap("role", ROLES, "en")


def _n(n: int, lang: str | None = None) -> str:
    with _in_lang(lang):
        return fmt_num(n)


def _messages(n: int, lang: str | None = None) -> str:
    """'1 mensagem', '3 mensagens', '1 message'."""
    with _in_lang(lang):
        return tn(n, "{n} mensagem", "{n} mensagens")


def _calls(n: int, lang: str | None = None) -> str:
    """'1 ligação', '3 ligações', '1 call'."""
    with _in_lang(lang):
        return tn(n, "{n} ligação", "{n} ligações")


def _items(n: int, calls: bool = False, lang: str | None = None) -> str:
    return _calls(n, lang) if calls else _messages(n, lang)


def _month_name(month: int) -> str:
    """Long month name in the current language ('março', 'March', 'marzo')."""
    text = i18n.fmt_month(f"2000-{month:02d}", long=True)
    return text.replace(" de 2000", "").replace(" 2000", "").strip()


def _bound(low: int | None, high: int | None, lang: str | None = None, style=None, calls: bool = False) -> str | None:
    """A count of messages or calls, said with its noun and preserving the owner's comparator:
    'pelo menos 10 mensagens', 'mais de 3 mensagens', 'menos de 5 mensagens', 'no máximo 2 mensagens',
    'cerca de 5 mensagens (entre 3 e 7)'. None for no bound, 'at most 0' (said apart: 'nunca'),
    or 'at least 1' (said by the verb alone)."""
    with _in_lang(lang):
        low = low or None           # at least 0 is no bound
        if low is None and high is None or high == 0:
            return None
        if low is not None and high is not None:
            if isinstance(style, (list, tuple)) and len(style) == 2 and style[0] == "approx" and low < high:
                return t("cerca de {target} (entre {low} e {high})",
                         target=_items(style[1], calls), low=fmt_num(low), high=fmt_num(high))
            if low == high:
                return t("exatamente {items}", items=_items(low, calls))
            return t("entre {low} e {high}", low=fmt_num(low), high=_items(high, calls))
        if low is not None:
            if low <= 1:
                return None
            if style == "ge":
                return t("pelo menos {items}", items=_items(low, calls))
            return t("mais de {items}", items=_items(low - 1, calls))
        if style == "lt":
            return t("menos de {items}", items=_items(high + 1, calls))
        return t("no máximo {items}", items=_items(high, calls))


def _say_day(ts: int, lang: str | None = None) -> str:
    from .memoria import say_date

    return say_date(_day(ts), lang)


def _clauses(f: dict, lang: str | None = None) -> list[str]:
    """What narrows the list beyond the counts, each as a clause."""
    from .memoria import say_period

    with _in_lang(lang):
        out = []
        if roles := _as_list(f["role"]):
            if len(roles) == 1:
                out.append(t("com o papel “{role}”", role=role_name(roles[0])))
            else:
                out.append(t("com o papel {roles}", roles=i18n.join([f"“{role_name(r)}”" for r in roles], last="or")))
        if ex_roles := _as_list(f.get("exclude_role")):
            if len(ex_roles) == 1:
                out.append(t("que não têm o papel “{role}”", role=role_name(ex_roles[0])))
            else:
                out.append(t("que não têm o papel {roles}",
                             roles=i18n.join([f"“{role_name(r)}”" for r in ex_roles], last="or")))
        if langs := _as_list(f.get("language")):
            said = label("language", langs[0]) if len(langs) == 1 else i18n.join([label("language", c) for c in langs],
                                                                                 last="or")
            out.append(t("com quem você conversa em {lang}", lang=said))
        if ex_langs := _as_list(f.get("exclude_language")):
            if len(ex_langs) == 1:
                out.append(t("com quem você conversa em outra língua que não o {lang}",
                             lang=label("language", ex_langs[0])))
            else:
                out.append(t("com quem você conversa em outra língua que não {langs}",
                             langs=i18n.join([label("language", c) for c in ex_langs], last="or")))
        if genders := _as_list(f.get("gender")):
            g_words = {"f": t("mulheres"), "m": t("homens"), "none": t("sem gênero identificado")}
            out.append(i18n.join([g_words[g] for g in genders if g in g_words], last="or"))
        if countries := _as_list(f.get("country")):
            from . import places

            c_words = [t("sem lugar conhecido") if c == "none" else places.country_name(c) for c in countries]
            if countries == ["none"]:
                out.append(c_words[0])
            else:
                out.append(t("no país {countries}", countries=i18n.join(c_words, last="or")))
        if f.get("city"):
            if f["city"] == "none":
                out.append(t("sem cidade conhecida"))
            else:
                out.append(t("na cidade “{city}”", city=f["city"]))
        if f.get("place_sure") == "likely":
            out.append(t("com lugar só provável"))
        elif f.get("place_sure") == "sure":
            out.append(t("com lugar confirmado"))
        if words := f.get("mentions"):
            said = i18n.join([f"“{w}”" for w in words])
            if f.get("n_subject_circles"):
                out.append(tn(f["n_subject_circles"],
                              "que citaram {words} nas conversas com você ou estão no círculo com esse nome",
                              "que citaram {words} nas conversas com você ou estão nos {n} círculos com esse nome",
                              words=said))
            else:
                out.append(t("que citaram {words} nas conversas com você", words=said))
        if f.get("emails"):
            out.append(tn(len(f["emails"]), "que têm o e-mail da sua lista ({n} endereço)",
                          "que têm algum dos {n} e-mails da sua lista"))
        if f.get("exclude_emails"):
            out.append(tn(len(f["exclude_emails"]), "fora quem tem o e-mail da sua lista ({n} endereço)",
                          "fora quem tem algum dos {n} e-mails da sua lista"))
        if f.get("last_before"):
            out.append(t("sem contato desde {day} (mensagens e ligações contam)", day=_say_day(f["last_before"])))
        if f.get("last_after"):
            out.append(t("com algum contato desde {day} (mensagem ou ligação)", day=_say_day(f["last_after"])))
        if f.get("first_after") or f.get("first_before"):
            span = {"start": f.get("first_after") or interactions.MIN_TS,
                    "end": f.get("first_before") or _midnight(int(datetime.now(timezone.utc).timestamp())) + 86400}
            out.append(t("que você conheceu (primeiro contato) {period}", period=say_period(span)))
        if f.get("named_circle"):
            out.append(t("do círculo “{circle}”", circle=f["named_circle"]))
        if f.get("place"):
            out.append(t("que moram em “{place}” (pela cidade ou país do cartão)", place=f["place"]))
        if f.get("title"):
            out.append(t("com a profissão ou cargo “{title}” (pelo cartão)", title=f["title"]))
        if f.get("birthday_from"):
            if f.get("birthday_month"):
                said = t("em {month}", month=_month_name(f["birthday_month"]))
            elif f.get("birthday_msg"):
                said = render(f["birthday_msg"])
            else:
                cur = i18n.current()
                said = f.get("birthday_label" if cur == "pt" else "birthday_label_en") \
                    or _say_days(f["birthday_from"], f["birthday_to"])
            out.append(t("que fazem aniversário {when} (pelo cartão)", when=said))
        if f.get("org"):
            out.append(t("que trabalham em “{org}” (pelo domínio do e-mail ou pelo cartão)", org=f["org"]))
        return out


def _say_days(start: str, end: str, lang: str | None = None) -> str:
    """'de 1 de março a 31 de março', 'em 5 de maio': days of the year, with no year."""
    with _in_lang(lang):
        def day(md):
            m, d = int(md[:2]), int(md[3:])
            return t("{day} de {month}", day=d, month=_month_name(m))

        if start == end:
            return t("em {day}", day=day(start))
        return t("de {a} a {b}", a=day(start), b=day(end))


def role_name(role: str, lang: str | None = None) -> str:
    """'amigo', 'família' / 'friend', 'family': a role as the owner reads it."""
    with _in_lang(lang):
        return label("role", role)


def channel_say(channel: str, lang: str | None = None) -> str:
    """'e-mail e conversas um a um', 'só e-mail', 'só WhatsApp'."""
    with _in_lang(lang):
        key = _CHANNEL_KEYS.get(channel)
        if key:
            return t(key)
        name = MESSENGER_SAY.get(channel, label("channel", channel))
        return t("só {channel}", channel=name)


def _count_parts(f: dict, lang: str | None = None) -> list[tuple[str, bool]]:
    """The counts as clauses -> [(clause, is "at least one")]."""
    with _in_lang(lang):
        calls = bool(f.get("calls"))
        comps = f.get("comparators") or {}
        parts = []
        sent = _bound(f["min_sent"], f["max_sent"], style=comps.get("sent"), calls=calls)
        if sent:
            parts.append((t("para quem você fez {bound}", bound=sent) if calls
                          else t("a quem você mandou {bound}", bound=sent), False))
        elif (f["min_sent"] or 0) >= 1 and f["max_sent"] is None:
            parts.append((t("para quem você ligou") if calls
                          else t("a quem você mandou pelo menos 1 mensagem"), True))
        if f["max_sent"] == 0:
            parts.append((t("para quem você nunca ligou") if calls
                          else t("a quem você nunca escreveu"), False))
        received = _bound(f["min_received"], f["max_received"], style=comps.get("received"), calls=calls)
        if received:
            parts.append((t("que fizeram {bound} para você", bound=received) if calls
                          else t("que mandaram {bound} para você", bound=received), False))
        elif (f["min_received"] or 0) >= 1 and f["max_received"] is None:
            parts.append((t("que ligaram para você") if calls
                          else t("que escreveram para você"), True))
        if f["max_received"] == 0:
            parts.append((t("que nunca ligaram para você") if calls
                          else t("que nunca escreveram para você"), False))
        total = _bound(f["min_total"], f["max_total"], style=comps.get("total"), calls=calls)
        if total:
            parts.append((t("com quem você trocou {bound}, somando os dois lados", bound=total), False))
        elif (f["min_total"] or 0) >= 1 and f["max_total"] is None:
            parts.append((t("com quem você falou por telefone") if calls
                          else t("com quem você trocou alguma mensagem"), True))
        if f["max_total"] == 0:
            parts.append((t("com quem você nunca falou por telefone") if calls
                          else t("com quem você nunca trocou mensagens"), False))
        return parts


def _period_text(f: dict) -> str:
    from .memoria import say_period

    if f.get("period_msg"):
        return render(f["period_msg"])
    if f.get("start") is not None or f.get("end") is not None:
        return say_period({"start": f.get("start") or interactions.MIN_TS,
                           "end": f.get("end") or _midnight(int(datetime.now(timezone.utc).timestamp())) + 86400})
    cur = i18n.current()
    period = f.get("period_label" if cur == "pt" else "period_label_en") or f.get("period_label")
    if not period and (f["since_year"] or f["until_year"]):
        a, b = f["since_year"], f["until_year"]
        if a and b:
            period = t("de {a} a {b}", a=a, b=b)
        elif a:
            period = t("desde {a}", a=a)
        else:
            period = t("até {b}", b=b)
    return period or ""


def _order_text(f: dict) -> str:
    order, calls, direction = f["order"], bool(f.get("calls")), f.get("direction")
    if order == "recente" and direction == "in":
        return t("da última ligação recebida") if calls else t("da última mensagem recebida")
    if order == "recente" and direction == "out":
        return t("da última ligação feita") if calls else t("da última mensagem enviada")
    if calls and order in _ORDER_CALL_KEYS:
        return t(_ORDER_CALL_KEYS[order])
    return t(_ORDER_KEYS[order])


def _one_text(f: dict) -> str:
    order, calls, direction = f["order"], bool(f.get("calls")), f.get("direction")
    if order == "recente" and direction == "in":
        return t("a última pessoa que ligou para você") if calls else t("a última pessoa que escreveu para você")
    if order == "recente" and direction == "out":
        return t("a última pessoa para quem você ligou") if calls else t("a última pessoa a quem você escreveu")
    if calls and order in _ONE_CALL_KEYS:
        return t(_ONE_CALL_KEYS[order])
    return t(_ONE_KEYS[order])


def interpretation(f: dict, lang: str | None = None, singular: bool = False) -> str:
    """What was understood, in the owner's words: 'pessoas a quem você mandou mais de 3
    mensagens e que mandaram mais de 3 mensagens para você (e-mail e conversas um a um)', or,
    for one person, 'a pessoa mais próxima de você hoje, com o papel “amigo”'. The circle
    comes right after "pessoas", the channel right after the counts it narrows."""
    with _in_lang(lang):
        calls = bool(f.get("calls"))
        counts = _count_parts(f)
        if singular:     # "a pessoa que mais escreveu para você": no need to add "among those who wrote"
            counts = [c for c in counts if not c[1]]
        parts = [c for c, _ in counts]
        clauses = _clauses(f)
        people = t("pessoas")
        if f["circle"]:
            people += f" {t(_CIRCLE_KEYS[f['circle']])}"
        if parts:
            people += (", " if f["circle"] else " ") + i18n.join(parts)
        if singular:
            text = _one_text(f)
            if parts or f["circle"]:
                text = t("{one} entre as {people}", one=text, people=people)
        elif parts or clauses or f["circle"]:
            text = people
        else:
            text = t("todas as pessoas")
        if calls:
            if f["channel"] != "todos":
                text += " " + t("(ligações, {channel})", channel=channel_say(f["channel"]))
            else:
                text += " " + t("(ligações)")
        elif parts or f["channel"] != "todos":
            text += f" ({channel_say(f['channel'])})"
        if clauses:
            text += (", " if parts or f["circle"] or singular else " ") + ", ".join(clauses)
        if period := _period_text(f):
            text += f", {period}"
        if f["has_email"]:
            text += ", " + t("com e-mail (o melhor de cada pessoa; os mortos ficam de fora)")
        return text


def say_groups(groups: list[str], lang: str | None = None) -> str:
    with _in_lang(lang):
        said = []
        for g in groups:
            key = _GROUP_KEYS.get("counts" if g in COUNT_KEYS else g)
            word = t(key) if key else g
            if word not in said:
                said.append(word)
        return i18n.join(said)


def model_note(groups: list[str], lang: str | None = None) -> str:
    """'Lido pelo modelo local: a língua e o período; confira.'"""
    if not groups:
        return ""
    with _in_lang(lang):
        return t("Lido pelo modelo local: {groups}; confira.", groups=say_groups(groups))


def unused_note(words: list[str], lang: str | None = None) -> str:
    """The words no rule and no filter could use, said back: never dropped in silence."""
    if not words:
        return ""
    with _in_lang(lang):
        said = ", ".join(f"“{w}”" for w in words[:6])
        return t("Não usei: {words} — não sei filtrar por isso; diga de outro jeito se mudar a resposta.", words=said)


def describe(found: dict, lang: str | None = None, by_model=False, unused: list[str] = (), singular: bool = False,
             lead: str | None = None) -> str:
    """The answer's line: what was understood, what was read by the model or not used, how many
    match, how many are shown and in what order. `by_model` is True or the groups it read;
    `lead` is a sentence said before the result."""
    with _in_lang(lang):
        f, total, shown = found["filters"], found["total"], len(found["rows"])
        head = t("Entendi: {said}.", said=interpretation(f, singular=singular))
        if by_model:
            head += " " + (model_note(by_model) if isinstance(by_model, (list, tuple))
                           else t("(parte lida pelo modelo local: confira)"))
        if unused:
            head += " " + unused_note(list(unused))
        if lead:
            head += " " + lead
        if found.get("missing"):
            if "gender" in found["missing"] and "language" not in found["missing"] and "circles" not in found["missing"]:
                if not settings.get("estimate_gender"):
                    return head + " " + t("A estimativa de gênero está desligada nas preferências.")
                return head + " " + t("Ainda não sei o gênero de cada pessoa: atualize as pessoas (Fontes → Atualizar) e pergunte de novo.")
            if "place" in found["missing"] and "language" not in found["missing"] and "circles" not in found["missing"]:
                return head + " " + t("Ainda não sei o lugar de cada pessoa: atualize as pessoas (Fontes → Atualizar) e pergunte de novo.")
            if "circles" in found["missing"] and "language" not in found["missing"]:
                return head + " " + surface.say(
                    terminal=N_("Os círculos ainda não foram montados: rode `contacts circulos` e pergunte de novo."),
                    screen=N_(
                        "Os círculos ainda não foram montados: abra a tela Fontes, atualize a etapa Círculos e pergunte de novo."
                    ),
                )
            return head + " " + t("Ainda não sei a língua de cada pessoa: atualize as pessoas (Fontes → Atualizar) e pergunte de novo.")
        if not total:
            head += " " + t("Não encontrei ninguém assim.")
            return head + (" " + archive_note(found["archive_end"]) if found.get("archive_end") else "")
        if singular:
            return head + " " + one(found)
        order = _order_text(f)
        if shown >= total:
            tail = " " + tn(total, "É {n} pessoa, {order}.", "São {n} pessoas, {order}.", order=order)
        else:
            tail = " " + t("São {total}; aqui estão {shown}, {order}.",
                           total=fmt_num(total), shown=fmt_num(shown), order=order)
        if found["flagged"]:
            n = found["flagged"]
            tail += " " + tn(n, "{n} não deve ser contatada (sinalizadas, com o motivo).",
                             "{n} não devem ser contatadas (sinalizadas, com o motivo).")
        return head + tail


def archive_note(day: str, lang: str | None = None) -> str:
    """'Suas mensagens importadas vão até 20 de novembro de 2026.': why a recent period is empty."""
    from .memoria import say_date

    with _in_lang(lang):
        return t("Suas mensagens importadas vão até {date}.", date=say_date(day))


def one(found: dict, lang: str | None = None) -> str:
    """The answer to "who is the most...": the name, why, and the next few as context."""
    with _in_lang(lang):
        f = found["filters"]
        rows, order, calls, direction = found["rows"], f["order"], bool(f.get("calls")), f.get("direction")
        top = rows[0]
        name = top["name"] or top["uid"]
        if order == "proximidade":
            why = t(_WHY_CLOSE_KEY)
        elif order in ("volume", "menos"):
            if calls:
                why = t("{total} (você fez {sent}, recebeu {received})",
                        total=_calls(top["sent"] + top["received"]),
                        sent=fmt_num(top["sent"]), received=fmt_num(top["received"]))
            else:
                why = t("{total} (você mandou {sent}, recebeu {received})",
                        total=_messages(top["sent"] + top["received"]),
                        sent=fmt_num(top["sent"]), received=fmt_num(top["received"]))
        elif order == "recebidas":
            if calls:
                why = t("fez {received} para você (você fez {sent})",
                        received=_calls(top["received"]), sent=fmt_num(top["sent"]))
            else:
                why = t("mandou {received} para você (você mandou {sent})",
                        received=_messages(top["received"]), sent=fmt_num(top["sent"]))
        elif order == "enviadas":
            if calls:
                why = t("você fez {sent} (recebeu {received})",
                        sent=_calls(top["sent"]), received=fmt_num(top["received"]))
            else:
                why = t("você mandou {sent} (recebeu {received})",
                        sent=_messages(top["sent"]), received=fmt_num(top["received"]))
        elif order == "recente":
            day_said = _say_day_text(top["last"])
            if direction == "in":
                why = t("ligou para você em {date}", date=day_said) if calls else t("escreveu para você em {date}", date=day_said)
            elif direction == "out":
                why = t("você ligou em {date}", date=day_said) if calls else t("você escreveu em {date}", date=day_said)
            elif calls:
                why = t("última ligação em {date}", date=day_said)
            else:
                why = t("último contato em {date}", date=day_said)
        elif order == "antigo":
            why = t("primeiro contato em {date}", date=_say_day_text(top["first"]))
        else:
            why = ""
        text = t("É {name} — {why}.", name=name, why=why) if why else t("É {name}.", name=name)
        if top.get("dnc"):
            text += " " + t("(não contatar: {reason})", reason=render(top.get("dnc_msg") or dnc_msg(top["dnc"])))
        after = [r["name"] or r["uid"] for r in rows[1:]]
        if after:
            text += " " + t("Depois vêm {names}.", names=i18n.join(after))
        return text


def _say_day_text(day: str | None, lang: str | None = None) -> str:
    from .memoria import say_date

    return say_date(day, lang)


def unread(numbers: list[str], lang: str | None = None) -> str:
    """The numbers the rules could not place, said back, with a phrasing they read."""
    with _in_lang(lang):
        said = ", ".join(f"“{n}”" for n in numbers)
        return t("Não soube onde usar {said}: diga, por exemplo, “pessoas que me mandaram mais de 5 mensagens” "
                 "ou “a quem mandei pelo menos 5 e-mails”.", said=said)
