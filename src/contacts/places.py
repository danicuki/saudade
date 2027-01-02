"""Where each person is (`person_place`), offline and recomputable.

Step 1 (zero runtime network calls, zero local-model calls): combines geographical evidence
from the embedded public datasets (`src/contacts/placedata/` — GeoNames CC BY 4.0 and Natural
Earth 1:110m public domain, compiled by `tools/build_places_data.py`), offline phone-number
prefixes (`phonenumbers` and `phonenumbers.geocoder`), contact cards (`agenda`, `twitter`,
`icq`, `linkedin` including `recentes/contact_info.jsonl`), and public profile enrichments
(`person_enrichment` `location` from GitHub / Gravatar).

Key rules:
- The user's correction (`owner_place`: `mode = 'place'` or `'none'` to clear) is anchored by
  identity, survives every rebuild of `people`, and always wins.
- Organisations (`kinds.py`) and the owner (`is_me = 1`) never receive a row in `person_place`.
- Sparse evidence yields a likely answer (`confidence < SURE_CONFIDENCE`, shown as "provável"),
  never silence: a lone phone number gives a likely country (and region/city when its prefix
  specifies one); a declared place agreeing with the phone (or two agreeing declared sources)
  is sure (`confidence >= SURE_CONFIDENCE`).
- Phone numbers from two different countries with no declared place produce two evidences on
  the dossier, and neither wins alone.
- `since_year` and `until_year` stay `NULL` in Step 1 (reserved for Step 2).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import functools
import gzip
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import NamedTuple

import phonenumbers
from phonenumbers import geocoder

from . import db, i18n, kinds, settings
from .i18n import N_, t
from .text import plain

VERSION = "1"
SURE_CONFIDENCE = 0.80
HOMONYM_RATIO = 4.0
MEGACITY_POP = 500_000

MODE_PLACE = "place"
MODE_NONE = "none"
OWNER_MODES = (MODE_PLACE, MODE_NONE)

SRC_OWNER = "owner"
SRC_AGENDA = "agenda"
SRC_LINKEDIN = "linkedin"
SRC_GITHUB = "github"
SRC_GRAVATAR = "gravatar"
SRC_TWITTER = "twitter"
SRC_FACEBOOK = "facebook"
SRC_SIGNAL = "signal"
SRC_ICQ = "icq"
SRC_PHONE = "phone"

DECLARED_RANK = {
    SRC_OWNER: 0,
    SRC_AGENDA: 1,
    SRC_LINKEDIN: 2,
    SRC_GITHUB: 3,
    SRC_GRAVATAR: 4,
    SRC_TWITTER: 5,
    SRC_FACEBOOK: 6,
    SRC_SIGNAL: 7,
    SRC_ICQ: 8,
    SRC_PHONE: 9,
}

PLACEDATA_DIR = Path(__file__).resolve().parent / "placedata"
CITIES_PATH = PLACEDATA_DIR / "cities.tsv.gz"
COUNTRIES_PATH = PLACEDATA_DIR / "countries.json"
WORLD_PATH = PLACEDATA_DIR / "world_110m.json"

SCHEMA = """
CREATE TABLE person_place (
    person_id INTEGER PRIMARY KEY,   -- people.id of this build
    country TEXT NOT NULL,           -- ISO 3166-1 alpha-2
    region TEXT,                     -- 1st-level administrative division code/name, or NULL
    city TEXT,                       -- canonical city name, or NULL
    lat REAL,
    lon REAL,
    source TEXT NOT NULL,            -- owner | agenda | linkedin | github | gravatar | twitter | icq | phone
    confidence REAL NOT NULL,        -- 0..1 (>= 0.80: sure; < 0.80: likely / provável)
    n_sources INTEGER NOT NULL,      -- distinct agreeing evidence sources
    since_year INTEGER,              -- NULL in Step 1 (Step 2)
    until_year INTEGER               -- NULL in Step 1 (Step 2)
);
CREATE INDEX idx_person_place_country ON person_place(country);
CREATE INDEX idx_person_place_city ON person_place(country, city);

