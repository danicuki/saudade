"""Each person's gender (`person_gender`): woman (`f`), man (`m`), or not identified.

Step 1 (no local model, zero network calls): combines evidence from the embedded public
census/registry first-name table (`src/contacts/namedata/`), the archive itself (first-person
gendered words in the person's own messages, the owner's 1-to-1 greetings to them, honorific
titles and generational suffixes on contact cards, and gendered kinship words/relations), and
the name-ending fallback (`relations.gender`) strictly for first names absent from the table.

Key rules:
- The user's correction (`owner_gender`: `'f'`, `'m'`, or `'none'` to clear) is anchored by
  identity, survives every rebuild of `people`, and always wins.
- Organisations (`kinds.py`) and the owner (`is_me = 1`) never receive a row in `person_gender`.
- A first name used by both sexes (< 95% one-sided in the applicable country/language) gets no
  answer from the table and never falls back to the name-ending rule.
- Cross-country names (such as *Andrea*, *Simone*, *Michele*, or *Nicola*) resolve by the
  person's language (`person_language`), phone/card country, `default_region`, and
  `data_languages`, in that order; with none of those matching, only when the sources agree.
- Competing automatic evidences go to the stronger side; ties stay not identified.
- When `settings.get("estimate_gender")` is turned off, `person_gender` stays empty (the
  People filter and Profile fact hide), while `owner_gender` decisions remain intact.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import phonenumbers

from . import db, i18n, interactions, kinds, languages, lexicon, relations, settings
from .i18n import N_, t
from .identity import norm_name

VERSION = "1"

FEMALE, MALE, NONE = "f", "m", "none"
GENDERS = (FEMALE, MALE)
OWNER_VALUES = (FEMALE, MALE, NONE)

# Source codes stored in `person_gender.source` (translated at display boundaries).
SRC_OWNER = "owner"
SRC_KINSHIP = "kinship"
SRC_AGENDA = "agenda"
SRC_NAME = "name"
SRC_GREETING = "greeting"
SRC_MESSAGES = "messages"
SRC_ENDING = "name_ending"

SOURCES = (SRC_OWNER, SRC_KINSHIP, SRC_AGENDA, SRC_NAME, SRC_GREETING, SRC_MESSAGES, SRC_ENDING)
LIKELY_CONFIDENCE = 0.8

NAMEDATA_PATH = Path(__file__).resolve().parent / "namedata" / "names.tsv.gz"
TABLE_COUNTRIES = ("BR", "US", "ES", "IT", "FR", "DE", "GB")
MUNICIPAL_COUNTRIES = frozenset({"IT", "DE"})

# Language -> table country codes.
LANG_COUNTRIES: dict[str, tuple[str, ...]] = {
    "pt": ("BR",),
    "it": ("IT",),
    "es": ("ES",),
    "fr": ("FR",),
    "de": ("DE",),
    "en": ("US", "GB"),
}

# ISO-3166 region code (phone or default_region) -> table country codes.
REGION_COUNTRIES: dict[str, tuple[str, ...]] = {
    "BR": ("BR",), "PT": ("BR",), "AO": ("BR",), "MZ": ("BR",), "CV": ("BR",),
    "US": ("US",), "CA": ("US",),
    "GB": ("GB",), "UK": ("GB",), "IE": ("GB",), "AU": ("GB", "US"), "NZ": ("GB", "US"),
    "IT": ("IT",), "SM": ("IT",), "VA": ("IT",),
    "ES": ("ES",), "MX": ("ES",), "AR": ("ES",), "CO": ("ES",), "CL": ("ES",),
    "PE": ("ES",), "UY": ("ES",), "VE": ("ES",), "EC": ("ES",), "BO": ("ES",),
    "PY": ("ES",), "CR": ("ES",), "PA": ("ES",), "DO": ("ES",), "GT": ("ES",),
    "FR": ("FR",), "MC": ("FR",), "BE": ("FR",),
    "DE": ("DE",), "AT": ("DE",),
}

# Free-text country names on address-book cards (flattened) -> table country code.
CARD_COUNTRY_MAP: dict[str, str] = {
    "brasil": "BR", "brazil": "BR", "portugal": "BR",
    "estados unidos": "US", "united states": "US", "usa": "US", "eua": "US", "canada": "US",
    "reino unido": "GB", "united kingdom": "GB", "uk": "GB", "england": "GB", "inglaterra": "GB",
    "scotland": "GB", "wales": "GB", "ireland": "GB", "irlanda": "GB",
    "italia": "IT", "italy": "IT",
    "espanha": "ES", "espana": "ES", "spain": "ES", "mexico": "ES", "argentina": "ES",
    "colombia": "ES", "chile": "ES", "peru": "ES", "uruguai": "ES", "uruguay": "ES",
    "franca": "FR", "france": "FR", "belgica": "FR", "belgique": "FR", "belgium": "FR",
    "alemanha": "DE", "germany": "DE", "deutschland": "DE", "austria": "DE", "osterreich": "DE",
}

# Gendered spouse words in `kin.card` (whose neutral target `conjuge` carries no gender itself).
_CARD_SPOUSE_GENDER: dict[str, str] = {
    "esposa": FEMALE, "mulher": FEMALE, "namorada": FEMALE, "noiva": FEMALE, "companheira": FEMALE,
    "wife": FEMALE, "moglie": FEMALE, "fidanzata": FEMALE, "compagna": FEMALE, "novia": FEMALE,
    "marido": MALE, "esposo": MALE, "namorado": MALE, "noivo": MALE, "companheiro": MALE,
    "husband": MALE, "fidanzato": MALE, "compagno": MALE, "novio": MALE,
}

SCHEMA = """
CREATE TABLE person_gender (
    person_id INTEGER PRIMARY KEY,   -- people.id of this build
    gender TEXT NOT NULL,            -- f | m
    sure INTEGER NOT NULL,           -- 1: sure; 0: likely (provável)
    confidence REAL NOT NULL,        -- 0..1
    source TEXT NOT NULL,            -- owner | kinship | agenda | name | greeting | messages | name_ending
    n_sources INTEGER NOT NULL       -- agreeing evidence sources
);
CREATE INDEX idx_person_gender_gender ON person_gender(gender);
"""

OWNER_SCHEMA = """
CREATE TABLE IF NOT EXISTS owner_gender (
    identity_id INTEGER PRIMARY KEY,  -- the person's own anchor when the owner said it
    gender TEXT NOT NULL,             -- f | m | none
    created_at INTEGER NOT NULL
);
"""

CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS person_gender_cache (
    sig TEXT PRIMARY KEY,
    f_self_strong INTEGER NOT NULL DEFAULT 0,
    f_self_weak INTEGER NOT NULL DEFAULT 0,
    m_self_strong INTEGER NOT NULL DEFAULT 0,
    m_self_weak INTEGER NOT NULL DEFAULT 0,
    f_greet INTEGER NOT NULL DEFAULT 0,
    m_greet INTEGER NOT NULL DEFAULT 0
);
"""

MAIL_CHARS = 4000
CHAT_CHARS = 1000
TIE_MARGIN = 0.02
CLEAR_WIN_MARGIN = 0.20

_NAMES_CACHE: dict[str, dict[str, tuple[int, int]]] | None = None

