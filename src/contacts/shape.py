"""Numeric and categorical archive shape (`shape.json`), strict validator, salted collision
filter, and byte-level privacy leak scanner for disguised demonstration databases.

Privacy by construction:
1. `extract(con)` reads the user's database strictly read-only (`mode=ro`) with aggregate SQL,
   turning people, companies, circles, and group chats into positional indices (`0..N-1`) and
   coarsening dates to months (`YYYY-MM-01`) or years (`YYYY`).
2. `check(d)` recursively rejects any string, key, or number outside small closed sets, valid
   ISO dates (`YYYY` or `YYYY-MM-DD`), booleans, and bounded non-negative integers.
3. `build_avoid(source_con)` hashes real names, handles, phones, companies, titles, secrets,
   and >=25-char sentences in memory with a random per-run salt (never storing plaintext) so
   the generator avoids collisions without ever seeing real names.
4. `leaks(source_con, folder)` scans every file inside the generated demo folder (databases,
   FTS5 search index, preferences, `shape.json`, photos, keys, logs): its raw bytes and, for
   SQLite files, every value of every table (columns of a row are stored side by side, so a
   whole name next to another text has no edge in the raw bytes). It returns the number of
   occurrences of any identifier, name, company, title, preference secret, or >=25-char text
   from the source archive.
   - Where there is text (a text value, a text file) everything is looked for, single words
     included. Among bytes that are not text (the pages of a database, packed numbers, a search
     index, a picture) a few bytes now and then spell a short word, so only what cannot be
     there by accident counts: addresses, links, names of two words or more, long sentences.
   - What the program itself writes for every owner never counts: text found in its own code
     (`_program_strings`, read from the code only, never from values held while running) and
     in the source's own table definitions.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import contextlib
from datetime import date, datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time
import unicodedata
from typing import Callable

from . import i18n, people_query, story_notes
from .i18n import N_, t

SHAPE_VERSION = 1
MIN_PEOPLE = 30
DEFAULT_MAX_PEOPLE = 1500
DEFAULT_MAX_MESSAGES = 400_000
MAX_ORGS = 120
MAX_LISTS = 60
MAX_GROUPS = 250
MAX_CIRCLES = 120
MAX_INT = 50_000_000
MIN_YEAR = 1970
MAX_YEAR = 2100

# Closed vocabularies allowed anywhere inside `shape.json`.
LANG_CODES = frozenset({"pt", "en", "it", "es", "fr", "de"})
REGION_CODES = frozenset({
    "BR", "PT", "US", "GB", "IT", "ES", "FR", "DE", "CA", "IE", "AR", "MX", "CL", "CO", "UY",
    "PE", "AU", "NZ", "CH", "NL", "BE", "AT", "SE", "NO", "DK", "FI", "PL", "CZ", "GR", "IL",
    "IN", "JP", "KR", "CN", "ZA", "OTHER",
})
ENTITY_KINDS = frozenset({"pessoa", "organizacao", "lista"})
LAYER_CODES = frozenset({"conversou", "so_voce", "so_elas", "so_grupos", "so_listas", "so_contatos"})
CHANNEL_CODES = frozenset({
    "email", "whatsapp", "signal", "telegram", "linkedin", "facebook", "instagram", "twitter", "icq", "sms",
})
SOURCE_CODES = frozenset({
    "gmail", "email", "agenda", "whatsapp", "signal", "telegram", "linkedin", "facebook",
    "instagram", "twitter", "icq", "pasta", "list", "org", "domain",
})
IDENTITY_KINDS = frozenset({
    "email", "phone", "whatsapp", "signal", "telegram", "linkedin", "facebook", "instagram", "twitter", "icq",
})
DIRECTION_CODES = frozenset({"in", "out", "call", "voice_in", "voice_out"})
ROLE_CODES = frozenset({
    "familia", "romance", "amigo", "socio", "equipe", "colega", "negocios", "academico", "prestador", "conhecido",
})
ROLE_WHEN_CODES = frozenset({"hoje", "passado", "sempre"})
CIRCLE_KIND_CODES = frozenset({
    "whatsapp", "telegram", "signal", "list", "org", "domain", "facebook", "instagram", "linkedin", "twitter", "group",
})

CLOSED_WORDS = (
    LANG_CODES
    | REGION_CODES
    | ENTITY_KINDS
    | LAYER_CODES
    | CHANNEL_CODES
    | SOURCE_CODES
    | IDENTITY_KINDS
    | DIRECTION_CODES
    | ROLE_CODES
    | ROLE_WHEN_CODES
    | CIRCLE_KIND_CODES
)

SCHEMA_KEYS = frozenset({
    "version", "owner", "lang", "region", "first_year", "last_year", "n_emails",
    "totals", "people", "people_with_contact", "orgs", "lists", "messages",
    "by_layer", "by_source", "by_year",
    "n_people", "first_month", "last_month",
    "circles", "size", "kind", "parent", "years",
    "groups", "source", "members", "from_me",
    "layer", "today", "peak", "has_story", "in_agenda", "identities", "cards",
    "roles", "role", "when", "contact",
    "rest", "by_card", "by_identity", "messages_in", "messages_out",
})

_ROLE_REMAP = {
    "prestador_de_servico": "prestador",
    "conjuge_ou_namoro": "romance",
    "colega_de_trabalho": "colega",
    "colega_de_estudo": "academico",
    "cliente": "negocios",
}

_ISO_YEAR_RE = re.compile(r"^\d{4}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RE_PREFIX = re.compile(r"^(?:(?:re|fwd|fw|enc|res|tr|aw|sv|r)\s*:\s*)+", re.IGNORECASE)
# The date a note opens with, however it is written: "2019-04:", "**2019-04-02** –", "[2019 a 2020] -",
# "2019-04-02 14:30:", "2019-04-02/05:". What is left is looked for on its own.
_NOTE_DAY = r"(?:(?:19|20)\d\d(?:[-/.]\d{1,2}){0,2}|\d{1,2}(?:[-/.]\d{1,2})?)(?:[ T]\d{1,2}:\d\d(?::\d\d)?)?"
_NOTE_DATE_PREFIX = re.compile(
    r"^\s*(?:[-*•–—]\s*|\d{1,2}[.)]\s+)?[*_(\[]*(?=(?:19|20)\d\d)"
    rf"(?:{_NOTE_DAY}(?:\s*(?:[-–—/~,]|\.\.+|\b(?:a|e|y|to|and|until|até|ate|al)\b)\s*{_NOTE_DAY})*[*_)\]]*\s*(?::|[–—-](?=\s))[*_\s]*"
    r"|[^\n:]{0,44}:[*\s]*|\d{4}-\d\d(?:-\d\d)?\s+)")
_SENTENCE_SPLIT = re.compile(r"[\r\n.!?;]+")
_DIGITS_ONLY = re.compile(r"\D+")
_WS_RE = re.compile(r"\s+")
_UTF8_LATIN_UPPER = re.compile(rb"\xc3([\x80-\x96\x98-\x9e])")
_UTF8_CHAR = rb"(?:[a-z0-9]|[\xc2-\xf4][\x80-\xbf]{1,3})"
_BYTE_TOKEN_4 = re.compile(_UTF8_CHAR + rb"{4,}")
_DIGIT_TOKEN_8 = re.compile(rb"\d{8,}")
_RUN_OF_WORDS = re.compile(_UTF8_CHAR + rb"+(?:,?[ .@_/-]" + _UTF8_CHAR + rb"+)+")
_PAIR_SEP = re.compile(rb",?[ .@_/-]")
_ENDS_UTF8_CHAR = re.compile(_UTF8_CHAR + rb"$")
_UTF8_RUN = re.compile(_UTF8_CHAR + rb"+")
_MAX_NEEDLE_WORDS = 12       # words in a name, title or address looked up inside an invented text
_NAME_WORDS = 4              # a candidate of up to this many words is asked about as a name
_PHONE_LIKE = re.compile(r"\+?\d[\d ().\-/]{5,}\d")   # one phone number as people write it
_PHONE_MAX_DIGITS = 15   # the longest a phone number can be (E.164)
_MAX_SENTENCE_WORDS = 60     # a sentence is cut at 120 characters
_STARTS_UTF8_CHAR = re.compile(rb"^" + _UTF8_CHAR)
_CHUNK_SIZE = 8 * 1024 * 1024
_CHUNK_OVERLAP = 16 * 1024


class ShapeError(ValueError):
    """Raised when a shape dictionary violates the closed-vocabulary / numeric schema."""


class ShapeTooSmallError(ValueError):
    """Raised when the source database has fewer than `MIN_PEOPLE` people with contact."""

    def __init__(self, n_people: int, minimum: int = MIN_PEOPLE) -> None:
        self.n_people = int(n_people)
        self.minimum = int(minimum)
        super().__init__(f"too few people with contact ({self.n_people} < {self.minimum})")


class ShapeLeakError(RuntimeError):
    """Raised when `leaks()` finds one or more source occurrences in the generated folder."""

    def __init__(self, count: int) -> None:
        self.count = int(count)
        super().__init__(f"leak check found {self.count} occurrence(s)")


_EXHAUSTED_MESSAGES = {
    "person": N_("Não foi possível sortear um nome de pessoa inventado sem colisão."),
    "organization": N_("Não foi possível sortear uma organização inventada sem colisão."),
    "email": N_("Não foi possível sortear um endereço de e-mail inventado sem colisão."),
    "phone": N_("Não foi possível sortear um telefone inventado sem colisão."),
    "handle": N_("Não foi possível sortear um identificador inventado sem colisão."),
    "group": N_("Não foi possível sortear um grupo inventado sem colisão."),
    "list": N_("Não foi possível sortear uma lista inventada sem colisão."),
    "dialogue": N_("Não foi possível sortear uma mensagem inventada sem colisão."),
    "story": N_("Não foi possível sortear uma história inventada sem colisão."),
    "campaign": N_("Não foi possível sortear uma campanha inventada sem colisão."),
    "topic": N_("Não foi possível sortear um tema inventado sem colisão."),
}


class ShapeExhaustedError(RuntimeError):
    """Raised when `avoid` rejects every candidate for a value kind within the attempt cap."""

    def __init__(self, kind: str) -> None:
        clean_kind = kind if kind in _EXHAUSTED_MESSAGES else "person"
        self.kind = clean_kind
        super().__init__(t(_EXHAUSTED_MESSAGES[clean_kind]))


# ------------------------------------------------------------------ validation (`check`)


def _is_iso_year(val: str) -> bool:
    if not isinstance(val, str) or not _ISO_YEAR_RE.match(val):
        return False
    yr = int(val)
    return MIN_YEAR <= yr <= MAX_YEAR


def _is_iso_full_date(val: str) -> bool:
    if not isinstance(val, str) or not _ISO_DATE_RE.match(val):
        return False
    try:
        dt = date.fromisoformat(val)
    except ValueError:
        return False
    return MIN_YEAR <= dt.year <= MAX_YEAR


def _is_iso_date(val: str) -> bool:
    return _is_iso_year(val) or _is_iso_full_date(val)


def _is_bounded_int(val: object, lo: int = 0, hi: int = MAX_INT) -> bool:
    return type(val) is int and lo <= val <= hi


def _walk_firewall(node: object, where: str = "$", depth: int = 0) -> None:
    """Universal recursive firewall: no free text, no floats, no None, no unknown keys at any depth."""
    if depth > 12:
        raise ShapeError(f"nesting too deep at {where}")
    if type(node) is dict:
        if len(node) > MAX_INT:
            raise ShapeError(f"mapping too large at {where}")
        for k, v in node.items():
            if type(k) is not str or not (k in SCHEMA_KEYS or k in CLOSED_WORDS or _is_iso_year(k)):
                raise ShapeError(f"disallowed key at {where}")
            _walk_firewall(v, f"{where}.{k}", depth + 1)
        return
    if type(node) is list:
        if len(node) > MAX_INT:
            raise ShapeError(f"list too large at {where}")
        for idx, item in enumerate(node):
            _walk_firewall(item, f"{where}[{idx}]", depth + 1)
        return
    if type(node) is bool:
        return
    if type(node) is int:
        if not (0 <= node <= MAX_INT):
            raise ShapeError(f"integer out of bounds at {where}")
        return
    if type(node) is str:
        if node in CLOSED_WORDS or _is_iso_date(node):
            return
        raise ShapeError(f"disallowed string value at {where}")
    raise ShapeError(f"disallowed value type {type(node).__name__} at {where}")


def _require_keys(obj: object, required: set[str], optional: set[str], where: str) -> dict:
    if type(obj) is not dict:
        raise ShapeError(f"expected object at {where}")
    keys = set(obj.keys())
    if not required <= keys:
        raise ShapeError(f"missing required keys at {where}")
    if not keys <= (required | optional):
        raise ShapeError(f"unexpected keys at {where}")
    return obj


def _require_code_map(obj: object, allowed_keys: frozenset[str] | None, where: str, *, year_keys: bool = False) -> dict:
    if type(obj) is not dict:
        raise ShapeError(f"expected mapping at {where}")
    for k, v in obj.items():
        if year_keys:
            if not _is_iso_year(k):
                raise ShapeError(f"expected ISO year key at {where}")
        elif allowed_keys is not None and k not in allowed_keys:
            raise ShapeError(f"invalid code key at {where}")
        if not _is_bounded_int(v):
            raise ShapeError(f"expected integer count at {where}.{k}")
    return obj


def check(d: object) -> dict:
    """Validate `d` strictly against closed sets, bounded integers, booleans, and ISO dates.

    Returns `d` unchanged if valid; raises `ShapeError` on any violation.
    """
    _walk_firewall(d)
    top = _require_keys(
        d,
        {"version", "owner", "totals", "orgs", "circles", "groups", "people", "rest"},
        set(),
        "$",
    )
    if top["version"] != SHAPE_VERSION:
        raise ShapeError("unsupported shape version")

    owner = _require_keys(top["owner"], {"lang", "region", "first_year", "last_year", "n_emails"}, set(), "$.owner")
    if owner["lang"] not in LANG_CODES:
        raise ShapeError("invalid owner.lang")
    if owner["region"] not in REGION_CODES:
        raise ShapeError("invalid owner.region")
    if not (_is_iso_year(owner["first_year"]) and _is_iso_year(owner["last_year"])):
        raise ShapeError("invalid owner years")
    if not _is_bounded_int(owner["n_emails"], 1, 50):
        raise ShapeError("invalid owner.n_emails")

    totals = _require_keys(
        top["totals"],
        {"people", "people_with_contact", "orgs", "lists", "messages", "by_layer", "by_source", "by_year"},
        set(),
        "$.totals",
    )
    for k in ("people", "people_with_contact", "orgs", "lists", "messages"):
        if not _is_bounded_int(totals[k]):
            raise ShapeError(f"invalid totals.{k}")
    _require_code_map(totals["by_layer"], LAYER_CODES, "$.totals.by_layer")
    _require_code_map(totals["by_source"], SOURCE_CODES, "$.totals.by_source")
    if type(totals["by_year"]) is not dict:
        raise ShapeError("expected totals.by_year dict")
    for yr, ch_map in totals["by_year"].items():
        if not _is_iso_year(yr):
            raise ShapeError("invalid year in totals.by_year")
        _require_code_map(ch_map, CHANNEL_CODES, f"$.totals.by_year.{yr}")

    orgs = top["orgs"]
    if type(orgs) is not list:
        raise ShapeError("expected orgs list")
    for idx, org in enumerate(orgs):
        o = _require_keys(org, {"n_people", "by_year"}, {"first_month", "last_month"}, f"$.orgs[{idx}]")
        if not _is_bounded_int(o["n_people"]):
            raise ShapeError(f"invalid orgs[{idx}].n_people")
        for mk in ("first_month", "last_month"):
            if mk in o and not _is_iso_full_date(o[mk]):
                raise ShapeError(f"invalid orgs[{idx}].{mk}")
        _require_code_map(o["by_year"], None, f"$.orgs[{idx}].by_year", year_keys=True)

    circles = top["circles"]
    if type(circles) is not list:
        raise ShapeError("expected circles list")
    n_circles = len(circles)
    for idx, circ in enumerate(circles):
        c = _require_keys(
            circ,
            {"size", "kind", "first_year", "last_year", "parent", "years"},
            set(),
            f"$.circles[{idx}]",
        )
        if not _is_bounded_int(c["size"]):
            raise ShapeError(f"invalid circles[{idx}].size")
        if c["kind"] not in CIRCLE_KIND_CODES:
            raise ShapeError(f"invalid circles[{idx}].kind")
        if not (_is_iso_year(c["first_year"]) and _is_iso_year(c["last_year"])):
            raise ShapeError(f"invalid circles[{idx}] years")
        if type(c["parent"]) is not list or len(c["parent"]) > 1:
            raise ShapeError(f"invalid circles[{idx}].parent")
        if c["parent"] and (not _is_bounded_int(c["parent"][0], 0, max(0, n_circles - 1)) or c["parent"][0] == idx):
            raise ShapeError(f"invalid circles[{idx}].parent index")
        _require_code_map(c["years"], None, f"$.circles[{idx}].years", year_keys=True)

    groups = top["groups"]
    people = top["people"]
    if type(groups) is not list or type(people) is not list:
        raise ShapeError("expected groups and people lists")
    n_people = len(people)
    n_groups = len(groups)
    n_orgs = len(orgs)

    for idx, grp in enumerate(groups):
        g = _require_keys(grp, {"source", "size", "members", "by_year", "from_me"}, set(), f"$.groups[{idx}]")
        if g["source"] not in CHANNEL_CODES:
            raise ShapeError(f"invalid groups[{idx}].source")
        if not (_is_bounded_int(g["size"]) and _is_bounded_int(g["from_me"])):
            raise ShapeError(f"invalid groups[{idx}] counts")
        if type(g["members"]) is not list or not all(_is_bounded_int(m, 0, max(0, n_people - 1)) for m in g["members"]) or (not n_people and g["members"]):
            raise ShapeError(f"invalid groups[{idx}].members")
        _require_code_map(g["by_year"], None, f"$.groups[{idx}].by_year", year_keys=True)

    for idx, person in enumerate(people):
        p = _require_keys(
            person,
            {
                "kind", "layer", "today", "peak", "lang", "has_story", "in_agenda",
                "identities", "cards", "roles", "circles", "groups", "orgs", "contact",
            },
            {"first_month", "last_month"},
            f"$.people[{idx}]",
        )
        if p["kind"] not in ENTITY_KINDS:
            raise ShapeError(f"invalid people[{idx}].kind")
        if p["layer"] not in (LAYER_CODES | ENTITY_KINDS):
            raise ShapeError(f"invalid people[{idx}].layer")
        if not (_is_bounded_int(p["today"], 0, 100) and _is_bounded_int(p["peak"], 0, 100)):
            raise ShapeError(f"invalid people[{idx}] closeness")
        if p["lang"] not in LANG_CODES:
            raise ShapeError(f"invalid people[{idx}].lang")
        if type(p["has_story"]) is not bool or type(p["in_agenda"]) is not bool:
            raise ShapeError(f"invalid people[{idx}] flags")
        for mk in ("first_month", "last_month"):
            if mk in p and not _is_iso_full_date(p[mk]):
                raise ShapeError(f"invalid people[{idx}].{mk}")
        _require_code_map(p["identities"], IDENTITY_KINDS, f"$.people[{idx}].identities")
        if type(p["cards"]) is not list or not all(c in SOURCE_CODES for c in p["cards"]):
            raise ShapeError(f"invalid people[{idx}].cards")
        if type(p["roles"]) is not list:
            raise ShapeError(f"invalid people[{idx}].roles")
        for r_idx, rl in enumerate(p["roles"]):
            ro = _require_keys(rl, {"role", "when"}, set(), f"$.people[{idx}].roles[{r_idx}]")
            if ro["role"] not in ROLE_CODES or ro["when"] not in ROLE_WHEN_CODES:
                raise ShapeError(f"invalid people[{idx}].roles[{r_idx}]")
        if type(p["circles"]) is not list or (p["circles"] and (not n_circles or not all(_is_bounded_int(x, 0, n_circles - 1) for x in p["circles"]))):
            raise ShapeError(f"invalid people[{idx}].circles")
        if type(p["groups"]) is not list or (p["groups"] and (not n_groups or not all(_is_bounded_int(x, 0, n_groups - 1) for x in p["groups"]))):
            raise ShapeError(f"invalid people[{idx}].groups")
        if type(p["orgs"]) is not list or len(p["orgs"]) > 3 or (p["orgs"] and (not n_orgs or not all(_is_bounded_int(x, 0, n_orgs - 1) for x in p["orgs"]))):
            raise ShapeError(f"invalid people[{idx}].orgs")
        if type(p["contact"]) is not dict:
            raise ShapeError(f"invalid people[{idx}].contact")
        for yr, ch_map in p["contact"].items():
            if not _is_iso_year(yr) or type(ch_map) is not dict:
                raise ShapeError(f"invalid people[{idx}].contact.{yr}")
            for ch, dir_map in ch_map.items():
                if ch not in CHANNEL_CODES:
                    raise ShapeError(f"invalid people[{idx}].contact.{yr}.{ch}")
                _require_code_map(dir_map, DIRECTION_CODES, f"$.people[{idx}].contact.{yr}.{ch}")

    rest = _require_keys(
        top["rest"],
        {"people", "orgs", "lists", "by_layer", "by_card", "by_identity", "messages_in", "messages_out"},
        set(),
        "$.rest",
    )
    for k in ("people", "orgs", "lists", "messages_in", "messages_out"):
        if not _is_bounded_int(rest[k]):
            raise ShapeError(f"invalid rest.{k}")
    _require_code_map(rest["by_layer"], LAYER_CODES, "$.rest.by_layer")
    _require_code_map(rest["by_card"], SOURCE_CODES, "$.rest.by_card")
    _require_code_map(rest["by_identity"], IDENTITY_KINDS, "$.rest.by_identity")

    return top


# ------------------------------------------------------------------ read-only queries


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def has_real_data(con: sqlite3.Connection) -> bool:
    """True when `con` actually contains imported records or built people (never disk-only files)."""
    have = _tables(con)
    if "people" in have and con.execute("SELECT 1 FROM people WHERE is_me = 0 LIMIT 1").fetchone():
        return True
    for tbl in ("messages", "chat_messages", "cards", "social_events"):
        if tbl in have and con.execute(f"SELECT 1 FROM {tbl} LIMIT 1").fetchone():
            return True
    return False


def count_people_with_contact(con: sqlite3.Connection) -> int:
    """Count real people (`is_me = 0`, person kind) who had at least one 1-on-1 message or call."""
    have = _tables(con)
    if "people" not in have:
        return 0
    cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    kind_where = "AND p.kind = 'pessoa'" if "kind" in cols else ""
    row = con.execute(
        f"""
        SELECT COUNT(*) FROM people p
        WHERE p.is_me = 0 {kind_where}
          AND (COALESCE(p.n_in_personal, 0) + COALESCE(p.n_out, 0)
               + COALESCE(p.chat_in, 0) + COALESCE(p.chat_out, 0)) > 0
        """
    ).fetchone()
    return int(row[0] or 0)


def _clamp_year(yr: int) -> int | None:
    now_yr = max(2026, datetime.now(timezone.utc).year)
    if 1990 <= yr <= now_yr:
        return yr
    return None


def _month_from_ts(ts: int | float | None) -> str | None:
    if not ts or ts < 631152000:  # 1990-01-01
        return None
    try:
        dt = datetime.fromtimestamp(int(ts), timezone.utc)
    except (OSError, OverflowError, ValueError):
        return None
    if _clamp_year(dt.year) is None:
        return None
    return f"{dt.year:04d}-{dt.month:02d}-01"


def _month_from_day(day: str | None) -> str | None:
    if not day or len(day) < 7:
        return None
    try:
        yr = int(day[:4])
        mo = int(day[5:7])
    except ValueError:
        return None
    if _clamp_year(yr) is None or not (1 <= mo <= 12):
        return None
    return f"{yr:04d}-{mo:02d}-01"


def _person_layer(wrote: int, got: int, n_groups: int, n_cards: int, n_emails: int) -> str:
    if wrote > 0 and got > 0:
        return "conversou"
    if wrote > 0 and got == 0:
        return "so_voce"
    if wrote == 0 and got > 0:
        return "so_elas"
    if n_groups > 0:
        return "so_grupos"
    if n_cards == 0 and n_emails > 0:
        return "so_listas"
    return "so_contatos"


def _read_owner_codes(config_path: Path | None, owner_lang: str | None, owner_region: str | None) -> tuple[str, str]:
    raw_lang = owner_lang
    raw_region = owner_region
    if (raw_lang is None or raw_region is None) and config_path is not None and config_path.is_file():
        with contextlib.suppress(OSError, ValueError, TypeError):
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                if raw_lang is None and isinstance(cfg.get("language"), str):
                    raw_lang = cfg["language"]
                if raw_region is None and isinstance(cfg.get("default_region"), str):
                    raw_region = cfg["default_region"]
    lang = raw_lang if raw_lang in LANG_CODES else "pt"
    default_reg = "BR" if lang == "pt" else ("IT" if lang == "it" else ("ES" if lang == "es" else "GB"))
    region = raw_region if raw_region in REGION_CODES else default_reg
    return lang, region


def extract(
    con: sqlite3.Connection,
    *,
    max_people: int = DEFAULT_MAX_PEOPLE,
    owner_lang: str | None = None,
    owner_region: str | None = None,
    config_path: Path | None = None,
) -> dict:
    """Extract the strictly numerical and closed-code shape of `con` (read-only safe)."""
    have = _tables(con)
    n_contact = count_people_with_contact(con)
    if n_contact < MIN_PEOPLE:
        raise ShapeTooSmallError(n_contact, MIN_PEOPLE)

    lang, region = _read_owner_codes(config_path, owner_lang, owner_region)
    n_owner_emails = 1
    if "me" in have:
        cnt = con.execute(
            "SELECT COUNT(*) FROM me WHERE confirmed = 1 OR (confirmed IS NULL AND source IN ('seed', 'owner'))"
        ).fetchone()[0]
        n_owner_emails = max(1, min(20, int(cnt or 1)))

    p_cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    kind_expr = "p.kind" if "kind" in p_cols else "'pessoa'"
    has_closeness = "closeness" in have
    if has_closeness:
        p_rows = con.execute(
            f"""
            SELECT p.id, {kind_expr}, p.in_agenda,
                   COALESCE(p.n_emails, 0), COALESCE(p.n_phones, 0), COALESCE(p.n_cards, 0),
                   COALESCE(p.n_in_personal, 0), COALESCE(p.n_out, 0),
                   COALESCE(p.chat_in, 0), COALESCE(p.chat_out, 0), COALESCE(p.n_groups, 0),
                   p.first_ts, p.last_ts, p.chat_first_ts, p.chat_last_ts,
                   c.today, c.peak, c.first_day, c.last_day
            FROM people p
            LEFT JOIN closeness c ON c.person_id = p.id
            WHERE p.is_me = 0
            """
        ).fetchall()
    else:
        p_rows = con.execute(
            f"""
            SELECT p.id, {kind_expr}, p.in_agenda,
                   COALESCE(p.n_emails, 0), COALESCE(p.n_phones, 0), COALESCE(p.n_cards, 0),
                   COALESCE(p.n_in_personal, 0), COALESCE(p.n_out, 0),
                   COALESCE(p.chat_in, 0), COALESCE(p.chat_out, 0), COALESCE(p.n_groups, 0),
                   p.first_ts, p.last_ts, p.chat_first_ts, p.chat_last_ts,
                   NULL, NULL, NULL, NULL
            FROM people p
            WHERE p.is_me = 0
            """
        ).fetchall()

    pessoas_all: list[dict] = []
    orgs_all: list[dict] = []
    by_layer_totals: Counter[str] = Counter()

    for (
        pid, pkind, in_ag, n_em, n_ph, n_cd, n_in_p, n_out_p, ch_in, ch_out, n_grp,
        f_ts, l_ts, cf_ts, cl_ts, c_today, c_peak, c_fday, c_lday,
    ) in p_rows:
        wrote = int(n_out_p) + int(ch_out)
        got = int(n_in_p) + int(ch_in)
        ts_candidates = [t_v for t_v in (f_ts, l_ts, cf_ts, cl_ts) if t_v and t_v >= 631152000]
        first_m = _month_from_day(c_fday) or (_month_from_ts(min(ts_candidates)) if ts_candidates else None)
        last_m = _month_from_day(c_lday) or (_month_from_ts(max(ts_candidates)) if ts_candidates else None)
        if first_m and last_m and first_m > last_m:
            first_m, last_m = last_m, first_m
        entry = {
            "pid": int(pid),
            "in_agenda": bool(in_ag),
            "n_emails": int(n_em),
            "n_phones": int(n_ph),
            "n_cards": int(n_cd),
            "wrote": wrote,
            "got": got,
            "n_groups": int(n_grp),
            "today": max(0, min(100, round(float(c_today)))) if c_today is not None else 0,
            "peak": max(0, min(100, round(float(c_peak)))) if c_peak is not None else 0,
            "ranked": c_today is not None,
            "score": max(float(c_today or 0.0), float(c_peak or 0.0) * 0.6),
            "first_month": first_m,
            "last_month": last_m,
        }
        if pkind == "pessoa":
            layer = _person_layer(wrote, got, int(n_grp), int(n_cd), int(n_em))
            entry["layer"] = layer
            by_layer_totals[layer] += 1
            pessoas_all.append(entry)
        else:
            orgs_all.append(entry)

    # Order people by presence (ranked closeness first, then message volume, groups, cards).
    pessoas_all.sort(
        key=lambda e: (e["ranked"], e["score"], e["today"], e["wrote"] + e["got"], e["n_groups"], e["n_cards"], -e["pid"]),
        reverse=True,
    )

    cap_p = max(MIN_PEOPLE, int(max_people))
    kept_pessoas = pessoas_all[:cap_p]
    rest_pessoas = pessoas_all[cap_p:]
    kept_pid_to_pos: dict[int, int] = {e["pid"]: idx for idx, e in enumerate(kept_pessoas)}
    rest_pids: set[int] = {e["pid"] for e in rest_pessoas}

    # --- Workplace links between people and organisations (in memory only; names/domains never leave) ---
    person_to_org_pids: defaultdict[int, set[int]] = defaultdict(set)
    org_people_count: Counter[int] = Counter()
    if orgs_all and {"person_identities", "identities"} <= have:
        from .circles import base_domain, org_key
        from .dossier import _free_mail

        org_pid_set = {o["pid"] for o in orgs_all}
        real_pid_set = {p["pid"] for p in pessoas_all}
        domain_to_orgs: defaultdict[str, list[int]] = defaultdict(list)
        key_to_orgs: defaultdict[str, list[int]] = defaultdict(list)

        for pid, o_name in con.execute("SELECT id, name FROM people WHERE is_me = 0 AND name IS NOT NULL AND name != ''"):
            if pid in org_pid_set:
                if ok := org_key(o_name):
                    key_to_orgs[ok].append(pid)

        for pid, em in con.execute(
            "SELECT pi.person_id, i.value FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " WHERE instr(i.value, '@') > 0"
        ):
            dom = em.rsplit("@", 1)[-1].lower()
            if not dom or _free_mail(dom):
                continue
            bdom = base_domain(dom)
            if pid in org_pid_set:
                domain_to_orgs[bdom].append(pid)

        if domain_to_orgs:
            for pid, em in con.execute(
                "SELECT pi.person_id, i.value FROM person_identities pi"
                " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
                " WHERE instr(i.value, '@') > 0"
            ):
                if pid not in real_pid_set:
                    continue
                dom = em.rsplit("@", 1)[-1].lower()
                if dom and not _free_mail(dom):
                    for opid in domain_to_orgs.get(base_domain(dom), ()):
                        person_to_org_pids[pid].add(opid)

        if key_to_orgs and {"cards", "person_cards"} <= have:
            for pid, c_org in con.execute(
                "SELECT pc.person_id, c.org FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
                " WHERE c.org IS NOT NULL AND c.org != ''"
            ):
                if pid not in real_pid_set:
                    continue
                if ok := org_key(c_org):
                    for opid in key_to_orgs.get(ok, ()):
                        person_to_org_pids[pid].add(opid)

        for pid, opids in person_to_org_pids.items():
            for opid in opids:
                org_people_count[opid] += 1

    orgs_all.sort(
        key=lambda o: (org_people_count[o["pid"]] > 0, org_people_count[o["pid"]], o["wrote"] + o["got"], -o["pid"]),
        reverse=True,
    )
    kept_orgs = orgs_all[:MAX_ORGS]
    rest_orgs_n = max(0, len(orgs_all) - len(kept_orgs))
    org_pid_to_org_pos: dict[int, int] = {o["pid"]: idx for idx, o in enumerate(kept_orgs)}

    # --- Mailing lists (`email_lists`) ---
    orig_lists = 0
    kept_lists: list[dict] = []
    if "email_lists" in have:
        orig_lists = int(con.execute("SELECT COUNT(*) FROM email_lists").fetchone()[0] or 0)
        if "message_addresses" in have and "messages" in have:
            l_rows = con.execute(
                """
                SELECT l.address_id, strftime('%Y', m.ts, 'unixepoch') AS yr, COUNT(DISTINCT a.message_id)
                FROM email_lists l
                LEFT JOIN message_addresses a ON a.address_id = l.address_id
                LEFT JOIN messages m ON m.id = a.message_id AND m.ts >= 631152000
                GROUP BY l.address_id, yr
                """
            ).fetchall()
            list_by_aid: defaultdict[int, Counter[str]] = defaultdict(Counter)
            for aid, yr, cnt in l_rows:
                list_by_aid.setdefault(int(aid), Counter())
                if yr and yr.isdigit() and _clamp_year(int(yr)) is not None and cnt:
                    list_by_aid[int(aid)][yr] += int(cnt)
            ranked_lists = sorted(list_by_aid.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
            for _aid, yr_counts in ranked_lists[:MAX_LISTS]:
                kept_lists.append({"years": dict(yr_counts)})
    rest_lists_n = max(0, orig_lists - len(kept_lists))

    # --- Contact per person × year × channel × direction ---
    contact_by_pid: defaultdict[int, dict[str, dict[str, Counter[str]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(Counter))
    )
    totals_by_year: defaultdict[str, Counter[str]] = defaultdict(Counter)
    all_years: set[int] = set()

    if "interactions" in have:
        for pid, yr_raw, ch, dir_code, cnt in con.execute(
            """
            SELECT person_id, CAST(substr(day, 1, 4) AS INTEGER) AS yr, channel,
                   CASE WHEN kind = 'call' THEN 'call'
                        WHEN kind = 'voice' AND direction = 'out' THEN 'voice_out'
                        WHEN kind = 'voice' THEN 'voice_in'
                        ELSE direction END AS dir,
                   COUNT(*)
            FROM interactions
            WHERE day >= '1990-01-01'
            GROUP BY person_id, yr, channel, dir
            """
        ):
            if yr_raw is None:
                continue
            yr_clamped = _clamp_year(int(yr_raw))
            if yr_clamped is None:
                continue
            yr_s = f"{yr_clamped:04d}"
            ch_s = ch if ch in CHANNEL_CODES else "email"
            d_s = dir_code if dir_code in DIRECTION_CODES else "in"
            c_i = int(cnt)
            all_years.add(yr_clamped)
            totals_by_year[yr_s][ch_s] += c_i
            contact_by_pid[int(pid)][yr_s][ch_s][d_s] += c_i
    else:
        # Fallback if `interactions` was not built yet.
        if {"messages", "message_addresses", "message_flags", "addresses", "identities", "person_identities"} <= have:
            for pid, yr_raw, f_me, cnt in con.execute(
                """
                SELECT pi.person_id, CAST(strftime('%Y', m.ts, 'unixepoch') AS INTEGER) AS yr,
                       f.from_me, COUNT(DISTINCT a.message_id)
                FROM person_identities pi
                JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'
                JOIN addresses ad ON ad.email = i.value
                JOIN message_addresses a ON a.address_id = ad.id
                JOIN message_flags f ON f.message_id = a.message_id
                JOIN messages m ON m.id = a.message_id
                WHERE m.ts >= 631152000 AND f.is_spam = 0
                  AND ((a.role = 'from' AND f.from_me = 0 AND f.is_bulk = 0)
                       OR (a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1 AND f.n_rcpt <= 5 AND f.is_draft = 0))
                GROUP BY pi.person_id, yr, f.from_me
                """
            ):
                yr_c = _clamp_year(int(yr_raw or 0))
                if yr_c is not None:
                    yr_s = f"{yr_c:04d}"
                    d_s = "out" if f_me else "in"
                    contact_by_pid[int(pid)][yr_s]["email"][d_s] += int(cnt)
                    totals_by_year[yr_s]["email"] += int(cnt)
                    all_years.add(yr_c)
        if {"chat_threads", "chat_members", "chat_messages", "person_identities"} <= have:
            for pid, src, yr_raw, f_me, kind_m, cnt in con.execute(
                """
                SELECT pi.person_id, t.source, CAST(strftime('%Y', m.ts, 'unixepoch') AS INTEGER) AS yr,
                       m.from_me, m.kind, COUNT(*)
                FROM chat_threads t
                JOIN chat_members cm ON cm.thread_id = t.id
                JOIN person_identities pi ON pi.identity_id = cm.identity_id
                JOIN chat_messages m ON m.thread_id = t.id
                WHERE t.is_group = 0 AND m.ts >= 631152000
                GROUP BY pi.person_id, t.source, yr, m.from_me, m.kind
                """
            ):
                yr_c = _clamp_year(int(yr_raw or 0))
                if yr_c is not None:
                    yr_s = f"{yr_c:04d}"
                    ch_s = src if src in CHANNEL_CODES else "whatsapp"
                    d_s = "call" if kind_m == "call" else (
                        ("voice_out" if f_me else "voice_in") if kind_m == "voice" else ("out" if f_me else "in")
                    )
                    contact_by_pid[int(pid)][yr_s][ch_s][d_s] += int(cnt)
                    totals_by_year[yr_s][ch_s] += int(cnt)
                    all_years.add(yr_c)

    # --- Identities & Cards per person ---
    idents_by_pid: defaultdict[int, Counter[str]] = defaultdict(Counter)
    rest_identities: Counter[str] = Counter()
    if {"person_identities", "identities"} <= have:
        for pid, ikind, cnt in con.execute(
            "SELECT pi.person_id, i.kind, COUNT(*) FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id GROUP BY pi.person_id, i.kind"
        ):
            if ikind in IDENTITY_KINDS:
                idents_by_pid[int(pid)][ikind] += int(cnt)
                if int(pid) in rest_pids:
                    rest_identities[ikind] += int(cnt)

    cards_by_pid: defaultdict[int, set[str]] = defaultdict(set)
    rest_cards: Counter[str] = Counter()
    if {"person_cards", "cards"} <= have:
        for pid, origin in con.execute(
            "SELECT DISTINCT pc.person_id, c.origin FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
        ):
            src = origin if origin in SOURCE_CODES else None
            if src:
                cards_by_pid[int(pid)].add(src)
                if int(pid) in rest_pids:
                    rest_cards[src] += 1

    # --- Languages & Stories & Roles ---
    lang_by_pid: dict[int, str] = {}
    if "person_language" in have:
        for pid, plang in con.execute("SELECT person_id, lang FROM person_language"):
            if plang in LANG_CODES:
                lang_by_pid[int(pid)] = plang
    # The invented lists follow the language the archive is in: the one most people talk in.
    # "Your language" in Preferences is only the fallback, since a person may set it to the
    # language they want to write and read the screens in, which need not be the archive's.
    if owner_lang is None and lang_by_pid:
        lang = Counter(lang_by_pid.values()).most_common(1)[0][0]

    story_pids: set[int] = set()
    if "person_story" in have:
        for (pid,) in con.execute("SELECT p.id FROM person_story s JOIN people p ON p.uid = s.uid"):
            story_pids.add(int(pid))

    roles_by_pid: dict[int, list[dict]] = {}
    if kept_pid_to_pos:
        from . import tags

        eff = tags.effective_roles_all(con, list(kept_pid_to_pos.keys()))
        for pid, r_list in eff.items():
            cleaned: list[dict] = []
            seen_r: set[str] = set()
            for r in r_list:
                raw_tag = r.get("tag") or ""
                mapped = _ROLE_REMAP.get(raw_tag, raw_tag)
                if mapped not in ROLE_CODES or mapped in seen_r:
                    continue
                seen_r.add(mapped)
                w = r.get("when")
                when_code = w if w in ROLE_WHEN_CODES else ("sempre" if mapped == "familia" else "hoje")
                cleaned.append({"role": mapped, "when": when_code})
            if cleaned:
                roles_by_pid[int(pid)] = cleaned

    # --- Circles ---
    circles_out: list[dict] = []
    person_circles: defaultdict[int, list[int]] = defaultdict(list)
    if {"circles", "circle_members"} <= have:
        has_co = "circle_overrides" in have
        co_join = "LEFT JOIN circle_overrides co ON co.key = c.key" if has_co else ""
        co_where = "WHERE COALESCE(co.hidden, 0) = 0" if has_co else ""
        c_rows = con.execute(
            f"""
            SELECT c.id, c.key, c.parent_key, c.size, c.name_kind, c.first_year, c.last_year, c.years
            FROM circles c {co_join} {co_where}
            ORDER BY c.parent_key IS NOT NULL, c.presence DESC, c.size DESC, c.id ASC
            LIMIT ?
            """,
            (MAX_CIRCLES,),
        ).fetchall()
        key_to_cpos: dict[str, int] = {r[1]: idx for idx, r in enumerate(c_rows)}
        cid_to_cpos: dict[int, int] = {int(r[0]): idx for idx, r in enumerate(c_rows)}
        for idx, (_cid, _ckey, pkey, csize, nkind, fy, ly, yrs_json) in enumerate(c_rows):
            yrs_clean: dict[str, int] = {}
            if yrs_json:
                with contextlib.suppress(ValueError, TypeError):
                    parsed_y = json.loads(yrs_json)
                    if isinstance(parsed_y, dict):
                        for yk, yv in parsed_y.items():
                            if str(yk).isdigit() and (yc := _clamp_year(int(yk))) is not None and int(yv or 0) > 0:
                                yrs_clean[f"{yc:04d}"] = int(yv)
                                all_years.add(yc)
            fy_c = _clamp_year(int(fy)) if fy and int(fy) else (min(int(y) for y in yrs_clean) if yrs_clean else 2020)
            ly_c = _clamp_year(int(ly)) if ly and int(ly) else (max(int(y) for y in yrs_clean) if yrs_clean else (fy_c or 2026))
            fy_c = fy_c or 2020
            ly_c = max(fy_c, ly_c or fy_c)
            parent_list = [key_to_cpos[pkey]] if (pkey and pkey in key_to_cpos and key_to_cpos[pkey] != idx) else []
            ckind = nkind if nkind in CIRCLE_KIND_CODES else "group"
            circles_out.append({
                "size": max(0, int(csize or 0)),
                "kind": ckind,
                "first_year": f"{fy_c:04d}",
                "last_year": f"{ly_c:04d}",
                "parent": parent_list,
                "years": yrs_clean,
            })
        if cid_to_cpos:
            for cid, pid in con.execute(f"SELECT m.circle_id, p.id FROM circle_members m {people_query.MEMBER_NOW} WHERE m.core = 1"):
                cpos = cid_to_cpos.get(int(cid))
                if cpos is not None and int(pid) in kept_pid_to_pos:
                    person_circles[int(pid)].append(cpos)

    # --- Group chats ---
    groups_out: list[dict] = []
    person_groups: defaultdict[int, list[int]] = defaultdict(list)
    if {"chat_threads", "chat_members"} <= have:
        grp_meta: dict[int, tuple[str, int, set[int]]] = {}
        raw_members: defaultdict[int, set[int]] = defaultdict(set)
        raw_ident_counts: Counter[int] = Counter()
        has_pi = "person_identities" in have
        if has_pi:
            for tid, src, iid, pid in con.execute(
                """
                SELECT t.id, t.source, cm.identity_id, pi.person_id
                FROM chat_threads t
                JOIN chat_members cm ON cm.thread_id = t.id
                LEFT JOIN person_identities pi ON pi.identity_id = cm.identity_id
                WHERE t.is_group = 1
                """
            ):
                tid_i = int(tid)
                raw_ident_counts[tid_i] += 1
                if pid is not None and int(pid) in kept_pid_to_pos:
                    raw_members[tid_i].add(kept_pid_to_pos[int(pid)])
                grp_meta.setdefault(tid_i, (src if src in CHANNEL_CODES else "whatsapp", 0, set()))
        else:
            for tid, src, cnt in con.execute(
                "SELECT t.id, t.source, COUNT(*) FROM chat_threads t"
                " JOIN chat_members cm ON cm.thread_id = t.id WHERE t.is_group = 1 GROUP BY t.id"
            ):
                grp_meta[int(tid)] = (src if src in CHANNEL_CODES else "whatsapp", int(cnt), set())

        grp_years: defaultdict[int, Counter[str]] = defaultdict(Counter)
        grp_from_me: Counter[int] = Counter()
        if "chat_messages" in have:
            for tid, yr_raw, cnt, n_mine in con.execute(
                """
                SELECT t.id, CAST(strftime('%Y', m.ts, 'unixepoch') AS INTEGER) AS yr,
                       COUNT(*), SUM(m.from_me = 1)
                FROM chat_threads t
                JOIN chat_messages m ON m.thread_id = t.id
                WHERE t.is_group = 1 AND m.ts >= 631152000
                GROUP BY t.id, yr
                """
            ):
                tid_i = int(tid)
                grp_from_me[tid_i] += int(n_mine or 0)
                if yr_raw is not None and (yc := _clamp_year(int(yr_raw))) is not None:
                    yr_s = f"{yc:04d}"
                    grp_years[tid_i][yr_s] += int(cnt)
                    src_ch = grp_meta.get(tid_i, ("whatsapp",))[0]
                    totals_by_year[yr_s][src_ch] += int(cnt)
                    all_years.add(yc)

        ranked_tids = sorted(
            grp_meta.keys(),
            key=lambda tid_i: (
                len(raw_members[tid_i]) >= 3,
                sum(grp_years[tid_i].values()),
                len(raw_members[tid_i]),
                raw_ident_counts[tid_i],
                -tid_i,
            ),
            reverse=True,
        )
        for gpos, tid_i in enumerate(ranked_tids[:MAX_GROUPS]):
            src_ch = grp_meta[tid_i][0]
            mem_positions = sorted(raw_members[tid_i])
            g_size = max(len(mem_positions), int(raw_ident_counts[tid_i]))
            groups_out.append({
                "source": src_ch,
                "size": g_size,
                "members": mem_positions,
                "by_year": dict(sorted(grp_years[tid_i].items())),
                "from_me": int(grp_from_me[tid_i]),
            })
            for p_pos in mem_positions:
                person_groups[kept_pessoas[p_pos]["pid"]].append(gpos)

    # --- Assemble `orgs` and `people` positional lists ---
    orgs_out: list[dict] = []
    for o in kept_orgs:
        opid = o["pid"]
        o_years: dict[str, int] = {}
        for yr_s, ch_map in sorted(contact_by_pid.get(opid, {}).items()):
            tot_y = sum(sum(dm.values()) for dm in ch_map.values())
            if tot_y > 0:
                o_years[yr_s] = tot_y
        org_item: dict = {
            "n_people": int(org_people_count[opid]),
            "by_year": o_years,
        }
        if o["first_month"]:
            org_item["first_month"] = o["first_month"]
        if o["last_month"]:
            org_item["last_month"] = o["last_month"]
        orgs_out.append(org_item)

    people_out: list[dict] = []
    for e in kept_pessoas:
        pid = e["pid"]
        c_dict: dict[str, dict[str, dict[str, int]]] = {}
        for yr_s, ch_map in sorted(contact_by_pid.get(pid, {}).items()):
            c_dict[yr_s] = {
                ch_s: {d_s: int(v) for d_s, v in sorted(dm.items()) if v > 0}
                for ch_s, dm in sorted(ch_map.items())
                if any(v > 0 for v in dm.values())
            }
        linked_org_positions = sorted(
            org_pid_to_org_pos[opid]
            for opid in person_to_org_pids.get(pid, ())
            if opid in org_pid_to_org_pos
        )[:3]
        p_item: dict = {
            "kind": "pessoa",
            "layer": e["layer"],
            "today": e["today"],
            "peak": e["peak"],
            "lang": lang_by_pid.get(pid, lang),
            "has_story": pid in story_pids,
            "in_agenda": e["in_agenda"],
            "identities": dict(sorted(idents_by_pid.get(pid, {}).items())),
            "cards": sorted(cards_by_pid.get(pid, ())),
            "roles": roles_by_pid.get(pid, []),
            "circles": sorted(set(person_circles.get(pid, ()))),
            "groups": sorted(set(person_groups.get(pid, ()))),
            "orgs": linked_org_positions,
            "contact": c_dict,
        }
        if e["first_month"]:
            p_item["first_month"] = e["first_month"]
        if e["last_month"]:
            p_item["last_month"] = e["last_month"]
        people_out.append(p_item)

    # Also append detailed organisations and mailing lists into `people` as requested in 2.1
    # (`tipo (pessoa/empresa/lista)`), while `groups[i].members` point strictly to `0..len(kept_pessoas)-1`.
    for org_idx, o in enumerate(kept_orgs):
        opid = o["pid"]
        c_dict = {
            yr_s: {
                ch_s: {d_s: int(v) for d_s, v in sorted(dm.items()) if v > 0}
                for ch_s, dm in sorted(ch_map.items())
                if any(v > 0 for v in dm.values())
            }
            for yr_s, ch_map in sorted(contact_by_pid.get(opid, {}).items())
        }
        o_p_item: dict = {
            "kind": "organizacao",
            "layer": "organizacao",
            "today": 0,
            "peak": 0,
            "lang": lang_by_pid.get(opid, lang),
            "has_story": False,
            "in_agenda": o["in_agenda"],
            "identities": dict(sorted(idents_by_pid.get(opid, {}).items())),
            "cards": sorted(cards_by_pid.get(opid, ())),
            "roles": [],
            "circles": [],
            "groups": [],
            "orgs": [org_idx],
            "contact": c_dict,
        }
        if o["first_month"]:
            o_p_item["first_month"] = o["first_month"]
        if o["last_month"]:
            o_p_item["last_month"] = o["last_month"]
        people_out.append(o_p_item)

    for lst in kept_lists:
        lst_contact = {
            yr_s: {"email": {"in": int(cnt)}}
            for yr_s, cnt in sorted(lst["years"].items())
            if cnt > 0
        }
        people_out.append({
            "kind": "lista",
            "layer": "lista",
            "today": 0,
            "peak": 0,
            "lang": lang,
            "has_story": False,
            "in_agenda": False,
            "identities": {"email": 1},
            "cards": [],
            "roles": [],
            "circles": [],
            "groups": [],
            "orgs": [],
            "contact": lst_contact,
        })

    # --- Totals by source and raw message count ---
    by_source: Counter[str] = Counter()
    total_raw_msgs = 0
    if "messages" in have:
        n_mail = int(con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] or 0)
        if n_mail > 0:
            by_source["email"] = n_mail
            total_raw_msgs += n_mail
    if {"chat_messages", "chat_threads"} <= have:
        for src, cnt in con.execute(
            "SELECT t.source, COUNT(*) FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id GROUP BY t.source"
        ):
            c_i = int(cnt or 0)
            total_raw_msgs += c_i
            if src in SOURCE_CODES and c_i > 0:
                by_source[src] += c_i
    if "cards" in have:
        for origin, cnt in con.execute("SELECT origin, COUNT(*) FROM cards GROUP BY origin"):
            if origin in SOURCE_CODES and origin not in by_source and cnt:
                by_source[origin] = int(cnt)
    if "social_events" in have:
        for src, cnt in con.execute("SELECT source, COUNT(*) FROM social_events GROUP BY source"):
            if src in SOURCE_CODES and src not in by_source and cnt:
                by_source[src] = int(cnt)

    if not all_years:
        now_y = max(2026, datetime.now(timezone.utc).year)
        first_year_s, last_year_s = f"{now_y:04d}", f"{now_y:04d}"
    else:
        first_year_s = f"{min(all_years):04d}"
        last_year_s = f"{max(all_years):04d}"

    rest_by_layer: Counter[str] = Counter()
    rest_in = 0
    rest_out = 0
    for e in rest_pessoas:
        rest_by_layer[e["layer"]] += 1
        rest_in += e["got"]
        rest_out += e["wrote"]

    out = {
        "version": SHAPE_VERSION,
        "owner": {
            "lang": lang,
            "region": region,
            "first_year": first_year_s,
            "last_year": last_year_s,
            "n_emails": n_owner_emails,
        },
        "totals": {
            "people": len(pessoas_all),
            "people_with_contact": n_contact,
            "orgs": len(orgs_all),
            "lists": orig_lists,
            "messages": total_raw_msgs,
            "by_layer": {k: int(by_layer_totals.get(k, 0)) for k in sorted(LAYER_CODES)},
            "by_source": {k: int(v) for k, v in sorted(by_source.items()) if v > 0},
            "by_year": {
                yr_s: {ch_s: int(v) for ch_s, v in sorted(ch_map.items()) if v > 0}
                for yr_s, ch_map in sorted(totals_by_year.items())
                if any(v > 0 for v in ch_map.values())
            },
        },
        "orgs": orgs_out,
        "circles": circles_out,
        "groups": groups_out,
        "people": people_out,
        "rest": {
            "people": len(rest_pessoas),
            "orgs": rest_orgs_n,
            "lists": rest_lists_n,
            "by_layer": {k: int(rest_by_layer.get(k, 0)) for k in sorted(LAYER_CODES)},
            "by_card": {k: int(v) for k, v in sorted(rest_cards.items()) if v > 0},
            "by_identity": {k: int(v) for k, v in sorted(rest_identities.items()) if v > 0},
            "messages_in": rest_in,
            "messages_out": rest_out,
        },
    }
    return check(out)


# ------------------------------------------------------------------ salted collision filter (`build_avoid`)


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _plain_phrase(text: str) -> str:
    s = _strip_accents(str(text or "")).lower()
    s = re.sub(r"[^\w\s@.-]+", " ", s)
    return _WS_RE.sub(" ", s).strip()


def _words_only(text: str) -> str:
    s = _strip_accents(str(text or "")).lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return _WS_RE.sub(" ", s).strip()


def _clean_subject(subj: str) -> str:
    s = _WS_RE.sub(" ", str(subj or "")).strip()
    s = _RE_PREFIX.sub("", s).strip()
    return s


_SENTENCE_LETTERS = 6


def _iter_long_sentences(text: str):
    if not text or len(text) < 25:
        return
    for part in _SENTENCE_SPLIT.split(text):
        line = part.strip()
        while line.startswith(">"):
            line = line[1:].lstrip()
        line = _WS_RE.sub(" ", line).strip()
        # A sentence has words. A row of numbers and signs ("2019, 2020, 2021, 2022", a list
        # of ids) is no one's sentence, and any base holds such rows by chance.
        if len(line) >= 25 and sum(ch.isalnum() for ch in line) >= 12 and sum(ch.isalpha() for ch in line) >= _SENTENCE_LETTERS:
            yield line[:120]


def _iter_config_secrets(config_path: Path | None):
    """Yield personal strings (emails, names, hosts, API keys, custom word lists) from real config.json."""
    if config_path is None or not config_path.is_file():
        return
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(cfg, dict):
        return

    def _walk_cfg(key_path: str, val: object) -> None:
        if isinstance(val, dict):
            for k, sub in val.items():
                _walk_cfg(f"{key_path}.{k}" if key_path else str(k), sub)
        elif isinstance(val, list):
            for item in val:
                _walk_cfg(key_path, item)
        elif isinstance(val, str):
            s = val.strip()
            if not s or len(s) < 4:
                return
            if s in CLOSED_WORDS or s in ("auto", "gemma4:26b-a4b-it-q8_0", "qwen3.8:latest", "nomic-embed-text:latest"):
                return
            if key_path == "ollama_host" and s.rstrip("/") in ("http://127.0.0.1:11434", "http://localhost:11434", "127.0.0.1:11434"):
                return
            secrets_found.append((key_path, s))
            if "://" in s:
                after_scheme = s.split("://", 1)[1].rstrip("/")
                if len(after_scheme) >= 5 and after_scheme not in ("127.0.0.1:11434", "localhost:11434"):
                    secrets_found.append((key_path, after_scheme))
                    host_only = after_scheme.split("/", 1)[0].split(":", 1)[0]
                    if len(host_only) >= 5 and host_only not in ("127.0.0.1", "localhost"):
                        secrets_found.append((key_path, host_only))

    secrets_found: list[tuple[str, str]] = []
    _walk_cfg("", cfg)
    yield from secrets_found


def build_avoid(source_con: sqlite3.Connection, *, config_path: Path | None = None) -> Callable[[str], bool]:
    """Build an in-memory salted-hash predicate `avoid(text) -> bool` from `source_con`.

    Only 16-byte salted HMAC-SHA256 digests are retained in memory; no plaintext name, address,
    handle, phone, company, title, or sentence is kept, written to disk, or logged.
    """
    salt = secrets.token_bytes(32)
    digests: set[bytes] = set()

    def _digest(tag: str, val: str) -> bytes:
        return hmac.new(salt, f"{tag}\x00{val}".encode("utf-8", "ignore"), hashlib.sha256).digest()[:16]

    def _add_word_phrase(text: str | None, *, min_words: int = 1, min_len: int = 3) -> None:
        if not text:
            return
        w = _words_only(text)
        if len(w) < min_len:
            return
        parts = w.split()
        if len(parts) < min_words:
            return
        digests.add(_digest("w", w))
        if len(parts) >= 3 and min_words >= 2:
            # Two neighbouring words of a longer name, and its first and last: asked only about
            # a candidate that is itself a name (a few words), never inside a sentence.
            for i in range(len(parts) - 1):
                pair = f"{parts[i]} {parts[i + 1]}"
                if len(pair) >= 5:
                    digests.add(_digest("p", pair))
            ends = f"{parts[0]} {parts[-1]}"
            if len(ends) >= 5:
                digests.add(_digest("p", ends))

    def _add_raw(text: str | None, *, min_len: int = 4) -> None:
        if not text:
            return
        low = _WS_RE.sub(" ", text.strip().lower())
        if len(low) >= min_len:
            digests.add(_digest("r", low))
        plain = _plain_phrase(low)
        if len(plain) >= min_len:
            digests.add(_digest("r", plain))

    def _add_sentence(sent: str | None) -> None:
        """A long sentence is kept by its words alone, so that it is also refused inside a
        longer one: the final check looks for it as a loose piece of text."""
        if not sent:
            return
        words = _words_only(sent).split()
        if len(sent) >= 120 and len(words) > 3:
            words = words[:-1]          # the cut at 120 characters may have split the last word
        if len(words) >= 3:
            digests.add(_digest("s", " ".join(words)))
        else:
            _add_raw(sent, min_len=25)

    def _add_handle(val: str | None) -> None:
        if not val:
            return
        s = val.strip().lstrip("@").lower()
        if s.startswith("name:"):
            raw_nm = s[5:].strip()
            _add_word_phrase(raw_nm, min_words=2, min_len=5)
            if not _is_single_common_word(raw_nm):
                _add_word_phrase(raw_nm, min_words=1, min_len=3)
                _add_raw(raw_nm, min_len=3)
            return
        if len(s) >= 3 and not _is_single_common_word(s):
            digests.add(_digest("r", s))
            _add_word_phrase(s, min_words=1, min_len=3)
        if len(s) >= 3:
            digests.add(_digest("r", f"@{s}"))

    def _add_email(em: str | None) -> None:
        if not em or "@" not in em:
            return
        s = em.strip().lower()
        digests.add(_digest("r", s))
        local, _, dom = s.partition("@")
        if len(local) >= 3 and not _is_single_common_word(local):
            digests.add(_digest("r", local))
            _add_word_phrase(local, min_words=1, min_len=4)
        if dom and not dom.endswith(".example"):
            digests.add(_digest("r", dom))

    def _add_digits(raw: str | None) -> None:
        if not raw:
            return
        d = _DIGITS_ONLY.sub("", raw)
        if len(d) >= 8:
            digests.add(_digest("d", d))
            for tail in (8, 9, 10, 11):
                if len(d) >= tail:
                    digests.add(_digest("d", d[-tail:]))

    have = _tables(source_con)

    # 1. People and organisations
    if "people" in have:
        p_cols = {r[1] for r in source_con.execute("PRAGMA table_info(people)")}
        k_expr = "kind" if "kind" in p_cols else "'pessoa'"
        n_cols = ["name", *(["name_auto"] if "name_auto" in p_cols else [])]
        for *pnames, pkind in source_con.execute(f"SELECT {', '.join(n_cols)}, {k_expr} FROM people"):
            for name in pnames:
                if not name:
                    continue
                if pkind != "pessoa":
                    _add_word_phrase(name, min_words=1, min_len=3)
                    _add_raw(name, min_len=3)
                else:
                    _add_word_phrase(name, min_words=2, min_len=5)

    # 2. Cards (names, nicknames, orgs, titles, cities, countries)
    if "cards" in have:
        for name, given, family, nick, org, title, city, country, note in source_con.execute(
            "SELECT name, given, family, nickname, org, title, city, country, note FROM cards"
        ):
            _add_word_phrase(name, min_words=2, min_len=5)
            if given and family:
                _add_word_phrase(f"{given} {family}", min_words=2, min_len=5)
            if nick:
                _add_word_phrase(nick, min_words=2, min_len=5)
                if not _is_single_common_word(nick):
                    _add_word_phrase(nick, min_words=1, min_len=3)
                    _add_raw(nick, min_len=3)
            if org:
                _add_word_phrase(org, min_words=1, min_len=3)
                _add_raw(org, min_len=3)
            if title:
                _add_word_phrase(title, min_words=1, min_len=3)
                _add_raw(title, min_len=3)
            if city and not _public_place(city):
                _add_word_phrase(city, min_words=1, min_len=3)
                _add_raw(city, min_len=3)
            if country and not _is_single_common_word(country) and not _public_place(country):
                _add_word_phrase(country, min_words=1, min_len=3)
                _add_raw(country, min_len=3)
            if note:
                for sent in _iter_long_sentences(note):
                    _add_sentence(sent)
    if "owner_place" in have:
        op_cols = {r[1] for r in source_con.execute("PRAGMA table_info(owner_place)")}
        op_sel = [c for c in ("text", "city", "region") if c in op_cols]
        if op_sel:
            for row in source_con.execute(f"SELECT {', '.join(op_sel)} FROM owner_place"):
                for val in row:
                    if val and not _public_place(val):
                        _add_word_phrase(val, min_words=1, min_len=3)
                        _add_raw(val, min_len=3)
                        for sent in _iter_long_sentences(val):
                            _add_sentence(sent)
    if "owner_life_fact" in have:
        for row in source_con.execute("SELECT what, place, json_extract(fact, '$.what'), json_extract(fact, '$.place') FROM owner_life_fact"):
            for val in row:
                if val and not _public_place(val) and not _is_single_common_word(val):
                    _add_word_phrase(val, min_words=1, min_len=3)
                    _add_raw(val, min_len=3)
                    for sent in _iter_long_sentences(val):
                        _add_sentence(sent)
    if "owner_name" in have:
        for (oname,) in source_con.execute("SELECT name FROM owner_name WHERE name IS NOT NULL AND name != ''"):
            _add_word_phrase(oname, min_words=2, min_len=5)
            if not _is_single_common_word(oname):
                _add_word_phrase(oname, min_words=1, min_len=3)
                _add_raw(oname, min_len=3)
            for sent in _iter_long_sentences(oname):
                _add_sentence(sent)
    if "card_identities" in have:
        for (raw_val,) in source_con.execute("SELECT DISTINCT raw FROM card_identities WHERE raw IS NOT NULL AND raw != ''"):
            if "@" in raw_val:
                _add_email(raw_val)
            else:
                _add_digits(raw_val)

    # 3. Identities, addresses, owner addresses, signature phones
    if "identities" in have:
        for ikind, val in source_con.execute("SELECT kind, value FROM identities"):
            if ikind == "email":
                _add_email(val)
            elif ikind == "phone":
                _add_digits(val)
            else:
                _add_handle(val)
                if ikind in ("telegram", "icq"):
                    _add_digits(val)
    if "addresses" in have:
        for (em,) in source_con.execute("SELECT email FROM addresses"):
            _add_email(em)
    if "me" in have:
        for (em,) in source_con.execute("SELECT email FROM me"):
            _add_email(em)
    if "owner_identities" in have:
        for ikind, val in source_con.execute("SELECT kind, value FROM owner_identities"):
            if ikind == "email":
                _add_email(val)
            elif ikind == "phone":
                _add_digits(val)
            else:
                _add_handle(val)
    if "signature_phones" in have:
        for (ph,) in source_con.execute("SELECT DISTINCT phone FROM signature_phones"):
            _add_digits(ph)
    if "message_addresses" in have:
        for (mname,) in source_con.execute("SELECT DISTINCT name FROM message_addresses WHERE name IS NOT NULL AND name != ''"):
            _add_word_phrase(mname, min_words=2, min_len=5)

    # 4. Groups, circles, lists, campaigns, topics, twitter profiles
    if "chat_threads" in have:
        for (gtitle,) in source_con.execute("SELECT DISTINCT title FROM chat_threads WHERE title IS NOT NULL AND title != ''"):
            _add_word_phrase(gtitle, min_words=1, min_len=3)
            _add_raw(gtitle, min_len=3)
    for c_tbl, cols in (
        ("circles", ("name", "auto_name", "model_name")),
        ("circle_overrides", ("name",)),
        ("circle_names", ("name", "model_name")),
    ):
        if c_tbl in have:
            usable = [c for c in cols if c in {r[1] for r in source_con.execute(f"PRAGMA table_info({c_tbl})")}]
            if usable:
                for row in source_con.execute(f"SELECT {', '.join(usable)} FROM {c_tbl}"):
                    for val in row:
                        if val:
                            _add_word_phrase(val, min_words=1, min_len=3)
                            _add_raw(val, min_len=3)
    if "owner_lists" in have:
        for lname, lwords in source_con.execute("SELECT name, words FROM owner_lists"):
            _add_word_phrase(lname, min_words=1, min_len=3)
            _add_raw(lname, min_len=3)
            if lwords:
                with contextlib.suppress(ValueError, TypeError):
                    for w in json.loads(lwords):
                        if isinstance(w, str):
                            _add_word_phrase(w, min_words=1, min_len=4)
    if "owner_list_addresses" in have:
        ola_cols = {r[1] for r in source_con.execute("PRAGMA table_info(owner_list_addresses)")}
        sel = ["address"] + [c for c in ("raw", "hint") if c in ola_cols]
        for row in source_con.execute(f"SELECT {', '.join(sel)} FROM owner_list_addresses"):
            _add_email(row[0])
            if "raw" in sel and row[sel.index("raw")]:
                _add_email(row[sel.index("raw")])
            if "hint" in sel and row[sel.index("hint")]:
                _add_word_phrase(row[sel.index("hint")], min_words=2, min_len=5)
    if "email_lists" in have:
        for (em,) in source_con.execute("SELECT email FROM email_lists WHERE email IS NOT NULL"):
            _add_email(em)
    for t_tbl in ("topic_clusters", "topic_labels"):
        if t_tbl in have:
            for (lbl,) in source_con.execute(f"SELECT DISTINCT label FROM {t_tbl} WHERE label IS NOT NULL AND label != ''"):
                _add_word_phrase(lbl, min_words=1, min_len=4)
                _add_raw(lbl, min_len=4)
    if "twitter_profiles" in have:
        tp_cols = {r[1] for r in source_con.execute("PRAGMA table_info(twitter_profiles)")}
        sel = [c for c in ("handle", "name", "location", "website", "bio") if c in tp_cols]
        if sel:
            for row in source_con.execute(f"SELECT {', '.join(sel)} FROM twitter_profiles"):
                rec = dict(zip(sel, row))
                _add_handle(rec.get("handle"))
                _add_word_phrase(rec.get("name"), min_words=2, min_len=5)
                if not _public_place(rec.get("location")):
                    _add_word_phrase(rec.get("location"), min_words=1, min_len=3)
                _add_raw(rec.get("website"), min_len=5)
                for sent in _iter_long_sentences(rec.get("bio") or ""):
                    _add_sentence(sent)

    # 5. Long texts (>= 25 chars): subjects, bodies, chats, notes, stories, comments, campaigns, meta
    if "messages" in have:
        for subj, b_new, body in source_con.execute("SELECT subject, body_new, body FROM messages"):
            if subj:
                cs = _clean_subject(subj)
                if len(cs) >= 25 and sum(c.isalnum() for c in cs) >= 12 and sum(c.isalpha() for c in cs) >= _SENTENCE_LETTERS:
                    _add_sentence(cs[:120])
            txt = b_new if b_new else body
            if txt:
                for sent in _iter_long_sentences(txt):
                    _add_sentence(sent)
    if "chat_messages" in have:
        for (ctxt,) in source_con.execute("SELECT text FROM chat_messages WHERE text IS NOT NULL AND LENGTH(text) >= 25"):
            for sent in _iter_long_sentences(ctxt):
                _add_sentence(sent)
    if "voice_transcripts" in have:
        for vsha, vtxt in source_con.execute("SELECT sha256, text FROM voice_transcripts"):
            if vsha:
                _add_raw(vsha, min_len=16)
            if vtxt and len(vtxt) >= 25:
                for sent in _iter_long_sentences(vtxt):
                    _add_sentence(sent)
    if "chat_media" in have:
        for (csha,) in source_con.execute("SELECT DISTINCT sha256 FROM chat_media WHERE sha256 IS NOT NULL AND sha256 != ''"):
            _add_raw(csha, min_len=16)
    if "profile_overrides" in have:
        for (note,) in source_con.execute("SELECT note FROM profile_overrides WHERE note IS NOT NULL AND note != ''"):
            _add_raw(note[:120], min_len=6)
            for sent in _iter_long_sentences(note):
                _add_sentence(sent)
    if "person_story" in have:
        for (stxt,) in source_con.execute("SELECT text FROM person_story WHERE text IS NOT NULL"):
            for sent in _iter_long_sentences(stxt):
                _add_sentence(sent)
    if "story_notes" in have:
        for (ntxt,) in source_con.execute("SELECT notes FROM story_notes WHERE notes IS NOT NULL"):
            for sent in _iter_long_sentences(story_notes.without_refs(ntxt)):
                _add_sentence(sent)
            for line in story_notes.without_refs(ntxt).splitlines():
                stripped = _NOTE_DATE_PREFIX.sub("", line)
                if stripped != line:
                    for sent in _iter_long_sentences(stripped):
                        _add_sentence(sent)
    if "year_sheets" in have:
        for (ytxt,) in source_con.execute("SELECT text FROM year_sheets WHERE text IS NOT NULL"):
            for sent in _iter_long_sentences(ytxt):
                _add_sentence(sent)
    if "person_enrichment" in have:
        pe_cols = {r[1] for r in source_con.execute("PRAGMA table_info(person_enrichment)")}
        if {"field", "value"} <= pe_cols:
            has_pe_url = "url" in pe_cols
            for row in source_con.execute(f"SELECT field, value{', url' if has_pe_url else ''} FROM person_enrichment"):
                fld, val = row[0], row[1]
                url_v = row[2] if has_pe_url else None
                if fld == "name":
                    _add_word_phrase(val, min_words=2, min_len=5)
                elif fld == "location" and _public_place(val):
                    pass
                elif fld in ("org", "title", "location"):
                    _add_word_phrase(val, min_words=1, min_len=4)
                    _add_raw(val, min_len=4)
                elif fld == "bio":
                    for sent in _iter_long_sentences(val or ""):
                        _add_sentence(sent)
                else:
                    _add_raw(val, min_len=5)
                if url_v:
                    _add_raw(url_v, min_len=6)
    if "attachments" in have:
        for (fname,) in source_con.execute("SELECT DISTINCT filename FROM attachments WHERE filename IS NOT NULL AND LENGTH(filename) >= 6"):
            _add_raw(fname, min_len=6)
    if "system_feedback" in have:
        for (ftxt,) in source_con.execute("SELECT text FROM system_feedback WHERE text IS NOT NULL"):
            _add_raw(ftxt[:120], min_len=6)
            for sent in _iter_long_sentences(ftxt):
                _add_sentence(sent)
    if "ask_verdict" in have:
        av_cols = [c for c in ("question", "answer", "expected") if c in {r[1] for r in source_con.execute("PRAGMA table_info(ask_verdict)")}]
        if av_cols:
            for row in source_con.execute(f"SELECT {', '.join(av_cols)} FROM ask_verdict"):
                for vtxt in row:
                    if vtxt:
                        s_vt = str(vtxt).strip()
                        _add_raw(s_vt[:120], min_len=6)
                        _add_word_phrase(s_vt, min_words=1, min_len=6)
                        for sent in _iter_long_sentences(s_vt):
                            _add_sentence(sent)
    for camp_tbl in ("campaigns", "campaign_versions"):
        if camp_tbl in have:
            usable = [c for c in ("title", "url", "body") if c in {r[1] for r in source_con.execute(f"PRAGMA table_info({camp_tbl})")}]
            if usable:
                for row in source_con.execute(f"SELECT {', '.join(usable)} FROM {camp_tbl}"):
                    rec = dict(zip(usable, row))
                    _add_word_phrase(rec.get("title"), min_words=1, min_len=4)
                    _add_raw(rec.get("title"), min_len=4)
                    _add_raw(rec.get("url"), min_len=6)
                    for sent in _iter_long_sentences(rec.get("body") or ""):
                        _add_sentence(sent)
    for note_tbl, note_col in (("do_not_contact", "reason"), ("contact_log", "note")):
        if note_tbl in have and note_col in {r[1] for r in source_con.execute(f"PRAGMA table_info({note_tbl})")}:
            for (nt,) in source_con.execute(f"SELECT {note_col} FROM {note_tbl} WHERE {note_col} IS NOT NULL AND {note_col} != ''"):
                if not str(nt).startswith("code:"):
                    _add_raw(str(nt)[:120], min_len=6)
                    for sent in _iter_long_sentences(str(nt)):
                        _add_sentence(sent)
    if "campaign_people" in have:
        cp_cols = {r[1] for r in source_con.execute("PRAGMA table_info(campaign_people)")}
        sel = [c for c in ("address", "subscribe_email", "subject", "draft", "note") if c in cp_cols]
        if sel:
            for row in source_con.execute(f"SELECT {', '.join(sel)} FROM campaign_people"):
                rec = dict(zip(sel, row))
                for ek in ("address", "subscribe_email"):
                    val = rec.get(ek)
                    if val:
                        _add_email(val) if "@" in val else _add_digits(val)
                if rec.get("subject"):
                    cs = _clean_subject(rec["subject"])
                    if len(cs) >= 25:
                        _add_sentence(cs[:120])
                for tk in ("draft", "note"):
                    for sent in _iter_long_sentences(rec.get(tk) or ""):
                        _add_sentence(sent)
    if "campaign_groups" in have:
        for (gdraft,) in source_con.execute("SELECT draft FROM campaign_groups WHERE draft IS NOT NULL"):
            for sent in _iter_long_sentences(gdraft):
                _add_sentence(sent)
    if "meta" in have:
        for mkey, mval in source_con.execute("SELECT key, value FROM meta WHERE value IS NOT NULL AND value != ''"):
            s = str(mval).strip()
            if not _is_system_meta(str(mkey), s) and len(s) >= 6:
                _add_raw(s[:120], min_len=6)

    # 6. Preferences secrets (`config.json`)
    for kpath, sval in _iter_config_secrets(config_path):
        if "@" in sval and "://" not in sval:
            _add_email(sval)
        elif kpath == "whatsapp_my_names":
            _add_word_phrase(sval, min_words=1, min_len=3)
            _add_raw(sval, min_len=3)
        else:
            _add_raw(sval, min_len=4)
            _add_word_phrase(sval, min_words=1, min_len=4)

    # Everything the final check looks for as a whole word, name or address is refused by its
    # exact form too, read from the very list that check uses, so the two cannot drift apart.
    def _digest_exact(folded: bytes) -> bytes:
        return hmac.digest(salt, b"n\x00" + folded, "sha256")[:16]

    for nkind, needle in _iter_source_needles(source_con, config_path, texts=False):
        if nkind == "word":
            digests.add(_digest_exact(needle))

    def _holds_whole_needle(candidate: str) -> bool:
        """Whether a whole-word needle stands somewhere inside `candidate` (the same edges the
        final check asks for: runs of whole words, and "@name" when no address comes before)."""
        folded = _fold_utf8_lower(candidate.encode("utf-8", "ignore"))
        spans = [m.span() for m in _UTF8_RUN.finditer(folded)]
        for first, (start, _end) in enumerate(spans):
            at_sign = start > 0 and folded[start - 1 : start] == b"@" and not (
                start > 1 and (_is_word_byte(folded[start - 2]) or folded[start - 2] in _ADDRESS_LOCAL_BYTES)
            )
            for last in range(first, min(len(spans), first + _MAX_NEEDLE_WORDS)):
                piece = folded[start : spans[last][1]]
                if len(piece) >= 4 and _digest_exact(piece) in digests:
                    return True
                if at_sign and _digest_exact(b"@" + piece) in digests:
                    return True
        return False

    def avoid(candidate: str) -> bool:
        if not candidate:
            return False
        s = candidate.strip()
        if not s:
            return False
        if _holds_whole_needle(s):
            return True
        low = _WS_RE.sub(" ", s.lower())
        if _digest("r", low) in digests:
            return True
        plain = _plain_phrase(low)
        if plain and _digest("r", plain) in digests:
            return True
        if "@" in low and " " not in low:
            local, _, dom = low.partition("@")
            if local and _digest("r", local) in digests:
                return True
            if local and _digest("w", _words_only(local)) in digests:
                return True
            if dom and _digest("r", dom) in digests:
                return True
        w = _words_only(s)
        if w:
            if _digest("w", w) in digests:
                return True
            parts = w.split()
            # A long sentence of the source inside this text, by its words.
            for first in range(len(parts) - 2):
                run = parts[first] + " " + parts[first + 1]
                for nxt in range(first + 2, min(len(parts), first + _MAX_SENTENCE_WORDS)):
                    run += " " + parts[nxt]
                    if _digest("s", run) in digests:
                        return True
            if _digest("p", w) in digests:
                return True
            if 3 <= len(parts) <= _NAME_WORDS and not any(ch.isdigit() for ch in w):
                # A candidate name (a few words, no numbers): also by a real name, or two
                # neighbouring words of one, inside it, and by its first and last words.
                for span in range(2, len(parts)):
                    for i in range(len(parts) - span + 1):
                        piece = " ".join(parts[i : i + span])
                        if _digest("w", piece) in digests or _digest("p", piece) in digests:
                            return True
                ends = f"{parts[0]} {parts[-1]}"
                if _digest("w", ends) in digests or _digest("p", ends) in digests:
                    return True
        # Phone numbers: each number written in the text, never the digits of separate numbers
        # (two years, a date and a count) put together.
        for found in _PHONE_LIKE.finditer(s):
            digits = _DIGITS_ONLY.sub("", found.group(0))
            if len(digits) < 8:
                continue
            if _digest("d", digits) in digests:
                return True
            for tail in (8, 9, 10, 11):
                if len(digits) >= tail and _digest("d", digits[-tail:]) in digests:
                    return True
        for sent in _iter_long_sentences(s):
            if _digest("r", sent.lower()) in digests or _digest("r", _plain_phrase(sent)) in digests:
                return True
        return False

    return avoid


# ------------------------------------------------------------------ byte-level leak scan (`leaks`)


_SIGN_PATTERNS: tuple[tuple[re.Pattern[bytes], bytes], ...] | None = None


def _byte_class(values) -> bytes:
    """A regular-expression class for a set of byte values."""
    ordered = sorted(values)
    out = b"["
    start = prev = ordered[0]
    for val in ordered[1:] + [None]:
        if val is not None and val == prev + 1:
            prev = val
            continue
        out += b"\\x%02x" % start if start == prev else b"\\x%02x-\\x%02x" % (start, prev)
        if val is not None:
            start = prev = val
    return out + b"]"


def _sign_patterns() -> tuple[tuple[re.Pattern[bytes], bytes], ...]:
    """For each UTF-8 length (2, 3, 4 bytes), the pattern of the characters outside ASCII that
    are signs (punctuation, symbols, spaces, control and format characters: an ellipsis, a
    curly quote, a dash, a no-break space, an emoji) and as many spaces to put in their place.
    Read from the Unicode tables of the Python that runs; letters, digits and the marks written
    on a letter are not signs."""
    global _SIGN_PATTERNS
    if _SIGN_PATTERNS is None:
        tails: dict[int, dict[bytes, set[int]]] = {2: {}, 3: {}, 4: {}}
        for code in range(0x80, 0x20000):
            cat = unicodedata.category(chr(code))
            if cat[0] in "PSZ" or cat in ("Cc", "Cf"):
                enc = chr(code).encode("utf-8")
                tails[len(enc)].setdefault(enc[:-1], set()).add(enc[-1])
        built = []
        for size in (2, 3, 4):
            # Heads that take the same last bytes share one branch.
            by_class: dict[tuple[bytes, bytes], set[int]] = {}
            for head, lasts in tails[size].items():
                by_class.setdefault((head[:-1], _byte_class(lasts)), set()).add(head[-1])
            by_start: dict[bytes, list[bytes]] = {}
            for (start, last_class), mids in sorted(by_class.items()):
                by_start.setdefault(start, []).append(_byte_class(mids) + last_class)
            branches = [
                b"".join(b"\\x%02x" % val for val in start) + (alts[0] if len(alts) == 1 else b"(?:" + b"|".join(alts) + b")")
                for start, alts in sorted(by_start.items())
            ]
            built.append((re.compile(b"|".join(branches)), b" " * size))
        _SIGN_PATTERNS = tuple(built)
    return _SIGN_PATTERNS


def _fold_utf8_lower(data: bytes) -> bytes:
    """`data` as it is compared: ASCII `A-Z` and UTF-8 Latin-1 accented capitals (`À..Þ`,
    `\xc3[\x80-\x9e]`) in lower case, and each sign outside ASCII turned into spaces of the
    same length, so that a word next to an ellipsis, a curly quote or an emoji ends there, as
    it does next to a comma. The length never changes."""
    low = data.lower()
    if low.isascii():
        return low
    if b"\xc3" in low:
        low = _UTF8_LATIN_UPPER.sub(lambda m: b"\xc3" + bytes([m.group(1)[0] + 0x20]), low)
    for pattern, blank in _sign_patterns():
        low = pattern.sub(blank, low)
    return low


# Words SQLite itself writes in a schema (its search indexes, counters and automatic indexes).
_SQLITE_WORDS = frozenset({
    "sqlite", "autoindex", "sequence", "stat", "virtual", "using", "without", "rowid", "content",
    "data", "block", "docsize", "config", "segid", "term", "pgno", "tokenize", "trigram", "unicode",
    "remove", "diacritics", "porter", "contentless", "detail", "trigger", "table", "index", "create",
    "primary", "integer", "text", "real", "blob", "null", "unique", "default", "where",
})


_LETTERS_RE = re.compile(r"[A-Za-zÀ-ÿ]+")
_VOCABULARY: tuple[frozenset[str], bytes] | None = None


def _program_code_objects():
    """The compiled code of every module of this program, loaded or not, without running any.

    Only the code is read (what the source files say), never the values a running program
    holds: a table filled while it works may carry text of the owner's archive, and that must
    not pass for "the program's own text"."""
    import importlib.util
    import pkgutil
    import sys

    root = __package__.split(".")[0]
    names = {name for name in list(sys.modules) if name == root or name.startswith(root + ".")}
    with contextlib.suppress(Exception):
        package = sys.modules[root]
        names.update(info.name for info in pkgutil.walk_packages(package.__path__, root + "."))
    for name in sorted(names):
        if name.rpartition(".")[2] == "__main__":
            continue
        try:
            module = sys.modules.get(name)
            spec = module.__spec__ if module is not None else importlib.util.find_spec(name)
            code = spec.loader.get_code(name) if spec is not None and spec.loader is not None else None
        except Exception:
            continue
        if code is not None:
            yield code


def _program_strings() -> set[str]:
    """Every piece of text written in this program's code: the constants of its modules,
    functions and classes (sentences, codes, SQL, table and column names), the names used in
    the code, and the shipped interface catalogs.

    A base written by this program holds such text whoever its owner is (a status code, a
    column name, a fixed sentence), so finding it in a generated base tells nothing about the
    source."""
    import types

    strings: set[str] = set()

    def consts(code: types.CodeType) -> None:
        strings.update(code.co_names)
        strings.update(code.co_varnames)
        pending = list(code.co_consts)
        while pending:
            const = pending.pop()
            if isinstance(const, str):
                strings.add(const)
            elif isinstance(const, types.CodeType):
                consts(const)
            elif isinstance(const, (tuple, frozenset)):
                pending.extend(const)

    for code in _program_code_objects():
        consts(code)
    for lang in i18n.offered():
        with contextlib.suppress(Exception):
            for key, value in i18n.catalog(lang).items():
                for item in (key, value):
                    if isinstance(item, str):
                        strings.add(item)
                    elif isinstance(item, (list, tuple)):
                        strings.update(x for x in item if isinstance(x, str))
                    elif isinstance(item, dict):
                        strings.update(x for x in item.values() if isinstance(x, str))
    return strings


def _program_vocabulary() -> tuple[frozenset[str], bytes]:
    """`(single words, whole text)` of the program itself. The same in every run of one
    version of the program: it does not depend on what was loaded or done before."""
    global _VOCABULARY
    if _VOCABULARY is None:
        words: set[str] = set(_SQLITE_WORDS)
        pieces: list[bytes] = []
        for value in _program_strings():
            for tok in _LETTERS_RE.findall(value):
                low = tok.lower()
                words.add(low)
                words.add(_strip_accents(low))
            if len(value) >= 8:
                folded = _fold_utf8_lower(value.encode("utf-8", "ignore"))
                pieces.append(folded)
                plain = _fold_utf8_lower(_strip_accents(value).encode("utf-8", "ignore"))
                if plain != folded:
                    pieces.append(plain)
        _VOCABULARY = (frozenset(words), b"\x00".join(pieces))
    return _VOCABULARY


def _common_single_words() -> frozenset[str]:
    """Single words that tell nothing about anybody: every word written in this program's own
    code (`_program_strings`), the generator's fixed lists among them. Names of two or
    more words, handles, addresses, phones, secrets and long sentences are looked for all the
    same, unless the program's own text holds them whole (`_program_text`)."""
    return _program_vocabulary()[0]