CREATE TABLE person_place_evidence (
    person_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    source TEXT NOT NULL,
    country TEXT NOT NULL,
    region TEXT,
    city TEXT,
    lat REAL,
    lon REAL,
    when_text TEXT,
    weight REAL NOT NULL,
    PRIMARY KEY (person_id, seq)
);
"""

OWNER_SCHEMA = """
CREATE TABLE IF NOT EXISTS owner_place (
    identity_id INTEGER PRIMARY KEY,  -- exclusive anchor identity of the person
    text TEXT,                        -- raw place text typed by the owner (NULL when mode = 'none')
    country TEXT,
    region TEXT,
    city TEXT,
    lat REAL,
    lon REAL,
    mode TEXT NOT NULL,               -- 'place' | 'none'
    created_at INTEGER NOT NULL
);
"""


class Place(NamedTuple):
    country: str
    region: str | None
    city: str | None
    lat: float
    lon: float


@dataclass(frozen=True)
class CityRecord:
    country: str
    region: str
    name: str
    lat: float
    lon: float
    pop: int
    cap_rank: int


@dataclass(frozen=True)
class PlaceEvidence:
    source: str
    place: Place
    weight: float
    ts: int = 0
    when_text: str | None = None
    guessed_homonym: bool = False


# City-states and territories where country name == city name.
CITY_STATES: dict[str, tuple[str, str | None]] = {
    "SG": ("Singapore", None),
    "MC": ("Monaco", None),
    "LU": ("Luxembourg", None),
    "HK": ("Hong Kong", None),
    "MO": ("Macao", None),
    "GI": ("Gibraltar", None),
    "VA": ("Vatican City", None),
    "SM": ("San Marino", None),
    "AD": ("Andorra la Vella", None),
}

# Unambiguous short codes allowed even without a second segment.
SAFE_STANDALONE_CODES: dict[str, str] = {
    "usa": "US",
    "eua": "US",
    "uk": "GB",
    "uae": "AE",
    "eau": "AE",
    "brasil": "BR",
    "brazil": "BR",
}

# Colloquial metropolitan areas, nicknames, and region shorthands -> (country, region, city_name | None).
METRO_ALIASES: dict[str, tuple[str, str | None, str | None]] = {
    "bay area": ("US", "CA", "San Francisco"),
    "sf bay area": ("US", "CA", "San Francisco"),
    "san francisco bay area": ("US", "CA", "San Francisco"),
    "silicon valley": ("US", "CA", "San Jose"),
    "east bay": ("US", "CA", "Oakland"),
    "south bay": ("US", "CA", "San Jose"),
    "nyc": ("US", "NY", "New York City"),
    "new york city": ("US", "NY", "New York City"),
    "new york": ("US", "NY", "New York City"),
    "nova york": ("US", "NY", "New York City"),
    "nova iorque": ("US", "NY", "New York City"),
    "nueva york": ("US", "NY", "New York City"),
    "tri state area": ("US", "NY", "New York City"),
    "manhattan": ("US", "NY", "New York City"),
    "brooklyn": ("US", "NY", "New York City"),
    "queens": ("US", "NY", "New York City"),
    "bronx": ("US", "NY", "New York City"),
    "washington dc": ("US", "DC", "Washington"),
    "washington d c": ("US", "DC", "Washington"),
    "dc": ("US", "DC", "Washington"),
    "d c": ("US", "DC", "Washington"),
    "dmv": ("US", "DC", "Washington"),
    "washington state": ("US", "WA", None),
    "dfw": ("US", "TX", "Dallas"),
    "dallas fort worth": ("US", "TX", "Dallas"),
    "twin cities": ("US", "MN", "Minneapolis"),
    "research triangle": ("US", "NC", "Raleigh"),
    "gta": ("CA", "ON", "Toronto"),
    "greater toronto area": ("CA", "ON", "Toronto"),
    "sampa": ("BR", "SP", "São Paulo"),
    "sp capital": ("BR", "SP", "São Paulo"),
    "sao paulo capital": ("BR", "SP", "São Paulo"),
    "grande sp": ("BR", "SP", "São Paulo"),
    "grande sao paulo": ("BR", "SP", "São Paulo"),
    "abc paulista": ("BR", "SP", "São Paulo"),
    "grande abc": ("BR", "SP", "São Paulo"),
    "floripa": ("BR", "SC", "Florianópolis"),
    "bh": ("BR", "MG", "Belo Horizonte"),
    "belzonte": ("BR", "MG", "Belo Horizonte"),
    "poa": ("BR", "RS", "Porto Alegre"),
    "cwb": ("BR", "PR", "Curitiba"),
    "gyn": ("BR", "GO", "Goiânia"),
    "bsb": ("BR", "DF", "Brasília"),
    "brasilia df": ("BR", "DF", "Brasília"),
    "rio": ("BR", "RJ", "Rio de Janeiro"),
    "errejota": ("BR", "RJ", "Rio de Janeiro"),
    "nikiti": ("BR", "RJ", "Niterói"),
    "sjc": ("BR", "SP", "São José dos Campos"),
    "cdmx": ("MX", None, "Mexico City"),
    "ciudad de mexico": ("MX", None, "Mexico City"),
    "cidade do mexico": ("MX", None, "Mexico City"),
    "mexico df": ("MX", None, "Mexico City"),
    "mexico d f": ("MX", None, "Mexico City"),
    "caba": ("AR", None, "Buenos Aires"),
    "baires": ("AR", None, "Buenos Aires"),
    "capital federal argentina": ("AR", None, "Buenos Aires"),
    "ciudad autonoma de buenos aires": ("AR", None, "Buenos Aires"),
    "gran buenos aires": ("AR", None, "Buenos Aires"),
    "lx": ("PT", None, "Lisbon"),
    "invicta": ("PT", None, "Porto"),
    "vitoria gasteiz": ("ES", None, "Gasteiz / Vitoria"),
    "bcn": ("ES", None, "Barcelona"),
    "cote d azur": ("FR", None, "Nice"),
    "randstad": ("NL", None, "Amsterdam"),
    "ruhrgebiet": ("DE", None, "Essen"),
}

# Jokes, vague expressions, remote-work markers, and fictional worlds -> None.
VAGUE_EXACT = frozenset({
    "o mundo", "mundo", "no mundo", "pelo mundo", "cidadao do mundo", "citizen of the world",
    "world", "the world", "worldwide", "global", "globally", "international",
    "earth", "planet earth", "planeta terra", "terra", "gaia", "pale blue dot", "3rd rock from the sun",
    "mars", "marte", "moon", "the moon", "lua", "na lua", "jupiter", "saturn", "pluto",
    "universe", "the universe", "universo", "cosmos", "milky way", "via lactea", "outer space", "espaco",
    "internet", "the internet", "na internet", "interwebs", "web", "the web", "www", "online",
    "cyberspace", "ciberespaco", "metaverse", "metaverso", "matrix", "the matrix",
    "cloud", "the cloud", "na nuvem", "nuvem", "localhost", "127 0 0 1", "0 0 0 0", "dev null",
    "remote", "remoto", "remotely", "trabalho remoto", "working remotely", "fully remote", "100 remote", "100 remoto",
    "home office", "work from home", "wfh", "anywhere", "everywhere", "nowhere", "somewhere",
    "em qualquer lugar", "qualquer lugar", "nenhum lugar", "lugar nenhum", "por ai", "algum lugar",
    "aqui", "ali", "la", "here", "there", "over here", "over there",
    "home", "my home", "at home", "em casa", "casa", "minha casa", "sweet home", "bed", "my bed",
    "narnia", "hogwarts", "wakanda", "gotham", "gotham city", "metropolis", "krypton",
    "middle earth", "terra media", "mordor", "shire", "the shire", "westeros", "winterfell",
    "tatooine", "coruscant", "pandora", "atlantis", "atlantida", "neverland", "terra do nunca", "wonderland",
    "bikini bottom", "fenda do biquini", "hyrule", "kanto", "konoha", "asgard", "valhalla", "olympus",
    "heaven", "hell", "ceu", "no ceu", "inferno", "purgatory", "nirvana", "utopia", "dystopia",
    "coracao", "no seu coracao", "seu coracao", "your heart", "in your heart", "my mind", "na minha cabeca",
    "n a", "na", "none", "null", "nil", "undefined", "unknown", "desconhecido", "nao informado", "sem local",
    "secret", "secreto", "privado", "private", "undisclosed", "redacted", "classified",
    "tbd", "tba", "soon", "loading", "404", "error", "earth c 137",
    "europa", "europe", "asia", "africa", "america latina", "latin america", "south america",
    "america do sul", "north america", "america do norte", "central america", "america central",
    "middle east", "oriente medio", "oceania", "antarctica", "antartida", "eu", "european union", "uniao europeia",
    "mercosul", "latam", "emea", "apac",
})

_URL_OR_HANDLE_RE = re.compile(
    r"(?:https?://|www\.|\b[\w-]+\.(?:com|org|net|io|dev|app|ai|edu|gov|br|pt|uk|it|es|de|fr|me|co)\b|^@\w+)",
    re.I,
)
_REMOTE_NOISE_RE = re.compile(
    r"\b(?:remote|remoto|remotely|work(?:ing)?\s+from\s+home|home\s+office|wfh|hybrid|hibrido|100%\s*remote|100%\s*remoto)\b",
    re.I,
)
_METRO_WRAP_PATTERNS = (
    re.compile(r"^regiao\s+metropolitana\s+d[aeo]\s+"),
    re.compile(r"^area\s+metropolitana\s+d[aeio]\s+"),
    re.compile(r"\s+e\s+regiao(?:\s+metropolitana)?$"),
    re.compile(r"^greater\s+"),
    re.compile(r"\s+metropolitan\s+area$"),
    re.compile(r"\s+metro\s+area$"),
    re.compile(r"\s+area$"),
    re.compile(r"^grande\s+"),
    re.compile(r"^gran\s+"),
    re.compile(r"^city\s+of\s+"),
    re.compile(r"^cidade\s+d[aeo]\s+"),
    re.compile(r"^municipio\s+d[aeo]\s+"),
    re.compile(r"^provincia\s+d[aeio]\s+"),
    re.compile(r"^estado\s+d[aeo]\s+"),
    re.compile(r"^state\s+of\s+"),
)
_FLAG_BASE = 0x1F1E6
_SPLIT_SEG_RE = re.compile(r"(?:(?<!\s)\s+)?(?:[,;|/•·●▪↔→]|(?<=\s)[-–—]\s|(?<=[A-Za-zÀ-ÿ])-(?=[A-Z]{2}\b))\s*")
_PAREN_RE = re.compile(r"\(([^()]{1,60})\)|\[([^\[\]]{1,60})\]")
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


class _PlaceIndex:
    """In-memory geographical index built once per process from `src/contacts/placedata/`."""

    def __init__(self) -> None:
        self.countries: dict[str, dict] = {}
        self.country_by_alias: dict[str, str] = {}
        # country -> alias -> (code_or_name, full_name)
        self.regions_by_country: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
        # global region alias -> list[(country, reg_label, reg_name, country_pop)]
        self.regions_global: dict[str, list[tuple[str, str, str, int]]] = defaultdict(list)
        # city_display: "CC:CanonicalName" -> {"pt": ..., "en": ...}
        self.city_display: dict[str, dict[str, str]] = {}
        # primary normalized city name -> list[CityRecord] (sorted by pop desc)
        self.cities_primary: dict[str, list[CityRecord]] = defaultdict(list)
        # secondary alternate normalized city name -> list[CityRecord] (sorted by pop desc)
        self.cities_alt: dict[str, list[CityRecord]] = defaultdict(list)
        # (country, canonical_lower) -> CityRecord
        self.city_exact: dict[tuple[str, str], CityRecord] = {}
        # (country, region_label_lower) -> largest CityRecord in that region (for state coordinates)
        self.region_top_city: dict[tuple[str, str], CityRecord] = {}

        if COUNTRIES_PATH.is_file():
            cdata = json.loads(COUNTRIES_PATH.read_text(encoding="utf-8"))
            self.countries = cdata.get("countries") or {}
            self.city_display = cdata.get("city_display") or {}
            for cc, info in self.countries.items():
                for alias in info.get("aliases") or ():
                    # If two countries share an alias (rare), keep the higher-population country
                    prev_cc = self.country_by_alias.get(alias)
                    if prev_cc is None or info.get("pop", 0) > self.countries[prev_cc].get("pop", 0):
                        self.country_by_alias[alias] = cc
            raw_regs = cdata.get("regions") or {}
            for cc, reg_list in raw_regs.items():
                c_pop = int((self.countries.get(cc) or {}).get("pop") or 0)
                cmap = self.regions_by_country[cc]
                for rinfo in reg_list:
                    code = rinfo.get("code") or ""
                    rname = rinfo.get("name") or ""
                    label = code or rname
                    if not label:
                        continue
                    for al in rinfo.get("aliases") or ():
                        cmap.setdefault(al, (label, rname))
                        if len(al) >= 4:
                            self.regions_global[al].append((cc, label, rname, c_pop))

        for al, items in self.regions_global.items():
            items.sort(key=lambda x: -x[3])

        if CITIES_PATH.is_file():
            raw = gzip.decompress(CITIES_PATH.read_bytes()).decode("utf-8")
            for line in raw.splitlines():
                if not line:
                    continue
                parts = line.split("\t")
                if len(parts) < 8:
                    continue
                cc, reg, name, lat_s, lon_s, pop_s, cap_s, alts_s = parts[:8]
                rec = CityRecord(cc, reg, name, float(lat_s), float(lon_s), int(pop_s), int(cap_s))
                base_n = _norm_token(name)
                if not base_n:
                    continue
                prev_exact = self.city_exact.get((cc, name.lower()))
                if prev_exact is None or rec.pop > prev_exact.pop:
                    self.city_exact[(cc, name.lower())] = rec
                prev_base = self.city_exact.get((cc, base_n))
                if prev_base is None or rec.pop > prev_base.pop:
                    self.city_exact[(cc, base_n)] = rec
                if reg:
                    rkey = (cc, reg.lower())
                    prev_rt = self.region_top_city.get(rkey)
                    if prev_rt is None or rec.pop > prev_rt.pop:
                        self.region_top_city[rkey] = rec

                prim_keys = {base_n}
                disp = self.city_display.get(f"{cc}:{name}")
                if disp:
                    for dv in disp.values():
                        if dn := _norm_token(dv):
                            prim_keys.add(dn)
                for pk in prim_keys:
                    self.cities_primary[pk].append(rec)

                if alts_s:
                    for alt in alts_s.split(","):
                        if alt and alt not in prim_keys:
                            self.cities_alt[alt].append(rec)

        for bucket in (self.cities_primary, self.cities_alt):
            for k_list in bucket.values():
                k_list.sort(key=lambda r: (-r.pop, -r.cap_rank, r.country, r.name))


_INDEX: _PlaceIndex | None = None
_INDEX_LOCK = threading.Lock()
_WORLD_CACHE: dict | None = None


def _index() -> _PlaceIndex:
    global _INDEX
    if _INDEX is None:
        with _INDEX_LOCK:          # two pages at once would each read the whole list of cities
            if _INDEX is None:
                _INDEX = _PlaceIndex()
    return _INDEX


def get_ready() -> None:
    """Read the list of cities now (a second or two), so the first page that names one does not wait."""
    _index()


def world_shapes() -> dict:
    """Return Natural Earth 1:110m country polygons `{"format_version": 1, "countries": [...]}`."""
    global _WORLD_CACHE
    if _WORLD_CACHE is None:
        if WORLD_PATH.is_file():
            _WORLD_CACHE = json.loads(WORLD_PATH.read_text(encoding="utf-8"))
        else:
            _WORLD_CACHE = {"format_version": 1, "countries": []}
    return _WORLD_CACHE


def _norm_token(raw: str | None) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    for src, dst in (
        ("ß", "ss"), ("ẞ", "ss"), ("ø", "o"), ("Ø", "o"), ("ł", "l"), ("Ł", "l"),
        ("đ", "d"), ("Đ", "d"), ("æ", "ae"), ("Æ", "ae"), ("œ", "oe"), ("Œ", "oe"),
    ):
        text = text.replace(src, dst)
    return " ".join(re.findall(r"[a-z0-9]+", plain(text)))


def _extract_flag_countries(raw: str, valid_countries: dict[str, dict]) -> list[str]:
    """Extract ISO-2 country codes from Unicode Regional Indicator flag emojis (`🇧🇷` -> `'BR'`)."""
    found: list[str] = []
    chars = list(raw)
    i = 0
    while i < len(chars) - 1:
        o1, o2 = ord(chars[i]), ord(chars[i + 1])
        if _FLAG_BASE <= o1 <= _FLAG_BASE + 25 and _FLAG_BASE <= o2 <= _FLAG_BASE + 25:
            cc = chr(ord("A") + (o1 - _FLAG_BASE)) + chr(ord("A") + (o2 - _FLAG_BASE))
            if cc in valid_countries and cc not in found:
                found.append(cc)
            i += 2
            continue
        i += 1
    return found


def is_public_place_text(text: str | None) -> bool:
    """True when `text` is nothing but names of cities, regions and countries that the
    embedded public tables hold ("São Paulo", "Lisboa, Portugal", "Campinas - SP"). Such a
    text is public geography, not a text of anyone's archive. Anything else in it (a street,
    a joke, a town the tables do not hold) makes it False."""
    raw = " ".join(str(text or "").split())
    if not raw or len(raw) > 80:
        return False
    idx = _index()
    segs = [seg for seg in _SPLIT_SEG_RE.split(raw) if seg and seg.strip()]
    if not segs:
        return False
    for seg in segs:
        tok = _norm_token(seg)
        if not tok:
            return False
        if tok in idx.country_by_alias or tok in idx.cities_primary or tok in idx.cities_alt or tok in idx.regions_global:
            continue
        if len(tok) <= 3 and any(tok in cmap for cmap in idx.regions_by_country.values()):
            continue   # a state or province code: "SP", "RJ", "CA"
        return False
    return True


def is_sure(confidence: float | None) -> bool:
    return float(confidence or 0.0) >= SURE_CONFIDENCE


def country_name(cc: str | None, lang: str | None = None) -> str:
    if not cc:
        return ""
    idx = _index()
    info = idx.countries.get(cc.upper())
    if not info:
        return cc.upper()
    active = (lang or i18n.current() or "pt")[:2]
    return info.get("en" if active == "en" else "pt") or info.get("en") or cc.upper()


def city_name(cc: str | None, city: str | None, lang: str | None = None) -> str:
    if not city:
        return ""
    idx = _index()
    active = (lang or i18n.current() or "pt")[:2]
    key = f"{(cc or '').upper()}:{city}"
    disp = idx.city_display.get(key)
    if disp:
        return disp.get("en" if active == "en" else "pt") or city
    return city


def country_centroid(cc: str | None) -> tuple[float, float]:
    """Return `(lat, lon)` centroid for ISO-2 country `cc`."""
    if not cc:
        return (0.0, 0.0)
    info = _index().countries.get(cc.upper())
    if not info:
        return (0.0, 0.0)
    return (float(info.get("lat") or 0.0), float(info.get("lon") or 0.0))


def canonical_cities_for(city_text: str | None, country: str | None = None) -> list[str]:
    """Canonical `person_place.city` names matching `city_text` (canonical or localized exonym)."""
    raw = (city_text or "").strip()
    if not raw:
        return []
    idx = _index()
    norm_q = _norm_token(raw)
    cc_filter = country.strip().upper() if (country and len(country.strip()) == 2) else None
    out: list[str] = [raw]

    for key, disp in idx.city_display.items():
        cc, _, canon = key.partition(":")
        if cc_filter and cc != cc_filter:
            continue
        if _norm_token(canon) == norm_q or any(_norm_token(v) == norm_q for v in disp.values()):
            if canon not in out:
                out.append(canon)

    resolved = resolve(raw, country_hint=cc_filter)
    if resolved is not None and resolved.city and (not cc_filter or resolved.country == cc_filter):
        if resolved.city not in out:
            out.append(resolved.city)
    return out


def format_place(
    country: str | None,
    region: str | None = None,
    city: str | None = None,
    *,
    lang: str | None = None,
) -> str:
    """Human-readable localized place string (`'Lisboa, Portugal'`, `'Campinas, SP, Brasil'`, `'Brasil'`)."""
    if not country:
        return ""
    cc = country.upper()
    cname = country_name(cc, lang)
    loc_city = city_name(cc, city, lang) if city else ""
    reg = (region or "").strip()
    if loc_city:
        # Show short 2-3 letter state code between city and country for large federations (BR, US, CA, AU)
        # unless city name equals state name ("São Paulo, SP, Brasil" -> "São Paulo, Brasil"; "New York, NY" -> "New York, United States").
        if reg and cc in ("BR", "US", "CA", "AU") and len(reg) <= 3 and reg.isupper():
            idx = _index()
            reg_full = (idx.regions_by_country.get(cc) or {}).get(reg.lower(), ("", ""))[1]
            if _norm_token(reg_full) != _norm_token(city) and _norm_token(reg) != _norm_token(city):
                return f"{loc_city}, {reg}, {cname}"
        return f"{loc_city}, {cname}"
    if reg:
        idx = _index()
        reg_full = (idx.regions_by_country.get(cc) or {}).get(_norm_token(reg), (reg, reg))[1] or reg
        if _norm_token(reg_full) != _norm_token(cname):
            return f"{reg_full}, {cname}"
    return cname


def _country_place(cc: str) -> Place:
    info = _index().countries[cc]
    if cc in CITY_STATES:
        cs_city, cs_reg = CITY_STATES[cc]
        rec = _index().city_exact.get((cc, cs_city.lower()))
        if rec is not None:
            return Place(cc, cs_reg, rec.name, rec.lat, rec.lon)
    return Place(cc, None, None, float(info.get("lat") or 0.0), float(info.get("lon") or 0.0))


def _region_place(cc: str, reg_label: str) -> Place:
    idx = _index()
    top = idx.region_top_city.get((cc, reg_label.lower()))
    if top is not None:
        return Place(cc, reg_label, None, top.lat, top.lon)
    info = idx.countries[cc]
    return Place(cc, reg_label, None, float(info.get("lat") or 0.0), float(info.get("lon") or 0.0))


def _city_place(rec: CityRecord) -> Place:
    return Place(rec.country, rec.region or None, rec.name, rec.lat, rec.lon)


def _is_eponymous_major_city(rec: CityRecord, cc: str, reg_label: str) -> bool:
    """True when `rec` is the eponymous capital or >=80k city inside `(cc, reg_label)`
    (e.g. Porto in Porto district, Zürich in Zurich canton, São Paulo in SP)."""
    return (
        rec.country == cc
        and rec.region.lower() == reg_label.lower()
        and (rec.pop >= 80_000 or rec.cap_rank >= 1)
    )


def _match_country_token(tok: str, *, allow_iso2: bool = False) -> str | None:
    if not tok:
        return None
    idx = _index()
    if tok in SAFE_STANDALONE_CODES:
        return SAFE_STANDALONE_CODES[tok]
    if allow_iso2 and len(tok) == 2 and tok.upper() in idx.countries:
        return tok.upper()
    if len(tok) >= 3 and tok in idx.country_by_alias:
        return idx.country_by_alias[tok]
    return None


def _strip_metro_wrappers(tok: str) -> list[str]:
    """Generate stripped variants for LinkedIn/profile metropolitan wrappers (`'sao paulo e regiao'` -> `'sao paulo'`)."""
    out = [tok]
    cur = tok
    for pat in _METRO_WRAP_PATTERNS:
        nxt = pat.sub("", cur).strip()
        if nxt and nxt != cur and len(nxt) >= 3:
            if nxt not in out:
                out.append(nxt)
            cur = nxt
    return out


def _lookup_city_candidates(
    tok: str,
    *,
    country: str | None = None,
    region: str | None = None,
) -> list[CityRecord]:
    idx = _index()
    for variant in _strip_metro_wrappers(tok):
        prim = idx.cities_primary.get(variant) or []
        if country:
            prim = [r for r in prim if r.country == country]
        if region:
            prim_reg = [r for r in prim if r.region.lower() == region.lower()]
            if prim_reg:
                return prim_reg
        if prim:
            return prim

        alts = idx.cities_alt.get(variant) or []
        if country:
            alts = [r for r in alts if r.country == country]
        if region:
            alts_reg = [r for r in alts if r.region.lower() == region.lower()]
            if alts_reg:
                return alts_reg
        if alts:
            return alts
    return []


def _decide_city_list(
    cands: list[CityRecord],
    *,
    explicit_scope: bool,
) -> tuple[Place, bool] | None:
    """Choose a winner from `cands` (already sorted by `pop` desc).
    When `explicit_scope` is True (country or region was given in text), top population in that
    country/region wins unless two cities in the same country without region are nearly tied
    (like Springfield MO vs Springfield MA in `"Springfield, USA"`, which returns country-only).
    When `explicit_scope` is False, requires population ratio >= `HOMONYM_RATIO`; otherwise falls
    back to country-only if all viable candidates belong to one country, or `None`."""
    if not cands:
        return None
    # Deduplicate same (country, canonical name) keeping largest pop (unless region distinguishes them)
    top = cands[0]
    if len(cands) == 1:
        return _city_place(top), False

    second = cands[1]
    ratio = (top.pop / second.pop) if second.pop > 0 else 999.0

    # National capital boost when not explicitly scoped only if already substantially larger (>= 2.5x)
    eff_ratio = ratio * (1.35 if top.cap_rank == 2 and second.cap_rank < 2 else 1.0)

    if eff_ratio >= HOMONYM_RATIO:
        guessed = not explicit_scope and top.country != second.country
        return _city_place(top), guessed

    # Ambiguous homonym (difference is not large):
    # Check if all significant candidates (within 1/5th of top.pop) belong to the SAME country!
    floor = max(15_000, int(top.pop * 0.2))
    viable_countries = {r.country for r in cands if r.pop >= floor}
    if len(viable_countries) == 1:
        only_cc = next(iter(viable_countries))
        viable_regs = {r.region for r in cands if r.pop >= floor and r.region}
        if len(viable_regs) == 1 and len({r.name for r in cands if r.pop >= floor}) == 1:
            return _city_place(top), False
        return _country_place(only_cc), not explicit_scope
    return None


@functools.lru_cache(maxsize=16384)
def resolve_detail(
    text: str | None,
    *,
    country_hint: str | None = None,
    allow_iso2: bool = False,
) -> tuple[Place, bool] | None:
    """Resolve free text into `(Place, guessed_homonym)` or `None`."""
    raw = (text or "").strip()
    if not raw and not country_hint:
        return None
    idx = _index()
    if not idx.countries:
        return None

    hint_cc: str | None = None
    if country_hint:
        ht = _norm_token(country_hint)
        hint_cc = _match_country_token(ht, allow_iso2=True)

    if not raw:
        return (_country_place(hint_cc), False) if hint_cc else None

    if len(raw) > 160:
        raw = raw[:160]
    if _URL_OR_HANDLE_RE.search(raw):
        return (_country_place(hint_cc), False) if hint_cc else None

    flag_ccs = _extract_flag_countries(raw, idx.countries)
    if hint_cc is None and len(flag_ccs) == 1:
        hint_cc = flag_ccs[0]

    full_norm = _norm_token(raw)
    if not full_norm:
        return (_country_place(hint_cc), False) if hint_cc else None
    if full_norm.isdigit() or full_norm in VAGUE_EXACT:
        return None

    # Strip remote/hybrid parentheticals or words ("Lisboa (Remoto)" -> "Lisboa", "Remote - Brazil" -> "Brazil")
    cleaned_raw = _REMOTE_NOISE_RE.sub(" ", raw)
    cleaned_norm = _norm_token(cleaned_raw)
    if not cleaned_norm or cleaned_norm in VAGUE_EXACT or cleaned_norm.isdigit():
        return (_country_place(hint_cc), False) if hint_cc else None

    # 1. Exact metro/colloquial alias on whole phrase
    if cleaned_norm in METRO_ALIASES:
        m_cc, m_reg, m_city = METRO_ALIASES[cleaned_norm]
        if not hint_cc or hint_cc == m_cc:
            if m_city:
                rec = idx.city_exact.get((m_cc, m_city.lower()))
                if rec is not None:
                    return _city_place(rec), False
            if m_reg:
                return _region_place(m_cc, m_reg), False
            return _country_place(m_cc), False

    # 2. Whole-phrase country match ("Brasil", "United Kingdom", "EUA")
    whole_cc = _match_country_token(cleaned_norm, allow_iso2=allow_iso2)
    if whole_cc and (not hint_cc or hint_cc == whole_cc):
        return _country_place(whole_cc), False

    # 3. Extract parenthetical qualifiers ("Campinas (SP)", "Cambridge (UK)") into segments
    paren_parts: list[str] = []
    for m in _PAREN_RE.finditer(cleaned_raw):
        inner = _norm_token(m.group(1) or m.group(2) or "")
        if inner and inner not in VAGUE_EXACT:
            paren_parts.append(inner)
    base_no_paren = _PAREN_RE.sub(" , ", cleaned_raw)
    raw_segs = [_norm_token(s) for s in _SPLIT_SEG_RE.split(base_no_paren)]
    segs = [s for s in [*raw_segs, *paren_parts] if s and s not in VAGUE_EXACT and not s.isdigit()]
    if not segs:
        return (_country_place(hint_cc), False) if hint_cc else None

    # Deduplicate consecutive identical segments ("São Paulo, São Paulo, Brasil" -> ["sao paulo", "sao paulo", "brasil"])
    # Keep multiplicity note so "São Paulo, São Paulo, Brasil" recognizes city + state + country cleanly!

    # 4. Single segment case
    if len(segs) == 1:
        seg = segs[0]
        if seg in METRO_ALIASES:
            m_cc, m_reg, m_city = METRO_ALIASES[seg]
            if not hint_cc or hint_cc == m_cc:
                if m_city and (rec := idx.city_exact.get((m_cc, m_city.lower()))):
                    return _city_place(rec), False
                return (_region_place(m_cc, m_reg) if m_reg else _country_place(m_cc)), False

        seg_cc = _match_country_token(seg, allow_iso2=allow_iso2)
        if seg_cc and (not hint_cc or hint_cc == seg_cc):
            return _country_place(seg_cc), False

        # If country_hint is known, check region vs city inside hint_cc
        if hint_cc:
            reg_hit = (idx.regions_by_country.get(hint_cc) or {}).get(seg)
            city_cands = _lookup_city_candidates(seg, country=hint_cc)
            if reg_hit and (
                len(seg) <= 3
                or not city_cands
                or (
                    city_cands[0].pop < MEGACITY_POP
                    and city_cands[0].cap_rank < 2
                    and not _is_eponymous_major_city(city_cands[0], hint_cc, reg_hit[0])
                )
            ):
                return _region_place(hint_cc, reg_hit[0]), False
            if city_cands:
                res = _decide_city_list(city_cands, explicit_scope=True)
                if res is not None:
                    return res
            if reg_hit:
                return _region_place(hint_cc, reg_hit[0]), False
            return _country_place(hint_cc), False

        # Check major state/province names ("California", "Ontario", "Minas Gerais", "Santa Catarina", "Florida")
        # before letting a small homonymous town (< 500k, non-national-capital) steal the match.
        city_cands = _lookup_city_candidates(seg)
        has_megacity_or_cap = bool(city_cands and (city_cands[0].pop >= MEGACITY_POP or city_cands[0].cap_rank == 2))
        if not has_megacity_or_cap and seg in idx.regions_global:
            reg_matches = idx.regions_global[seg]
            top_reg = reg_matches[0]
            if not (city_cands and _is_eponymous_major_city(city_cands[0], top_reg[0], top_reg[1])):
                if len(reg_matches) == 1 or top_reg[3] >= 3 * reg_matches[1][3]:
                    # Make sure top_reg's country is a large nation or no rival city is much bigger
                    if not city_cands or top_reg[3] >= 10 * city_cands[0].pop:
                        return _region_place(top_reg[0], top_reg[1]), False

        if city_cands:
            return _decide_city_list(city_cands, explicit_scope=False)

        # Last chance: whitespace-separated "City ST" or "City Country" without comma ("Sao Paulo SP", "Austin TX", "Lisboa Portugal")
        words = seg.split()
        if len(words) >= 2:
            tail = words[-1]
            head = " ".join(words[:-1])
            if head and head not in VAGUE_EXACT:
                sub = _resolve_two_parts(head, tail, hint_cc=hint_cc)
                if sub is not None:
                    return sub
            if len(words) >= 3:
                tail2 = " ".join(words[-2:])
                head2 = " ".join(words[:-2])
                if head2 and head2 not in VAGUE_EXACT:
                    sub2 = _resolve_two_parts(head2, tail2, hint_cc=hint_cc)
                    if sub2 is not None:
                        return sub2
        return None

    # 5. Multi-segment case (e.g. ["sao paulo", "sp"], ["sp", "brasil"], ["austin", "tx", "usa"], ["lisbon", "pt"])
    return _resolve_segments(segs, hint_cc=hint_cc)


def _resolve_two_parts(first: str, second: str, *, hint_cc: str | None = None) -> tuple[Place, bool] | None:
    return _resolve_segments([first, second], hint_cc=hint_cc)


def _resolve_segments(segs: list[str], *, hint_cc: str | None = None) -> tuple[Place, bool] | None:
    idx = _index()
    explicit_cc = hint_cc

    # Identify trailing country token if present (allowing 2-letter ISO2 in trailing position ONLY when
    # it either is not a US/BR/CA/AU state of an already-matched city, or matches the city's country).
    rem = list(segs)
    if len(rem) >= 2:
        last_tok = rem[-1]
        cand_cc = _match_country_token(last_tok, allow_iso2=(len(last_tok) == 2))
        if cand_cc and (explicit_cc is None or explicit_cc == cand_cc):
            # Guard against "Austin, TX" / "Campinas, SP" / "Toronto, ON" / "San Francisco, CA"
            # where 2-letter state code ("CA" = California vs Canada, "PA" = Pará/Pennsylvania vs Panama,
            # "MA" = Maranhão/Massachusetts vs Morocco, "ES" = Espírito Santo vs Spain, "PR" = Paraná vs Puerto Rico,
            # "AL" = Alagoas/Alabama vs Albania, "PE" = Pernambuco vs Peru, "SC" = Santa Catarina vs Seychelles)!
            is_ambig_iso2 = len(last_tok) == 2 and last_tok not in SAFE_STANDALONE_CODES
            if not is_ambig_iso2:
                explicit_cc = cand_cc
                rem.pop()
            else:
                head_tok = rem[0]
                # Does `last_tok` match a state/province where `head_tok` is a real city?
                state_city_hits: list[CityRecord] = []
                for st_cc in ("BR", "US", "CA", "AU", "MX", "IT"):
                    if hint_cc and st_cc != hint_cc:
                        continue
                    reg_map = idx.regions_by_country.get(st_cc) or {}
                    if last_tok in reg_map:
                        reg_label = reg_map[last_tok][0]
                        state_city_hits.extend(_lookup_city_candidates(head_tok, country=st_cc, region=reg_label))
                country_city_hits = _lookup_city_candidates(head_tok, country=cand_cc)

                if state_city_hits and not country_city_hits:
                    state_city_hits.sort(key=lambda r: -r.pop)
                    best_st = state_city_hits[0]
                    if len(state_city_hits) == 1 or best_st.pop >= HOMONYM_RATIO * state_city_hits[1].pop:
                        return _city_place(best_st), False
                elif country_city_hits and not state_city_hits:
                    explicit_cc = cand_cc
                    rem.pop()
                elif state_city_hits and country_city_hits:
                    state_city_hits.sort(key=lambda r: -r.pop)
                    country_city_hits.sort(key=lambda r: -r.pop)
                    prim_set = set(idx.cities_primary.get(head_tok) or ())
                    st_prim = state_city_hits[0] in prim_set
                    cc_prim = country_city_hits[0] in prim_set
                    if st_prim and not cc_prim:
                        return _city_place(state_city_hits[0]), False
                    if cc_prim and not st_prim:
                        explicit_cc = cand_cc
                        rem.pop()
                    elif state_city_hits[0].pop >= 2 * country_city_hits[0].pop:
                        return _city_place(state_city_hits[0]), False
                    elif country_city_hits[0].pop >= 2 * state_city_hits[0].pop:
                        explicit_cc = cand_cc
                        rem.pop()
                    else:
                        return None
                else:
                    # Maybe head_tok is a region of cand_cc ("SP, BR")
                    if head_tok in (idx.regions_by_country.get(cand_cc) or {}):
                        explicit_cc = cand_cc
                        rem.pop()

    # Now `explicit_cc` may be set, and `rem` has 1+ segments (e.g. ["sao paulo", "sp"], ["sp"], ["sao paulo"])
    explicit_reg: str | None = None
    if explicit_cc and len(rem) >= 2:
        reg_map = idx.regions_by_country.get(explicit_cc) or {}
        if rem[-1] in reg_map:
            explicit_reg = reg_map[rem[-1]][0]
            rem.pop()
    elif not explicit_cc and len(rem) >= 2:
        # Try matching `rem[-1]` as a region code/name across countries where `rem[0]` exists as a city!
        reg_tok = rem[-1]
        head_tok = rem[0]
        matched_pairs: list[CityRecord] = []
        for cc, reg_map in idx.regions_by_country.items():
            if reg_tok in reg_map:
                reg_label = reg_map[reg_tok][0]
                matched_pairs.extend(_lookup_city_candidates(head_tok, country=cc, region=reg_label))
        if matched_pairs:
            matched_pairs.sort(key=lambda r: -r.pop)
            return _decide_city_list(matched_pairs, explicit_scope=True)

    if not rem:
        if explicit_cc and explicit_reg:
            return _region_place(explicit_cc, explicit_reg), False
        return (_country_place(explicit_cc), False) if explicit_cc else None

    first_seg = rem[0]

    # Metro alias in first segment ("Bay Area, CA, USA", "NYC, USA", "Grande São Paulo, Brasil")
    if first_seg in METRO_ALIASES:
        m_cc, m_reg, m_city = METRO_ALIASES[first_seg]
        if not explicit_cc or explicit_cc == m_cc:
            if m_city and (rec := idx.city_exact.get((m_cc, m_city.lower()))):
                return _city_place(rec), False
            return (_region_place(m_cc, m_reg or explicit_reg) if (m_reg or explicit_reg) else _country_place(m_cc)), False

    if explicit_cc:
        reg_map = idx.regions_by_country.get(explicit_cc) or {}
        # Case like "SP, Brasil" or "Minas Gerais, Brasil" or "California, USA" (only region + country, no city!)
        if len(rem) == 1 and not explicit_reg and first_seg in reg_map:
            reg_label, _reg_name = reg_map[first_seg]
            # Check if first_seg is a 2-3 letter code ("SP, Brasil", "RJ, Brasil", "CA, USA") -> region!
            # Or full name where either it's not a megacity ("Minas Gerais, Brasil", "California, USA")
            if len(first_seg) <= 3:
                return _region_place(explicit_cc, reg_label), False
            city_cands = _lookup_city_candidates(first_seg, country=explicit_cc, region=reg_label)
            if not city_cands or (
                city_cands[0].pop < MEGACITY_POP
                and city_cands[0].cap_rank < 2
                and not _is_eponymous_major_city(city_cands[0], explicit_cc, reg_label)
            ):
                return _region_place(explicit_cc, reg_label), False

        city_cands = _lookup_city_candidates(first_seg, country=explicit_cc, region=explicit_reg)
        if city_cands:
            res = _decide_city_list(city_cands, explicit_scope=True)
            if res is not None:
                return res
        if explicit_reg:
            return _region_place(explicit_cc, explicit_reg), False
        if first_seg in reg_map:
            return _region_place(explicit_cc, reg_map[first_seg][0]), False
        # Unrecognized small town (< 15k) with a known explicit country -> keep the country!
        return _country_place(explicit_cc), False

    # No explicit country or region matched the trailing segments:
    # Check if two distinct places were written ("São Paulo / Lisboa"): resolve the first segment if unambiguous!
    first_res = resolve_detail(first_seg)
    if first_res is not None:
        return first_res
    return None


def resolve(
    text: str | None,
    *,
    country_hint: str | None = None,
    allow_iso2: bool = False,
) -> Place | None:
    """Resolve free text (`'Lisboa'`, `'SP, Brasil'`, `'São Paulo - SP'`, `'Bay Area'`) into
    `Place(country, region, city, lat, lon)` or `None`."""
    res = resolve_detail(text, country_hint=country_hint, allow_iso2=allow_iso2)
    return res[0] if res is not None else None


def suggest(query: str, *, lang: str | None = None, limit: int = 8) -> list[dict]:
    """Offline autocomplete suggestions for the Profile place editor."""
    q = _norm_token(query)
    if len(q) < 2:
        return []
    idx = _index()
    active_lang = (lang or i18n.current() or "pt")[:2]
    out: list[dict] = []
    seen: set[tuple[str, str | None, str | None]] = set()

    def push(cc: str, reg: str | None, city: str | None) -> None:
        key = (cc, reg if not city else None, city)
        if key in seen:
            return
        seen.add(key)
        label = format_place(cc, reg, city, lang=active_lang)
        out.append({"country": cc, "region": reg, "city": city, "label": label})

    # 1. Direct resolve of what the user typed so far
    if direct := resolve(query, allow_iso2=False):
        push(direct.country, direct.region, direct.city)

    # 2. Matching countries
    for cc, info in sorted(idx.countries.items(), key=lambda kv: -int(kv[1].get("pop") or 0)):
        pt_n = _norm_token(info.get("pt"))
        en_n = _norm_token(info.get("en"))
        if pt_n.startswith(q) or en_n.startswith(q):
            push(cc, None, None)
            if len(out) >= limit:
                return out[:limit]

    # 3. Matching cities by prefix (highest population first)
    city_hits: list[CityRecord] = []
    for k, recs in idx.cities_primary.items():
        if k.startswith(q):
            city_hits.extend(recs[:2])
    city_hits.sort(key=lambda r: (-r.pop, -r.cap_rank, r.name))
    for rec in city_hits:
        push(rec.country, rec.region or None, rec.name)
        if len(out) >= limit:
            break
    return out[:limit]


# --- Phone geocoding -----------------------------------------------------------------


@functools.lru_cache(maxsize=16384)
def phone_place(number: str) -> Place | None:
    """Offline phone number (`+5511987654321`, `+351213456789`) -> `Place` or `None`."""
    raw = (number or "").strip()
    if not raw:
        return None
    if not raw.startswith("+"):
        if raw.isdigit() and len(raw) >= 8:
            raw = "+" + raw
        else:
            return None
    try:
        parsed = phonenumbers.parse(raw, None)
    except phonenumbers.NumberParseException:
        return None

    idx = _index()
    reg = phonenumbers.region_code_for_number(parsed)
    if not reg and parsed.country_code and parsed.country_code not in (1, 7):
        cand = phonenumbers.region_code_for_country_code(parsed.country_code)
        if cand and cand != "ZZ":
            reg = cand
    if not reg or reg not in idx.countries:
        return None

    desc = geocoder.description_for_number(parsed, "pt") or geocoder.description_for_number(parsed, "en") or ""
    desc = desc.strip()
    if not desc:
        return _country_place(reg)

    desc_norm = _norm_token(desc)
    c_pt = _norm_token(idx.countries[reg].get("pt"))
    c_en = _norm_token(idx.countries[reg].get("en"))
    if not desc_norm or desc_norm in (c_pt, c_en):
        return _country_place(reg)

    # Explicit "City - UF" or "City, ST" from libphonenumber (landlines / city area codes)
    if " - " in desc or "," in desc:
        resolved = resolve(desc, country_hint=reg)
        if resolved is not None:
            return resolved

    # State-wide mobile/area prefixes in federations ("São Paulo", "Ceará", "Massachusetts", "Ontario")
    if reg in ("BR", "US", "CA", "AU"):
        reg_map = idx.regions_by_country.get(reg) or {}
        if desc_norm in reg_map:
            return _region_place(reg, reg_map[desc_norm][0])

    resolved = resolve(desc, country_hint=reg)
    return resolved if resolved is not None else _country_place(reg)


# --- Evidence combination & user overrides -------------------------------------------


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _iso_to_ts(raw_date: str | None) -> int:
    if not raw_date:
        return 0
    s = str(raw_date).strip()
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        try:
            dt = datetime.fromisoformat(s[:10]).replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            pass
    if m := _YEAR_RE.search(s):
        yr = int(m.group(1))
        if 1990 <= yr <= 2100:
            return int(datetime(yr, 7, 1, tzinfo=timezone.utc).timestamp())
    return 0


def _ts_to_when(ts: int) -> str | None:
    if not ts or ts <= 0:
        return None
    try:
        return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d")
    except (OSError, OverflowError, ValueError):
        return None


def combine_evidences(evidences: list[PlaceEvidence]) -> tuple[Place, str, float, int] | None:
    """Combine evidences for one person -> `(place, source, confidence, n_sources)` or `None`."""
    if not evidences:
        return None

    phones = [ev for ev in evidences if ev.source == SRC_PHONE]
    declared = [ev for ev in evidences if ev.source != SRC_PHONE]

    phone_countries = {ev.place.country for ev in phones}

    if not declared:
        # Only phone numbers: two different countries -> neither wins alone!
        if len(phone_countries) != 1:
            return None
        only_cc = next(iter(phone_countries))
        cities = {ev.place.city for ev in phones if ev.place.city}
        regs = {ev.place.region for ev in phones if ev.place.region}
        if len(cities) == 1:
            best_p = next(ev.place for ev in phones if ev.place.city)
            conf = 0.58
        elif not cities and len(regs) == 1:
            best_p = next(ev.place for ev in phones if ev.place.region)
            conf = 0.56
        else:
            best_p = _country_place(only_cc)
            conf = 0.52
        return best_p, SRC_PHONE, conf, 1

    # Deduplicate declared evidences to at most one best/newest per source
    by_source: dict[str, PlaceEvidence] = {}
    for ev in declared:
        prev = by_source.get(ev.source)
        if prev is None or (ev.ts, ev.weight, bool(ev.place.city)) > (prev.ts, prev.weight, bool(prev.place.city)):
            by_source[ev.source] = ev
    dedup_declared = list(by_source.values())

    # Rank declared candidates: archival ICQ yields to any current declared source; newer timestamps (>180 days) win
    def _decl_sort_key(ev: PlaceEvidence) -> tuple:
        is_current = ev.source != SRC_ICQ
        day_bucket = ev.ts // (180 * 86400) if ev.ts > 0 else 0
        return (
            is_current,
            day_bucket,
            round(ev.weight, 3),
            bool(ev.place.city),
            bool(ev.place.region),
            -DECLARED_RANK.get(ev.source, 99),
        )

    dedup_declared.sort(key=_decl_sort_key, reverse=True)
    lead = dedup_declared[0]

    # Check agreeing vs conflicting declared sources
    agreeing_sources: set[str] = {lead.source}
    best_place = lead.place
    has_rival_declared = False

    for other in dedup_declared[1:]:
        if other.place.country != best_place.country:
            # Rival country: only counts as contemporary conflict if other is also current and not >> older
            if other.source != SRC_ICQ and (lead.ts - other.ts) < 365 * 86400:
                has_rival_declared = True
            continue
        # Same country! Check if city conflicts or refines
        if best_place.city and other.place.city and best_place.city != other.place.city:
            if other.source != SRC_ICQ and (lead.ts - other.ts) < 365 * 86400:
                has_rival_declared = True
            continue
        agreeing_sources.add(other.source)
        if not best_place.city and other.place.city:
            best_place = other.place
        elif not best_place.region and other.place.region:
            best_place = Place(best_place.country, other.place.region, best_place.city, best_place.lat, best_place.lon)

    phone_agrees = best_place.country in phone_countries
    if phone_agrees:
        agreeing_sources.add(SRC_PHONE)

    n_sources = len(agreeing_sources)

    # An archival ICQ card says where the person was two decades ago. A phone of the same
    # country does not confirm that city today; a phone of the same city or region does.
    icq_backed_by_country_only = (
        lead.source == SRC_ICQ
        and agreeing_sources <= {SRC_ICQ, SRC_PHONE}
        and not any(
            ev.place.country == best_place.country
            and (
                (best_place.city and ev.place.city == best_place.city)
                or (best_place.region and ev.place.region == best_place.region)
            )
            for ev in phones
        )
    )

    if has_rival_declared and n_sources == 1:
        conf = round(min(0.76, max(0.65, lead.weight - 0.12)), 2)
    elif icq_backed_by_country_only:
        conf = 0.72 if n_sources >= 2 else 0.68
    elif n_sources >= 2:
        # Declared + agreeing phone (or 2+ agreeing declared sources) = sure ("certo")
        conf = round(min(0.98, max(0.90, lead.weight + 0.08 + 0.02 * (n_sources - 2))), 2)
    elif lead.source == SRC_ICQ:
        # Archival ~2001-2003 ICQ card alone -> likely ("provável")
        conf = 0.68
    elif lead.guessed_homonym:
        # Bare homonym decided by population without confirming phone/second source -> likely ("provável")
        conf = 0.74
    else:
        # Unambiguous current declared place (agenda, LinkedIn, GitHub, Twitter) -> sure
        conf = round(max(0.82, min(0.88, lead.weight)), 2)

    return best_place, lead.source, conf, n_sources


def ensure_owner_schema(con) -> None:
    db.ddl(con, OWNER_SCHEMA)


def _owner_verdicts(con, ids=None) -> dict[int, dict]:
    """`person_id -> {mode, text, country, region, city, lat, lon, created_at}` from `owner_place`."""
    if not (_has(con, "owner_place") and _has(con, "person_identities")):
        return {}
    by_pid = kinds._verdicts(
        con,
        "owner_place",
        "t.mode, t.text, t.country, t.region, t.city, t.lat, t.lon, t.created_at",
        ids,
    )
    out: dict[int, dict] = {}
    for pid, by_shared in by_pid.items():
        rows = kinds._theirs(by_shared)
        if not rows:
            continue
        best = max(rows, key=lambda r: r[7])
        mode, text_v, cc, reg, city, lat, lon, created_at = best
        if mode in OWNER_MODES:
            out[pid] = {
                "mode": mode,
                "text": text_v,
                "country": cc,
                "region": reg,
                "city": city,
                "lat": float(lat) if lat is not None else None,
                "lon": float(lon) if lon is not None else None,
                "created_at": int(created_at),
            }
    return out


def said(con, person_id: int) -> dict | None:
    """The owner's explicit decision on `person_id`'s place, or `None`."""
    return _owner_verdicts(con, [person_id]).get(person_id)


def set_said(
    con,
    person_id: int,
    anchor: int | None,
    text: str | None,
    *,
    clear: bool = False,
) -> Place | None:
    """Record the owner's correction on `person_id`'s exclusive `anchor` identity:
    - `clear=True`: store `mode='none'` ("não sei / apagar"), clearing `person_place` across rebuilds;
    - `text=None` (and `clear=False`): delete `owner_place` override, returning to automatic rules;
    - `text="..."`: resolve `text` into a `Place` (raising `ValueError` if unrecognized) and store `mode='place'`.
    Refreshes `person_place` for `person_id`. Does not commit."""
    if (clear or text is not None) and anchor is None:
        raise ValueError(t("identidade ausente"))
    resolved: Place | None = None
    clean_text: str | None = None
    if not clear and text is not None:
        clean_text = " ".join(str(text).split())[:120]
        if not clean_text:
            raise ValueError(t("escreva uma cidade ou um país"))
        resolved = resolve(clean_text, allow_iso2=True)
        if resolved is None:
            raise ValueError(t("lugar não reconhecido; escreva cidade e país (ex.: Lisboa, Portugal) ou só o país"))

    ensure_owner_schema(con)
    own = [
        r[0]
        for r in con.execute(
            "SELECT pi.identity_id FROM person_identities pi WHERE pi.person_id = ? AND NOT EXISTS"
            " (SELECT 1 FROM person_identities o WHERE o.identity_id = pi.identity_id AND o.person_id != pi.person_id)",
            (person_id,),
        )
    ]
    if own:
        con.execute("DELETE FROM owner_place WHERE identity_id IN (SELECT value FROM json_each(?))", (json.dumps(own),))
    now = int(time.time())
    if clear:
        con.execute(
            "INSERT OR REPLACE INTO owner_place(identity_id, text, country, region, city, lat, lon, mode, created_at)"
            " VALUES (?, NULL, NULL, NULL, NULL, NULL, NULL, ?, ?)",
            (anchor, MODE_NONE, now),
        )
    elif resolved is not None:
        con.execute(
            "INSERT OR REPLACE INTO owner_place(identity_id, text, country, region, city, lat, lon, mode, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (anchor, clean_text, resolved.country, resolved.region, resolved.city, resolved.lat, resolved.lon, MODE_PLACE, now),
        )
    if _has(con, "person_place"):
        refresh_people(con, [person_id])
    return resolved


def restore_said(con, person_id: int, anchor: int | None, previous: dict | None) -> None:
    """Restore a previous `said(con, person_id)` snapshot (for Undo). The place is resolved
    again from the snapshot's text: what is stored always comes from the tables of this
    program, never from the fields of a request. Does not commit."""
    if previous is None:
        set_said(con, person_id, anchor, None, clear=False)
        return
    if not isinstance(previous, dict):
        raise ValueError(t("lugar inválido"))
    if previous.get("mode") == MODE_NONE:
        set_said(con, person_id, anchor, None, clear=True)
        return
    text = previous.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError(t("lugar inválido"))
    set_said(con, person_id, anchor, text, clear=False)


# --- Freshness fingerprint & batch computation ---------------------------------------


def fingerprint(con) -> str:
    parts: list = [VERSION, settings.get("default_region")]
    if _has(con, "people"):
        parts.append(
            con.execute(
                f"SELECT COUNT(*), COALESCE(SUM(p.id), 0) FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"
            ).fetchone()
        )
    if _has(con, "person_identities") and _has(con, "identities"):
        parts.append(
            con.execute(
                "SELECT COUNT(*), COALESCE(SUM(pi.identity_id), 0)"
                " FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                " WHERE i.kind IN ('phone', 'whatsapp')"
            ).fetchone()
        )
    if _has(con, "cards") and _has(con, "person_cards"):
        parts.append(
            con.execute(
                "SELECT COUNT(*), COALESCE(SUM(c.id), 0)"
                " FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
                " WHERE (c.city IS NOT NULL AND c.city != '') OR (c.country IS NOT NULL AND c.country != '')"
            ).fetchone()
        )
    if _has(con, "person_enrichment"):
        parts.append(
            con.execute(
                "SELECT COUNT(*), COALESCE(MAX(fetched_at), 0) FROM person_enrichment WHERE field = 'location'"
            ).fetchone()
        )
    if _has(con, "owner_place"):
        h = hashlib.blake2b(digest_size=8)
        for row in con.execute("SELECT identity_id, mode, country, region, city, created_at FROM owner_place ORDER BY identity_id"):
            h.update(repr(row).encode())
        parts.append(h.hexdigest())
    return "|".join(str(p) for p in parts)


def is_fresh(con) -> bool:
    return (
        _has(con, "person_place")
        and _has(con, "person_place_evidence")
        and _has(con, "meta")
        and db.get_meta(con, "places_fingerprint") == fingerprint(con)
    )


def _compute_rows(
    con,
    *,
    pids: set[int] | None = None,
    ignore_owner: bool = False,
) -> tuple[list[tuple], list[tuple], int]:
    """Compute `(place_rows, evidence_rows, eligible_people_count)` for `pids` (or everyone)."""
    if not (_has(con, "people") and _has(con, "person_identities")):
        return [], [], 0

    orgs = kinds.organisations(con, pids)
    where_scope = ""
    scope_args: tuple = ()
    if pids is not None:
        where_scope = " AND p.id IN (SELECT value FROM json_each(?))"
        scope_args = (json.dumps(sorted(pids)),)

    people_rows = [
        (int(pid), uid or "")
        for pid, uid in con.execute(
            f"SELECT p.id, p.uid FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}{where_scope}",
            scope_args,
        )
        if pid not in orgs
    ]
    if not people_rows:
        return [], [], 0

    eligible_ids = {pid for pid, _ in people_rows}
    uid_to_pid = {uid: pid for pid, uid in people_rows if uid}
    ids_json = json.dumps(sorted(eligible_ids))

    owner_map = {} if ignore_owner else _owner_verdicts(con, eligible_ids)

    imported_ts: dict[str, int] = {}
    if _has(con, "meta"):
        for k_meta, v_meta in con.execute("SELECT key, value FROM meta WHERE key LIKE 'imported_at:%'"):
            origin = k_meta.split(":", 1)[1]
            if str(v_meta or "").strip().isdigit():
                imported_ts[origin] = int(v_meta)

    twitter_seen: dict[int, str] = {}
    if _has(con, "twitter_profiles"):
        for pid, seen_on in con.execute(
            "SELECT pi.person_id, tp.seen_on FROM person_identities pi"
            " JOIN twitter_profiles tp ON tp.identity_id = pi.identity_id"
            " WHERE pi.person_id IN (SELECT value FROM json_each(?)) AND tp.seen_on IS NOT NULL AND tp.seen_on != ''",
            (ids_json,),
        ):
            if pid not in twitter_seen or seen_on > twitter_seen[pid]:
                twitter_seen[pid] = seen_on

    evs_by_pid: dict[int, list[PlaceEvidence]] = defaultdict(list)

    # 1. Phone numbers (`phone` and numeric `whatsapp` identities)
    if _has(con, "identities"):
        seen_person_phones: set[tuple[int, str]] = set()
        for pid, kind, val in con.execute(
            "SELECT pi.person_id, i.kind, i.value FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id"
            " WHERE i.kind IN ('phone', 'whatsapp') AND pi.person_id IN (SELECT value FROM json_each(?))"
            " ORDER BY i.id",
            (ids_json,),
        ):
            if kind == "whatsapp" and (val.startswith(("lid:", "name:")) or not val.lstrip("+").isdigit()):
                continue
            norm_ph = val if val.startswith("+") else f"+{val}"
            if (pid, norm_ph) in seen_person_phones:
                continue
            seen_person_phones.add((pid, norm_ph))
            pl = phone_place(norm_ph)
            if pl is not None:
                w = 0.58 if (pl.city or pl.region) else 0.52
                evs_by_pid[pid].append(PlaceEvidence(SRC_PHONE, pl, w))

    # 2. Contact cards (`agenda`, `linkedin`, `twitter`, `icq`, ...)
    if _has(con, "cards") and _has(con, "person_cards"):
        base_card_weights = {
            SRC_AGENDA: 0.86,
            SRC_LINKEDIN: 0.85,
            SRC_TWITTER: 0.82,
            SRC_ICQ: 0.68,
            SRC_FACEBOOK: 0.78,
            SRC_SIGNAL: 0.78,
        }
        for pid, origin, src_file, city_raw, country_raw in con.execute(
            "SELECT pc.person_id, c.origin, c.source, c.city, c.country"
            " FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
            " WHERE pc.person_id IN (SELECT value FROM json_each(?))"
            "   AND ((c.city IS NOT NULL AND c.city != '') OR (c.country IS NOT NULL AND c.country != ''))"
            " ORDER BY c.id",
            (ids_json,),
        ):
            c_city = (city_raw or "").strip()
            c_country = (country_raw or "").strip()
            if c_city and c_country:
                det = resolve_detail(c_city, country_hint=c_country)
                if det is None:
                    det = resolve_detail(f"{c_city}, {c_country}")
            elif c_city:
                det = resolve_detail(c_city)
            else:
                det = resolve_detail(c_country, allow_iso2=True)
            if det is None:
                continue
            pl, guessed = det
            base_w = base_card_weights.get(origin, 0.78)
            w = max(0.60, base_w - (0.10 if guessed else 0.0))

            ts = 0
            when_str: str | None = None
            if origin == SRC_TWITTER and pid in twitter_seen:
                when_str = twitter_seen[pid]
                ts = _iso_to_ts(when_str)
            elif origin == SRC_LINKEDIN and src_file:
                if ym := _YEAR_RE.findall(src_file):
                    when_str = ym[-1]
                    ts = _iso_to_ts(when_str)
            elif origin == SRC_ICQ:
                when_str = "2003"
                ts = _iso_to_ts("2003")
            if ts == 0:
                ts = imported_ts.get(origin, 0)
            evs_by_pid[pid].append(PlaceEvidence(origin, pl, round(w, 3), ts=ts, when_text=when_str, guessed_homonym=guessed))

    # 3. GitHub / Gravatar enrichment (`person_enrichment`, `field = 'location'`)
    if _has(con, "person_enrichment") and uid_to_pid:
        uids_json = json.dumps(sorted(uid_to_pid))
        for uid, provider, loc_val, fetched_at in con.execute(
            "SELECT uid, provider, value, fetched_at FROM person_enrichment"
            " WHERE field = 'location' AND value IS NOT NULL AND value != ''"
            "   AND uid IN (SELECT value FROM json_each(?))"
            " ORDER BY fetched_at ASC",
            (uids_json,),
        ):
            pid = uid_to_pid.get(uid)
            if pid is None:
                continue
            det = resolve_detail(loc_val)
            if det is None:
                continue
            pl, guessed = det
            src = provider if provider in (SRC_GITHUB, SRC_GRAVATAR) else SRC_GITHUB
            w = 0.83 - (0.10 if guessed else 0.0)
            f_ts = int(fetched_at or 0)
            evs_by_pid[pid].append(
                PlaceEvidence(src, pl, round(w, 3), ts=f_ts, when_text=_ts_to_when(f_ts), guessed_homonym=guessed)
            )

    place_rows: list[tuple] = []
    evidence_rows: list[tuple] = []

    for pid, _uid in people_rows:
        evs = evs_by_pid.get(pid, ())
        # Deduplicate identical (source, country, region, city) evidences for clean dossier display
        seen_ev: set[tuple[str, str, str | None, str | None]] = set()
        seq = 0
        for ev in sorted(evs, key=lambda e: (-e.weight, DECLARED_RANK.get(e.source, 99))):
            ekey = (ev.source, ev.place.country, ev.place.region, ev.place.city)
            if ekey in seen_ev:
                continue
            seen_ev.add(ekey)
            seq += 1
            evidence_rows.append((
                pid,
                seq,
                ev.source,
                ev.place.country,
                ev.place.region,
                ev.place.city,
                ev.place.lat,
                ev.place.lon,
                ev.when_text,
                ev.weight,
            ))

        override = owner_map.get(pid)
        if override is not None:
            if override["mode"] == MODE_NONE:
                continue
            if override["mode"] == MODE_PLACE and override.get("country"):
                place_rows.append((
                    pid,
                    override["country"],
                    override.get("region"),
                    override.get("city"),
                    override.get("lat"),
                    override.get("lon"),
                    SRC_OWNER,
                    1.0,
                    1,
                    None,
                    None,
                ))
                continue

        combined = combine_evidences(list(evs))
        if combined is not None:
            pl, win_src, conf, n_src = combined
            place_rows.append((
                pid,
                pl.country,
                pl.region,
                pl.city,
                pl.lat,
                pl.lon,
                win_src,
                conf,
                n_src,
                None,
                None,
            ))

    return place_rows, evidence_rows, len(people_rows)


def build(con, quiet: bool = False, now: int | None = None) -> dict[str, int]:
    """Recompute `person_place` and `person_place_evidence` in one short transaction.
    Prints aggregate counts only. -> `{country_iso2: count}`."""
    started = time.monotonic()
    now = int(now or time.time())
    con.commit()

    place_rows, evidence_rows, considered = _compute_rows(con)

    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("DROP TABLE IF EXISTS person_place_evidence")
        con.execute("DROP TABLE IF EXISTS person_place")
        db.ddl(con, SCHEMA)
        if place_rows:
            con.executemany("INSERT INTO person_place VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", place_rows)
        if evidence_rows:
            con.executemany("INSERT INTO person_place_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", evidence_rows)
        db.set_meta(con, "places_fingerprint", fingerprint(con))
        db.set_meta(con, "places_built_at", now)
        con.commit()
    except BaseException:
        con.rollback()
        raise

    by_country = Counter(r[1] for r in place_rows)
    if not quiet:
        n_cities = sum(1 for r in place_rows if r[3])
        n_likely = sum(1 for r in place_rows if not is_sure(r[7]))
        top_countries = ", ".join(f"{cc} {i18n.fmt_num(cnt)}" for cc, cnt in by_country.most_common(6)) or t("nenhum")
        print(
            t(
                "Lugares: {n} pessoas com lugar ({cities} com cidade, {countries} países: {top}; {likely} só provável); "
                "{unknown} sem lugar conhecido; em {sec} s.",
                n=i18n.fmt_num(len(place_rows)),
                cities=i18n.fmt_num(n_cities),
                countries=i18n.fmt_num(len(by_country)),
                top=top_countries,
                likely=i18n.fmt_num(n_likely),
                unknown=i18n.fmt_num(max(0, considered - len(place_rows))),
                sec=f"{time.monotonic() - started:.1f}",
            )
        )
    return dict(by_country.most_common())


def refresh_people(con, person_ids) -> None:
    """Update `person_place` and `person_place_evidence` in place for `person_ids`. Does not commit."""
    pids = {int(p) for p in person_ids if p is not None}
    if not pids or not _has(con, "person_place"):
        return
    ids_json = json.dumps(sorted(pids))
    con.execute("DELETE FROM person_place WHERE person_id IN (SELECT value FROM json_each(?))", (ids_json,))
    if _has(con, "person_place_evidence"):
        con.execute("DELETE FROM person_place_evidence WHERE person_id IN (SELECT value FROM json_each(?))", (ids_json,))
    place_rows, evidence_rows, _ = _compute_rows(con, pids=pids)
    if place_rows:
        con.executemany("INSERT OR REPLACE INTO person_place VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", place_rows)
    if evidence_rows and _has(con, "person_place_evidence"):
        con.executemany("INSERT OR REPLACE INTO person_place_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", evidence_rows)
    if _has(con, "meta"):
        db.set_meta(con, "places_fingerprint", fingerprint(con))


def ensure(con) -> bool:
    """Rebuild `person_place` if people, sources, or user overrides changed since the last build."""
    if is_fresh(con):
        return False
    build(con, quiet=True)
    return True


def of_person(con, person_id: int, likely: bool = True) -> dict | None:
    """Return `{country, region, city, lat, lon, source, confidence, sure, n_sources, since_year, until_year}`
    for `person_id`, or `None`."""
    if not _has(con, "person_place"):
        return None
    row = con.execute(
        "SELECT country, region, city, lat, lon, source, confidence, n_sources, since_year, until_year"
        " FROM person_place WHERE person_id = ?",
        (person_id,),
    ).fetchone()
    if row is None:
        return None
    conf = float(row[6])
    sure = is_sure(conf)
    if not (sure or likely):
        return None
    return {
        "country": row[0],
        "region": row[1],
        "city": row[2],
        "lat": float(row[3]) if row[3] is not None else None,
        "lon": float(row[4]) if row[4] is not None else None,
        "source": row[5],
        "confidence": conf,
        "sure": sure,
        "n_sources": int(row[7]),
        "since_year": row[8],
        "until_year": row[9],
    }


def evidences_of_person(con, person_id: int) -> list[dict]:
    """All distinct automatic place evidences recorded for `person_id`."""
    if not _has(con, "person_place_evidence"):
        return []
    rows = con.execute(
        "SELECT source, country, region, city, lat, lon, when_text, weight"
        " FROM person_place_evidence WHERE person_id = ? ORDER BY seq",
        (person_id,),
    ).fetchall()
    return [
        {
            "source": r[0],
            "country": r[1],
            "region": r[2],
            "city": r[3],
            "lat": float(r[4]) if r[4] is not None else None,
            "lon": float(r[5]) if r[5] is not None else None,
            "when": r[6],
            "confidence": round(float(r[7]), 2),
        }
        for r in rows
    ]


def automatic_of_person(con, person_id: int) -> dict | None:
    """What automatic rules say for `person_id` ignoring `owner_place`."""
    if not (_has(con, "people") and _has(con, "person_identities")):
        return None
    place_rows, _, _ = _compute_rows(con, pids={person_id}, ignore_owner=True)
    if not place_rows:
        return None
    _, cc, reg, city, lat, lon, src, conf, n_src, sy, uy = place_rows[0]
    return {
        "country": cc,
        "region": reg,
        "city": city,
        "lat": float(lat) if lat is not None else None,
        "lon": float(lon) if lon is not None else None,
        "source": src,
        "confidence": float(conf),
        "sure": is_sure(conf),
        "n_sources": int(n_src),
        "since_year": sy,
        "until_year": uy,
    }


# --- command line --------------------------------------------------------------------


def register(sub) -> list[str]:
    sub.add_parser("lugares", help=N_("estima o país e a cidade de cada pessoa pelas fichas e pelos telefones (só números)"))
    return ["lugares"]


def run(args) -> None:
    con = db.connect()
    build(con)
    con.close()