_DOTTED_TITLES = (
    (re.compile(r"\bdott\.?\s*ssa\b", re.I), "dottssa"),
    (re.compile(r"\bprof\.?\s*ssa\b", re.I), "profssa"),
    (re.compile(r"\bsig\.?\s*ra\b", re.I), "sigra"),
    (re.compile(r"\bgent\.?\s*ma\b", re.I), "gentma"),
    (re.compile(r"\bgent\.?\s*mo\b", re.I), "gentmo"),
)

# Passive / 3rd-person "forced to" constructions that must not count as "thank you" in Portuguese.
_PASSIVE_OBRIGAD = re.compile(
    r"\b(?:ser|sera|seria|foi|for|era|esta|estava|fica|ficou|sendo|ve\s+se|viu\s+se|"
    r"empresa|parte|contratad[oa]|locatari[oa]|pessoa|ela|ele)\s+obrigad[oa]\b"
    r"|(?<!\bfui\s)(?<!\bsou\s)(?<!\bestou\s)\bobrigad[oa]\s+a\s+[a-z]{2,}"
    r"|\bo\s+obrigado\b"
)
# Adjective "grata surpresa" ("pleasant surprise") that is not 1st-person "grateful".
_ADJ_GRAT = re.compile(
    r"\b(?:uma|que)\s+grat[oa]\b"
    r"|\bgrat[oa]\s+(?:surpresa|noticia|lembranca|recordacao|memoria|satisfacao)\b"
)
_GRAT_1P = re.compile(
    r"(?:^|[.!,;:\n]\s*|\b(?:muito|fico|fiquei|sou|estou|eternamente|imensamente|super|desde\s+ja)\s+)(grat[oa])\b"
)


@dataclass(frozen=True)
class Evidence:
    source: str
    gender: str
    weight: float
    sure: bool


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _plain(text: str) -> str:
    text = (text or "").replace("ß", "ss").replace("ẞ", "ss")
    for pat, repl in _DOTTED_TITLES:
        text = pat.sub(repl, text)
    s = unicodedata.normalize("NFKD", text)
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def load_names(path: Path | None = None) -> dict[str, dict[str, tuple[int, int]]]:
    """Load `name -> {country: (female_permille, mag10)}` from `names.tsv.gz` (cached)."""
    global _NAMES_CACHE
    if path is None and _NAMES_CACHE is not None:
        return _NAMES_CACHE
    target = path or NAMEDATA_PATH
    if not target.is_file():
        return {}
    raw = gzip.decompress(target.read_bytes()).decode("utf-8")
    table: dict[str, dict[str, tuple[int, int]]] = {}
    for line in raw.splitlines():
        if not line:
            continue
        name, payload = line.split("\t", 1)
        by_cc: dict[str, tuple[int, int]] = {}
        for part in payload.split(","):
            cc, pm_s, mag_s = part.split(":")
            by_cc[cc] = (int(pm_s), int(mag_s))
        table[name] = by_cc
    if path is None:
        _NAMES_CACHE = table
    return table


# --- 1. Name table & name ending ----------------------------------------------------


def _tier_decision(present: list[tuple[str, int, int]]) -> Evidence | None:
    """Decide from `[(country, female_permille, mag10)]` within one priority tier, or None if
    ambiguous (< 95%) or conflicting across countries in the tier."""
    has_f = any(pm >= 950 for _, pm, _ in present)
    has_m = any(pm <= 50 for _, pm, _ in present)
    if has_f and has_m:
        return None
    if len(present) == 1:
        cc, pm, mag = present[0]
        if 50 < pm < 950:
            return None
        g = FEMALE if pm >= 950 else MALE
        side_pm = pm if g == FEMALE else (1000 - pm)
        eff_mag = mag + (10 if cc in MUNICIPAL_COUNTRIES else 0)
    else:
        # Multi-country tier (e.g. data_languages or global fallback): refuse if two countries
        # lean to opposite sides (e.g. Andrea/Simone/Nicola/Jean/Jan).
        leans_f = any(pm > 600 for _, pm, _ in present)
        leans_m = any(pm < 400 for _, pm, _ in present)
        if leans_f and leans_m:
            return None
        if not (has_f or has_m):
            return None
        num_f = 0.0
        den = 0.0
        for _, pm, mag in present:
            w = 10.0 ** (mag / 10.0)
            num_f += w * (pm / 1000.0)
            den += w
        share_f = num_f / den if den > 0 else 0.5
        if 0.05 < share_f < 0.95:
            return None
        g = FEMALE if share_f >= 0.95 else MALE
        agreeing = [
            (cc, pm if g == FEMALE else 1000 - pm, mag + (10 if cc in MUNICIPAL_COUNTRIES else 0))
            for cc, pm, mag in present
            if (pm >= 950 if g == FEMALE else pm <= 50)
        ]
        if not agreeing:
            return None
        cc, side_pm, eff_mag = max(agreeing, key=lambda x: (x[2], x[1]))

    sure = (eff_mag >= 23 and side_pm >= 970) or (eff_mag >= 27 and side_pm >= 950)
    weight = (0.95 + 0.01 * min(1.0, max(0.0, (side_pm - 970) / 30.0))) if sure else 0.80
    return Evidence(SRC_NAME, g, round(weight, 3), sure)


def lookup_name(
    first: str,
    tiers: tuple[tuple[str, ...], ...] | list[tuple[str, ...]] = (),
    *,
    table: dict[str, dict[str, tuple[int, int]]] | None = None,
) -> tuple[bool, Evidence | None]:
    """Look up a normalized first-name token in `table` across ordered country `tiers`.
    Returns `(in_table, Evidence | None)`. If a matching tier contains `first` and deems it
    ambiguous or conflicting, stops immediately with `(True, None)` rather than falling through."""
    if not first:
        return False, None
    names = load_names() if table is None else table
    entries = names.get(first)
    if not entries:
        return False, None
    for ccs in tiers:
        present = [(cc, entries[cc][0], entries[cc][1]) for cc in ccs if cc in entries]
        if present:
            return True, _tier_decision(present)
    all_present = [(cc, entries[cc][0], entries[cc][1]) for cc in TABLE_COUNTRIES if cc in entries]
    if not all_present:
        all_present = [(cc, pm, mag) for cc, (pm, mag) in entries.items()]
    return True, _tier_decision(all_present)


def _phone_region(number: str) -> str | None:
    if not number or not number.startswith("+"):
        return None
    try:
        parsed = phonenumbers.parse(number, None)
        code = phonenumbers.region_code_for_number(parsed)
        return code if code else None
    except Exception:
        return None