def _program_text() -> bytes:
    """The text of this program's code in one block, lower case, pieces split by a zero byte."""
    return _program_vocabulary()[1]


def _schema_text(con: sqlite3.Connection) -> bytes:
    """The names and SQL of the tables and indexes of `con`: written by this program and by
    SQLite, the same for every owner."""
    pieces: list[bytes] = []
    for row in con.execute("SELECT name, tbl_name, sql FROM sqlite_master"):
        for value in row:
            if isinstance(value, bytes):
                pieces.append(_fold_utf8_lower(value))
            elif isinstance(value, str) and value:
                pieces.append(_fold_utf8_lower(value.encode("utf-8", "ignore")))
    return b"\x00".join(pieces)


def _public_place(text) -> bool:
    """A place text of the source that is nothing but names from the program's own public
    tables of cities, regions and countries (places.py). That is public geography: an invented
    person may live in a city where a real one lives, so such a text is neither avoided nor
    looked for. Who lives where never crosses (the shape carries no place), and a place text
    with anything else in it (a street, a town the tables do not hold) stays forbidden."""
    if not text or not isinstance(text, str):
        return False
    from . import places

    return places.is_public_place_text(text)


def _is_single_common_word(text: str) -> bool:
    s = text.strip()
    if not s or any(ch.isdigit() for ch in s):
        return False
    # Multi-word or punctuated handles/domains (`ana.silva`, `ana-silva`, `ana_silva`) are NEVER single common words.
    if not re.fullmatch(r"[A-Za-zÀ-ÿ]+", s):
        return False
    low = s.lower()
    common = _common_single_words()
    return low in common or _strip_accents(low) in common


_SYSTEM_META_KEYS = frozenset({
    "accents:done",
    "body_new_langs",
    "campaigns_schema",
    "circles_built_at",
    "closeness_built_on",
    "closeness_reference",
    "deliverability_refreshed_at",
    "deliverability_version",
    "embed_space",
    "enrich_signature_urls",
    "gender_built_at",
    "gender_cache_sources",
    "gender_fingerprint",
    "identified_at",
    "ingest_state",
    "ingested_at",
    "ingested_messages",
    "intake_dismissed",
    "interactions_fingerprint",
    "languages_built_at",
    "languages_cache_sources",
    "languages_fingerprint",
    "match_candidates_version",
    "orgs_built_at",
    "people_built_at",
    "places_built_at",
    "places_fingerprint",
    "seen_initialized_at",
    "signature_phones_ingest",
    "signature_phones_version",
    "stories_built_at",
    "story_seconds",
    "tags_built_at",
    "text_index:chat",
    "text_index:email",
    "ties_built_at",
    "topics_built_at",
    "topics_fit_space",
    "topics_fit_units",
    "topics_label_lang",
})


def _is_system_meta(key: str, val: str) -> bool:
    if key in _SYSTEM_META_KEYS or key.startswith(("imported_at:", "intake_fp:", "intake_waiting:")):
        return True
    s = val.strip()
    if not s or len(s) < 5:
        return True
    with contextlib.suppress(ValueError):
        float(s)
        return True
    if _is_iso_date(s):
        return True
    return False