def person_country_tiers(
    lang: str | None,
    phone_regions: list[str],
    card_countries: list[str],
    default_region: str,
    data_languages: list[str],
) -> tuple[tuple[str, ...], ...]:
    """Ordered `(countries, ...)` tiers for resolving cross-country first names:
    1. `person_language` (narrowed to GB vs US when English and phone/card/region specifies one);
    2. phone / card country of this person;
    3. `default_region`;
    4. `data_languages`."""
    tiers: list[tuple[str, ...]] = []

    person_ccs: list[str] = []
    for reg in phone_regions:
        for cc in REGION_COUNTRIES.get(reg.upper(), ()):
            if cc not in person_ccs:
                person_ccs.append(cc)
    for raw_c in card_countries:
        flat_c = " ".join(re.findall(r"[a-z]+", _plain(raw_c)))
        if (mapped := CARD_COUNTRY_MAP.get(flat_c)) and mapped not in person_ccs:
            person_ccs.append(mapped)

    def_ccs = REGION_COUNTRIES.get((default_region or "").upper(), ())

    if lang and lang in LANG_COUNTRIES:
        if lang == "en":
            if "GB" in person_ccs and "US" not in person_ccs:
                tiers.append(("GB",))
            elif "US" in person_ccs and "GB" not in person_ccs:
                tiers.append(("US",))
            elif def_ccs == ("GB",):
                tiers.append(("GB", "US"))
            else:
                tiers.append(("US", "GB"))
        else:
            tiers.append(LANG_COUNTRIES[lang])

    if person_ccs:
        t_person = tuple(person_ccs)
        if t_person not in tiers:
            tiers.append(t_person)

    if def_ccs and def_ccs not in tiers:
        tiers.append(def_ccs)

    arch_ccs: list[str] = []
    for dl in data_languages:
        for cc in LANG_COUNTRIES.get(dl, ()):
            if cc not in arch_ccs:
                arch_ccs.append(cc)
    if arch_ccs:
        t_arch = tuple(arch_ccs)
        if t_arch not in tiers:
            tiers.append(t_arch)

    return tuple(tiers)


# --- 2. Name extraction & card honorifics / suffixes --------------------------------


def _strip_titles_and_extract_first(
    raw_name: str,
    all_titles: frozenset[str],
    kin_prefixes: frozenset[str],
) -> str:
    """Extract the person's normalized first given name from a display name, skipping leading
    honorific titles, particles, and leading kinship words when followed by a given name."""
    if not raw_name or "@" in raw_name:
        return ""
    flat = _plain(raw_name)
    tokens = [tok for tok in re.findall(r"[a-z]+", flat) if len(tok) > 1]
    while tokens and tokens[0] in all_titles:
        tokens.pop(0)
    if len(tokens) >= 2 and tokens[0] in kin_prefixes:
        tokens.pop(0)
    while tokens and (tokens[0] in all_titles or tokens[0] in relations.PARTICLES):
        tokens.pop(0)
    return tokens[0] if tokens else ""


def _honorific_or_suffix(
    raw_names: list[str],
    gender_titles: dict[str, str],
    all_titles: frozenset[str],
    suffixes: dict[str, str],
    numerals: frozenset[str],
) -> Evidence | None:
    """Check raw card/person names for an unambiguous gendered honorific prefix (`Dra.`, `Sra.`,
    `Mr.`, `Mrs.`, `Dott.ssa`, `Mme`, `Frau`, `Herr`) or generational suffix (`Filho`, `Filha`,
    `Neto`, `Neta`, `Jr.`). Conflicting titles across cards yield None."""
    found: set[str] = set()
    for raw in raw_names:
        if not raw or "@" in raw:
            continue
        tokens = re.findall(r"[a-z]+", _plain(raw))
        if len(tokens) < 2:
            continue
        # Leading honorifics (e.g. "Prof. Dra. Helena" -> checks "prof", then "dra" with remaining name)
        i = 0
        while i < len(tokens) - 1 and (tokens[i] in all_titles or tokens[i] in gender_titles):
            if g := gender_titles.get(tokens[i]):
                found.add(g)
            i += 1
        # Trailing generational suffix (skipping trailing roman numerals like II / III)
        j = len(tokens) - 1
        while j > i and tokens[j] in numerals:
            j -= 1
        if j > i and (g_suf := suffixes.get(tokens[j])):
            found.add(g_suf)
    if len(found) == 1:
        return Evidence(SRC_AGENDA, next(iter(found)), 0.94, True)
    return None


def _card_kin_gender(
    card_texts: list[str],
    kin_card_map: dict[str, str],
    connectors: frozenset[str],
) -> str | None:
    """Detect `"esposa do Roberto"`, `"filha do Roberto"`, `"husband of Ana"` on agenda cards."""
    found: set[str] = set()
    for raw in card_texts:
        if not raw:
            continue
        tokens = re.findall(r"[a-z]+", _plain(raw))
        for idx, tok in enumerate(tokens[:-2]):
            if tokens[idx + 1] not in connectors:
                continue
            if g := _CARD_SPOUSE_GENDER.get(tok):
                found.add(g)
            elif (kin_code := kin_card_map.get(tok)) and kin_code in relations.KIN:
                if (kg := relations.KIN[kin_code][1]) in GENDERS:
                    found.add(kg)
    return next(iter(found)) if len(found) == 1 else None


# --- 3. Message text scanning (self-reference & owner's 1-to-1 greetings) -----------


class _TextRules:
    """Compiled regular expressions for the active archive languages (`gender.self` & `gender.greeting`)."""

    def __init__(self, arch_langs: tuple[str, ...]):
        self_map = lexicon.mapping("gender.self", arch_langs)
        greet_map = lexicon.mapping("gender.greeting", arch_langs)

        self.self_entries: list[tuple[re.Pattern, str, str, str]] = []
        hint_words: set[str] = set()
        for phrase, (g, strength) in sorted(self_map.items(), key=lambda kv: -len(kv[0])):
            if phrase in ("grata", "grato"):
                pat = re.compile(r"\b" + re.escape(phrase) + r"\b")
            else:
                pat = re.compile(r"\b" + r"\s+".join(re.escape(w) for w in phrase.split()) + r"\b")
            self.self_entries.append((pat, phrase, g, strength))
            hint_words.add(phrase.split()[0])

        self.fast_self = (
            re.compile("|".join(re.escape(w) for w in sorted(hint_words, key=len, reverse=True)))
            if hint_words
            else None
        )

        # Greetings at the start of an outgoing 1-to-1 message's first line.
        # Optional neutral lead-in ("oi", "olá", "hi", "hello", "bom dia", "buongiorno", "hola"...).
        self.greet_map = greet_map
        phrases = sorted(greet_map, key=len, reverse=True)
        if phrases:
            alt = "|".join(r"\s+".join(re.escape(w) for w in p.split()) for p in phrases)
            lead = (
                r"(?:(?:oi|ola|bom\s+dia|boa\s+tarde|boa\s+noite|hi|hello|hey|dear|"
                r"ciao|buongiorno|buonasera|salve|hola|buenos\s+dias|buenas\s+tardes|"
                r"bonjour|salut|hallo|guten\s+tag|guten\s+morgen)[,!\s]+)?"
            )
            self.greet_re = re.compile(rf"^\s*{lead}(?P<phrase>{alt})\b(?P<rest>[^\n]{{0,50}})")
            g_hints = {p.split()[0] for p in phrases}
            self.fast_greet = re.compile("|".join(re.escape(w) for w in sorted(g_hints, key=len, reverse=True)))
        else:
            self.greet_re = None
            self.fast_greet = None


_TITLE_ONLY_GREETINGS = frozenset({
    "mr", "mrs", "ms", "miss", "sr", "sra", "srta", "dra", "profa", "dona", "don",
    "sigra", "dottssa", "profssa", "mme", "mlle",
})
_CARA_STOP = frozenset({"voce", "vc", "tudo", "como", "que", "nao", "ja", "eu", "isso", "ta", "to", "beleza"})