_SQLITE_MAGIC = b"SQLite format 3\x00"


def _is_sqlite_file(fpath: Path) -> bool:
    with open(fpath, "rb") as fh:
        return fh.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC


def _raw_chunks(fpath: Path):
    """The bytes of `fpath`, folded to lower case, in overlapping blocks:
    `(block, where the bytes not seen in the block before start)`."""
    with open(fpath, "rb") as fh:
        tail = b""
        while True:
            block = fh.read(_CHUNK_SIZE)
            if not block:
                break
            combined = tail + block
            yield _fold_utf8_lower(combined), len(tail)
            tail = combined[-_CHUNK_OVERLAP:] if len(combined) >= _CHUNK_OVERLAP else combined


_NOT_TEXT = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BLOCK_JOIN = b"\x00"


def _value_chunks(fpath: Path):
    """Every text and blob value stored in the tables of the SQLite file `fpath`, one after
    the other with a zero byte in between, as `(block, 0, binary)`: values that are text in
    one kind of block, values that are not (numbers packed in bytes, search indexes) in another.

    Inside the file the columns of a row sit side by side with nothing between them: a name
    stored next to another text has no edge in the raw bytes, so a search that wants an edge
    on both sides (a whole name, a whole address) would walk past it. Read as values, each
    one has its own edges."""
    con = sqlite3.connect(fpath.resolve().as_uri() + "?mode=ro", uri=True)
    con.text_factory = bytes
    try:
        text_parts: list[bytes] = []
        other_parts: list[bytes] = []
        text_size = other_size = 0
        tables = con.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
        for row in con.execute("SELECT name, tbl_name, sql FROM sqlite_master"):
            for value in row:
                if isinstance(value, bytes) and value:
                    text_parts.append(value)
                    text_size += len(value) + 1
        for raw_name, raw_sql in tables:
            name = raw_name.decode("utf-8", "replace")
            virtual = (raw_sql or b"").lstrip().upper().startswith(b"CREATE VIRTUAL")
            quoted = '"' + name.replace('"', '""') + '"'
            try:
                cursor = con.execute(f"SELECT * FROM {quoted}")
            except sqlite3.OperationalError:
                if virtual:      # an index kind this SQLite cannot open: its storage tables are read as plain tables
                    continue
                raise
            for row in cursor:
                for value in row:
                    if not isinstance(value, bytes) or not value:
                        continue
                    if _NOT_TEXT.search(value):
                        other_parts.append(value)
                        other_size += len(value) + 1
                    else:
                        text_parts.append(value)
                        text_size += len(value) + 1
                if text_size >= _CHUNK_SIZE:
                    yield _fold_utf8_lower(_BLOCK_JOIN.join(text_parts)), 0, False
                    text_parts, text_size = [], 0
                if other_size >= _CHUNK_SIZE:
                    yield _fold_utf8_lower(_BLOCK_JOIN.join(other_parts)), 0, True
                    other_parts, other_size = [], 0
        if text_parts:
            yield _fold_utf8_lower(_BLOCK_JOIN.join(text_parts)), 0, False
        if other_parts:
            yield _fold_utf8_lower(_BLOCK_JOIN.join(other_parts)), 0, True
    finally:
        con.close()