def _scan_self_text(raw_text: str, rules: _TextRules, *, is_mail: bool) -> tuple[bool, bool, bool, bool]:
    """Scan one message written by the contact -> `(f_strong, f_weak, m_strong, m_weak)`."""
    if not raw_text or rules.fast_self is None:
        return (False, False, False, False)
    if is_mail:
        from .text import drop_footers

        low_raw = raw_text.lower()
        if languages._FOOTER_HINT.search(low_raw):
            raw_text = drop_footers(raw_text)
        kept_paras = []
        for para in languages._PARAGRAPH.split(raw_text):
            p_low = para.lower()
            if len(set(languages._NOTICE.findall(p_low))) >= languages.NOTICE_CUES:
                continue
            kept_paras.append(para)
        if not kept_paras:
            return (False, False, False, False)
        flat = _plain("\n".join(kept_paras))
    else:
        flat = _plain(raw_text)

    if not rules.fast_self.search(flat):
        return (False, False, False, False)

    if "obrigad" in flat:
        flat = _PASSIVE_OBRIGAD.sub(" ", flat)
    if "grat" in flat:
        flat = _ADJ_GRAT.sub(" ", flat)

    fs = fw = ms = mw = False
    for pat, phrase, g, strength in rules.self_entries:
        if phrase in ("grata", "grato"):
            matched = any(m.group(1) == phrase for m in _GRAT_1P.finditer(flat))
        else:
            matched = bool(pat.search(flat))
        if not matched:
            continue
        if g == FEMALE:
            if strength == "strong":
                fs = True
            else:
                fw = True
        else:
            if strength == "strong":
                ms = True
            else:
                mw = True
    return (fs, fw, ms, mw)


def _scan_greeting_text(raw_text: str, rules: _TextRules) -> str | None:
    """Inspect the first non-empty line of a 1-to-1 message sent by the owner -> `'f' | 'm' | None`."""
    if not raw_text or rules.greet_re is None or rules.fast_greet is None:
        return None
    first_line = ""
    for line in raw_text.splitlines():
        stripped = line.strip()
        if stripped:
            first_line = stripped[:120]
            break
    if not first_line:
        return None
    flat = _plain(first_line)
    if not rules.fast_greet.search(flat):
        return None
    m = rules.greet_re.match(flat)
    if not m:
        return None
    phrase = " ".join(m.group("phrase").split())
    g = rules.greet_map.get(phrase)
    if g not in GENDERS:
        return None
    rest = m.group("rest") or ""
    # Colloquial Brazilian "Cara, ..." ("Dude, ..."): require "Cara <CapitalizedName>" with no comma right after.
    if phrase == "cara":
        if rest.lstrip().startswith((",", "!", "?", ".")) or not rest.strip():
            return None
        next_words = re.findall(r"[a-z]+", rest)
        if not next_words or next_words[0] in _CARA_STOP:
            return None
        if not re.search(r"\bCara\s+[A-ZÀ-ÖØ-Þ]", first_line):
            return None
    # Bare title ("Mr.", "Sra.", "Dra.") at line start requires a name word right after it ("Mr. Smith,").
    if phrase in _TITLE_ONLY_GREETINGS:
        next_words = re.findall(r"[a-z]+", rest)
        if not next_words:
            return None
    return g


MAIL_SCAN_SQL = f"""
SELECT pi.person_id, m.id, f.from_me, f.n_rcpt, m.subject, substr(m.body_new, 1, {MAIL_CHARS})
FROM person_identities pi
JOIN people p ON p.id = pi.person_id AND p.is_me = 0
JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'
JOIN addresses ad ON ad.email = i.value
JOIN message_addresses a ON a.address_id = ad.id
CROSS JOIN message_flags f ON f.message_id = a.message_id
JOIN messages m ON m.id = a.message_id
WHERE f.is_spam = 0
  AND m.ts BETWEEN :min_ts AND :max_ts
  AND m.body_new IS NOT NULL AND m.body_new != ''
  AND (
      (a.role = 'from' AND f.from_me = 0 AND f.is_bulk = 0)
   OR (a.role = 'to' AND f.from_me = 1 AND f.n_rcpt = 1 AND f.is_draft = 0)
  )
"""


def _person_signatures(con) -> dict[int, str]:
    """`person_id -> composition signature` over all identities of the person and assigned 1:1
    chat threads (independent of `people.id`, so rebuilds reuse cached message scans)."""
    idents: dict[int, list[int]] = defaultdict(list)
    if _has(con, "person_identities") and _has(con, "people"):
        for pid, iid in con.execute(
            "SELECT pi.person_id, pi.identity_id FROM person_identities pi"
            " JOIN people p ON p.id = pi.person_id AND p.is_me = 0"
            " ORDER BY pi.person_id, pi.identity_id"
        ):
            idents[pid].append(iid)
    chats: dict[int, list[int]] = defaultdict(list)
    if _has(con, "chat_threads") and _has(con, "chat_members"):
        for pid, tid, _ in con.execute(interactions.chat_pairs(con)):
            chats[pid].append(tid)
    sigs: dict[int, str] = {}
    for pid, iids in idents.items():
        raw = f"i:{','.join(map(str, iids))}|c:{','.join(map(str, sorted(chats.get(pid, []))))}".encode()
        sigs[pid] = hashlib.blake2b(raw, digest_size=12).hexdigest()
    return sigs