def _chunks_of(fpath: Path):
    """All that is searched in one generated file, as `(block, where its new bytes start,
    binary)`: its raw bytes and, for a SQLite file, its values too. A file that cannot be read
    is an error, never "nothing found".

    `binary` says the block is not plain text: the pages of a SQLite file (where numbers,
    lengths and neighbouring values touch the text), a value with control bytes, a picture.
    There, bytes that only happen to spell a short word are common, so only what cannot be
    there by accident is counted (`_safe_among_bytes`); every single word is still looked for
    in every text value and text file."""
    if _is_sqlite_file(fpath):
        for folded, new_from in _raw_chunks(fpath):
            yield folded, new_from, True
        yield from _value_chunks(fpath)
    else:
        for folded, new_from in _raw_chunks(fpath):
            yield folded, new_from, _NOT_TEXT.search(folded) is not None


def _safe_among_bytes(nkind: str, pat: bytes) -> bool:
    """Whether finding this needle among bytes that are not text means something: a loose
    piece of text (a long sentence, a link) or a whole run of two words or more (a full name,
    an address), of eight bytes at least. A single short word, a handle or a row of digits can
    be spelled there by a number next to a word."""
    if len(pat) < 8:
        return False
    if nkind == "sub":
        return True
    return nkind == "word" and len(_UTF8_RUN.findall(pat)) >= 2