def _scan_messages(
    con,
    params: dict,
    rules: _TextRules,
    *,
    only: set[int] | None = None,
) -> dict[int, list[int]]:
    """Scan personal emails and chats once -> `{person_id: [fs, fw, ms, mw, fg, mg]}`."""
    counts: dict[int, list[int]] = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
    qparams = {**params, "only": json.dumps(sorted(only))} if only is not None else params

    if all(_has(con, tbl) for tbl in ("messages", "message_addresses", "addresses", "message_flags", "identities")):
        mail_sql = MAIL_SCAN_SQL
        if only is not None:
            mail_sql += "\n  AND pi.person_id IN (SELECT value FROM json_each(:only))"
        seen_pairs: set[tuple[int, int, int]] = set()
        last_mid: int | None = None
        cached_res: tuple | None = None
        for pid, mid, from_me, _n_rcpt, subject, body in con.execute(mail_sql + "\nORDER BY m.id", qparams):
            pair_key = (pid, mid, int(from_me))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            if mid != last_mid:
                last_mid = mid
                if languages.MACHINE_SUBJECT.search(subject or ""):
                    cached_res = None
                elif from_me:
                    cached_res = ("g", _scan_greeting_text(body, rules))
                else:
                    cached_res = ("s", _scan_self_text(body, rules, is_mail=True))
            if not cached_res:
                continue
            if cached_res[0] == "g":
                g = cached_res[1]
                if g == FEMALE:
                    counts[pid][4] += 1
                elif g == MALE:
                    counts[pid][5] += 1
            else:
                fs, fw, ms, mw = cached_res[1]
                if fs or fw or ms or mw:
                    row = counts[pid]
                    row[0] += int(fs)
                    row[1] += int(fw)
                    row[2] += int(ms)
                    row[3] += int(mw)

    if _has(con, "chat_messages") and _has(con, "chat_threads") and _has(con, "chat_members"):
        chat_1to1 = (
            f"SELECT pr.person_id, m.from_me, substr(m.text, 1, {CHAT_CHARS})"
            f" FROM ({interactions.chat_pairs(con)}) pr"
            " JOIN chat_messages m ON m.thread_id = pr.thread_id"
            " WHERE m.kind = 'text' AND m.text IS NOT NULL AND m.text != ''"
            "   AND m.ts BETWEEN :min_ts AND :max_ts"
        )
        if only is not None:
            chat_1to1 += " AND pr.person_id IN (SELECT value FROM json_each(:only))"
        short_self: dict[str, tuple[bool, bool, bool, bool]] = {}
        for pid, from_me, text in con.execute(chat_1to1, qparams):
            if from_me:
                g = _scan_greeting_text(text, rules)
                if g == FEMALE:
                    counts[pid][4] += 1
                elif g == MALE:
                    counts[pid][5] += 1
            else:
                short = len(text) <= 48
                res = short_self.get(text) if short else None
                if res is None:
                    res = _scan_self_text(text, rules, is_mail=False)
                    if short and len(short_self) < 100_000:
                        short_self[text] = res
                fs, fw, ms, mw = res
                if fs or fw or ms or mw:
                    row = counts[pid]
                    row[0] += int(fs)
                    row[1] += int(fw)
                    row[2] += int(ms)
                    row[3] += int(mw)

        # Group messages written by an exclusive identity of the person (self-reference only).
        exclusive_sender: dict[int, int] = {}
        for iid, pid, n_holders in con.execute(
            "SELECT pi.identity_id, MIN(pi.person_id), COUNT(DISTINCT pi.person_id)"
            " FROM person_identities pi JOIN people p ON p.id = pi.person_id AND p.is_me = 0"
            " GROUP BY pi.identity_id"
        ):
            if n_holders == 1 and (only is None or pid in only):
                exclusive_sender[iid] = pid
        if exclusive_sender:
            grp_sql = (
                f"SELECT m.sender_id, substr(m.text, 1, {CHAT_CHARS})"
                " FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id AND t.is_group = 1"
                " WHERE m.from_me = 0 AND m.sender_id IS NOT NULL"
                "   AND m.kind = 'text' AND m.text IS NOT NULL AND m.text != ''"
                "   AND m.ts BETWEEN :min_ts AND :max_ts"
            )
            for sid, text in con.execute(grp_sql, params):
                pid = exclusive_sender.get(sid)
                if pid is None:
                    continue
                short = len(text) <= 48
                res = short_self.get(text) if short else None
                if res is None:
                    res = _scan_self_text(text, rules, is_mail=False)
                    if short and len(short_self) < 100_000:
                        short_self[text] = res
                fs, fw, ms, mw = res
                if fs or fw or ms or mw:
                    row = counts[pid]
                    row[0] += int(fs)
                    row[1] += int(fw)
                    row[2] += int(ms)
                    row[3] += int(mw)

    return dict(counts)


def _message_evidences(scan: tuple[int, int, int, int, int, int] | list[int]) -> list[Evidence]:
    """Turn `[f_self_strong, f_self_weak, m_self_strong, m_self_weak, f_greet, m_greet]` into evidences."""
    fs, fw, ms, mw, fg, mg = scan
    out: list[Evidence] = []

    # 1. Self-reference in the person's own messages ("Uma vez só = provável; duas ou mais e sempre igual = certa").
    f_total = fs + fw
    m_total = ms + mw
    if f_total > 0 and m_total == 0:
        if fs >= 2:
            out.append(Evidence(SRC_MESSAGES, FEMALE, 0.92, True))
        elif fs == 1:
            out.append(Evidence(SRC_MESSAGES, FEMALE, 0.75, False))
        elif fw >= 2:
            out.append(Evidence(SRC_MESSAGES, FEMALE, 0.72, True))
        else:
            out.append(Evidence(SRC_MESSAGES, FEMALE, 0.60, False))
    elif m_total > 0 and f_total == 0:
        if ms >= 2:
            out.append(Evidence(SRC_MESSAGES, MALE, 0.92, True))
        elif ms == 1:
            out.append(Evidence(SRC_MESSAGES, MALE, 0.75, False))
        elif mw >= 2:
            # e.g. "obrigado" 2+ times and never "obrigada": sure when alone, but lower weight than female names!
            out.append(Evidence(SRC_MESSAGES, MALE, 0.65, True))
        else:
            out.append(Evidence(SRC_MESSAGES, MALE, 0.55, False))
    elif f_total > 0 and m_total > 0:
        # Mixed forms are never sure; strong female repeated >= 3x a lone weak "obrigado" still counts as likely.
        if fs >= 3 * m_total and ms == 0:
            out.append(Evidence(SRC_MESSAGES, FEMALE, 0.70, False))
        elif ms >= 3 * f_total and fs == 0:
            out.append(Evidence(SRC_MESSAGES, MALE, 0.70, False))

    # 2. Owner's 1-to-1 greetings to the person.
    if fg > 0 and mg == 0:
        out.append(Evidence(SRC_GREETING, FEMALE, 0.93 if fg >= 2 else 0.78, fg >= 2))
    elif mg > 0 and fg == 0:
        out.append(Evidence(SRC_GREETING, MALE, 0.93 if mg >= 2 else 0.78, mg >= 2))
    elif fg >= 3 * mg and fg >= 3:
        out.append(Evidence(SRC_GREETING, FEMALE, 0.72, False))
    elif mg >= 3 * fg and mg >= 3:
        out.append(Evidence(SRC_GREETING, MALE, 0.72, False))

    return out


# --- 4. Combining evidences & user overrides ----------------------------------------


def combine_evidences(evidences: list[Evidence]) -> tuple[str, int, float, str, int] | None:
    """Combine independent evidences for one person -> `(gender, sure_int, confidence, source, n_sources)`
    or `None` when empty or tied."""
    if not evidences:
        return None
    by_side_source: dict[str, dict[str, Evidence]] = {FEMALE: {}, MALE: {}}
    for ev in evidences:
        if ev.gender not in GENDERS:
            continue
        cur = by_side_source[ev.gender].get(ev.source)
        if cur is None or ev.weight > cur.weight or (ev.weight == cur.weight and ev.sure and not cur.sure):
            by_side_source[ev.gender][ev.source] = ev

    f_list = sorted(by_side_source[FEMALE].values(), key=lambda e: (-e.weight, not e.sure, SOURCES.index(e.source)))
    m_list = sorted(by_side_source[MALE].values(), key=lambda e: (-e.weight, not e.sure, SOURCES.index(e.source)))

    if not f_list and not m_list:
        return None

    def side_score(items: list[Evidence]) -> float:
        if not items:
            return 0.0
        return items[0].weight + 0.15 * sum(e.weight for e in items[1:])

    sf = side_score(f_list)
    sm = side_score(m_list)
    if f_list and m_list and abs(sf - sm) <= TIE_MARGIN:
        return None

    if sf > sm:
        winners, loser_score = f_list, sm
    else:
        winners, loser_score = m_list, sf

    win_score = max(sf, sm)
    top = winners[0]
    n_sources = len(winners)
    fought = loser_score > 0.0
    margin = win_score - loser_score

    if fought and margin < CLEAR_WIN_MARGIN:
        sure = False
        conf = round(min(0.88, max(0.55, top.weight - 0.10)), 3)
    else:
        strong_agree = sum(1 for e in winners if e.weight >= 0.72) >= 2
        sure = bool(top.sure or strong_agree)
        if sure:
            boost = 0.02 * (n_sources - 1)
            conf = round(min(0.99, max(0.85, top.weight + boost)), 3)
        else:
            conf = round(min(0.89, max(0.55, top.weight)), 3)

    return (top.gender, int(sure), conf, top.source, n_sources)


def ensure_owner_schema(con) -> None:
    db.ddl(con, OWNER_SCHEMA)


def _owner_verdicts(con, ids=None) -> dict[int, str]:
    """`person_id -> 'f' | 'm' | 'none'` from `owner_gender`, prioritizing exclusive identities."""
    if not (_has(con, "owner_gender") and _has(con, "person_identities")):
        return {}
    by_pid = kinds._verdicts(con, "owner_gender", "t.gender, t.created_at", ids)
    out: dict[int, str] = {}
    for pid, by_shared in by_pid.items():
        rows = kinds._theirs(by_shared)
        if rows:
            val = max(rows, key=lambda r: r[1])[0]
            if val in OWNER_VALUES:
                out[pid] = val
    return out


def said(con, person_id: int) -> str | None:
    """The owner's explicit word on this person's gender (`'f'`, `'m'`, `'none'`), or `None`."""
    return _owner_verdicts(con, [person_id]).get(person_id)


def set_said(con, person_id: int, anchor: int | None, gender: str | None) -> None:
    """Record the owner's word (`'f'`, `'m'`, `'none'` to clear, or `None` to remove override)
    on `person_id`'s exclusive `anchor` identity, and refresh `person_gender` for `person_id`.
    Does not commit."""
    if gender is not None and gender not in OWNER_VALUES:
        raise ValueError(t("gênero inválido"))
    if gender is not None and anchor is None:
        raise ValueError(t("identidade ausente"))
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
        con.execute("DELETE FROM owner_gender WHERE identity_id IN (SELECT value FROM json_each(?))", (json.dumps(own),))
    if gender is not None:
        con.execute(
            "INSERT OR REPLACE INTO owner_gender(identity_id, gender, created_at) VALUES (?, ?, ?)",
            (anchor, gender, int(time.time())),
        )
    if _has(con, "person_gender"):
        refresh_people(con, [person_id])


# --- 5. Fingerprints, incremental cache & build -------------------------------------


def _scan_fingerprint(con) -> str:
    """Fingerprint of message/chat sources and archive lexicon languages for `person_gender_cache`."""
    arch_langs = ",".join(lexicon.langs("archive"))
    parts: list = [VERSION, arch_langs, db.get_meta(con, "body_new_langs") if _has(con, "meta") else ""]
    if _has(con, "chat_threads"):
        h = hashlib.blake2b(digest_size=8)
        for row in con.execute("SELECT id, source, ext_id, is_group FROM chat_threads ORDER BY id"):
            h.update(repr(row).encode())
        parts.append(h.hexdigest())
    if _has(con, "chat_messages"):
        parts += con.execute("SELECT COUNT(*), MAX(id) FROM chat_messages").fetchone()
    if _has(con, "messages"):
        parts += con.execute("SELECT COUNT(*), MAX(id) FROM messages").fetchone()
    if _has(con, "message_flags"):
        parts += con.execute(
            "SELECT COUNT(*), COALESCE(SUM(from_me), 0), COALESCE(SUM(is_bulk), 0), COALESCE(SUM(is_spam), 0)"
            " FROM message_flags"
        ).fetchone()
    return "|".join(str(p) for p in parts)


def fingerprint(con) -> str:
    """Full freshness fingerprint for `person_gender`."""
    enabled = int(bool(settings.get("estimate_gender")))
    if not enabled:
        return f"{VERSION}|off"
    parts: list = [
        VERSION,
        "on",
        settings.get("default_region"),
        settings.get("language"),
        ",".join(settings.get("data_languages")),
        interactions.fingerprint(con) if _has(con, "person_identities") else "",
    ]
    if _has(con, "people"):
        parts.append(
            con.execute(
                f"SELECT COUNT(*), COALESCE(SUM(p.id), 0) FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"
            ).fetchone()
        )
    if _has(con, "person_language"):
        parts.append(con.execute("SELECT COUNT(*) FROM person_language").fetchone()[0])
    if _has(con, "owner_gender"):
        h = hashlib.blake2b(digest_size=8)
        for row in con.execute("SELECT identity_id, gender, created_at FROM owner_gender ORDER BY identity_id"):
            h.update(repr(row).encode())
        parts.append(h.hexdigest())
    if _has(con, "owner_relations"):
        parts.append(con.execute("SELECT COUNT(*), COALESCE(MAX(created_at), 0) FROM owner_relations").fetchone())
    if _has(con, "person_relations"):
        parts.append(con.execute("SELECT COUNT(*) FROM person_relations").fetchone()[0])
    return "|".join(str(p) for p in parts)


def is_fresh(con) -> bool:
    return _has(con, "person_gender") and _has(con, "meta") and db.get_meta(con, "gender_fingerprint") == fingerprint(con)