def _collect_demo_index(files: list[Path]) -> tuple[set[bytes], set[bytes], set[bytes], set[bytes], set[bytes]]:
    """Pass 1: read everything once and return
    `(word_tokens, pair_tokens, digit_tokens, grams4, triple_tokens)`."""
    word_tokens: set[bytes] = set()
    phrase_runs: set[bytes] = set()
    digit_tokens: set[bytes] = set()
    for fpath in files:
        for folded, _new_from, _binary in _chunks_of(fpath):
            word_tokens.update(_BYTE_TOKEN_4.findall(folded))
            phrase_runs.update(_RUN_OF_WORDS.findall(folded))
            digit_tokens.update(_DIGIT_TOKEN_8.findall(folded))

    pair_tokens: set[bytes] = set()
    triple_tokens: set[bytes] = set()
    for run in phrase_runs:
        ws = _PAIR_SEP.split(run)
        for i in range(len(ws) - 1):
            pair_tokens.add(ws[i] + b" " + ws[i + 1])
        for i in range(len(ws) - 2):
            triple_tokens.add(ws[i] + b" " + ws[i + 1] + b" " + ws[i + 2])

    grams4: set[bytes] = set()
    for tok in word_tokens:
        n = len(tok)
        if n == 4:
            grams4.add(tok)
        else:
            grams4.update(tok[i : i + 4] for i in range(n - 3))
    return word_tokens, pair_tokens, digit_tokens, grams4, triple_tokens