def _compute_rows(
    con,
    *,
    pids: set[int] | None = None,
    scans: dict[int, tuple[int, int, int, int, int, int]],
    table: dict[str, dict[str, tuple[int, int]]] | None = None,
) -> tuple[list[tuple], int]:
    """Compute `person_gender` rows `(pid, gender, sure, confidence, source, n_sources)` for
    `pids` (or all non-owner, non-organisation people) -> `(rows, eligible_people_count)`."""
    if not (_has(con, "people") and _has(con, "person_identities")):
        return [], 0

    orgs = kinds.organisations(con, pids)
    where_scope = ""
    scope_args: tuple = ()
    if pids is not None:
        where_scope = " AND p.id IN (SELECT value FROM json_each(?))"
        scope_args = (json.dumps(sorted(pids)),)

    people_rows = [
        (pid, uid, name or "")
        for pid, uid, name in con.execute(
            f"SELECT p.id, p.uid, p.name FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}{where_scope}",
            scope_args,
        )
        if pid not in orgs
    ]
    if not people_rows:
        return [], 0

    eligible_ids = {pid for pid, _, _ in people_rows}
    uid_to_pid = {uid: pid for pid, uid, _ in people_rows if uid}
    ids_json = json.dumps(sorted(eligible_ids))

    owner_map = _owner_verdicts(con, eligible_ids)

    # Languages
    lang_of: dict[int, str] = {}
    if _has(con, "person_language"):
        for pid, lang in con.execute(
            "SELECT person_id, lang FROM person_language WHERE person_id IN (SELECT value FROM json_each(?))",
            (ids_json,),
        ):
            if lang:
                lang_of[pid] = lang

    # Phone regions
    phones_of: dict[int, list[str]] = defaultdict(list)
    if _has(con, "identities"):
        for pid, val in con.execute(
            "SELECT pi.person_id, i.value FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'phone'"
            " WHERE pi.person_id IN (SELECT value FROM json_each(?)) ORDER BY i.id",
            (ids_json,),
        ):
            if reg := _phone_region(val):
                phones_of[pid].append(reg)

    # Cards (names, nicknames, countries, titles)
    card_names: dict[int, list[str]] = defaultdict(list)
    card_countries: dict[int, list[str]] = defaultdict(list)
    agenda_texts: dict[int, list[str]] = defaultdict(list)
    if _has(con, "cards") and _has(con, "person_cards"):
        for pid, origin, cname, cnick, ctitle, ccountry in con.execute(
            "SELECT pc.person_id, c.origin, c.name, c.nickname, c.title, c.country"
            " FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
            " WHERE pc.person_id IN (SELECT value FROM json_each(?)) ORDER BY c.id",
            (ids_json,),
        ):
            if cname:
                card_names[pid].append(cname)
            if ccountry:
                card_countries[pid].append(ccountry)
            if origin == "agenda":
                for piece in (cname, cnick, ctitle):
                    if piece:
                        agenda_texts[pid].append(piece)

    # Kinship: owner_relations, owner_kin (agenda + profile_overrides.note), kin.card, person_relations
    kin_ev: dict[int, Evidence] = {}
    if _has(con, "owner_relations"):
        for (pa, pb), w in relations.owner_words(con).items():
            rel = w.get("relation")
            holder = w.get("holder")
            if holder in eligible_ids and holder in (pa, pb) and rel in relations.KIN:
                if (kg := relations.KIN[rel][1]) in GENDERS:
                    kin_ev[holder] = Evidence(SRC_KINSHIP, kg, 0.98, True)

    for pid, (_cat, kg) in relations.owner_kin(con).items():
        if pid in eligible_ids and kg in GENDERS and pid not in kin_ev:
            kin_ev[pid] = Evidence(SRC_KINSHIP, kg, 0.97, True)

    arch_langs = lexicon.langs("archive")
    kin_card_map = lexicon.mapping("kin.card", arch_langs, owner=True)
    connectors = lexicon.words("kin.connector", arch_langs)
    for pid, texts in agenda_texts.items():
        if pid not in kin_ev:
            if (kg := _card_kin_gender(texts, kin_card_map, connectors)) in GENDERS:
                kin_ev[pid] = Evidence(SRC_KINSHIP, kg, 0.91, True)

    if _has(con, "person_relations"):
        for rel, p_val, holder_uid in con.execute(
            "SELECT relation, p, holder_uid FROM person_relations WHERE holder_uid IS NOT NULL AND p >= 0.5"
            " ORDER BY p DESC"
        ):
            pid = uid_to_pid.get(holder_uid)
            if pid is not None and pid not in kin_ev and rel in relations.KIN:
                if (kg := relations.KIN[rel][1]) in GENDERS:
                    kin_ev[pid] = Evidence(SRC_KINSHIP, kg, round(0.72 * float(p_val), 3), False)

    all_titles = lexicon.words("names.titles") | frozenset(lexicon.mapping("gender.title"))
    gender_titles = lexicon.mapping("gender.title")
    suffixes = lexicon.mapping("names.suffix")
    numerals = lexicon.words("names.numeral")
    owner_kin_words, _, _ = relations.owner_vocabulary()
    kin_prefixes = frozenset(w for w in owner_kin_words if " " not in w)

    def_region = settings.get("default_region")
    data_langs = settings.get("data_languages")
    names_table = load_names() if table is None else table

    out_rows: list[tuple] = []
    for pid, _uid, pname in people_rows:
        override = owner_map.get(pid)
        if override == NONE:
            continue
        if override in GENDERS:
            out_rows.append((pid, override, 1, 1.0, SRC_OWNER, 1))
            continue

        evs: list[Evidence] = []
        if kev := kin_ev.get(pid):
            evs.append(kev)

        raw_names = [r for r in (pname, *card_names.get(pid, ())) if r]
        if aev := _honorific_or_suffix(raw_names, gender_titles, all_titles, suffixes, numerals):
            evs.append(aev)

        first = ""
        for candidate_name in raw_names:
            first = _strip_titles_and_extract_first(candidate_name, all_titles, kin_prefixes)
            if first:
                break

        if first:
            tiers = person_country_tiers(
                lang_of.get(pid),
                phones_of.get(pid, []),
                card_countries.get(pid, []),
                def_region,
                data_langs,
            )
            in_table, nev = lookup_name(first, tiers, table=names_table)
            if nev is not None:
                evs.append(nev)
            elif not in_table:
                if (end_g := relations.gender(first)) in GENDERS:
                    evs.append(Evidence(SRC_ENDING, end_g, 0.68, False))

        if scan := scans.get(pid):
            evs.extend(_message_evidences(scan))

        combined = combine_evidences(evs)
        if combined is not None:
            out_rows.append((pid, *combined))

    return out_rows, len(people_rows)


def build(
    con,
    quiet: bool = False,
    now: int | None = None,
    *,
    table: dict[str, dict[str, tuple[int, int]]] | None = None,
) -> dict[str, int]:
    """Recompute `person_gender` for every person and replace the table in one short transaction.
    When `estimate_gender` is off, writes an empty `person_gender` table without touching
    `owner_gender`. -> `{'f': count, 'm': count}`."""
    started = time.monotonic()
    now = int(now or time.time())
    con.commit()

    enabled = bool(settings.get("estimate_gender"))
    rows: list[tuple] = []
    new_cache: list[tuple] = []
    considered = 0
    scan_fp = _scan_fingerprint(con)
    cache_valid = (
        _has(con, "person_gender_cache")
        and _has(con, "meta")
        and db.get_meta(con, "gender_cache_sources") == scan_fp
    )

    if enabled and _has(con, "people") and _has(con, "person_identities"):
        params = {"min_ts": interactions.MIN_TS, "max_ts": now + interactions.FUTURE_SLACK}
        sigs = _person_signatures(con)
        scans: dict[int, tuple[int, int, int, int, int, int]] = {}
        rules = _TextRules(lexicon.langs("archive"))
        zero = (0, 0, 0, 0, 0, 0)

        if cache_valid:
            cached = {
                sig: (fs, fw, ms, mw, fg, mg)
                for sig, fs, fw, ms, mw, fg, mg in con.execute(
                    "SELECT sig, f_self_strong, f_self_weak, m_self_strong, m_self_weak, f_greet, m_greet"
                    " FROM person_gender_cache"
                )
            }
            missing = {pid for pid, sig in sigs.items() if sig not in cached}
            if missing:
                fresh_scans = _scan_messages(con, params, rules, only=missing)
                for pid in missing:
                    val = tuple(fresh_scans.get(pid, zero))
                    cached[sigs[pid]] = val
                    new_cache.append((sigs[pid], *val))
            for pid, sig in sigs.items():
                val = cached.get(sig, zero)
                if any(val):
                    scans[pid] = val
        else:
            fresh_scans = _scan_messages(con, params, rules)
            seen_sigs: set[str] = set()
            for pid, sig in sigs.items():
                val = tuple(fresh_scans.get(pid, zero))
                if any(val):
                    scans[pid] = val
                if sig not in seen_sigs:
                    seen_sigs.add(sig)
                    new_cache.append((sig, *val))

        rows, considered = _compute_rows(con, scans=scans, table=table)

    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("DROP TABLE IF EXISTS person_gender")
        db.ddl(con, SCHEMA)
        if rows:
            con.executemany("INSERT INTO person_gender VALUES (?, ?, ?, ?, ?, ?)", rows)
        if enabled:
            db.ddl(con, CACHE_SCHEMA)
            if not cache_valid:
                con.execute("DELETE FROM person_gender_cache")
                if new_cache:
                    con.executemany(
                        "INSERT OR REPLACE INTO person_gender_cache VALUES (?, ?, ?, ?, ?, ?, ?)", new_cache
                    )
            elif new_cache:
                con.executemany(
                    "INSERT OR REPLACE INTO person_gender_cache VALUES (?, ?, ?, ?, ?, ?, ?)", new_cache
                )
            db.set_meta(con, "gender_cache_sources", scan_fp)
        db.set_meta(con, "gender_fingerprint", fingerprint(con))
        db.set_meta(con, "gender_built_at", now)
        con.commit()
    except BaseException:
        con.rollback()
        raise

    counts = Counter(r[1] for r in rows)
    if not quiet:
        if not enabled:
            print(t("Gênero: estimativa desligada nas preferências."))
        else:
            print(
                t(
                    "Gênero: {n} pessoas identificadas ({women} mulheres, {men} homens; {likely} só provável); "
                    "{unknown} não identificadas; em {sec} s.",
                    n=i18n.fmt_num(len(rows)),
                    women=i18n.fmt_num(counts.get(FEMALE, 0)),
                    men=i18n.fmt_num(counts.get(MALE, 0)),
                    likely=i18n.fmt_num(sum(1 for r in rows if not r[2])),
                    unknown=i18n.fmt_num(max(0, considered - len(rows))),
                    sec=f"{time.monotonic() - started:.1f}",
                )
            )
    return {g: counts[g] for g in GENDERS if counts[g]}


def refresh_people(con, person_ids) -> None:
    """Update `person_gender` rows in place for `person_ids` (after a user override or kind change).
    Does not commit."""
    pids = {int(p) for p in person_ids if p is not None}
    if not pids or not _has(con, "person_gender"):
        return
    ids_json = json.dumps(sorted(pids))
    con.execute("DELETE FROM person_gender WHERE person_id IN (SELECT value FROM json_each(?))", (ids_json,))
    if not settings.get("estimate_gender"):
        if _has(con, "meta"):
            db.set_meta(con, "gender_fingerprint", fingerprint(con))
        return

    sigs = {pid: sig for pid, sig in _person_signatures(con).items() if pid in pids}
    scans: dict[int, tuple[int, int, int, int, int, int]] = {}
    missing: set[int] = set()
    if _has(con, "person_gender_cache") and sigs:
        sig_to_pids: dict[str, list[int]] = defaultdict(list)
        for pid, sig in sigs.items():
            sig_to_pids[sig].append(pid)
        found_sigs: set[str] = set()
        for sig, fs, fw, ms, mw, fg, mg in con.execute(
            "SELECT sig, f_self_strong, f_self_weak, m_self_strong, m_self_weak, f_greet, m_greet"
            " FROM person_gender_cache WHERE sig IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(sig_to_pids)),),
        ):
            found_sigs.add(sig)
            val = (fs, fw, ms, mw, fg, mg)
            if any(val):
                for pid in sig_to_pids[sig]:
                    scans[pid] = val
        missing = {pid for pid, sig in sigs.items() if sig not in found_sigs}
    else:
        missing = set(pids)

    if missing:
        now = int(time.time())
        params = {"min_ts": interactions.MIN_TS, "max_ts": now + interactions.FUTURE_SLACK}
        fresh = _scan_messages(con, params, _TextRules(lexicon.langs("archive")), only=missing)
        for pid, vals in fresh.items():
            if any(vals):
                scans[pid] = tuple(vals)

    rows, _ = _compute_rows(con, pids=pids, scans=scans)
    if rows:
        con.executemany("INSERT OR REPLACE INTO person_gender VALUES (?, ?, ?, ?, ?, ?)", rows)
    if _has(con, "meta"):
        db.set_meta(con, "gender_fingerprint", fingerprint(con))


def ensure(con) -> bool:
    """Rebuild `person_gender` if people, sources, decisions, or the preference changed."""
    if is_fresh(con):
        return False
    build(con, quiet=True)
    return True


def of_person(con, person_id: int, likely: bool = True) -> dict | None:
    """`{gender, sure, confidence, source, n_sources}` for `person_id`, or `None` when not
    identified or when `estimate_gender` is off."""
    if not settings.get("estimate_gender") or not _has(con, "person_gender"):
        return None
    row = con.execute(
        "SELECT gender, sure, confidence, source, n_sources FROM person_gender WHERE person_id = ?",
        (person_id,),
    ).fetchone()
    if row is None:
        return None
    sure = bool(row[1])
    if not (sure or likely):
        return None
    return {
        "gender": row[0],
        "sure": sure,
        "confidence": float(row[2]),
        "source": row[3],
        "n_sources": int(row[4]),
    }


def automatic_of_person(con, person_id: int) -> dict | None:
    """What the automatic rules say for `person_id` ignoring `owner_gender` (used by the UI
    to decide whether clearing an override needs `'none'` or a simple delete)."""
    if not settings.get("estimate_gender") or not (_has(con, "people") and _has(con, "person_identities")):
        return None
    pids = {person_id}
    sigs = {pid: sig for pid, sig in _person_signatures(con).items() if pid in pids}
    scans: dict[int, tuple[int, int, int, int, int, int]] = {}
    if _has(con, "person_gender_cache") and person_id in sigs:
        row = con.execute(
            "SELECT f_self_strong, f_self_weak, m_self_strong, m_self_weak, f_greet, m_greet"
            " FROM person_gender_cache WHERE sig = ?",
            (sigs[person_id],),
        ).fetchone()
        if row is not None:
            if any(row):
                scans[person_id] = tuple(row)
        else:
            now = int(time.time())
            params = {"min_ts": interactions.MIN_TS, "max_ts": now + interactions.FUTURE_SLACK}
            fresh = _scan_messages(con, params, _TextRules(lexicon.langs("archive")), only=pids)
            if person_id in fresh and any(fresh[person_id]):
                scans[person_id] = tuple(fresh[person_id])
    else:
        now = int(time.time())
        params = {"min_ts": interactions.MIN_TS, "max_ts": now + interactions.FUTURE_SLACK}
        fresh = _scan_messages(con, params, _TextRules(lexicon.langs("archive")), only=pids)
        if person_id in fresh and any(fresh[person_id]):
            scans[person_id] = tuple(fresh[person_id])

    # Temporarily compute without owner_gender by shadowing _owner_verdicts via direct calculation.
    orgs = kinds.organisations(con, pids)
    if person_id in orgs:
        return None
    p_row = con.execute(
        f"SELECT p.uid, p.name FROM people p WHERE p.id = ? AND p.is_me = 0 AND {kinds.PERSON_ONLY}",
        (person_id,),
    ).fetchone()
    if not p_row:
        return None

    saved = said(con, person_id)
    if saved is None:
        rows, _ = _compute_rows(con, pids=pids, scans=scans)
    else:
        # Compute automatic evidence directly when an override currently exists.
        orig = globals()["_owner_verdicts"]
        try:
            globals()["_owner_verdicts"] = lambda _c, _ids=None: {}
            rows, _ = _compute_rows(con, pids=pids, scans=scans)
        finally:
            globals()["_owner_verdicts"] = orig
    if not rows:
        return None
    _, g, sure, conf, src, n_src = rows[0]
    return {"gender": g, "sure": bool(sure), "confidence": float(conf), "source": src, "n_sources": int(n_src)}


# --- command line ------------------------------------------------------------------


def register(sub) -> list[str]:
    sub.add_parser("genero", help=N_("estima o gênero de cada pessoa pelo prenome e pelas conversas (só números)"))
    return ["genero"]


def run(args) -> None:
    con = db.connect()
    build(con)
    con.close()