def _passes_index_filter(
    nkind: str,
    needle: bytes,
    word_tokens: set[bytes],
    pair_tokens: set[bytes],
    digit_tokens: set[bytes],
    grams4: set[bytes],
    triple_tokens: set[bytes] | None = None,
) -> bool:
    """True when `needle` cannot be ruled out by the Pass-1 index (it never rules out a needle
    that is there: whole words inside the needle are whole words wherever it occurs, and so are
    the runs of two and three of them)."""
    if nkind == "phone":
        return needle in digit_tokens
    matches = list(_BYTE_TOKEN_4.finditer(needle))
    if nkind == "word":
        if any(m.group(0) not in word_tokens for m in matches):
            return False
        for rm in _RUN_OF_WORDS.finditer(needle):
            ws = _PAIR_SEP.split(rm.group(0))
            for i in range(len(ws) - 1):
                if (ws[i] + b" " + ws[i + 1]) not in pair_tokens:
                    return False
            if triple_tokens is not None:
                for i in range(len(ws) - 2):
                    if (ws[i] + b" " + ws[i + 1] + b" " + ws[i + 2]) not in triple_tokens:
                        return False
        return True

    # `nkind == "sub"`
    nlen = len(needle)
    for m in matches:
        tok = m.group(0)
        if m.start() > 0 and m.end() < nlen:
            if tok not in word_tokens:
                return False
        else:
            if tok[:4] not in grams4 or tok[-4:] not in grams4:
                return False
            if len(tok) >= 8 and tok[2:6] not in grams4:
                return False
    for rm in _RUN_OF_WORDS.finditer(needle):
        ws = _PAIR_SEP.split(rm.group(0))
        # Drop boundary words if touching the start or end of `needle` (could be partial words in `sub` mode)
        lo_i = 1 if rm.start() == 0 else 0
        hi_i = len(ws) - 1 if rm.end() == nlen else len(ws)
        for i in range(lo_i, hi_i - 1):
            if (ws[i] + b" " + ws[i + 1]) not in pair_tokens:
                return False
        if triple_tokens is not None:
            for i in range(lo_i, hi_i - 2):
                if (ws[i] + b" " + ws[i + 1] + b" " + ws[i + 2]) not in triple_tokens:
                    return False
    return True


def _is_word_char(ch: str) -> bool:
    """A letter, a digit, or a mark written over or after a letter (a vowel sign, an accent
    typed apart): the mark belongs to the word it is written on."""
    return ch.isalnum() or unicodedata.category(ch).startswith("M")


def _without_edge_signs(text: str) -> str:
    """`text` without the signs before its first and after its last letter or digit. A mark
    written on the last letter stays: it is part of the word."""
    core = text.strip()
    start, end = 0, len(core)
    while start < end and not core[start].isalnum():
        start += 1
    while end > start and not _is_word_char(core[end - 1]):
        end -= 1
    return core[start:end]


def _iter_source_needles(source_con: sqlite3.Connection, config_path: Path | None, *, texts: bool = True):
    """Yield `(kind, folded_utf8_bytes)` needles from `source_con` and `config_path`.

    `kind`:
      - `'sub'`: unanchored byte substring (emails, URLs, secrets, meta values, >=25-char sentences)
      - `'word'`: bounded by non-alphanumeric bytes `(?<![a-z0-9\\x80-\\xff])...(?![a-z0-9\\x80-\\xff])`
      - `'phone'`: digit sequence bounded by non-digit bytes `(?<!\\d)...(?!\\d)`
    """
    seen: set[tuple[str, bytes]] = set()

    def _emit(nkind: str, raw_str: str) -> tuple[str, bytes] | None:
        if nkind == "word" and not raw_str.lstrip().startswith("@") and not any(ch.isspace() for ch in raw_str.strip()):
            # One word with signs stuck to it ("Ana!", "(status)") is that word: an everyday
            # word of the program does not become a find because of a sign, and an unusual one
            # is looked for with or without it. Handles ("@name") and anything written with
            # a space stay exactly as written.
            core = _without_edge_signs(raw_str)
            if core and _is_single_common_word(core):
                return None
            if len(core.encode("utf-8", "ignore")) >= 4:
                raw_str = core
        # Signs outside ASCII fold to spaces: the ones at the edges are not part of the value,
        # unless what they leave is too short to be looked for alone (three letters between
        # emojis): that one is looked for as it is written, signs and all.
        b = _fold_utf8_lower(raw_str.encode("utf-8", "ignore"))
        if len(b.strip()) >= 4:
            b = b.strip()
        if len(b) < 4:
            return None
        item = (nkind, b)
        if item in seen:
            return None
        seen.add(item)
        return item

    def _from_full_name(name: str | None):
        """A person's name as it is written, in any alphabet. A name of one word (a first
        name alone, a nickname used as a name) counts unless it is a word of the program
        itself; two words or more always count, initials and all."""
        if not name:
            return
        norm = _WS_RE.sub(" ", name.strip())
        if " " not in norm:
            yield from _from_title_or_org(norm, min_len=4)
            return
        if len(norm) < 5 or sum(ch.isalnum() for ch in norm) < 4:
            return
        if it := _emit("word", norm):
            yield it
        stripped = _strip_accents(norm)
        if stripped != norm and (it2 := _emit("word", stripped)):
            yield it2
        # One word between signs ("* Zurpel *"): the word alone counts too.
        core = _without_edge_signs(norm)
        if core != norm and " " not in core:
            yield from _from_title_or_org(core, min_len=4)

    def _from_title_or_org(text: str | None, *, min_len: int = 4):
        if not text:
            return
        norm = _WS_RE.sub(" ", text.strip())
        if len(norm) < min_len or _is_single_common_word(norm):
            return
        if not any(ch.isalpha() for ch in norm):
            # A name made of digits alone (a year, a number): any text holds such runs, so it
            # counts only when long enough to be a phone number, and then as one.
            digits = _DIGITS_ONLY.sub("", norm)
            if len(digits) >= 8 and (it_d := _emit("phone", digits)):
                yield it_d
            return
        if it := _emit("word", norm):
            yield it
        stripped = _strip_accents(norm)
        if stripped != norm and not _is_single_common_word(stripped) and (it2 := _emit("word", stripped)):
            yield it2

    def _from_email(em: str | None):
        if not em or "@" not in em:
            return
        s = em.strip().lower()
        if len(s) >= 5 and (it := _emit("word", s)):
            yield it

    def _from_phone(ph: str | None):
        if not ph:
            return
        if "," in ph or ";" in ph:
            # A comma or a semicolon stands between numbers, never inside one: each part is a
            # number of its own, and a row of short numbers ("2019, 2020, 2021") is none.
            for part in re.split(r"[,;]", ph):
                yield from _from_phone(part)
            return
        s = ph.strip()
        digits = _DIGITS_ONLY.sub("", s)
        if len(digits) > _PHONE_MAX_DIGITS and not any(c.isalpha() for c in s):
            return   # more digits than any phone number has: a row of numbers, not a phone
        if len(s) >= 8 and any(not c.isdigit() for c in s) and not (s[0] == "+" and s[1:].isdigit()):
            if it := _emit("sub", s):
                yield it
        if len(digits) >= 8:
            if it := _emit("phone", digits):
                yield it
            if len(digits) >= 11:
                # National number without 2-digit country code (e.g., 11998760101 from +5511998760101)
                nat = digits[-11:] if len(digits) >= 13 else digits[-10:]
                if len(nat) >= 9 and (it2 := _emit("phone", nat)):
                    yield it2

    def _from_handle(val: str | None):
        if not val:
            return
        s = val.strip()
        if s.startswith("name:"):
            yield from _from_full_name(s[5:])
            yield from _from_title_or_org(s[5:], min_len=5)
            return
        clean = s.lstrip("@")
        if len(clean) >= 3:
            if it_at := _emit("word", f"@{clean}"):
                yield it_at
        if len(clean) >= 5 and not _is_single_common_word(clean):
            if clean.isdigit():
                if len(clean) >= 8 and (it_d := _emit("phone", clean)):
                    yield it_d
            elif it := _emit("word", clean):
                yield it

    have = _tables(source_con)

    if "people" in have:
        p_cols = {r[1] for r in source_con.execute("PRAGMA table_info(people)")}
        k_expr = "kind" if "kind" in p_cols else "'pessoa'"
        n_cols = ["name", *(["name_auto"] if "name_auto" in p_cols else [])]
        for *pnames, pkind in source_con.execute(f"SELECT {', '.join(n_cols)}, {k_expr} FROM people"):
            for name in pnames:
                if not name:
                    continue
                if pkind != "pessoa":
                    yield from _from_title_or_org(name, min_len=4)
                else:
                    yield from _from_full_name(name)

    if "cards" in have:
        for name, given, family, nick, org, title, city, country, note in source_con.execute(
            "SELECT name, given, family, nickname, org, title, city, country, note FROM cards"
        ):
            yield from _from_full_name(name)
            if given and family:
                yield from _from_full_name(f"{given} {family}")
            yield from _from_title_or_org(nick, min_len=5)
            yield from _from_title_or_org(org, min_len=4)
            yield from _from_title_or_org(title, min_len=5)
            if not _public_place(city):
                yield from _from_title_or_org(city, min_len=5)
            if not _public_place(country):
                yield from _from_title_or_org(country, min_len=5)
            if note:
                for sent in _iter_long_sentences(note):
                    if it := _emit("sub", sent):
                        yield it

    if "owner_life_fact" in have:
        for row in source_con.execute("SELECT what, place, json_extract(fact, '$.what'), json_extract(fact, '$.place') FROM owner_life_fact"):
            for val in row:
                if val and not _public_place(val):
                    for sent in _iter_long_sentences(val):
                        if it := _emit("sub", sent):
                            yield it
                    yield from _from_title_or_org(val, min_len=5)

    if "owner_place" in have:
        op_cols = {r[1] for r in source_con.execute("PRAGMA table_info(owner_place)")}
        op_sel = [c for c in ("text", "city", "region") if c in op_cols]
        if op_sel:
            for row in source_con.execute(f"SELECT {', '.join(op_sel)} FROM owner_place"):
                for val in row:
                    if val and not _public_place(val):
                        for sent in _iter_long_sentences(val):
                            if it := _emit("sub", sent):
                                yield it
                        if len(str(val).strip()) < 25:
                            yield from _from_title_or_org(val, min_len=5)

    if "owner_name" in have:
        for (oname,) in source_con.execute("SELECT name FROM owner_name WHERE name IS NOT NULL AND name != ''"):
            yield from _from_full_name(oname)
            yield from _from_title_or_org(oname, min_len=4)
            for sent in _iter_long_sentences(oname):
                if it := _emit("sub", sent):
                    yield it

    if "card_identities" in have:
        for (raw_val,) in source_con.execute("SELECT DISTINCT raw FROM card_identities WHERE raw IS NOT NULL AND raw != ''"):
            if "@" in raw_val:
                yield from _from_email(raw_val)
            else:
                yield from _from_phone(raw_val)

    if "identities" in have:
        for ikind, val in source_con.execute("SELECT kind, value FROM identities"):
            if ikind == "email":
                yield from _from_email(val)
            elif ikind == "phone":
                yield from _from_phone(val)
            else:
                yield from _from_handle(val)

    if "addresses" in have:
        for (em,) in source_con.execute("SELECT email FROM addresses"):
            yield from _from_email(em)
    if "me" in have:
        for (em,) in source_con.execute("SELECT email FROM me"):
            yield from _from_email(em)
    if "owner_identities" in have:
        for ikind, val in source_con.execute("SELECT kind, value FROM owner_identities"):
            if ikind == "email":
                yield from _from_email(val)
            elif ikind == "phone":
                yield from _from_phone(val)
            else:
                yield from _from_handle(val)
    if "signature_phones" in have:
        for (ph,) in source_con.execute("SELECT DISTINCT phone FROM signature_phones"):
            yield from _from_phone(ph)
    if "message_addresses" in have:
        for (mname,) in source_con.execute("SELECT DISTINCT name FROM message_addresses WHERE name IS NOT NULL AND name != ''"):
            yield from _from_full_name(mname)

    if "chat_threads" in have:
        for (gtitle,) in source_con.execute("SELECT DISTINCT title FROM chat_threads WHERE title IS NOT NULL AND title != ''"):
            yield from _from_title_or_org(gtitle, min_len=4)

    for c_tbl, cols in (
        ("circles", ("name", "auto_name", "model_name")),
        ("circle_overrides", ("name",)),
        ("circle_names", ("name", "model_name")),
    ):
        if c_tbl in have:
            usable = [c for c in cols if c in {r[1] for r in source_con.execute(f"PRAGMA table_info({c_tbl})")}]
            if usable:
                for row in source_con.execute(f"SELECT {', '.join(usable)} FROM {c_tbl}"):
                    for val in row:
                        yield from _from_title_or_org(val, min_len=4)

    if "owner_lists" in have:
        for lname, lwords in source_con.execute("SELECT name, words FROM owner_lists"):
            yield from _from_title_or_org(lname, min_len=4)
            if lwords:
                with contextlib.suppress(ValueError, TypeError):
                    for w in json.loads(lwords):
                        if isinstance(w, str):
                            yield from _from_title_or_org(w, min_len=5)

    if "owner_list_addresses" in have:
        ola_cols = {r[1] for r in source_con.execute("PRAGMA table_info(owner_list_addresses)")}
        sel = ["address"] + [c for c in ("raw", "hint") if c in ola_cols]
        for row in source_con.execute(f"SELECT {', '.join(sel)} FROM owner_list_addresses"):
            yield from _from_email(row[0])
            if "raw" in sel and row[sel.index("raw")]:
                yield from _from_email(row[sel.index("raw")])
            if "hint" in sel and row[sel.index("hint")]:
                yield from _from_full_name(row[sel.index("hint")])

    if "email_lists" in have:
        for (em,) in source_con.execute("SELECT email FROM email_lists WHERE email IS NOT NULL"):
            yield from _from_email(em)

    for t_tbl in ("topic_clusters", "topic_labels"):
        if t_tbl in have:
            for (lbl,) in source_con.execute(f"SELECT DISTINCT label FROM {t_tbl} WHERE label IS NOT NULL AND label != ''"):
                yield from _from_title_or_org(lbl, min_len=5)

    if "twitter_profiles" in have:
        tp_cols = {r[1] for r in source_con.execute("PRAGMA table_info(twitter_profiles)")}
        sel = [c for c in ("handle", "name", "location", "website", "bio") if c in tp_cols]
        if sel:
            for row in source_con.execute(f"SELECT {', '.join(sel)} FROM twitter_profiles"):
                rec = dict(zip(sel, row))
                yield from _from_handle(rec.get("handle"))
                yield from _from_full_name(rec.get("name"))
                if not _public_place(rec.get("location")):
                    yield from _from_title_or_org(rec.get("location"), min_len=5)
                if rec.get("website") and len(rec["website"].strip()) >= 6:
                    if it := _emit("sub", rec["website"].strip()):
                        yield it
                for sent in _iter_long_sentences(rec.get("bio") or ""):
                    if it := _emit("sub", sent):
                        yield it

    if texts and "messages" in have:
        for subj, b_new, body in source_con.execute("SELECT subject, body_new, body FROM messages"):
            if subj:
                cs = _clean_subject(subj)
                if len(cs) >= 25 and sum(c.isalnum() for c in cs) >= 12 and sum(c.isalpha() for c in cs) >= _SENTENCE_LETTERS:
                    if it := _emit("sub", cs[:120]):
                        yield it
            txt = b_new if b_new else body
            if txt:
                for sent in _iter_long_sentences(txt):
                    if it := _emit("sub", sent):
                        yield it

    if texts and "chat_messages" in have:
        for (ctxt,) in source_con.execute("SELECT text FROM chat_messages WHERE text IS NOT NULL AND LENGTH(text) >= 25"):
            for sent in _iter_long_sentences(ctxt):
                if it := _emit("sub", sent):
                    yield it

    if "voice_transcripts" in have:
        for vsha, vtxt in source_con.execute("SELECT sha256, text FROM voice_transcripts"):
            if vsha and len(str(vsha).strip()) >= 16:
                if it_sha := _emit("sub", str(vsha).strip()):
                    yield it_sha
            if texts and vtxt and len(vtxt) >= 25:
                for sent in _iter_long_sentences(vtxt):
                    if it := _emit("sub", sent):
                        yield it
                    plain_sent = _strip_accents(sent)
                    if plain_sent != sent and (it_plain := _emit("sub", plain_sent)):
                        yield it_plain

    if "chat_media" in have:
        for (csha,) in source_con.execute("SELECT DISTINCT sha256 FROM chat_media WHERE sha256 IS NOT NULL AND sha256 != ''"):
            if len(str(csha).strip()) >= 16:
                if it_sha := _emit("sub", str(csha).strip()):
                    yield it_sha

    if "profile_overrides" in have:
        for (note,) in source_con.execute("SELECT note FROM profile_overrides WHERE note IS NOT NULL AND note != ''"):
            for sent in _iter_long_sentences(note):
                if it := _emit("sub", sent):
                    yield it
            if len(note.strip()) < 25:
                yield from _from_title_or_org(note, min_len=6)

    if "person_story" in have:
        for (stxt,) in source_con.execute("SELECT text FROM person_story WHERE text IS NOT NULL"):
            for sent in _iter_long_sentences(stxt):
                if it := _emit("sub", sent):
                    yield it

    if "story_notes" in have:
        for (ntxt,) in source_con.execute("SELECT notes FROM story_notes WHERE notes IS NOT NULL"):
            for sent in _iter_long_sentences(story_notes.without_refs(ntxt)):
                if it := _emit("sub", sent):
                    yield it
            for line in story_notes.without_refs(ntxt).splitlines():
                stripped = _NOTE_DATE_PREFIX.sub("", line)
                if stripped != line:
                    for sent in _iter_long_sentences(stripped):
                        if it := _emit("sub", sent):
                            yield it

    if "year_sheets" in have:
        for (ytxt,) in source_con.execute("SELECT text FROM year_sheets WHERE text IS NOT NULL"):
            for sent in _iter_long_sentences(ytxt):
                if it := _emit("sub", sent):
                    yield it

    if "person_enrichment" in have:
        pe_cols = {r[1] for r in source_con.execute("PRAGMA table_info(person_enrichment)")}
        if {"field", "value"} <= pe_cols:
            has_pe_url = "url" in pe_cols
            for row in source_con.execute(f"SELECT field, value{', url' if has_pe_url else ''} FROM person_enrichment"):
                fld, val = row[0], row[1]
                url_v = row[2] if has_pe_url else None
                if fld == "name":
                    yield from _from_full_name(val)
                elif fld == "location" and _public_place(val):
                    pass
                elif fld in ("org", "title", "location"):
                    yield from _from_title_or_org(val, min_len=5)
                elif fld == "bio":
                    for sent in _iter_long_sentences(val or ""):
                        if it := _emit("sub", sent):
                            yield it
                elif val and len(val.strip()) >= 6 and not _is_single_common_word(val):
                    if it := _emit("sub", val.strip()[:120]):
                        yield it
                if url_v and len(url_v.strip()) >= 6:
                    if it := _emit("sub", url_v.strip()[:120]):
                        yield it

    if "attachments" in have:
        for (fname,) in source_con.execute("SELECT DISTINCT filename FROM attachments WHERE filename IS NOT NULL AND LENGTH(filename) >= 6"):
            s = fname.strip()
            # A file name tells something only when its stem does: "image.png", "doc1.pdf" or
            # "0001.jpg" are anyone's, and as a loose piece of text they sit inside any name.
            stem_letters = "".join(_LETTERS_RE.findall(s.rsplit(".", 1)[0] if "." in s else s))
            if len(stem_letters) < 6 or _is_single_common_word(stem_letters):
                continue
            if it := _emit("word", s[:120]):
                yield it

    if "system_feedback" in have:
        for (ftxt,) in source_con.execute("SELECT text FROM system_feedback WHERE text IS NOT NULL"):
            for sent in _iter_long_sentences(ftxt):
                if it := _emit("sub", sent):
                    yield it
            if len(ftxt.strip()) < 25:
                yield from _from_title_or_org(ftxt, min_len=6)

    if "ask_verdict" in have:
        av_cols = [c for c in ("question", "answer", "expected") if c in {r[1] for r in source_con.execute("PRAGMA table_info(ask_verdict)")}]
        if av_cols:
            for row in source_con.execute(f"SELECT {', '.join(av_cols)} FROM ask_verdict"):
                for vtxt in row:
                    if not vtxt:
                        continue
                    s_vt = str(vtxt).strip()
                    for sent in _iter_long_sentences(s_vt):
                        if it := _emit("sub", sent):
                            yield it
                    if len(s_vt) < 25:
                        yield from _from_title_or_org(s_vt, min_len=6)
                    for tok in re.findall(r"[^\W_]{6,}", s_vt):
                        yield from _from_title_or_org(tok, min_len=6)

    for camp_tbl in ("campaigns", "campaign_versions"):
        if camp_tbl in have:
            usable = [c for c in ("title", "url", "body") if c in {r[1] for r in source_con.execute(f"PRAGMA table_info({camp_tbl})")}]
            if usable:
                for row in source_con.execute(f"SELECT {', '.join(usable)} FROM {camp_tbl}"):
                    rec = dict(zip(usable, row))
                    yield from _from_title_or_org(rec.get("title"), min_len=4)
                    if rec.get("url") and len(rec["url"].strip()) >= 6:
                        if it := _emit("sub", rec["url"].strip()):
                            yield it
                    for sent in _iter_long_sentences(rec.get("body") or ""):
                        if it := _emit("sub", sent):
                            yield it

    for note_tbl, note_col in (("do_not_contact", "reason"), ("contact_log", "note")):
        if note_tbl in have and note_col in {r[1] for r in source_con.execute(f"PRAGMA table_info({note_tbl})")}:
            for (nt,) in source_con.execute(f"SELECT {note_col} FROM {note_tbl} WHERE {note_col} IS NOT NULL AND {note_col} != ''"):
                s_nt = str(nt).strip()
                if not s_nt.startswith("code:"):
                    for sent in _iter_long_sentences(s_nt):
                        if it := _emit("sub", sent):
                            yield it
                    if len(s_nt) < 25:
                        yield from _from_title_or_org(s_nt, min_len=6)

    if "campaign_people" in have:
        cp_cols = {r[1] for r in source_con.execute("PRAGMA table_info(campaign_people)")}
        sel = [c for c in ("address", "subscribe_email", "subject", "draft", "note") if c in cp_cols]
        if sel:
            for row in source_con.execute(f"SELECT {', '.join(sel)} FROM campaign_people"):
                rec = dict(zip(sel, row))
                for ek in ("address", "subscribe_email"):
                    val = rec.get(ek)
                    if val:
                        if "@" in val:
                            yield from _from_email(val)
                        else:
                            yield from _from_phone(val)
                if rec.get("subject"):
                    cs = _clean_subject(rec["subject"])
                    if len(cs) >= 25 and sum(c.isalnum() for c in cs) >= 12 and sum(c.isalpha() for c in cs) >= _SENTENCE_LETTERS:
                        if it := _emit("sub", cs[:120]):
                            yield it
                for tk in ("draft", "note"):
                    for sent in _iter_long_sentences(rec.get(tk) or ""):
                        if it := _emit("sub", sent):
                            yield it

    if "campaign_groups" in have:
        for (gdraft,) in source_con.execute("SELECT draft FROM campaign_groups WHERE draft IS NOT NULL"):
            for sent in _iter_long_sentences(gdraft):
                if it := _emit("sub", sent):
                    yield it

    if "meta" in have:
        for mkey, mval in source_con.execute("SELECT key, value FROM meta WHERE value IS NOT NULL AND value != ''"):
            s = str(mval).strip()
            if not _is_system_meta(str(mkey), s) and not _is_single_common_word(s):
                if it := _emit("sub", s[:120]):
                    yield it

    for kpath, sval in _iter_config_secrets(config_path):
        if "@" in sval and "://" not in sval:
            yield from _from_email(sval)
        elif kpath == "whatsapp_my_names":
            yield from _from_full_name(sval)
            yield from _from_title_or_org(sval, min_len=5)
        elif not _is_single_common_word(sval):
            if it := _emit("sub", sval):
                yield it


def _is_word_byte(b_val: int) -> bool:
    return (48 <= b_val <= 57) or (97 <= b_val <= 122) or (b_val >= 0x80)


def _is_code_byte(b_val: int) -> bool:
    return (48 <= b_val <= 57) or (97 <= b_val <= 122)


_ADDRESS_LOCAL_BYTES = frozenset(b"._%+-")


_WINDOW = 8


def _window_filter(files: list[Path], candidates: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """Second sieve, and an exact one: a needle can only be in the text if every 8-byte piece
    of it is there too. One walk over the text, eight bytes at a time in each of the eight
    alignments, marks which pieces exist; a needle with a piece that exists nowhere is dropped.

    What the first sieve lets through by the tens of thousands (rows of short words and
    numbers, which have no long word to look up) ends here, so the one-by-one search that
    follows only has the few needles that may really be there."""
    import numpy as np

    pieces: list[tuple[int, ...]] = []
    wanted: set[int] = set()
    for _nkind, pat in candidates:
        if len(pat) < _WINDOW:
            pieces.append(())
            continue
        starts = list(range(0, len(pat) - _WINDOW + 1, _WINDOW))
        if starts[-1] != len(pat) - _WINDOW:
            starts.append(len(pat) - _WINDOW)
        mine = tuple(int.from_bytes(pat[st : st + _WINDOW], "little") for st in starts)
        pieces.append(mine)
        wanted.update(mine)
    if not wanted:
        return list(candidates)

    keys = np.array(sorted(wanted), dtype=np.uint64)
    there = np.zeros(keys.size, dtype=bool)
    last = keys.size - 1
    for fpath in files:
        for folded, _new_from, _binary in _chunks_of(fpath):
            size = len(folded)
            for shift in range(_WINDOW):
                count = (size - shift) // _WINDOW
                if count <= 0:
                    break
                words = np.frombuffer(folded, dtype="<u8", count=count, offset=shift)
                spots = np.searchsorted(keys, words)
                np.minimum(spots, last, out=spots)
                there[spots[keys[spots] == words]] = True
    found = {int(key) for key in keys[there]}
    return [item for item, mine in zip(candidates, pieces) if all(piece in found for piece in mine)]


def _is_whole(nkind: str, pat: bytes, folded: bytes, idx: int) -> bool:
    """Whether `pat`, found at `idx`, stands there with the edges its kind asks for."""
    end_idx = idx + len(pat)
    if nkind == "word":
        if pat[0:1] == b"@":
            # "@name" is a handle when nothing of an address comes before the sign; inside
            # "someone@name.example" it is only the start of a domain.
            if idx > 0 and (_is_word_byte(folded[idx - 1]) or folded[idx - 1] in _ADDRESS_LOCAL_BYTES):
                return False
        elif idx > 0 and _ENDS_UTF8_CHAR.search(folded[max(0, idx - 4) : idx]):
            return False
        if end_idx < len(folded) and _STARTS_UTF8_CHAR.match(folded[end_idx : end_idx + 4]):
            return False
    elif nkind == "phone":
        # A row of digits inside a code of letters and digits (a hash, a key) is no phone.
        if idx > 0 and _is_code_byte(folded[idx - 1]):
            return False
        if end_idx < len(folded) and _is_code_byte(folded[end_idx]):
            return False
    return True


def _stands_in(nkind: str, pat: bytes, text: bytes) -> bool:
    """Whether `pat` stands in `text` with the edges its kind asks for."""
    pos = text.find(pat)
    while pos >= 0:
        if _is_whole(nkind, pat, text, pos):
            return True
        pos = text.find(pat, pos + 1)
    return False


def _needle_hits(fpath: Path, candidates: list[tuple[str, bytes]]) -> dict[int, int]:
    """`needle number -> occurrences` in `fpath` (raw bytes and, for a SQLite file, table
    values), without counting twice what sits in the overlap of two blocks."""
    hits: dict[int, int] = {}
    if not candidates:
        return hits
    everything = list(enumerate(candidates))
    among_bytes = [(number, item) for number, item in everything if _safe_among_bytes(*item)]
    for folded, min_new_end, binary in _chunks_of(fpath):
        for number, (nkind, pat) in among_bytes if binary else everything:
            pos = folded.find(pat)
            while pos >= 0:
                # Count only what ends in the newly read part (the rest was seen before).
                if pos + len(pat) > min_new_end and _is_whole(nkind, pat, folded, pos):
                    hits[number] = hits.get(number, 0) + 1
                pos = folded.find(pat, pos + 1)
    return hits


def _count_needle_in_file(fpath: Path, candidates: list[tuple[str, bytes]]) -> int:
    """Occurrences of `candidates` in `fpath`."""
    return sum(_needle_hits(fpath, candidates).values())


def _leak_candidates(
    source_con: sqlite3.Connection, files: list[Path], config_path: Path | None
) -> list[tuple[str, bytes]]:
    """The needles of the source that may be in `files`: what passes the two sieves and is not
    text of the program itself or of the source's own table definitions."""
    index = _collect_demo_index(files)
    candidates: list[tuple[str, bytes]] = [
        item
        for item in _iter_source_needles(source_con, config_path)
        if _passes_index_filter(item[0], item[1], *index)
    ]
    candidates = _window_filter(files, candidates)
    if candidates:
        own = _program_text() + _BLOCK_JOIN + _schema_text(source_con)
        candidates = [item for item in candidates if not _stands_in(item[0], item[1], own)]
    return candidates


def leaks(source_con: sqlite3.Connection, folder: Path | str, *, config_path: Path | None = None) -> int:
    """Search every file in `folder` for personal strings of `source_con`: the raw bytes of
    each file and, for SQLite files, the values of every table as well.

    Returns ONLY the number of occurrences found (0 means clean). What is found both in the
    bytes and in a value is counted in each."""
    root = Path(folder)
    if not root.exists():
        return 0
    files = [p for p in sorted(root.rglob("*")) if p.is_file()]
    if not files:
        return 0
    candidates = _leak_candidates(source_con, files, config_path)
    return sum(_count_needle_in_file(fpath, candidates) for fpath in files)


# ------------------------------------------------------------------ CLI (aggregate counts only)


def main(argv: list[str] | None = None) -> None:
    """Extract and validate a database's numeric shape read-only, printing aggregate counts only."""
    from . import db, paths

    parser = argparse.ArgumentParser(description="extrai e confere o formato numérico da base (somente leitura, só contagens)")
    parser.add_argument("--db", type=Path, default=None, help="caminho do contacts.db (padrão: a base ativa)")
    parser.add_argument("--out", type=Path, default=None, help="gravar o shape.json neste caminho")
    parser.add_argument("--max-people", type=int, default=DEFAULT_MAX_PEOPLE, help="teto de pessoas detalhadas")
    args = parser.parse_args(argv)

    db_path = Path(args.db).resolve() if args.db is not None else Path(paths.DB).resolve()
    cfg_path = paths.config_for(db_path)
    t0 = time.monotonic()
    con = db.read_only(db_path)
    try:
        shaped = extract(con, max_people=args.max_people, config_path=cfg_path)
    finally:
        con.close()
    raw_json = json.dumps(shaped, indent=2, ensure_ascii=False) + "\n"
    check(json.loads(raw_json))
    elapsed = time.monotonic() - t0

    if args.out is not None:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(raw_json, encoding="utf-8")

    tot = shaped["totals"]
    n_det = sum(1 for p in shaped["people"] if p["kind"] == "pessoa")
    print(t(
        "Formato extraído e conferido em {seconds} s: {people} pessoas ({detailed} detalhadas, "
        "{with_contact} com conversa), {orgs} empresas, {lists} listas, {groups} grupos, "
        "{circles} círculos, {messages} mensagens ({years}), {kb} KB.",
        seconds=f"{elapsed:.2f}",
        people=i18n.fmt_num(tot["people"]),
        detailed=i18n.fmt_num(n_det),
        with_contact=i18n.fmt_num(tot["people_with_contact"]),
        orgs=i18n.fmt_num(tot["orgs"]),
        lists=i18n.fmt_num(tot["lists"]),
        groups=i18n.fmt_num(len(shaped["groups"])),
        circles=i18n.fmt_num(len(shaped["circles"])),
        messages=i18n.fmt_num(tot["messages"]),
        years=f"{shaped['owner']['first_year']}–{shaped['owner']['last_year']}",
        kb=i18n.fmt_num(max(1, round(len(raw_json.encode('utf-8')) / 1024))),
    ))


if __name__ == "__main__":
    main()
