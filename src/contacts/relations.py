"""How the people the owner knows relate to each other: who is married to whom, who is
family, who worked together.

The rest of the system sees the owner's world as a star (him and each person). This module
draws the lines between the others, so a dossier can say "Roberto, possivelmente marido"
among the people in common, a circle can be built from real ties, and a campaign can avoid
writing twice to a couple.

1. Candidate pairs, only among people who co-occur (never all N² pairs): members of the
   same group chat of up to MAX_GROUP people (small groups count most), people on the same
   personal e-mail of up to THREAD_RCPT recipients, people at the same organisation domain
   or card organisation (up to MAX_PAIR_SOURCE people each), people who share a phone,
   landline or e-mail (couples and families often do), a card in the owner's address book
   that names the other ("esposa do Roberto": name, nickname, organisation and title only;
   the card's note is private and never read), and, among the people the owner talks to,
   a rare surname held by a few of them.
2. Evidence, each piece a small, explicit probability for one relation type with its reason
   in Portuguese (see `pieces`): the same surname, or one using the other's surname as a
   married name; a group named like a family's, and how small it is; e-mails with only the two
   of them besides the owner (a household, when not colleagues); years at the same
   company domain; a shared landline; the owner's own roles for each of the two (two people
   of his family are family to each other; two who worked with him and write in the same
   threads worked together). Pieces of one type join as a noisy-OR: p = 1 - Π(1 - p_i).
   The types: conjuge (spouse or partner), familia (parents, children, siblings, relatives),
   colega (worked together), negocios (business across companies), amigos, and mesmo_grupo
   (only co-membership: never shown as a relation, capped under SHOW; an edge for graphs).
3. The owner's answers teach: every pair he answered turns each piece it had into a yes or a
   no for that piece's type, and the piece's probability moves toward what he said (a beta
   prior of PRIOR_WEIGHT answers at the rule's own value).
4. Optional, the local model (`ask_model`), for the most important doubtful pairs only (both
   people close to the owner): a yes/no question per type, read as a probability
   (evaluate.noul), over the titles of their shared groups, the rule reasons and a few short
   messages from the groups where both write. Keyed by the hash of what it read: redone
   only when that changes. `:cloud` models are refused.

Storage: `person_relations` (rules and model, by uid; rebuilt) and `owner_relations` (the
owner's word, by identity, so it survives every rebuild; 'nenhuma' allowed; never dropped,
in backup.OWNER_TABLES). The effective relation of a pair: the owner's word, else the model's
answer, else the rules'; shown as "provável" from SURE, "talvez" from SHOW.

For the circles (another module): `edges(con, min_p)` gives the person–person edges with a
weight. Console output: aggregate counts only, except `--show`, for the owner.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

from . import closeness, db, i18n, kinds, lexicon, mailfacts, roles_estimate, tags
from .identity import norm_name
from .roles_estimate import COMPANY_NOISE, domain_key, org_tokens, owner_surnames

VERSION = "1"
MODEL = "gemma4:26b-a4b-it-q8_0"      # the local model (Ollama); :cloud is refused
MODEL_VERSION = "2"                   # bump when the questions change, so the model is asked again
CTX = 12288

RELATIONS = ("conjuge", "familia", "colega", "negocios", "amigos", "mesmo_grupo")
SPECIFIC = RELATIONS[:-1]
# Kinship, precise and directed. "Y é pai de X" is kept as the word "pai" with Y as its holder (the
# person the word describes). Each word: (category, gender of the holder or None, label). The
# inverse category reads the same tie from the other side, gendered by that person (pai -> filho
# or filha; "filho(a)" when the first name does not tell). "familia" stays the generic kind.
KIN = {
    "conjuge": ("conjuge", None, "cônjuge"),
    "pai": ("genitor", "m", "pai"), "mae": ("genitor", "f", "mãe"), "genitor": ("genitor", None, "pai ou mãe"),
    "filho": ("filho", "m", "filho"), "filha": ("filho", "f", "filha"), "filho_a": ("filho", None, "filho(a)"),
    "irmao": ("irmao", "m", "irmão"), "irma": ("irmao", "f", "irmã"), "irmao_a": ("irmao", None, "irmão(ã)"),
    "avo": ("avo", "m", "avô"), "avo_f": ("avo", "f", "avó"), "avo_a": ("avo", None, "avô ou avó"),
    "neto": ("neto", "m", "neto"), "neta": ("neto", "f", "neta"), "neto_a": ("neto", None, "neto(a)"),
    "tio": ("tio", "m", "tio"), "tia": ("tio", "f", "tia"), "tio_a": ("tio", None, "tio(a)"),
    "sobrinho": ("sobrinho", "m", "sobrinho"), "sobrinha": ("sobrinho", "f", "sobrinha"),
    "sobrinho_a": ("sobrinho", None, "sobrinho(a)"),
    "primo": ("primo", "m", "primo"), "prima": ("primo", "f", "prima"), "primo_a": ("primo", None, "primo(a)"),
    "sogro": ("sogro", "m", "sogro"), "sogra": ("sogro", "f", "sogra"), "sogro_a": ("sogro", None, "sogro(a)"),
    "genro": ("genro", "m", "genro"), "nora": ("genro", "f", "nora"), "genro_nora": ("genro", None, "genro ou nora"),
    "cunhado": ("cunhado", "m", "cunhado"), "cunhada": ("cunhado", "f", "cunhada"),
    "cunhado_a": ("cunhado", None, "cunhado(a)"),
    "padrasto": ("padrasto", "m", "padrasto"), "madrasta": ("padrasto", "f", "madrasta"),
    "padrasto_a": ("padrasto", None, "padrasto ou madrasta"),
    "enteado": ("enteado", "m", "enteado"), "enteada": ("enteado", "f", "enteada"),
    "enteado_a": ("enteado", None, "enteado(a)"),
    "ex_conjuge": ("ex_conjuge", None, "ex-cônjuge"), "ex_marido": ("ex_conjuge", "m", "ex-marido"),
    "ex_mulher": ("ex_conjuge", "f", "ex-mulher"),
    # Sharing exactly one parent; and the child of one's stepfather or stepmother.
    "meio_irmao": ("meio_irmao", "m", "meio-irmão"), "meia_irma": ("meio_irmao", "f", "meia-irmã"),
    "meio_irmao_a": ("meio_irmao", None, "meio-irmão(ã)"),
    "irmao_criacao": ("irmao_criacao", "m", "irmão de criação"), "irma_criacao": ("irmao_criacao", "f", "irmã de criação"),
    "irmao_criacao_a": ("irmao_criacao", None, "irmão(ã) de criação"),
    "parente": ("parente", None, "outro parente"),
}
INVERSE = {"conjuge": "conjuge", "genitor": "filho", "filho": "genitor", "irmao": "irmao", "avo": "neto",
           "neto": "avo", "tio": "sobrinho", "sobrinho": "tio", "primo": "primo", "sogro": "genro", "genro": "sogro",
           "cunhado": "cunhado", "padrasto": "enteado", "enteado": "padrasto", "parente": "parente",
           "ex_conjuge": "ex_conjuge", "meio_irmao": "meio_irmao", "irmao_criacao": "irmao_criacao"}
HINT = {"irmao_criacao": "filho do padrasto ou da madrasta", "irma_criacao": "filha do padrasto ou da madrasta",
        "meio_irmao": "com um só pai ou mãe em comum", "meia_irma": "com um só pai ou mãe em comum"}
_KIN_BY = {(cat, g): key for key, (cat, g, _) in KIN.items()}
# The owner's menu: `conjuge` (spouse) is family too; the neutral words ("filho(a)") are for display only.
FAMILY_MENU = ("conjuge", "ex_conjuge", "pai", "mae", "filho", "filha", "irmao", "irma", "meio_irmao", "meia_irma",
               "irmao_criacao", "irma_criacao", "avo", "avo_f", "neto", "neta", "tio", "tia",
               "sobrinho", "sobrinha", "primo", "prima", "sogro", "sogra", "genro", "nora", "cunhado", "cunhada",
               "padrasto", "madrasta", "enteado", "enteada", "parente")
OTHER_MENU = ("colega", "negocios", "amigos")
OWNER_CHOICES = (*FAMILY_MENU, *OTHER_MENU, "nenhuma")
ACCEPTED = set(OWNER_CHOICES) | set(KIN) | {"familia"}   # "familia": his earlier generic word, still read
LABEL = {"conjuge": "cônjuge", "familia": "família", "colega": "colega", "negocios": "negócios",
         "amigos": "amigos", "mesmo_grupo": "mesmo grupo", "nenhuma": "nenhuma",
         **{k: v[2] for k, v in KIN.items()}}
ASK_KIN = "família (que parentesco?)"     # the generic guess, inviting the precise kind
# "<label> de <name>": what the other person's dossier says (kinship: "<own word> de").
PHRASE = {"conjuge": "cônjuge de", "familia": "família de", "colega": "colega de", "negocios": "negócios com",
          "amigos": "amizade com", "mesmo_grupo": "no mesmo grupo que"}
# How much an edge of each type ties two people, for graphs and circles (edges()).
TYPE_WEIGHT = {"conjuge": 1.0, "familia": 0.8, "amigos": 0.6, "colega": 0.5, "negocios": 0.3, "mesmo_grupo": 0.2}


def kin_key(cat: str, gender: str | None) -> str:
    """The word for a kinship category and the gender of the person it describes."""
    return _KIN_BY.get((cat, gender)) or _KIN_BY[(cat, None)]


def category(rel: str) -> str:
    """'pai' -> 'genitor'; a non-kinship type is its own category."""
    return KIN[rel][0] if rel in KIN else rel


def edge_type(rel: str) -> str:
    """The coarse type of a relation (kinship other than `conjuge` counts as `familia`)."""
    return rel if rel not in KIN or rel == "conjuge" else "familia"


def is_specific(rel: str) -> bool:
    return rel in SPECIFIC or rel in KIN


def menu() -> list[dict]:
    """The owner's choices, grouped for the page."""
    item = lambda r: {"relation": r, "label": LABEL[r], **({"hint": HINT[r]} if r in HINT else {})}  # noqa: E731
    return [{"code": "familia", "group": "Família", "items": [item(r) for r in FAMILY_MENU]},
            {"code": "outros", "group": "Outros", "items": [item(r) for r in OTHER_MENU]},
            {"code": "nenhuma", "group": "", "items": [{"relation": "nenhuma", "label": "nenhuma relação"}]}]


def kin_menu() -> list[dict]:
    """The owner's own kinship to someone: the family group alone."""
    return menu()[:1]

SHOW, SURE = 0.5, 0.8          # "talvez" from SHOW, "provável" from SURE
DEDUCED = "dedução"            # source of what follows by logic from the owner's words (deduce)
SOURCE_RANK = {"regra": 0, "modelo": 1, DEDUCED: 2}
P_MAX = 0.97                   # rules alone never claim certainty
MG_CAP = 0.45                  # co-membership alone stays under SHOW: never a chip
MIN_STORE = 0.2                # a specific relation is kept from here (mesmo_grupo from MIN_STORE_GROUP)
MIN_STORE_GROUP = 0.05
PRIOR_WEIGHT = 5.0             # the owner's answers move a piece's p as if it had been right this many times

MAX_GROUP = 60                 # a group of more people says nothing about who knows whom (pairs not listed)
THREAD_RCPT = 6                # an e-mail to at most this many people ties its participants
MAX_PAIR_SOURCE = 150          # a domain or card organisation lists its pairs up to this many people...
MAX_DOMAIN = 1000              # ... and only adds evidence to pairs found otherwise up to this many
COHERENCE, COHERENCE_MIN = 0.2, 5   # a domain of 5+ people is an organisation when this share of them
                                    # meet another of them in a group or an e-mail (else a provider)
RARE_GEN = 6                   # a surname held by at most this many people the owner talks to pairs them
RARE_SURNAME, COMMON_SURNAME = 30, 300   # holders among everyone: a rare surname says more
SHARED_FAMILY_MAX = 3          # a number or address held by more people than this is an office's
SHARED_OFFICE_MAX = 30
PAIR_ONLY_MIN = 2              # e-mails with only these two besides the owner, from this many threads
REVIEW_BAND = (0.35, SURE)


def __getattr__(name: str):
    if name == "REVIEW_MIN":
        return closeness.thresholds()[1]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# A group chat's title saying it is a family's, a couple's or a home's (accent-free), in the
# archive's languages (lexicon).
FAMILY_TITLE = r"\b({group.family_title}|{group.household_title})"
# Words of a name that are no surname: particles, and the masculine generational suffixes and
# numerals (the feminine "Filha" and "Neta" stay name tokens here, as before, though resolve.py
# reads them as suffixes). A name's words come from its culture: every table is read.
PARTICLES = (lexicon.words("names.particles") | lexicon.words("names.numeral")
             | {word for word, gender in lexicon.mapping("names.suffix").items() if gender == "m"})
# A first name says the gender often enough to tell a married name from a sibling's.
MALE_A = {"luca", "andrea", "joshua", "nikita", "elia", "mattia", "battista", "jonata", "isaia", "garcia"}
FEMALE_OTHER = {
    "beatriz", "raquel", "isabel", "ines", "carmen", "ester", "esther", "miriam", "ruth", "rachel", "elizabeth",
    "alice", "denise", "claire", "sarah", "hannah", "karen", "helen", "ellen", "lucy", "nicole", "simone",
    "michele", "isabelle", "louise", "rose", "ivone", "yasmin", "carol", "lourdes", "mercedes", "dolores", "judith",
    "noemi", "edith", "liz", "beth", "thais", "lais", "ingrid", "jane", "anne", "marie", "agnes", "irene",
    "solange", "aline", "cristiane", "viviane", "daiane", "rosane", "eliane", "luciane", "tatiane", "jaqueline",
    "jacqueline", "caroline", "gabrielle", "michelle", "danielle", "suzanne", "madalena", "consuelo", "rocio",
    "emily", "olivia", "abigail", "allison", "megan", "taylor", "kim", "lily", "joy", "sharon", "ruthe", "lilian",
    "vivian", "evelyn", "jennifer", "kathleen", "nathalie", "natalie", "leonor", "flor", "clarice",
    "berenice", "eunice", "beatrice", "laurence", "maite", "zoe", "noelle", "esmeralda", "mabel", "raissa",
}
MALE_OTHER = {
    "david", "daniel", "felipe", "henrique", "andre", "jose", "rafael", "gabriel", "miguel", "samuel", "carlos",
    "lucas", "thomas", "james", "peter", "richard", "mark", "simon", "michael", "andrew", "igor", "vinicius", "luis",
    "luiz", "jorge", "manuel", "raul", "abel", "noel", "joel", "ismael", "israel", "natan", "jonas", "elias",
    "matias", "tomas", "nicolas", "marcos", "mateus", "matheus", "moises", "guilherme", "alexandre", "jaime",
    "ruben", "fabian", "adrian", "christian", "cristian", "ivan", "juan", "julian", "martin", "sebastian", "victor",
    "vitor", "william", "john", "paul", "robert", "steven", "kevin", "brian", "eric", "alan", "allan", "edson",
    "nelson", "wilson", "anderson", "everton", "renan", "ruan", "yuri", "caique", "enrique", "felix", "max",
    "benjamin", "alexander", "josef", "joseph", "isaac", "jacob", "aron", "aaron", "uriel", "ariel", "abraham",
    "jean", "pierre", "philippe", "stephane", "lorenzo", "davide", "giorgio", "michel", "rene",
    "mike", "joe", "dave", "jack", "luke", "george", "stephen", "philip", "phil", "tim", "tom", "ben", "sam",
}
# Words on a card (name, nickname, organisation, title; never the note) that say how its person
# relates to someone named right after: "Ana (esposa do Roberto)". A type, or a kinship word
# (lexicon "kin.card", in the archive's languages; the card is the owner's own writing).
WORK_ROLES = {"colega", "equipe", "socio"}
# How the owner calls his own relatives: an address-book entry named "Mãe" or "Tia Rosa", or his
# note starting "Irmã mais nova" or saying "minha cunhada" -> (category, gender). His words, so
# read in his language (lexicon "kin.owner", "kin.owner_possessive"): `owner_vocabulary`.
# Two of the owner's relatives -> how the second relates to the first (its category), and how sure:
# his parent and his sibling -> the sibling is the parent's child. Keyed by (owner's word for the
# first, owner's word for the second).
DERIVE = {
    ("genitor", "irmao"): ("filho", 0.7), ("irmao", "genitor"): ("genitor", 0.7),
    ("genitor", "genitor"): ("conjuge", 0.6),
    ("irmao", "irmao"): ("irmao", 0.75), ("filho", "filho"): ("irmao", 0.75),
    ("conjuge", "filho"): ("filho", 0.65), ("filho", "conjuge"): ("genitor", 0.65),
    ("genitor", "avo"): ("genitor", 0.45), ("avo", "genitor"): ("filho", 0.45),
    ("filho", "neto"): ("filho", 0.5), ("neto", "filho"): ("genitor", 0.5),
    ("irmao", "sobrinho"): ("filho", 0.45), ("sobrinho", "irmao"): ("genitor", 0.45),
    ("genitor", "tio"): ("irmao", 0.4), ("tio", "genitor"): ("irmao", 0.4),
    ("tio", "primo"): ("filho", 0.4), ("primo", "tio"): ("genitor", 0.4),
    ("conjuge", "genitor"): ("sogro", 0.6), ("genitor", "conjuge"): ("genro", 0.6),
    ("conjuge", "irmao"): ("cunhado", 0.6), ("irmao", "conjuge"): ("cunhado", 0.6),
    ("irmao", "filho"): ("sobrinho", 0.6), ("filho", "irmao"): ("tio", 0.6),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS person_relations (
    uid_a TEXT NOT NULL,          -- uid_a < uid_b (people.uid: stable across rebuilds)
    uid_b TEXT NOT NULL,
    relation TEXT NOT NULL,       -- conjuge | familia | colega | negocios | amigos | mesmo_grupo | a KIN word
    p REAL NOT NULL,
    source TEXT NOT NULL,         -- regra | modelo
    reason TEXT,                  -- Portuguese, shown to the owner
    created_at INTEGER,
    input_hash TEXT,              -- modelo: hash of what it read (asked again only when it changes)
    holder_uid TEXT,              -- a KIN word: the person it describes (uid_a or uid_b); else NULL
    reason_codes TEXT,            -- JSON list of structured reason objects [{"code": ..., ...}]
    PRIMARY KEY (uid_a, uid_b, relation, source)
);
CREATE INDEX IF NOT EXISTS idx_person_relations_b ON person_relations(uid_b);
-- The owner's word on how two people relate, by identity (each person's own anchor), so it
-- survives every rebuild of people. 'nenhuma' = no relation to show. Never dropped.
CREATE TABLE IF NOT EXISTS owner_relations (
    ident_a INTEGER NOT NULL,     -- ident_a < ident_b
    ident_b INTEGER NOT NULL,
    relation TEXT NOT NULL,       -- a KIN word (pai, irma, conjuge...) | colega | negocios | amigos | nenhuma
                                  -- (| familia: the generic word of before)
    created_at INTEGER,
    holder INTEGER,               -- a KIN word: the identity (ident_a or ident_b) of the person it describes
    PRIMARY KEY (ident_a, ident_b)
);
"""


_READY: set[str] = set()   # databases whose tables this process already brought up to date


def ensure_schema(con) -> None:
    """Create the tables; tables made before a column existed get it in place (never dropped).
    Every path that reads or writes them calls this first (cheap after the first time), so an
    older table never makes a read or a save fail."""
    try:
        path = con.execute("PRAGMA database_list").fetchone()[2] or ""
    except Exception:
        path = ""
    if path and path in _READY:
        return
    con.executescript(SCHEMA)
    for table, column, kind in (("owner_relations", "holder", "INTEGER"), ("person_relations", "holder_uid", "TEXT"),
                                ("person_relations", "reason_codes", "TEXT")):
        if column not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            con.commit()
    if path:
        _READY.add(path)


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _year(ts) -> int | None:
    return datetime.fromtimestamp(ts, timezone.utc).year if ts else None


def _join(parts: list[str]) -> str:
    parts = list(dict.fromkeys(p for p in parts if p))
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " e " + parts[-1] if parts else ""


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


# --- who is who ------------------------------------------------------------------------------

def left_out(con) -> set[int]:
    """People never paired: the owner (and whoever holds one of his identities) and who is not
    a person (kinds.py: the owner's word first, then person_org)."""
    from . import kinds

    out = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    out |= {r[0] for r in con.execute(
        "SELECT DISTINCT o.person_id FROM person_identities o WHERE o.identity_id IN"
        " (SELECT pi.identity_id FROM person_identities pi JOIN people p ON p.id = pi.person_id AND p.is_me = 1)")}
    return out | kinds.organisations(con)


def _tokens(name: str) -> list[str]:
    return [t for t in norm_name(name or "").split() if t not in PARTICLES and len(t) > 1]


def gender(first: str) -> str | None:
    """'f', 'm' or None, from a first name (norm_name form): a cheap, explicit guess."""
    if not first:
        return None
    if first in MALE_A or first in MALE_OTHER:
        return "m"
    if first in FEMALE_OTHER or first.endswith("a"):
        return "f"
    if first.endswith("o") or first.endswith(("son", "er", "us", "or", "el")):
        return "m"
    return None


class Names:
    """Each person's name, its tokens and gender, and how common each token is as a first
    name and as a surname (over everyone)."""

    def __init__(self, con):
        self.name = {pid: name or "" for pid, name in con.execute("SELECT id, name FROM people")}
        self.tok = {pid: _tokens(name) for pid, name in self.name.items()}
        self.first_n: Counter[str] = Counter(t[0] for t in self.tok.values() if len(t) >= 2)
        self.last_n: Counter[str] = Counter(t[-1] for t in self.tok.values() if len(t) >= 2)

    def first(self, pid: int) -> str:
        words = self.name.get(pid, "").split()
        return words[0] if words else ""

    def surname_shown(self, pid: int, token: str) -> str:
        """The surname as written in the person's name (accents and case kept)."""
        for word in self.name.get(pid, "").split():
            if norm_name(word) == token:
                return word
        return token.title()

    def given_like(self, token: str) -> bool:
        """A token used mostly as a first name ("Maria" in "Ana Maria Souza"): not a surname."""
        return self.first_n[token] >= 5 and self.first_n[token] > 2 * self.last_n[token]

    def surnames(self, pid: int) -> list[str]:
        t = self.tok.get(pid, [])
        return [w for w in t[1:] if not self.given_like(w)] if len(t) >= 2 else []

    def gender(self, pid: int) -> str | None:
        t = self.tok.get(pid, [])
        return gender(t[0]) if t else None


# --- 1. candidate pairs -------------------------------------------------------------------------

def _new_info() -> dict:
    return {"groups": [], "threads": 0, "pair_only": 0, "mail_first": None, "mail_last": None, "shared": [],
            "named": [], "generated_by": set()}


class Candidates:
    def __init__(self, keep):
        self.keep = keep                     # pid -> bool: may be paired
        self.info: dict[tuple[int, int], dict] = {}

    def add(self, a: int, b: int, how: str) -> dict | None:
        if a == b or not self.keep(a) or not self.keep(b):
            return None
        key = _pair(a, b)
        entry = self.info.get(key)
        if entry is None:
            entry = self.info[key] = _new_info()
        entry["generated_by"].add(how)
        return entry


def _groups(con, cand: Candidates, owner_surnames: set[str]) -> dict[int, dict]:
    """Group chats of up to MAX_GROUP people: every pair of members. -> group id -> {n, title,
    family, writers}. Who wrote there (from_me = 0), to tell talking members from silent ones."""
    members: dict[int, set[int]] = defaultdict(set)
    everyone: Counter[int] = Counter()       # people in the group, the owner too: the size he sees
    titles = {}
    for tid, title, pid in con.execute(
            "SELECT cm.thread_id, t.title, pi.person_id FROM chat_members cm"
            " JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 1"
            " JOIN person_identities pi ON pi.identity_id = cm.identity_id GROUP BY cm.thread_id, pi.person_id"):
        titles[tid] = title or ""
        everyone[tid] += 1
        if cand.keep(pid):
            members[tid].add(pid)
    writers: dict[int, Counter] = defaultdict(Counter)
    small = [tid for tid, m in members.items() if 2 <= len(m) <= MAX_GROUP]
    if small:
        for tid, pid, n in con.execute(
                "SELECT m.thread_id, pi.person_id, COUNT(*) FROM chat_messages m"
                " JOIN person_identities pi ON pi.identity_id = m.sender_id"
                " WHERE m.from_me = 0 AND m.thread_id IN (SELECT value FROM json_each(?)) GROUP BY 1, 2",
                (json.dumps(small),)):
            writers[tid][pid] += n
    out = {}
    family_title = lexicon.compile(FAMILY_TITLE, lexicon.langs("archive"), re.I)
    for tid in small:
        people = sorted(members[tid])
        words = set(norm_name(titles[tid]).split())
        out[tid] = {"n": len(people), "size": everyone[tid], "title": titles[tid], "writers": writers[tid],
                    "family_title": bool(family_title.search(norm_name(titles[tid])) or words & owner_surnames),
                    "words": words}
        for i, a in enumerate(people):
            for b in people[i + 1:]:
                entry = cand.add(a, b, "grupo")
                if entry is not None:
                    entry["groups"].append(tid)
    return out


def _mail(con, cand: Candidates) -> None:
    """Personal e-mails (not bulk, spam or drafts) with at most THREAD_RCPT recipients: their
    participants, two by two, with the number of threads and the years; and `pair_only`, the
    threads where these two were the only people besides the owner (he writes to both at once,
    or one writes to him copying the other: a couple, a household)."""
    if not all(_has(con, t) for t in ("messages", "message_addresses", "addresses", "message_flags")):
        return
    con.execute("DROP TABLE IF EXISTS temp.rel_mail")
    con.execute(
        f"""CREATE TEMP TABLE rel_mail AS
           SELECT DISTINCT a.message_id, COALESCE(m.gm_thrid, 'm' || m.id) AS thread, m.ts, pi.person_id
           FROM message_flags f
           JOIN message_addresses a ON a.message_id = f.message_id AND a.role IN ('from', 'to', 'cc')
           JOIN {mailfacts.lines(con)} m ON m.id = f.message_id
           JOIN addresses ad ON ad.id = a.address_id
           JOIN identities i ON i.kind = 'email' AND i.value = ad.email
           JOIN person_identities pi ON pi.identity_id = i.id
           WHERE f.is_bulk = 0 AND f.is_spam = 0 AND f.is_draft = 0 AND f.n_rcpt <= ?""", (THREAD_RCPT,))
    con.execute("CREATE INDEX temp.idx_rel_mail ON rel_mail(message_id)")
    people = defaultdict(set)                      # message -> the people on it, the owner left out
    pairs: dict[tuple[int, int], list] = {}
    for a, b, msg, thread, ts in con.execute(
            "SELECT x.person_id, y.person_id, x.message_id, x.thread, x.ts FROM rel_mail x"
            " JOIN rel_mail y ON y.message_id = x.message_id AND y.person_id > x.person_id"):
        if not (cand.keep(a) and cand.keep(b)):
            continue
        people[msg] |= {a, b}
        entry = pairs.setdefault((a, b), [set(), None, None, set()])
        entry[0].add(thread)
        if ts:
            entry[1] = ts if entry[1] is None else min(entry[1], ts)
            entry[2] = ts if entry[2] is None else max(entry[2], ts)
        entry[3].add((msg, thread))
    con.execute("DROP TABLE IF EXISTS temp.rel_mail")
    for (a, b), (threads, first, last, msgs) in pairs.items():
        info = cand.add(a, b, "email")
        if info is not None:
            info["threads"] += len(threads)
            info["mail_first"], info["mail_last"] = first, last
            info["pair_only"] = len({thread for msg, thread in msgs if people[msg] == {a, b}})


def _domains(con, cand: Candidates) -> dict[int, dict[str, tuple]]:
    """person -> organisation domain -> (first year, last year, its people). Webmail left out, and
    a provider not on that list too (its people do not meet each other: COHERENCE). A domain of up
    to MAX_PAIR_SOURCE people pairs them all; up to MAX_DOMAIN it adds evidence to other pairs.
    Runs after the groups and e-mails, whose pairs tell who meets whom."""
    from .dossier import _free_mail

    found: dict[int, dict[str, tuple]] = defaultdict(dict)
    if _has(con, "addresses") and _has(con, "address_stats"):
        rows = con.execute(
            "SELECT pi.person_id, ad.domain, MIN(s.first_ts), MAX(s.last_ts) FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " JOIN addresses ad ON ad.email = i.value LEFT JOIN address_stats s ON s.address_id = ad.id"
            " WHERE COALESCE(s.is_machine, 0) = 0 GROUP BY 1, 2")
    else:
        rows = ((pid, value.rpartition("@")[2], None, None) for pid, value in con.execute(
            "SELECT pi.person_id, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " WHERE i.kind = 'email'"))
    holders: dict[str, list[int]] = defaultdict(list)
    for pid, domain, first, last in rows:
        domain = (domain or "").lower()
        if not domain or "." not in domain or _free_mail(domain) or not cand.keep(pid):
            continue
        found[pid][domain] = (_year(first), _year(last))
        holders[domain].append(pid)
    met: dict[int, set[int]] = defaultdict(set)      # who meets whom in groups and e-mails (found so far)
    for a, b in cand.info:
        met[a].add(b)
        met[b].add(a)
    for domain, pids in holders.items():
        people = set(pids)
        meeting = sum(1 for p in people if met[p] & people)
        if len(pids) > MAX_DOMAIN or (len(people) >= COHERENCE_MIN and meeting / len(people) < COHERENCE):
            for pid in pids:                           # a provider's customers, not an organisation
                found[pid].pop(domain, None)
            continue
        if len(pids) <= MAX_PAIR_SOURCE:
            pids = sorted(set(pids))
            for i, a in enumerate(pids):
                for b in pids[i + 1:]:
                    cand.add(a, b, "dominio")
    sizes = {d: len(set(p)) for d, p in holders.items()}
    for pid in found:
        found[pid] = {d: (*years, sizes[d]) for d, years in found[pid].items()}
    return found


def org_key(org: str) -> str:
    """A card organisation's key; "" for none ("Autônomo", "Self employed": lexicon "org.not_an_org")."""
    key = " ".join(org_tokens(org))
    return "" if key in lexicon.words("org.not_an_org", lexicon.langs("archive")) or len(key) < 3 else key


def _orgs(con, cand: Candidates) -> dict[int, dict[str, str]]:
    """person -> organisation on their cards (key -> as written). Small ones pair their people."""
    if not (_has(con, "cards") and _has(con, "person_cards")):
        return {}
    found: dict[int, dict[str, str]] = defaultdict(dict)
    holders: dict[str, set[int]] = defaultdict(set)
    for pid, org in con.execute("SELECT pc.person_id, k.org FROM person_cards pc JOIN cards k ON k.id = pc.card_id"
                                " WHERE k.org IS NOT NULL AND k.org != ''"):
        key = org_key(org)
        if key and cand.keep(pid):
            found[pid].setdefault(key, " ".join(org.split()))
            holders[key].add(pid)
    for key, pids in holders.items():
        if 2 <= len(pids) <= MAX_PAIR_SOURCE:
            pids = sorted(pids)
            for i, a in enumerate(pids):
                for b in pids[i + 1:]:
                    cand.add(a, b, "empresa")
    return found


def _landline(value: str, types: str | None) -> bool:
    if types and re.search(r"home|casa|resid|abitaz|fisso|fijo|domicil", types, re.I):
        return True
    try:
        import phonenumbers

        number = phonenumbers.parse(value if value.startswith("+") else "+" + value, None)
        return phonenumbers.number_type(number) == phonenumbers.PhoneNumberType.FIXED_LINE
    except Exception:
        return False


def _shared(con, cand: Candidates) -> None:
    """Phones and e-mails two people hold, as people or on the address-book card of one of them
    (a card listing the other's number). Few holders: a household; many: an office."""
    holders: dict[int, set[int]] = defaultdict(set)
    kinds, types = {}, defaultdict(str)
    for pid, iid, kind, value in con.execute(
            "SELECT pi.person_id, i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " WHERE i.kind IN ('phone', 'email', 'whatsapp', 'signal') AND i.id IN"
            " (SELECT identity_id FROM person_identities GROUP BY identity_id HAVING COUNT(DISTINCT person_id) > 1)"):
        holders[iid].add(pid)
        kinds[iid] = (kind, value)
    if _has(con, "card_identities") and _has(con, "person_cards"):
        for card_pid, owner_pid, iid, kind, value, typ in con.execute(
                "SELECT pc.person_id, pi.person_id, i.id, i.kind, i.value, ci.types FROM person_cards pc"
                " JOIN card_identities ci ON ci.card_id = pc.card_id"
                " JOIN identities i ON i.id = ci.identity_id AND i.kind IN ('phone', 'email')"
                " JOIN person_identities pi ON pi.identity_id = ci.identity_id WHERE pi.person_id != pc.person_id"):
            holders[iid] |= {card_pid, owner_pid}
            kinds[iid] = (kind, value)
            types[iid] += f",{typ or ''}"
    for iid, pids in holders.items():
        pids = sorted(p for p in pids if cand.keep(p))
        if len(pids) < 2 or len(pids) > SHARED_OFFICE_MAX:
            continue
        kind, value = kinds[iid]
        what = "email" if kind == "email" else ("fixo" if _landline(value, types.get(iid)) else "telefone")
        for i, a in enumerate(pids):
            for b in pids[i + 1:]:
                entry = cand.add(a, b, "identidade")
                if entry is not None:
                    entry["shared"].append((what, len(pids)))


def _rare_surnames(con, cand: Candidates, names: Names) -> None:
    """Among the people the owner talks to (closeness), those sharing a surname few of them hold."""
    if not _has(con, "closeness"):
        return
    by: dict[str, set[int]] = defaultdict(set)
    for (pid,) in con.execute("SELECT person_id FROM closeness"):
        for s in set(names.surnames(pid)):
            if len(s) >= 3:
                by[s].add(pid)
    for pids in by.values():
        if 2 <= len(pids) <= RARE_GEN:
            pids = sorted(pids)
            for i, a in enumerate(pids):
                for b in pids[i + 1:]:
                    cand.add(a, b, "sobrenome")


def _cards_naming(con, cand: Candidates, names: Names) -> None:
    """An address-book card (name, nickname, organisation, title; never its note) saying its
    person is "esposa do Roberto": the word, then a name. The name is matched to someone the
    person already co-occurs with by first name, or to a single person by first and last name."""
    if not (_has(con, "cards") and _has(con, "person_cards")):
        return
    by_first: dict[str, set[int]] = defaultdict(set)
    by_full: dict[str, set[int]] = defaultdict(set)
    for pid, t in names.tok.items():
        if t:
            by_first[t[0]].add(pid)
            if len(t) >= 2:
                by_full[f"{t[0]} {t[-1]}"].add(pid)
    partners: dict[int, set[int]] = defaultdict(set)
    for a, b in cand.info:
        partners[a].add(b)
        partners[b].add(a)
    langs = lexicon.langs("archive")
    card_words = lexicon.mapping("kin.card", langs, owner=True)
    connectors = lexicon.words("kin.connector", langs)
    for pid, name, nick, org, title in con.execute(
            "SELECT pc.person_id, k.name, k.nickname, k.org, k.title FROM person_cards pc JOIN cards k ON k.id = pc.card_id"):
        words = norm_name(" ".join(x for x in (name, nick, org, title) if x)).split()
        for i, word in enumerate(words):
            rel = card_words.get(word)
            if not rel:
                continue
            rest = [w for w in words[i + 1:i + 5] if w not in connectors]
            if not rest:
                continue
            hits = by_first.get(rest[0], set()) & partners[pid]
            if not hits and len(rest) >= 2:
                full = by_full.get(f"{rest[0]} {rest[1]}", set())
                hits = full if len(full) == 1 else set()
            for other in hits - {pid}:
                entry = cand.add(pid, other, "ficha")
                if entry is not None:
                    entry["named"].append((pid, word, rel))


# --- 2. evidence ---------------------------------------------------------------------------------

def _owner_roles(con, pids: set[int]) -> dict[int, set[str]]:
    """Each person's roles for the owner (tags.effective_roles: his word, else the model's run,
    else the estimates likely enough to show)."""
    packed = json.dumps(sorted(pids))
    full: set[int] = set()
    for table in ("person_tags", "profile_overrides"):
        if _has(con, table):
            full |= {r[0] for r in con.execute(
                f"SELECT DISTINCT pi.person_id FROM {table} t JOIN person_identities pi ON pi.identity_id = t.anchor"
                " WHERE pi.person_id IN (SELECT value FROM json_each(?))", (packed,))}
    out = {pid: {r["tag"] for r in tags.effective_roles(con, pid)} for pid in full}
    for pid, by_tag in tags.estimates_by_person(con, pids).items():
        if pid not in full:
            out[pid] = set(by_tag)
    return out


def _span(a0, a1, b0, b1) -> tuple[int, int] | None:
    if None in (a0, a1, b0, b1):
        return None
    lo, hi = max(a0, b0), min(a1, b1)
    return (lo, hi) if lo <= hi else None


def _years_pt(span: tuple[int, int]) -> str:
    return f"em {span[0]}" if span[0] == span[1] else f"de {span[0]} a {span[1]}"


def _pieces_structured(a: int, b: int, info: dict, ctx: dict) -> list[tuple[str, str, float, str, dict | None]]:
    """The evidence for one pair: [(key, relation, p, reason in Portuguese, structured reason code or None)]."""
    names: Names = ctx["names"]
    groups, domains, orgs, roles = ctx["groups"], ctx["domains"], ctx["orgs"], ctx["roles"]
    out: list[tuple[str, str, float, str, dict | None]] = []
    fa, fb = names.first(a), names.first(b)
    ga, gb = names.gender(a), names.gender(b)
    sa, sb = names.surnames(a), names.surnames(b)
    surnames = set(sa) | set(sb)

    # Groups: the smallest one of each kind speaks; co-membership itself is mesmo_grupo.
    shared = [groups[t] for t in info["groups"]]
    is_family = [bool(g["family_title"] or g["words"] & surnames) for g in shared]
    family = sorted((g for g, f in zip(shared, is_family) if f), key=lambda g: g["n"])
    other = sorted((g for g, f in zip(shared, is_family) if not f), key=lambda g: g["n"])
    writes = lambda g: bool(g["writers"][a] and g["writers"][b])  # noqa: E731
    if family:
        n, size = family[0]["n"], family[0]["size"]
        both_talk = any(writes(g) for g in family)
        talk = " (os dois escrevem lá)" if both_talk else ""
        what = f"o mesmo grupo de família de {size} pessoas{talk}"
        code = {"code": "grupo_familia", "size": size, "talk": both_talk}
        out.append(("grupo_familia", "familia", 0.45 if n <= 8 else 0.35 if n <= 20 else 0.2, what, code))
        out.append(("grupo_familia", "conjuge", 0.2 if n <= 8 else 0.1, what, code))
    if other:
        n, size = other[0]["n"], other[0]["size"]
        talk = any(writes(g) for g in other)
        if n == 2 and size <= 3:
            what = "um grupo só de vocês três"
            code = {"code": "grupo_minimo"}
            out.append(("grupo_minimo", "conjuge", 0.25, what, code))
            out.append(("grupo_minimo", "amigos", 0.2, what, code))
        elif n <= 12 and talk:
            out.append(("grupo_pequeno", "amigos", 0.2, f"conversam no mesmo grupo de {size} pessoas",
                        {"code": "grupo_pequeno", "size": size}))
    if shared:
        q = 1.0
        for g in shared:
            q *= 1 - min(0.9, 2 / g["n"])
        n_min = min(g["size"] for g in shared)
        what = (f"no mesmo grupo de {n_min} pessoas" if len(shared) == 1
                else f"em {len(shared)} grupos em comum (o menor com {n_min} pessoas)")
        out.append(("mesmo_grupo", "mesmo_grupo", 1 - q, what,
                    {"code": "mesmo_grupo", "n": len(shared), "size": n_min}))
    if info["threads"]:
        k = info["threads"]
        what = f"{k} conversa{'s' if k > 1 else ''} de e-mail com vocês"
        out.append(("emails_juntos", "mesmo_grupo", min(0.45, 0.08 * k), what, {"code": "emails_juntos", "n": k}))

    # Organisations: years together at the same domain; the same company on their cards.
    da, db_ = domains.get(a, {}), domains.get(b, {})
    common = sorted(set(da) & set(db_), key=lambda d: da[d][2])

    # E-mails with only the two of them besides the owner, outside a shared workplace: a household.
    k = info["pair_only"]
    if k >= PAIR_ONLY_MIN and not common:
        what = f"{k} conversas de e-mail só com os dois"
        if ga and gb and ga != gb:
            code = {"code": "emails_so_os_dois", "n": k}
            out.append(("emails_so_os_dois", "conjuge", 0.55 if k >= 2 * PAIR_ONLY_MIN else 0.45, what, code))
            out.append(("emails_so_os_dois", "familia", 0.15, what, code))
        else:
            code = {"code": "emails_so_os_dois_mesmo_genero", "n": k}
            out.append(("emails_so_os_dois_mesmo_genero", "familia", 0.2, what, code))
            out.append(("emails_so_os_dois_mesmo_genero", "amigos", 0.2, what, code))
            if not (ga and gb):
                out.append(("emails_so_os_dois_mesmo_genero", "conjuge", 0.2, what, code))
    for domain in common[:2]:
        a0, a1, size = da[domain]
        b0, b1, _ = db_[domain]
        dk = domain_key(domain)
        if dk and dk in surnames:
            what = f"e-mails no domínio da família ({domain})"
            code = {"code": "dominio_familia", "domain": domain}
            out.append(("dominio_familia", "familia", 0.4, what, code))
            out.append(("dominio_familia", "conjuge", 0.2, what, code))
            continue
        place = "universidade" if roles_estimate.academic_pattern().search(domain) else "empresa"
        span = _span(a0, a1, b0, b1)
        big = size > MAX_PAIR_SOURCE
        if span:
            verb = "estiveram" if place == "universidade" else "trabalharam"
            out.append(("mesmo_dominio", "colega", 0.4 if big else 0.6,
                        f"{verb} na mesma {place} ({domain}) {_years_pt(span)}",
                        {"code": "mesmo_dominio", "place": place, "domain": domain, "from": span[0], "to": span[1]}))
        elif None in (a0, a1, b0, b1):
            out.append(("mesmo_dominio", "colega", 0.3 if big else 0.45, f"e-mails na mesma {place} ({domain})",
                        {"code": "mesmo_dominio", "place": place, "domain": domain}))
        else:
            out.append(("dominio_outra_epoca", "colega", 0.15, f"na mesma {place} ({domain}), em épocas diferentes",
                        {"code": "dominio_outra_epoca", "place": place, "domain": domain}))
    oa, ob = orgs.get(a, {}), orgs.get(b, {})
    for key in sorted(set(oa) & set(ob))[:1]:
        out.append(("org_ficha", "colega", 0.45, f"a mesma empresa nas fichas ({oa[key]})",
                    {"code": "org_ficha", "org": oa[key]}))
    if not common and not set(oa) & set(ob):
        for x, y in ((oa, db_), (ob, da)):
            hit = next((d for d in y if domain_key(d) and domain_key(d) in {k.replace(" ", "") for k in x}), None)
            if hit:
                out.append(("org_dominio", "colega", 0.4, f"a empresa da ficha de um é o domínio do outro ({hit})",
                            {"code": "org_dominio", "domain": hit}))
                break

    # Numbers and addresses they share.
    seen = set()
    for what, holders in info["shared"]:
        if what in seen:
            continue
        seen.add(what)
        if holders > SHARED_FAMILY_MAX:
            out.append(("telefone_trabalho", "colega", 0.3, f"o mesmo {'e-mail' if what == 'email' else 'telefone'}"
                                                            f" de {holders} pessoas (um escritório?)",
                        {"code": "telefone_trabalho", "what": what, "holders": holders}))
        elif what == "fixo":
            code = {"code": "fixo"}
            out.append(("fixo", "familia", 0.55, "dividem o mesmo telefone fixo", code))
            out.append(("fixo", "conjuge", 0.45, "dividem o mesmo telefone fixo", code))
        elif what == "email":
            code = {"code": "email_comum"}
            out.append(("email_comum", "conjuge", 0.4, "dividem o mesmo e-mail", code))
            out.append(("email_comum", "familia", 0.35, "dividem o mesmo e-mail", code))
        else:
            code = {"code": "telefone"}
            out.append(("telefone", "familia", 0.35, "dividem o mesmo número de telefone", code))
            out.append(("telefone", "conjuge", 0.3, "dividem o mesmo número de telefone", code))

    # Surnames: the same one, one using the other's as a married name, one carrying the other's.
    married = False
    both_compound = False
    if sa and sb and sa[-1] == sb[-1] and len(sa[-1]) >= 3:
        last = sa[-1]
        shown = names.surname_shown(a, last)
        if (len(sa) >= 2 and len(sb) >= 2 and sa[-2] != sb[-2]
                and len(sa[-2]) >= 3 and len(sb[-2]) >= 3
                and sa[-2] not in sb and sb[-2] not in sa):
            # Both carry compound surnames with different middle surnames (e.g. [Mother, Father]):
            # ambiguous between parent–child, cousins and married couple; only strong household cues tip it.
            both_compound = True
            why_both = f"compartilham o último sobrenome ({shown}) com sobrenomes do meio diferentes"
            code_both = {"code": "sobrenome_casado_duplo", "surname": shown}
            if ga and gb and ga != gb:
                out.append(("sobrenome_casado_duplo", "conjuge", 0.25, why_both, code_both))
            elif not (ga and gb):
                out.append(("sobrenome_casado_duplo", "conjuge", 0.15, why_both, code_both))
        else:
            for x, y, fx, fy, gx, gy in ((sa, sb, fa, fb, ga, gb), (sb, sa, fb, fa, gb, ga)):
                if len(x) >= 2 and x[-2] not in y and len(x[-2]) >= 3:
                    if gx and gy and gx != gy:
                        married = True
                        out.append(("sobrenome_casado", "conjuge", 0.55, f"{fx} usa o sobrenome de {fy} ({shown})",
                                    {"code": "sobrenome_casado", "who": fx, "other": fy, "surname": shown}))
                    elif not (gx and gy):
                        married = True
                        out.append(("sobrenome_casado_incerto", "conjuge", 0.35, f"{fx} usa o sobrenome de {fy} ({shown})",
                                    {"code": "sobrenome_casado_incerto", "who": fx, "other": fy, "surname": shown}))
                    break
        holders = names.last_n[last]
        if married:
            out.append(("sobrenome", "familia", 0.15, f"mesmo sobrenome ({shown})",
                        {"code": "sobrenome", "surname": shown}))
        elif holders <= RARE_SURNAME:
            out.append(("sobrenome_raro", "familia", 0.45, f"mesmo sobrenome, raro ({shown})",
                        {"code": "sobrenome_raro", "surname": shown}))
        elif holders <= COMMON_SURNAME:
            out.append(("sobrenome", "familia", 0.3, f"mesmo sobrenome ({shown})",
                        {"code": "sobrenome", "surname": shown}))
        else:
            out.append(("sobrenome_comum", "familia", 0.1, f"mesmo sobrenome, muito comum ({shown})",
                        {"code": "sobrenome_comum", "surname": shown}))
    elif sa and sb:
        for x, y, fx, who in ((sa, sb, fa, b), (sb, sa, fb, a)):
            if y[-1] in x[:-1] and len(y[-1]) >= 3:
                shown = names.surname_shown(who, y[-1])
                code = {"code": "carrega_sobrenome", "who": fx, "surname": shown}
                out.append(("carrega_sobrenome", "familia", 0.35, f"{fx} carrega o sobrenome {shown}", code))
                out.append(("carrega_sobrenome", "conjuge", 0.1, f"{fx} carrega o sobrenome {shown}", code))
                break
    household_couple = ((k >= PAIR_ONLY_MIN and not common)
                        or any(w == "email" and h <= SHARED_FAMILY_MAX for w, h in info["shared"])
                        or bool(other and other[0]["n"] == 2))
    if married and (family or info["shared"] or (other and other[0]["n"] == 2)):
        out.append(("casal_composto", "conjuge", 0.5, "", None))   # the reasons are the pieces it joins
    elif both_compound and ga and gb and ga != gb and household_couple:
        out.append(("casal_composto", "conjuge", 0.5, "", None))

    # A card in the owner's address book that names the other.
    for holder, word, rel in info["named"]:
        about, other_p = (fa, fb) if holder == a else (fb, fa)
        why = f"a ficha de {about} na sua agenda diz “{word}” de {other_p}"
        if rel in KIN and rel != "conjuge":
            key = f"ficha_{category(rel)}"
            code = {"code": key, "who": about, "word": word, "other": other_p, "relation": rel}
            out.append((key, f"{rel}>{holder}", 0.85, why, code))
            out.append((key, "familia", 0.85, why, code))
        else:
            key = f"ficha_{rel}"
            code = {"code": key, "who": about, "word": word, "other": other_p, "relation": rel}
            out.append((key, rel, 0.85 if rel == "conjuge" else 0.65, why, code))

    # Precise kinship. Siblings carry the same two surnames; a married name only the partner's.
    if not married and len(sa) >= 2 and len(sb) >= 2 and sa[-2:] == sb[-2:] and min(map(len, sa[-2:])) >= 3:
        shown = " ".join(names.surname_shown(a, t) for t in sa[-2:])
        out.append(("mesmos_sobrenomes", f"irmao_a>{b}", 0.45, f"os mesmos dois sobrenomes ({shown})",
                    {"code": "mesmos_sobrenomes", "surnames": shown}))
    # Two of the owner's relatives, by his own words (his address-book names, his notes): his mother and
    # his sister -> mother and daughter.
    kin = ctx.get("owner_kin", {})
    if a in kin and b in kin:
        (ca, ga_), (cb, gb_) = kin[a], kin[b]
        derived = DERIVE.get((ca, cb))
        if derived:
            cat, p = derived
            ka, kb = kin_key(ca, ga_ or ga), kin_key(cb, gb_ or gb)
            why = f"você chama {fa} de {LABEL[ka]} e {fb} de {LABEL[kb]}"
            code = {"code": "dono_parentesco", "who_a": fa, "rel_a": ka, "who_b": fb, "rel_b": kb}
            if cat == "conjuge":
                out.append(("dono_parentesco", "conjuge", p, why, code))
            else:
                out.append(("dono_parentesco", f"{kin_key(cat, gb_ or gb)}>{b}", p, why, code))
                out.append(("dono_parentesco", "familia", p, why, code))

    # The owner's own roles for each of them.
    ra, rb = roles.get(a, set()), roles.get(b, set())
    together = bool(info["groups"] or info["threads"] or common or set(oa) & set(ob))
    if "familia" in ra and "familia" in rb:
        out.append(("dono_familia", "familia", 0.5, "os dois são da sua família", {"code": "dono_familia"}))
    if ra & WORK_ROLES and rb & WORK_ROLES and (info["threads"] or common or set(oa) & set(ob)):
        out.append(("dono_trabalho", "colega", 0.35, "os dois trabalharam com você", {"code": "dono_trabalho"}))
    if "academico" in ra and "academico" in rb and together:
        out.append(("dono_academico", "colega", 0.3, "os dois são da sua vida acadêmica", {"code": "dono_academico"}))
    if "amigo" in ra and "amigo" in rb and (info["groups"] or info["threads"]):
        out.append(("dono_amigos", "amigos", 0.4, "os dois são seus amigos", {"code": "dono_amigos"}))
    if info["threads"] and ((ra & WORK_ROLES and "negocios" in rb) or (rb & WORK_ROLES and "negocios" in ra)):
        out.append(("dono_trabalho_negocios", "negocios", 0.35,
                    "um trabalhou com você e o outro foi cliente ou parceiro, nas mesmas conversas",
                    {"code": "dono_trabalho_negocios"}))
    if info["threads"] >= 2 and da and db_ and not common:
        d1, d2 = sorted(da)[0], sorted(db_)[0]
        out.append(("empresas_diferentes", "negocios", 0.3,
                    f"de empresas diferentes ({d1}, {d2}) nas mesmas conversas de e-mail",
                    {"code": "empresas_diferentes", "domain_a": d1, "domain_b": d2}))
    return out


def pieces(a: int, b: int, info: dict, ctx: dict) -> list[tuple[str, str, float, str]]:
    """The evidence for one pair: [(key, relation, p, reason in Portuguese)]."""
    return [(k, r, p, w) for k, r, p, w, _ in _pieces_structured(a, b, info, ctx)]


def _norm_rel(rel: str) -> str:
    """A piece's relation without its holder ('irma>12' -> 'irma')."""
    return rel.split(">", 1)[0]


def _combine_structured(found: list[tuple], learned: dict | None = None) -> dict[str, tuple[float, str, list[dict]]]:
    """relation -> (p, reason, reason_codes): noisy-OR with structured reason codes alongside the
    Portuguese reason string (top 3 pieces with non-empty reasons, deduplicated by text)."""
    by: dict[str, list[tuple[float, str, dict | None]]] = defaultdict(list)
    for item in found:
        key, rel, p, why = item[:4]
        spec = item[4] if len(item) > 4 else ({"code": key} if why else None)
        cat = category(_norm_rel(rel))
        if learned and (key, cat) in learned:
            yes, no = learned[(key, cat)]
            p = (p * PRIOR_WEIGHT + yes) / (PRIOR_WEIGHT + yes + no)
        by[rel].append((p, why, spec))
    out = {}
    for rel, items in by.items():
        q = 1.0
        for p, _, _ in items:
            q *= 1 - p
        p = min(1 - q, MG_CAP if rel == "mesmo_grupo" else P_MAX)
        top = [(why, spec) for _, why, spec in sorted(items, key=lambda x: -x[0]) if why][:3]
        seen_why: set[str] = set()
        whys, specs = [], []
        for why, spec in top:
            if why not in seen_why:
                seen_why.add(why)
                whys.append(why)
                if spec is not None:
                    specs.append(spec)
        out[rel] = (round(p, 4), _join(whys), specs)
    return out


def combine(found: list[tuple[str, str, float, str]], learned: dict | None = None) -> dict[str, tuple[float, str]]:
    """relation -> (p, reason): the pieces of each type as a noisy-OR, each piece's p first moved
    by the owner's answers (`learned`: (key, category) -> (yes, no), see learn). A kinship
    relation is '<word>><holder pid>'."""
    return {rel: (p, reason) for rel, (p, reason, _) in _combine_structured(found, learned).items()}


def learn(found: dict[tuple[int, int], list], answers: dict[tuple[int, int], str]) -> tuple[dict, int]:
    """What the owner's answers say of each kind of piece: (key, category) -> (yes, no), over the
    pairs he answered that had it; combine then moves the piece's p to (p·K + yes) / (K + yes + no).
    A precise kinship answer says yes to the generic "familia" too (`conjuge` apart: it has its own
    type). Co-membership is a fact, not a guess: never moved. -> (counts, answers used)."""
    counts: dict[tuple[str, str], list] = defaultdict(lambda: [0, 0])
    used = 0
    for pair, said in answers.items():
        if pair not in found:
            continue
        used += 1
        said_cat = category(said)
        family = said == "familia" or (said in KIN and said != "conjuge")
        for key, cat in {(k, category(_norm_rel(r))) for k, r, _, _ in found[pair]}:
            if cat != "mesmo_grupo":
                counts[(key, cat)][0 if cat == said_cat or (cat == "familia" and family) else 1] += 1
    return {k: tuple(v) for k, v in counts.items()}, used


# --- the owner's word ----------------------------------------------------------------------------

def _canon_word(rel: str, holder, pair: tuple[int, int]) -> tuple:
    """Canonical representation of an owner's word on `pair`, so equivalent words from opposite
    sides (e.g. ('pai', B) and ('filha', A)) compare equal and never trigger a merge conflict."""
    if rel in KIN:
        f = _fact(rel, holder, pair)
        if f is not None:
            return f
        if KIN[rel][0] == "parente":
            return ("parente", None)
        return (rel, holder)
    return (rel, None)


def owner_words(con, pids: set[int] | None = None) -> dict[tuple[int, int], dict]:
    """(person, person) -> {"relation", "holder" (the person a kinship word describes, or None),
    "at", "conflict": [{"relation", "holder"}, ...]}. His words sit on identities, so after a
    join two words he gave the two profiles can meet on one pair: the newest wins and the older
    different ones are the conflict; a split gives each word back to its profile. A word
    between two identities that are now one person is kept, unused, until a split."""
    ensure_schema(con)
    sql = ("SELECT x.person_id, y.person_id, o.relation, o.created_at, o.holder, o.ident_a, o.ident_b, o.rowid"
           " FROM owner_relations o JOIN person_identities x ON x.identity_id = o.ident_a"
           f" JOIN people px ON px.id = x.person_id AND {kinds.person_only('px')}"
           " JOIN person_identities y ON y.identity_id = o.ident_b"
           f" JOIN people py ON py.id = y.person_id AND {kinds.person_only('py')}"
           " WHERE x.person_id != y.person_id")
    args: tuple = ()
    if pids is not None:
        sql += " AND (x.person_id IN (SELECT value FROM json_each(?)) OR y.person_id IN (SELECT value FROM json_each(?)))"
        packed = json.dumps(sorted(pids))
        args = (packed, packed)
    by: dict[tuple[int, int], list] = defaultdict(list)
    for x, y, rel, at, holder, ia, ib, rowid in con.execute(sql, args):
        who = x if holder == ia else y if holder == ib else None
        by[_pair(x, y)].append((at or 0, rowid, rel, who if rel in KIN else None))
    out = {}
    for key, words in by.items():
        words.sort()
        _, _, rel, who = words[-1]
        seen, conflict = {_canon_word(rel, who, key)}, []
        for _, _, r, w in reversed(words[:-1]):
            canon = _canon_word(r, w, key)
            if canon not in seen:
                seen.add(canon)
                conflict.append({"relation": r, "holder": w})
        out[key] = {"relation": rel, "holder": who, "at": words[-1][0], "conflict": conflict}
    return out


def set_owner(con, a: int, b: int, relation: str | None, now: int | None = None) -> None:
    """The owner's word: person `b` is `relation` of person `a` ("b é pai de a"); None takes his
    word on the pair back. Written on each one's own anchor (tags.own_anchor), and over every
    earlier word he gave between their identities (a join may have brought several), so a later
    split leaves both profiles with his newest word; a kinship word keeps, as `holder`, the
    identity of the person it describes."""
    ensure_schema(con)
    if relation is not None and relation not in ACCEPTED:
        raise ValueError(f"relação deve ser uma de {', '.join(OWNER_CHOICES)}")
    if a == b:
        raise ValueError("é a mesma pessoa")
    ids_a = [r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (a,))]
    ids_b = [r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (b,))]
    if not ids_a or not ids_b:
        raise ValueError("pessoa sem identidades")
    pa, pb = json.dumps(ids_a), json.dumps(ids_b)
    between = ("(ident_a IN (SELECT value FROM json_each(?)) AND ident_b IN (SELECT value FROM json_each(?)))"
               " OR (ident_a IN (SELECT value FROM json_each(?)) AND ident_b IN (SELECT value FROM json_each(?)))")
    if relation is None:
        con.execute(f"DELETE FROM owner_relations WHERE {between}", (pa, pb, pb, pa))
        con.commit()
        return
    x, y = tags.own_anchor(con, a), tags.own_anchor(con, b)
    if x == y:
        raise ValueError("as duas pessoas dividem a mesma identidade: separe antes")
    now = int(now if now is not None else time.time())
    of_b = set(ids_b)
    for ia, ib in con.execute(f"SELECT ident_a, ident_b FROM owner_relations WHERE {between}", (pa, pb, pb, pa)).fetchall():
        con.execute("UPDATE owner_relations SET relation = ?, created_at = ?, holder = ? WHERE ident_a = ? AND ident_b = ?",
                    (relation, now, (ib if ib in of_b else ia) if relation in KIN else None, ia, ib))
    con.execute("INSERT OR REPLACE INTO owner_relations(ident_a, ident_b, relation, created_at, holder) VALUES (?, ?, ?, ?, ?)",
                (min(x, y), max(x, y), relation, now, y if relation in KIN else None))
    con.commit()


def owner_spouses(con) -> set[int]:
    """People the owner said are his partner today (romance, 'atual')."""
    if not _has(con, "profile_overrides"):
        return set()
    pids = {r[0] for r in con.execute(
        "SELECT DISTINCT pi.person_id FROM profile_overrides o JOIN person_identities pi ON pi.identity_id = o.anchor"
        " WHERE o.roles LIKE '%romance%' OR o.roles LIKE '%conjuge_ou_namoro%'"
        " OR o.relation IN ('romance', 'conjuge_ou_namoro')")}
    return {pid for pid in pids if ((tags.owner_said(con, pid) or {}).get("roles") or {}).get("romance") == "atual"}


def owner_vocabulary() -> tuple[dict, frozenset, frozenset]:
    """The owner's words for his relatives ({word or phrase: (category, gender)}: "mae", "tia",
    "sister in law"), for "my" ("minha"), and those of his words that name a relative in an
    address-book entry only on their own ("son": "Son Nguyen" is a name), in his language (setting
    `language`; one the lexicon has no such words for: his archive's languages)."""
    langs = lexicon.langs("owner", key="kin.owner")
    return (lexicon.mapping("kin.owner", langs, owner=True),
            lexicon.words("kin.owner_possessive", langs, owner=True),
            lexicon.flagged("kin.owner", "alone", langs, owner=True))


_KIN_ARTICLES = frozenset({"la", "los", "las"})


def _kin_connectors() -> frozenset:
    """Genitive prepositions after a kin word saying it is someone else's relative ('Mother of John',
    'Madre dello sposo', 'Mãe do João'): kin connectors minus bare articles."""
    langs = lexicon.langs("archive") + lexicon.langs("owner", key="kin.owner")
    return lexicon.words("kin.connector", langs) - _KIN_ARTICLES


def _kin_word(text: str | None, note: bool = False,
              vocabulary: tuple | None = None) -> tuple[str, str | None] | None:
    kin, mine, *rest = vocabulary or owner_vocabulary()
    alone = rest[0] if rest else frozenset()
    words = norm_name(text or "").split()
    if not words:
        return None
    skip = _kin_connectors()
    after = lambda i: words[i] if i < len(words) else ""  # noqa: E731
    longest = max((key.count(" ") + 1 for key in kin), default=1)

    def phrase(i: int) -> tuple[int, tuple | None]:
        """The owner's kin word or phrase starting at word i, the longest first -> (its words, kin)."""
        for n in range(min(longest, len(words) - i), 0, -1):
            if (found := kin.get(" ".join(words[i:i + n]))) is not None:
                return n, found
        return 0, None

    if note:
        for i, w in enumerate(words[:-1]):
            if w in mine:
                n, found = phrase(i + 1)
                if found and after(i + 1 + n) not in skip:
                    return found
    n, found = phrase(0)
    # A phrase ("sister in law") counts as one word of the at most 3 of an address-book name.
    if found and after(n) not in skip and (note or len(words) - n + 1 <= 3):
        if not note:
            if n == 1 and words[0] in alone and len(words) > 1:
                return None                 # "Son Nguyen", "Mother Teresa": a name or a title
            from .orgs import business_name

            # "Vovó 7 Pastéis", "Tio Zeca Lanches": a business saved under a kin-like name.
            if any(ch.isdigit() for ch in text or "") or business_name(text):
                return None
        return found
    return None


def owner_kin(con) -> dict[int, tuple[str, str | None]]:
    """How the owner's relatives relate to him, in his own words: person -> (category, gender).
    An address-book entry named "Mãe" or "Tia Rosa"; his note starting "Irmã mais nova" or
    saying "minha cunhada" (his note wins); his partner today (romance) is his spouse (`conjuge`)."""
    out: dict[int, tuple[str, str | None]] = {}
    from . import kinds

    vocabulary = owner_vocabulary()
    not_people = kinds.organisations(con) if _has(con, "people") else set()   # a shop is nobody's brother
    if _has(con, "cards") and _has(con, "person_cards"):
        for pid, name, nick in con.execute("SELECT pc.person_id, k.name, k.nickname FROM person_cards pc"
                                           " JOIN cards k ON k.id = pc.card_id WHERE k.origin = 'agenda'"):
            found = (_kin_word(name, vocabulary=vocabulary) or _kin_word(nick, vocabulary=vocabulary)) \
                if pid not in not_people else None
            if found:
                out.setdefault(pid, found)
    if _has(con, "profile_overrides"):
        for pid, note in con.execute("SELECT pi.person_id, o.note FROM profile_overrides o JOIN person_identities pi"
                                     " ON pi.identity_id = o.anchor WHERE o.note IS NOT NULL AND o.note != ''"):
            found = _kin_word(note, note=True, vocabulary=vocabulary)
            if found:
                out[pid] = found
    for pid in owner_spouses(con):
        out[pid] = ("conjuge", out.get(pid, (None, None))[1])
    return out


# --- the effective relation ------------------------------------------------------------------------

def band(p: float) -> str | None:
    return "provável" if p >= SURE else "talvez" if p >= SHOW else None


def _genders(con, pids) -> dict[int, str | None]:
    return {pid: (gender(t[0]) if (t := _tokens(name)) else None) for pid, name in con.execute(
        "SELECT id, name FROM people WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(set(pids))),))}


def _parent_slot(pair, rel, holder, genders) -> tuple[int, str | None] | None:
    """(child, gender of the parent) when `rel` says one of the pair is the other's parent."""
    if rel not in KIN or KIN[rel][0] not in ("genitor", "filho") or holder not in pair:
        return None
    other = pair[1] if holder == pair[0] else pair[0]
    if KIN[rel][0] == "genitor":
        return other, KIN[rel][1] or genders.get(holder)
    return holder, genders.get(other)


class Constraints:
    """What the owner's own words rule out elsewhere: once he says who someone's spouse (`conjuge`) is (or
    that a person is his own partner), no other spouse is guessed for them; once he names
    someone's father or mother (or two parents), no other parent is guessed for that slot. Only
    his words: a guess never rules out another."""

    def __init__(self, con, said: dict | None = None):
        said = owner_words(con) if said is None else said
        self.married = set(owner_spouses(con))
        self.parents: set[tuple[int, str]] = set()
        self.parents_of: dict[int, set[int]] = defaultdict(set)
        genders = _genders(con, {p for k in said for p in k})
        for pair, w in said.items():
            if w["relation"] == "conjuge":
                self.married |= set(pair)
            slot = _parent_slot(pair, w["relation"], w["holder"], genders)
            if slot:
                child, g = slot
                parent = pair[1] if child == pair[0] else pair[0]
                self.parents_of[child].add(parent)
                if g:
                    self.parents.add(slot)

    def blocks(self, pair, rel: str, holder, genders) -> bool:
        if rel == "conjuge":
            return pair[0] in self.married or pair[1] in self.married
        slot = _parent_slot(pair, rel, holder, genders)
        if slot is None:
            return False
        child, g = slot
        parent = pair[1] if child == pair[0] else pair[0]
        others = self.parents_of.get(child, set()) - {parent}
        if len(others) >= 2:
            return True
        return (child, g) in self.parents if g else {(child, "m"), (child, "f")} <= self.parents


def _describe(rel: str, holder, viewer: int, other: int, genders) -> tuple[str, str]:
    """(the other's relation to the viewer, the viewer's to the other): "pai" held by the other
    reads "pai" in the viewer's list and "filho"/"filha"/"filho(a)" for the viewer."""
    if rel not in KIN or KIN[rel][0] in ("conjuge", "parente"):
        return rel, rel
    cat, g = KIN[rel][0], KIN[rel][1]
    inverse = INVERSE[cat]
    if holder == viewer:                       # a neutral word ("ex-cônjuge") gets the gender the name tells
        return kin_key(inverse, genders.get(other)), kin_key(cat, g or genders.get(viewer))
    return kin_key(cat, g or genders.get(other)), kin_key(inverse, genders.get(viewer))


MAX_SUGGEST = 5


def _decode_reason_codes(raw: str | None) -> list[dict]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except ValueError:
        return []


def _suggest(ranked: list, view, g_other: str | None) -> list[dict]:
    """The one-click choices for a pair, likeliest first: the relations the evidence points to
    (precise words, as the viewer's page reads the other), then, when the evidence says family,
    the commonest kinship words in the other's gender ("cônjuge", "irmã", "mãe", "filha", "prima"), else
    the commonest other ties ("amigos", "colega", "negócios")."""
    out: dict[str, str] = {}
    family = False
    for (rel, holder), (p, *_) in ranked:
        family = family or (p >= 0.3 and edge_type(rel) in ("familia", "conjuge"))
        if p >= MIN_STORE and rel != "familia":
            v = view(rel, holder)
            out.setdefault(v["relation"], v["label"])
    pads = (["conjuge", kin_key("irmao", g_other), kin_key("genitor", g_other), kin_key("filho", g_other),
             kin_key("primo", g_other)] if family else ["amigos", "colega", "negocios"])
    for rel in pads:
        if len(out) >= MAX_SUGGEST or (not family and len(out) >= 3):
            break
        out.setdefault(rel, LABEL[rel])
    return [{"relation": r, "label": label} for r, label in list(out.items())[:MAX_SUGGEST]]


def _view_for(viewer: int, other: int, genders: dict):
    """-> view(relation, holder): how `other` relates to `viewer`, as the viewer's page says it."""
    def view(rel, holder):
        mine, theirs = _describe(rel, holder, viewer, other, genders)
        return {"relation": mine, "label": LABEL.get(mine, mine), "self_relation": theirs,
                "self_label": LABEL.get(theirs, theirs), "type": edge_type(rel)}
    return view


def _likeliest(rows: list[tuple], pair: tuple[int, int], genders: dict, cons: Constraints | None,
               min_show: float) -> tuple[list[tuple], tuple | None]:
    """-> (every precise relation of the pair, likeliest first: [((relation, holder), (p, source,
    reason, reason_codes))], the one to show or None when nothing reaches `min_show`): the
    model's answer per relation over the rules'; a precise kinship ("irmã") over the generic
    "família" when it is nearly as likely."""
    best: dict[tuple, tuple[float, str, str, list[dict]]] = {}
    for row in rows:
        rel, p, source, reason, holder = row[:5]
        rcodes = row[5] if len(row) > 5 else []
        if not is_specific(rel) or (cons and cons.blocks(pair, rel, holder, genders)):
            continue
        k = (rel, holder if rel in KIN else None)
        if k not in best or SOURCE_RANK.get(source, 0) > SOURCE_RANK.get(best[k][1], 0):
            best[k] = (p, source, reason or "", rcodes)
    ranked = sorted(best.items(), key=lambda kv: (-kv[1][0], kv[0][0] == "familia", kv[0][0]))
    if not ranked:
        return ranked, None
    top = ranked[0]
    if top[0][0] == "familia":
        top = next((kv for kv in ranked if kv[0][0] in KIN and kv[0][0] != "conjuge"
                    and kv[1][0] >= SHOW and kv[1][0] >= top[1][0] - 0.15), top)
    return ranked, top if top[1][0] >= min_show else None


def _effective(rows: list[tuple], said: dict | None, viewer: int, other: int, genders: dict,
               cons: Constraints | None = None, min_show: float = SHOW) -> dict | None:
    """One pair's relation, as the viewer's page shows the other person: the owner's word, else
    the likeliest from `min_show` (see _likeliest). `rows`: (relation, p, source, reason,
    holder[, reason_codes]). None when nothing is likely enough."""
    ranked, top = _likeliest(rows, _pair(viewer, other), genders, cons, min_show)

    view = _view_for(viewer, other, genders)

    others = []
    for (rel, holder), (p, *_) in ranked:
        if p >= 0.3:
            v = view(rel, holder)
            others.append({"relation": v["relation"], "label": v["label"], "p": round(p, 3)})
    suggest = _suggest(ranked, view, genders.get(other))
    if said:
        v = view(said["relation"], said["holder"])
        old_views = [view(c["relation"], c["holder"]) for c in said["conflict"]]
        old = [ov["label"] for ov in old_views]
        notes = [f"você marcou {' e '.join(old)} antes e {v['label']} depois"] if old else []
        ccodes = [{"code": "merge_conflict", "old": [ov["relation"] for ov in old_views], "current": v["relation"]}] if old_views else []
        if said["relation"] not in ("nenhuma", "parente", "familia"):
            for (rel, holder), (p, source, reason, rcodes) in ranked:   # logic that says otherwise: shown, not applied
                if source == DEDUCED and view(rel, holder)["relation"] != v["relation"]:
                    logic_view = view(rel, holder)
                    notes.append(f"pela lógica seria {logic_view['label']} ({reason})")
                    ccodes.append({"code": "logic_conflict", "relation": logic_view["relation"],
                                   "reason_codes": rcodes, "reason": reason})
                    break
        conflict = "; ".join(notes) or None
        return {**v, "p": 1.0, "band": "dono", "source": "dono", "reason": "você disse",
                "reason_codes": [{"code": "dono"}], "conflict": conflict,
                "conflict_codes": ccodes,
                "others": [o for o in others if o["relation"] != v["relation"]], "suggest": suggest,
                "_kind": said["relation"], "_holder": said["holder"]}
    if top is None:
        return None
    (rel, holder), (p, source, reason, rcodes) = top
    v = view(rel, holder)
    if rel == "familia":
        v["label"] = ASK_KIN
    return {**v, "p": round(p, 3), "band": band(p), "source": source, "reason": reason, "reason_codes": rcodes,
            "conflict": None, "ask_kin": rel == "familia",
            "others": [o for o in others if o["relation"] != v["relation"]], "suggest": suggest,
            "_kind": rel, "_holder": holder}


def public(e: dict | None) -> dict | None:
    """An effective relation for the page: the build-local ids out."""
    return {k: v for k, v in e.items() if not k.startswith("_")} if e else e


def _pid_of(con, uids) -> dict[str, int]:
    return dict(con.execute(
        f"SELECT p.uid, p.id FROM people p WHERE {kinds.PERSON_ONLY}"
        " AND p.uid IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(set(uids))),)))


def _uid_of(con, pids) -> dict[int, str]:
    return dict(con.execute(
        f"SELECT p.id, p.uid FROM people p WHERE {kinds.PERSON_ONLY}"
        " AND p.id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(set(pids))),)))


def _uids(con) -> dict[int, str]:
    return dict(con.execute("SELECT id, uid FROM people"))


def _rows_by_pair(con, pids: set[int] | None = None, only_with: int | None = None, source: str | None = None,
                  codes: bool = True) -> dict[tuple[int, int], list]:
    """(pid, pid) -> [(relation, p, source, reason, holder pid, reason_codes)]: the rows of one
    person (`only_with`), of pairs within `pids`, of pairs with a row from `source`, or of
    everyone. Without `codes` the reason codes come empty: reading them takes most of the time."""
    ensure_schema(con)
    sql = "SELECT uid_a, uid_b, relation, p, source, reason, holder_uid, reason_codes FROM person_relations"
    if only_with is not None:
        uid = _uid_of(con, [only_with]).get(only_with)
        rows = con.execute(sql + " WHERE uid_a = ? UNION ALL " + sql + " WHERE uid_b = ?", (uid, uid)).fetchall()
    elif pids is not None:
        packed = json.dumps(sorted(_uid_of(con, pids).values()))
        rows = con.execute(sql + " WHERE uid_a IN (SELECT value FROM json_each(?)) AND uid_b IN"
                           " (SELECT value FROM json_each(?))", (packed, packed)).fetchall()
    elif source is not None:
        rows = con.execute(sql + " WHERE (uid_a, uid_b) IN (SELECT uid_a, uid_b FROM person_relations WHERE source = ?)"
                           " ORDER BY rowid", (source,)).fetchall()
    else:
        rows = con.execute(sql).fetchall()
    pid_of = _pid_of(con, [u for r in rows for u in r[:2]]) if rows else {}
    out: dict[tuple[int, int], list] = defaultdict(list)
    for ua, ub, rel, p, origin, reason, holder, rcodes in rows:
        a, b = pid_of.get(ua), pid_of.get(ub)
        if a is None or b is None or a == b:
            continue
        out[_pair(a, b)].append((rel, p, origin, reason, pid_of.get(holder) if holder else None,
                                 _decode_reason_codes(rcodes) if codes else []))
    return out


def for_person(con, pid: int, others: list[int] | None = None, limit: int = 8) -> dict:
    """The relations of one person, for the dossier: {"available", "by_pid": {other: effective,
    as this person's page shows the other}, "of": [the owner's words and the likely ones (SURE),
    with the other's uid and name and `phrase`, this person's own relation to them ("filha de")]}.
    `others` (the people in common): each gets its effective relation or None."""
    rows = _rows_by_pair(con, only_with=pid)
    said_all = owner_words(con)
    said = {k: v for k, v in said_all.items() if pid in k}
    cons = Constraints(con, said_all)
    genders = _genders(con, {p for k in set(rows) | set(said) for p in k} | {pid})
    by_pid: dict[int, dict | None] = {}
    for key in set(rows) | set(said):
        other = key[1] if key[0] == pid else key[0]
        by_pid[other] = public(_effective(rows.get(key, []), said.get(key), pid, other, genders, cons))
    for other in others or []:
        by_pid.setdefault(other, None)
    me = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}   # his own tie: in "Quem é para você"
    notable = [(o, e) for o, e in by_pid.items() if e and e["relation"] != "nenhuma" and not e.get("ask_kin")
               and o not in me and (e["band"] == "dono" or e["p"] >= SURE)]
    notable.sort(key=lambda oe: (oe[1]["band"] != "dono", -oe[1]["p"], oe[1]["relation"]))
    notable = notable[:limit]
    people = {pid_: (uid, name) for pid_, uid, name in con.execute(
        f"SELECT p.id, p.uid, p.name FROM people p WHERE {kinds.PERSON_ONLY}"
        " AND p.id IN (SELECT value FROM json_each(?))",
        (json.dumps([o for o, _ in notable]),))} if notable else {}
    phrase = lambda e: PHRASE.get(e["self_relation"]) or f"{e['self_label']} de"  # noqa: E731
    return {"available": True, "by_pid": by_pid,
            "of": [{"uid": people[o][0], "name": people[o][1] or "", "phrase": phrase(e), **e}
                   for o, e in notable if o in people]}


def pair_view(con, a: int, b: int) -> dict | None:
    """How `b` relates to `a`, as a's page shows it (for a page that just saved the owner's word)."""
    key = _pair(a, b)
    rows = _rows_by_pair(con, {a, b}).get(key, [])
    said_all = owner_words(con)
    return public(_effective(rows, said_all.get(key), a, b, _genders(con, {a, b}), Constraints(con, said_all)))


def _all_edges(con, min_p: float) -> list[tuple]:
    """(a, b, type, p, weight, precise relation, holder) for every pair, a < b."""
    if not _has(con, "person_relations"):
        return []
    rows = _rows_by_pair(con, codes=False)
    said = owner_words(con)
    cons = Constraints(con, said)
    genders = _genders(con, {p for k in set(rows) | set(said) for p in k})
    me = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    out = []
    for key in set(rows) | set(said):
        a, b = key
        if a in me or b in me:                     # the owner is the centre, not a node of the graph
            continue
        if key in said:
            w = said[key]
            if w["relation"] != "nenhuma":
                t = edge_type(w["relation"])
                out.append((a, b, t, 1.0, TYPE_WEIGHT[t], w["relation"], w["holder"]))
            continue
        _, top = _likeliest(rows[key], key, genders, cons, min_p)
        if top:
            (rel, holder), (p, *_) = top
            t, p = edge_type(rel), round(p, 3)
            out.append((a, b, t, p, round(p * TYPE_WEIGHT[t], 4), rel, holder))
            continue
        group = max((r[1] for r in rows[key] if r[0] == "mesmo_grupo"), default=0)
        if group >= min_p:
            out.append((a, b, "mesmo_grupo", round(group, 4), round(group * TYPE_WEIGHT["mesmo_grupo"], 4),
                        "mesmo_grupo", None))
    return sorted(out)


def edges(con, min_p: float = SHOW) -> list[tuple[int, int, str, float, float]]:
    """Person–person edges for graphs and circles, on this build's people.id:
    [(person_a, person_b, type, p, weight)], person_a < person_b, one edge per pair. `type` is
    conjuge | familia (any other kinship) | colega | negocios | amigos | mesmo_grupo. The owner's
    word first (p = 1; 'nenhuma' removes the pair), else the most likely relation with
    p >= min_p (the model's answer over the rules'; guesses his words rule out are dropped:
    see Constraints). mesmo_grupo (capped at MG_CAP) appears only with min_p <= MG_CAP and when
    nothing more specific reaches min_p. weight = p × TYPE_WEIGHT[type]. [] when relations were
    never built. graph() has the precise kinship and who holds it."""
    return [e[:5] for e in _all_edges(con, min_p)]


def _closeness(con) -> dict[int, tuple[float, float, float]]:
    """person -> (rank score MAX(today, 0.6 × peak), today, peak) for people (not organisations)."""
    if not _has(con, "closeness"):
        return {}
    return {pid: (max(t or 0, (p or 0) * 0.6), t or 0, p or 0)
            for pid, t, p in con.execute(
                f"SELECT c.person_id, c.today, c.peak FROM closeness c"
                f" JOIN people p ON p.id = c.person_id WHERE {kinds.PERSON_ONLY}")}


def graph(con, min_p: float = SHOW, limit: int = 300) -> dict:
    """Nodes (the `limit` closest people with an edge) and edges among them, by uid. Each edge:
    its type, the precise relation (`kind`, a KIN word for kinship) and, for kinship, `holder`,
    the uid of the person the word describes ("holder é <kind> do outro")."""
    from .closeness import circle

    found = _all_edges(con, min_p)
    close = _closeness(con)
    in_edges = {p for e in found for p in e[:2]}
    nodes = sorted(in_edges, key=lambda p: -close.get(p, (0, 0, 0))[0])[:limit]
    keep = set(nodes)
    rows = {pid: (uid, name) for pid, uid, name in con.execute(
        f"SELECT p.id, p.uid, p.name FROM people p WHERE {kinds.PERSON_ONLY}"
        " AND p.id IN (SELECT value FROM json_each(?))", (json.dumps(nodes),))}
    said = owner_words(con, keep) if keep else {}
    return {
        "nodes": [{"uid": rows[p][0], "name": rows[p][1] or "", "today": close.get(p, (0, None, None))[1],
                   "peak": close.get(p, (0, None, None))[2],
                   "circle": circle(*close[p][1:]) if p in close else None} for p in nodes if p in rows],
        "edges": [{"a": rows[a][0], "b": rows[b][0], "relation": t, "kind": kind, "label": LABEL.get(kind, kind),
                   "holder": rows[h][0] if h in rows else None, "p": p, "weight": w,
                   "source": "dono" if (a, b) in said else "inferido"}
                  for a, b, t, p, w, kind, h in found if a in keep and b in keep and a in rows and b in rows],
        "min_p": min_p,
    }


# --- 5. kinship by logic ----------------------------------------------------------------------------
#
# From the owner's words (and, weaker, his address-book names for his relatives and the confident
# guesses), what follows by logic: his mother-in-law and his spouse Ana -> the mother-in-law is Ana's
# mother. Deterministic rules over a few kinds of facts; each deduction keeps the premises it
# came from, in Portuguese. A deduction never overrides his word: where it disagrees, it is shown
# next to his word ("pela lógica seria…"), never applied, and never used to deduce further.

DEDUCE_P = 0.95        # one step of logic from premises that are all his word
LIKELY_P = 0.8         # a likely step: two people with one parent known in common are siblings
MARRIAGE_P = 0.85      # an uncle or aunt by marriage
GUESS_FACTOR = 0.8     # a premise that is a guess (p >= SURE, rules or model) counts less
AGENDA_P = 0.9         # his address book's or note's word for his own relative ("Mãe", "minha cunhada")

# Kinship categories as facts: (kind, a, b). Directed kinds read "a is <kind> of b" (a holds the
# word: parent(a, b) = a is b's father or mother); symmetric kinds keep a < b.
FACT_OF_CAT = {"genitor": ("parent", True), "filho": ("parent", False), "avo": ("grand", True),
               "neto": ("grand", False), "tio": ("uncle", True), "sobrinho": ("uncle", False),
               "sogro": ("inlaw", True), "genro": ("inlaw", False), "padrasto": ("step", True),
               "enteado": ("step", False), "conjuge": ("spouse", None), "ex_conjuge": ("ex", None),
               "irmao": ("sib", None), "meio_irmao": ("half", None), "irmao_criacao": ("stepsib", None),
               "primo": ("cousin", None), "cunhado": ("siblaw", None)}
CAT_OF_FACT = {"parent": "genitor", "grand": "avo", "uncle": "tio", "inlaw": "sogro", "step": "padrasto",
               "spouse": "conjuge", "ex": "ex_conjuge", "sib": "irmao", "half": "meio_irmao",
               "stepsib": "irmao_criacao", "cousin": "primo", "siblaw": "cunhado"}


def _fact(word: str, holder, pair) -> tuple | None:
    """A kinship word between the two people of `pair`, held by `holder`, as a fact."""
    cat = category(word) if word in KIN else None
    if cat not in FACT_OF_CAT:
        return None
    kind, first = FACT_OF_CAT[cat]
    if first is None:
        return (kind, *sorted(pair))
    if holder not in pair:
        return None
    other = pair[1] if holder == pair[0] else pair[0]
    return (kind, holder, other) if first else (kind, other, holder)


def owner_person(con) -> int | None:
    row = con.execute("SELECT MIN(id) FROM people WHERE is_me = 1").fetchone()
    return row[0] if row else None


class _Lookup(dict):
    """A dict whose missing keys read as empty, without being added."""

    def __missing__(self, key):
        return {}


def _step(F: dict, genders: dict) -> list[tuple]:
    """One round of the rules over the facts F -> [(fact, p, premises)]."""
    par, kids = defaultdict(dict), defaultdict(dict)
    sym: dict[str, dict] = {k: defaultdict(dict) for k in ("spouse", "sib", "half")}
    directed: dict[str, list] = defaultdict(list)
    for f in F:
        kind, a, b = f
        if kind == "parent":
            par[b][a] = f
            kids[a][b] = f
        elif kind in sym:
            sym[kind][a][b] = f
            sym[kind][b][a] = f
        else:
            directed[kind].append(f)
    p = lambda *fs: DEDUCE_P * math.prod(F[f][0] for f in fs)  # noqa: E731
    par, kids = _Lookup(par), _Lookup(kids)             # reads below never add keys
    sp, sib, half = _Lookup(sym["spouse"]), _Lookup(sym["sib"]), _Lookup(sym["half"])
    out = []

    def free(parent, child):
        """At most two parents, and at most one of each known gender."""
        g, others = genders.get(parent), [x for x in par[child] if x != parent]
        if len(others) >= 2:
            return False
        return not any(genders.get(x) == g for x in others) if g else True

    for a, spouses in sp.items():                      # the parents of one's spouse are one's in-laws
        for b, fs in spouses.items():
            for m, fp in par[a].items():
                if m not in (a, b) and m not in par[b]:
                    out.append((("inlaw", m, b), p(fp, fs), [fp, fs]))
            for c, fsib in {**sib[a], **half[a]}.items():   # one's spouse's siblings are cunhados
                if c != b:
                    out.append((("siblaw", *sorted((c, b))), p(fsib, fs), [fsib, fs]))
    for f in directed["inlaw"]:                        # an in-law of someone with one spouse: that spouse's parent
        _, m, b = f
        if len(sp[b]) == 1:
            (a, fs), = sp[b].items()
            if m != a and m not in par[a] and free(m, a):
                out.append((("parent", m, a), p(f, fs), [f, fs]))
    for children in kids.values():                     # children of one parent are siblings
        cs = sorted(children)
        for i, a in enumerate(cs):
            for b in cs[i + 1:]:
                shared = set(par[a]) & set(par[b])
                premises = [par[c][x] for x in sorted(shared) for c in (a, b)]
                only_a, only_b = set(par[a]) - shared, set(par[b]) - shared
                if len(shared) >= 2:
                    out.append((("sib", a, b), p(*premises), premises))
                elif only_a and only_b:
                    more = [par[a][min(only_a)], par[b][min(only_b)]]
                    out.append((("half", a, b), p(*premises, *more), premises + more))
                elif ("half", a, b) not in F:          # one shared parent is consistent with half-siblings
                    out.append((("sib", a, b), LIKELY_P / DEDUCE_P * p(*premises), premises))
    for a, siblings in sib.items():                    # full siblings (his word) share both parents
        for b, fsib in siblings.items():
            if F[fsib][1]:                             # a deduced sibling is no ground for another parent
                continue
            for m, fp in par[a].items():
                if m != b and m not in par[b] and free(m, b):
                    out.append((("parent", m, b), p(fsib, fp), [fsib, fp]))
    for child, parents in par.items():
        for m, fp in parents.items():
            for g, fg in par[m].items():               # a parent's parent: grandparent
                if g != child:
                    out.append((("grand", g, child), p(fp, fg), [fp, fg]))
            for u, fu in {**sib[m], **half[m]}.items():   # a parent's sibling: uncle or aunt
                if u != child:
                    out.append((("uncle", u, child), p(fp, fu), [fp, fu]))
            for q, fs in sp[m].items():                # a parent's spouse who is not a parent: step-parent
                if q != child and q not in parents:
                    g = genders.get(q)
                    known = [x for x in parents if x != m]
                    # only when the child's father (or mother) of q's gender is someone else
                    if (g and any(genders.get(x) == g for x in known)) or (not g and known):
                        out.append((("step", q, child), p(fp, fs, *[parents[x] for x in known]),
                                    [fp, fs, *[parents[x] for x in known]]))
    for f in directed["uncle"]:
        _, u, a = f
        for w, fs in sp[u].items():                    # an uncle's spouse: uncle or aunt by marriage
            if w != a and ("uncle", w, a) not in F:
                out.append((("uncle", w, a), MARRIAGE_P / DEDUCE_P * p(f, fs), [f, fs]))
        for c, fc in kids[u].items():                  # an uncle's children: cousins
            if c != a and c not in sib[a] and c not in half[a] and not set(par[a]) & set(par[c]):
                out.append((("cousin", *sorted((a, c))), p(f, fc), [f, fc]))
    for f in directed["step"]:                         # a step-parent's children: step-siblings
        _, q, a = f
        for c, fc in kids[q].items():
            if c != a and not set(par[a]) & set(par[c]):
                out.append((("stepsib", *sorted((a, c))), p(f, fc), [f, fc]))
    return out


def _parent_taken(F: dict, parent: int, child: int, genders: dict) -> bool:
    others = [f[1] for f in F if f[0] == "parent" and f[2] == child and f[1] != parent]
    if len(others) >= 2:
        return True
    g = genders.get(parent)
    return any(genders.get(x) == g for x in others) if g else False


def _say(f: tuple, names: dict, genders: dict, me: set) -> str:
    """A fact in Portuguese: "Maria é mãe de Ana", "Ana é sua cônjuge"."""
    kind, a, b = f
    if a in me and kind in ("spouse", "ex", "sib", "half", "stepsib", "cousin", "siblaw"):
        a, b = b, a
    key = kin_key(CAT_OF_FACT[kind], genders.get(a))
    if b in me and a not in me:
        poss = {"f": "sua", "m": "seu"}.get(KIN[key][1] or genders.get(a), "seu(sua)")
        return f"{names.get(a) or '?'} é {poss} {LABEL[key]}"
    if a in me:
        return f"você é {LABEL[key]} de {names.get(b) or '?'}"
    return f"{names.get(a) or '?'} é {LABEL[key]} de {names.get(b) or '?'}"


def deduce(con, use_guesses: bool = True) -> dict:
    """Rewrite the deductions (source DEDUCED) from the owner's words; cheap, run after each of his
    answers. Premises: his words (p 1), his address book's or note's word for his own relatives and his
    partner today (AGENDA_P; his partner: 1), and, unless `use_guesses` is off, the confident
    guesses (p >= SURE, × GUESS_FACTOR). His 'nenhuma' is no premise and stops deductions on that
    pair. -> counts."""
    ensure_schema(con)
    said = owner_words(con)
    premises: dict[tuple, float] = {}
    words: dict[tuple[int, int], tuple] = {}
    told: dict[int, str] = {}                       # genders his own words give ("pai" is a man)
    for pair, w in said.items():
        f = _fact(w["relation"], w["holder"], pair)
        words[pair] = (w["relation"], f)
        if f:
            premises[f] = 1.0
            if w["holder"] is not None and KIN[w["relation"]][1]:
                told[w["holder"]] = KIN[w["relation"]][1]
    me_pid = owner_person(con)
    me = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    if me_pid is not None:
        spouses = owner_spouses(con)
        for pid, (cat, g) in owner_kin(con).items():
            pair = _pair(pid, me_pid)
            f = _fact(kin_key(cat, g), pid, pair)
            if g:
                told.setdefault(pid, g)
            if f and pair not in words and pid not in me:
                premises[f] = max(premises.get(f, 0), 1.0 if pid in spouses else AGENDA_P)
    if use_guesses:
        rows = _rows_by_pair(con, codes=False)
        cons = Constraints(con, said)
        guess_genders = {**_genders(con, {p for pair in rows for p in pair} | {p for pair in words for p in pair}), **told}
        for pair, items in rows.items():
            if pair in words:
                continue
            model_fam = [r[1] for r in items if r[2] == "modelo" and r[0] == "familia"]
            fam_rejected = bool(model_fam) and max(model_fam) < SHOW
            best_fact: dict[tuple, tuple[int, float, str, int | None]] = {}
            for rel, p, source, _, holder, *_ in items:
                if source not in ("regra", "modelo") or rel not in KIN:
                    continue
                if source == "regra" and rel != "conjuge" and fam_rejected:
                    continue
                f = _fact(rel, holder, pair)
                if f is None:
                    continue
                rank = SOURCE_RANK[source]
                cur = best_fact.get(f)
                if cur is None or rank > cur[0] or (rank == cur[0] and p > cur[1]):
                    best_fact[f] = (rank, p, rel, holder)
            for f, (_rank, p, rel, holder) in best_fact.items():
                if p >= SURE and not cons.blocks(pair, rel, holder, guess_genders):
                    premises[f] = max(premises.get(f, 0), p * GUESS_FACTOR)
    people = {x for f in premises for x in f[1:]}
    genders = {**_genders(con, people), **told}
    F: dict[tuple, tuple[float, list]] = {f: (p, []) for f, p in premises.items()}
    found: dict[tuple, tuple[float, list]] = {}
    shown: dict[tuple, tuple[float, list]] = {}       # disagreeing with his word: shown, not applied
    for _ in range(8):
        changed = False
        for f, p, prem in _step(F, genders):
            pair = _pair(f[1], f[2])
            if pair[0] == pair[1] or (f in F and F[f][0] >= p):
                continue
            if pair in words:
                rel, mine = words[pair]
                if mine != f and rel != "nenhuma" and (f not in shown or shown[f][0] < p):
                    shown[f] = (p, prem)
                continue
            if f[0] == "parent" and f not in F and _parent_taken(F, f[1], f[2], genders):
                continue                               # one father and one mother (at most two parents)
            if f[0] == "half":                         # a later round proved different second parents: drop weak sib
                weak_sib = ("sib", f[1], f[2])
                if weak_sib in found:
                    found.pop(weak_sib, None)
                    F.pop(weak_sib, None)
            F[f] = found[f] = (p, prem)
            changed = True
        if not changed:
            break
    everyone = people | {x for f in list(found) + list(shown) for x in f[1:]}
    genders = {**_genders(con, everyone), **told}
    names = {pid: (name or "").split()[0] if (name or "").split() else "" for pid, name in con.execute(
        "SELECT id, name FROM people WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(everyone)),))}
    uid = _uid_of(con, everyone)
    now = int(time.time())
    rows = []
    for f, (p, prem) in sorted({**found, **shown}.items(), key=lambda kv: kv[1][0]):
        kind, a, b = f
        if a not in uid or b not in uid:
            continue
        reason = "porque " + _join([_say(x, names, genders, me) for x in prem])
        rcodes = [{"code": "deducao", "premises": [
            {"kind": x[0], "rel": kin_key(CAT_OF_FACT[x[0]], genders.get(x[1])),
             "a": "me" if x[1] in me else names.get(x[1]) or "",
             "b": "me" if x[2] in me else names.get(x[2]) or ""} for x in prem]}]
        ua, ub = sorted((uid[a], uid[b]))
        rows.append((ua, ub, kin_key(CAT_OF_FACT[kind], genders.get(a)), round(min(p, P_MAX), 4), DEDUCED, reason,
                     now, None, uid[a], json.dumps(rcodes, ensure_ascii=False)))
    con.execute("DELETE FROM person_relations WHERE source = ?", (DEDUCED,))
    con.executemany(INSERT_ROW, rows)
    con.commit()
    return {"premises": len(premises), "found": len(found), "conflicts": len(shown)}


def deductions(con, limit: int = 60) -> dict:
    """What logic found and the owner has not confirmed, likeliest first: items like the review
    queue's ("b é <relation> de a"; `a.me` when a is the owner), and the deductions that disagree
    with his word."""
    ensure_schema(con)
    me = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    rows = _rows_by_pair(con, source=DEDUCED)
    said = owner_words(con)
    genders = _genders(con, {p for k in rows for p in k})
    items, conflicts = [], []
    for pair, all_rows in rows.items():
        mine = [r for r in all_rows if r[2] == DEDUCED]
        if not mine:
            continue
        best = max(mine, key=lambda r: r[1])
        holder = best[4]
        a = next(iter(me & set(pair)), None) or (pair[1] if holder == pair[0] else pair[0])
        b = pair[1] if a == pair[0] else pair[0]
        e = _effective(mine, said.get(pair), a, b, genders, None, min_show=0.0)
        if not e:
            continue
        if pair in said:
            if e.get("conflict"):
                conflicts.append((a, b, e))
            continue
        items.append((a, b, e))
    items.sort(key=lambda x: -x[2]["p"])
    ids = {p for a, b, _ in items[:limit] + conflicts for p in (a, b)}
    people = {pid: (u, n) for pid, u, n in con.execute(
        f"SELECT p.id, p.uid, p.name FROM people p WHERE {kinds.PERSON_ONLY}"
        " AND p.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(ids)),))}
    side = lambda p: {"uid": people[p][0], "name": "você" if p in me else people[p][1] or "", "me": p in me}  # noqa: E731
    return {"available": True, "total": len(items), "choices": menu(),
            "items": [{"a": side(a), "b": side(b), **public(e)} for a, b, e in items[:limit] if a in people and b in people],
            "conflicts": [{"a": side(a), "b": side(b), **public(e)} for a, b, e in conflicts
                          if a in people and b in people]}


def kin_view(con, me: int, pid: int) -> dict:
    """The person's kinship to the owner, for "Quem é para você": his word or what logic found
    (`relation`, `band`), and one-click choices in the person's gender, likeliest first."""
    e = pair_view(con, me, pid)
    g = _genders(con, [pid]).get(pid)
    shown = e if e and (e["relation"] in KIN or e["band"] == "dono") else None
    suggest: dict[str, str] = {}
    if shown and shown["relation"] in KIN:
        suggest[shown["relation"]] = shown["label"]
    agenda = owner_kin(con).get(pid)
    if agenda:
        key = kin_key(agenda[0], agenda[1] or g)
        suggest.setdefault(key, LABEL[key])
    for o in (e or {}).get("others", []):
        if o["relation"] in KIN:
            suggest.setdefault(o["relation"], o["label"])
    for cat in ("conjuge", "genitor", "irmao", "filho", "primo", "tio", "cunhado"):
        key = kin_key(cat, g)
        suggest.setdefault(key, LABEL[key])
    return {**(shown or {"relation": None, "band": None}),
            "suggest": [{"relation": r, "label": label} for r, label in list(suggest.items())[:7]]}


# --- the review queue and the model's queue ------------------------------------------------------

def doubtful(con, low: float, high: float, min_close: float | None = None) -> list[tuple]:
    """Pairs of people both close to the owner (rank score >= min_close), with no word from him,
    whose most likely relation is in [low, high), or is the generic "família" from SHOW (which
    kinship?): [(min score, p, a, b, effective as a's page shows b)], closest first."""
    if min_close is None:
        min_close = closeness.thresholds()[1]
    close = {p: v[0] for p, v in _closeness(con).items() if v[0] >= min_close}
    if len(close) < 2 or not _has(con, "person_relations"):
        return []
    rows = _rows_by_pair(con, set(close))
    said = owner_words(con)
    cons = Constraints(con, said)
    genders = _genders(con, {p for k in rows for p in k})
    out = []
    for (a, b), items in rows.items():
        if (a, b) in said:
            continue
        e = _effective(items, None, a, b, genders, cons, min_show=0.0)
        if e and (low <= e["p"] < high or (e.get("ask_kin") and e["p"] >= SHOW)):
            e["band"] = e["band"] or "dúvida"
            out.append((min(close[a], close[b]), e["p"], a, b, public(e)))
    out.sort(key=lambda r: (-r[0], -r[1], r[2], r[3]))
    return out


def review_queue(con, limit: int = 30) -> dict:
    """The most useful doubts for the owner: both people close to him, the guess in REVIEW_BAND,
    or known to be family but not which kin. Each item: how `b` relates to `a`."""
    found = doubtful(con, *REVIEW_BAND)
    top = found[:limit]
    ids = sorted({p for r in top for p in r[2:4]})
    people = {pid: (uid, name) for pid, uid, name in con.execute(
        f"SELECT p.id, p.uid, p.name FROM people p WHERE {kinds.PERSON_ONLY}"
        " AND p.id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))}
    close = _closeness(con)
    side = lambda p: {"uid": people[p][0], "name": people[p][1] or "", "today": close.get(p, (0, None))[1]}  # noqa: E731
    return {"available": True, "total": len(found), "choices": menu(),
            "items": [{"a": side(a), "b": side(b), **guess} for _, _, a, b, guess in top if a in people and b in people]}


# --- 4. the local model ----------------------------------------------------------------------------

SYSTEM = ("Você responde perguntas sobre duas pessoas, a PESSOA A e a PESSOA B, que o dono de um arquivo de "
          "mensagens conhece. Use só as pistas e as mensagens dadas. Responda apenas com uma palavra: sim ou não.")
QUESTIONS = {
    "conjuge": "A PESSOA A e a PESSOA B são um casal (casados, namorados ou companheiros)?",
    "familia": "A PESSOA A e a PESSOA B são parentes (pais e filhos, irmãos, primos, tios, avós, sogros, cunhados)? "
               "Ser um casal não conta.",
    "colega": "A PESSOA A e a PESSOA B trabalham ou trabalharam juntas (na mesma empresa, projeto ou laboratório)?",
    "negocios": "A PESSOA A e a PESSOA B têm ou tiveram uma relação de negócios entre empresas diferentes (cliente, "
                "fornecedor, parceiro, investidor)?",
    "amigos": "A PESSOA A e a PESSOA B são amigas pessoais, além de parentesco e trabalho?",
}
# Asked of family pairs only (the familia answer, or the rules', from SHOW): which kinship, "B is
# <kind> of A", one yes/no each; the gendered word comes from B's first name.
KIN_QUESTIONS = {
    "genitor": "A PESSOA B é pai ou mãe da PESSOA A?",
    "filho": "A PESSOA B é filho ou filha da PESSOA A?",
    "irmao": "A PESSOA B é irmão ou irmã da PESSOA A?",
    "avo": "A PESSOA B é avô ou avó da PESSOA A?",
    "neto": "A PESSOA B é neto ou neta da PESSOA A?",
    "tio": "A PESSOA B é tio ou tia da PESSOA A?",
    "sobrinho": "A PESSOA B é sobrinho ou sobrinha da PESSOA A?",
    "primo": "A PESSOA B é primo ou prima da PESSOA A?",
    "sogro": "A PESSOA B é sogro ou sogra da PESSOA A?",
    "genro": "A PESSOA B é genro ou nora da PESSOA A?",
    "cunhado": "A PESSOA B é cunhado ou cunhada da PESSOA A?",
}
MAX_EXCERPTS = 16
EXCERPT_CHARS = 200


def model_state(con, a: int, b: int, rows: list[tuple]) -> str:
    """What the model reads about a pair: their names, the titles of their shared groups, the
    rules' reasons and a few short messages from the groups where both write. Local only."""
    names = dict(con.execute("SELECT id, name FROM people WHERE id IN (?, ?)", (a, b)))
    ids = {pid: [r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (pid,))]
           for pid in (a, b)}
    groups = con.execute(
        """SELECT t.id, t.title, (SELECT COUNT(DISTINCT identity_id) FROM chat_members WHERE thread_id = t.id)
           FROM chat_threads t WHERE t.is_group = 1
             AND t.id IN (SELECT thread_id FROM chat_members WHERE identity_id IN (SELECT value FROM json_each(?)))
             AND t.id IN (SELECT thread_id FROM chat_members WHERE identity_id IN (SELECT value FROM json_each(?)))
           ORDER BY 3""", (json.dumps(ids[a]), json.dumps(ids[b]))).fetchall()
    small = [g for g in groups if g[2] <= MAX_GROUP]
    lines = [f"PESSOA A: {names.get(a) or '(sem nome)'}", f"PESSOA B: {names.get(b) or '(sem nome)'}"]
    if groups:
        lines.append("GRUPOS EM COMUM: " + "; ".join(f"{t or '(sem título)'} ({n} pessoas)" for _, t, n in groups[:12]))
    reasons = [r[3] for r in rows if r[2] == "regra" and r[0] != "mesmo_grupo" and r[3]]  # noqa: E501
    if reasons:
        lines.append("PISTAS: " + "; ".join(dict.fromkeys(reasons)))
    label = {i: "A" for i in ids[a]} | {i: "B" for i in ids[b]}
    excerpts = []
    for tid, title, _ in small:
        found = con.execute(
            "SELECT m.ts, m.sender_id, m.text FROM chat_messages m WHERE m.thread_id = ? AND m.from_me = 0"
            " AND m.text IS NOT NULL AND m.sender_id IN (SELECT value FROM json_each(?)) ORDER BY m.ts DESC LIMIT ?",
            (tid, json.dumps(ids[a] + ids[b]), MAX_EXCERPTS)).fetchall()
        if {label[s] for _, s, _ in found} != {"A", "B"}:
            continue                       # only groups where both write
        for ts, sender, text in found:
            day = datetime.fromtimestamp(ts or 0, timezone.utc).date().isoformat()
            excerpts.append((ts or 0, f"[{day}, {title or 'grupo'}] {label[sender]}: {' '.join(text.split())[:EXCERPT_CHARS]}"))
    if excerpts:
        lines.append("MENSAGENS NOS GRUPOS EM QUE OS DOIS ESCREVEM:")
        lines += [x for _, x in sorted(excerpts, reverse=True)[:MAX_EXCERPTS]]
    return "\n".join(lines)


INSERT_ROW = ("INSERT OR REPLACE INTO person_relations(uid_a, uid_b, relation, p, source, reason, created_at,"
              " input_hash, holder_uid, reason_codes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)")


def ask_model(con=None, limit: int = 40, model: str = MODEL, ask=None, quiet: bool = False) -> dict:
    """The local model on the doubtful pairs of people close to the owner (doubtful, from 0.3
    to SURE), one yes/no question per type. A pair whose input did not change is skipped.
    `ask(model, state, question, num_ctx, system=...)`, evaluate.noul by default (a stub in
    tests). -> counts."""
    if "cloud" in model.lower():
        raise SystemExit(i18n.t("Modelo '{model}' roda fora desta máquina; recusado.", model=model))
    if ask is None:
        from .evaluate import noul as ask
    own = con is None
    con = con or db.connect()
    ensure_schema(con)
    uid_of = _uids(con)
    queue = doubtful(con, 0.3, SURE)[:limit]
    done = skipped = failed = 0
    from . import ollama

    with ollama.logged_step("relacoes-modelo", con, lazy=True):
        for _, _, a, b, _ in queue:
            ua, ub = sorted((uid_of[a], uid_of[b]))
            rows = con.execute("SELECT relation, p, source, reason, input_hash FROM person_relations"
                               " WHERE uid_a = ? AND uid_b = ?", (ua, ub)).fetchall()
            state = model_state(con, a, b, [r[:4] for r in rows])
            digest = hashlib.sha256(f"{MODEL_VERSION}|{model}|{state}".encode()).hexdigest()[:16]
            if any(r[2] == "modelo" and r[4] == digest for r in rows):
                skipped += 1
                continue
            ollama.mark_step_used()
            try:
                probs = {rel: float(ask(model, state, q, CTX, system=SYSTEM)) for rel, q in QUESTIONS.items()}
                family = max([probs["familia"]] + [r[1] for r in rows if r[2] == "regra" and is_specific(r[0])
                                                    and r[0] != "conjuge" and edge_type(r[0]) == "familia"])
                kin = {cat: float(ask(model, state, q, CTX, system=SYSTEM)) for cat, q in KIN_QUESTIONS.items()} \
                    if family >= SHOW else {}
            except SystemExit:
                raise
            except Exception as exc:
                failed += 1
                if not quiet and failed <= 3:
                    print("  " + i18n.t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
                continue
            now = int(time.time())
            why = "o modelo local leu os grupos em comum"
            rcodes = json.dumps([{"code": "modelo_grupos"}])
            g = _genders(con, [b]).get(b)
            con.execute("DELETE FROM person_relations WHERE uid_a = ? AND uid_b = ? AND source = 'modelo'", (ua, ub))
            con.executemany(INSERT_ROW, [(ua, ub, rel, round(p, 4), "modelo", why, now, digest, None, rcodes)
                                         for rel, p in probs.items()]
                            + [(ua, ub, kin_key(cat, g), round(p, 4), "modelo", why, now, digest, uid_of[b], rcodes)
                               for cat, p in kin.items()])
            con.commit()
            done += 1
    if done:
        deduce(con)
    if own:
        con.close()
    out = {"asked": done, "skipped": skipped, "failed": failed, "queue": len(queue)}
    if not quiet:
        print(i18n.t(
            "Modelo local ({model}): {done} pares perguntados, {skipped} já em dia, {failed} falhas, "
            "de {queue} pares em dúvida entre pessoas próximas.",
            model=model,
            done=i18n.fmt_num(done),
            skipped=i18n.fmt_num(skipped),
            failed=i18n.fmt_num(failed),
            queue=i18n.fmt_num(len(queue)),
        ))
    return out


# --- build ---------------------------------------------------------------------------------------

def build(con=None, quiet: bool = False) -> dict:
    """Rules for every candidate pair; rewrites the rules' rows of person_relations (the model's
    and the owner's stay). -> aggregate summary."""
    own = con is None
    con = con or db.connect()
    ensure_schema(con)
    started = time.monotonic()
    out_of = left_out(con)
    real = {r[0] for r in con.execute("SELECT id FROM people")}
    keep = lambda pid: pid in real and pid not in out_of  # noqa: E731
    names = Names(con)
    cand = Candidates(keep)
    groups = _groups(con, cand, owner_surnames(con))
    _mail(con, cand)
    domains = _domains(con, cand)
    orgs = _orgs(con, cand)
    _shared(con, cand)
    _rare_surnames(con, cand, names)
    _cards_naming(con, cand, names)
    kin = {p: v for p, v in owner_kin(con).items() if keep(p)}
    kin_pids = sorted(kin)                       # two of his relatives are a candidate pair
    for i, a in enumerate(kin_pids):
        for b in kin_pids[i + 1:]:
            if (kin[a][0], kin[b][0]) in DERIVE:
                cand.add(a, b, "parentesco")
    involved = {p for pair in cand.info for p in pair}
    ctx = {"names": names, "groups": groups, "domains": domains, "orgs": orgs, "owner_kin": kin,
           "roles": _owner_roles(con, involved) if involved else {}}
    found_detailed = {pair: _pieces_structured(*pair, info, ctx) for pair, info in cand.info.items()}
    found = {pair: [(k, r, p, w) for k, r, p, w, _ in items] for pair, items in found_detailed.items()}
    answers = {k: v["relation"] for k, v in owner_words(con).items() if k in found}
    learned, used = learn(found, answers)
    uid_of = _uids(con)
    now = int(time.time())
    rows = []
    for (a, b), items in found_detailed.items():
        ua, ub = sorted((uid_of[a], uid_of[b]))
        for rel, (p, reason, rcodes) in _combine_structured(items, learned).items():
            holder = None
            if ">" in rel:                       # a kinship word and the person it describes
                word, h = rel.split(">")
                holder = int(h)
                g = kin[holder][1] if holder in kin and kin[holder][1] else (KIN[word][1] or names.gender(holder))
                rel = kin_key(KIN[word][0], g)
            if p >= (MIN_STORE_GROUP if rel == "mesmo_grupo" else MIN_STORE):
                rows.append((ua, ub, rel, p, "regra", reason, now, None, uid_of[holder] if holder else None,
                             json.dumps(rcodes, ensure_ascii=False)))
    con.execute("DELETE FROM person_relations WHERE source = 'regra'")
    con.executemany(INSERT_ROW, rows)
    con.commit()
    deduced = deduce(con)
    summary = {"pairs": len(cand.info), "rows": len(rows), "answers": used, "deduced": deduced, "by": Counter(), "best": Counter(),
               "generated": Counter(h for info in cand.info.values() for h in info["generated_by"])}
    best: dict[tuple[str, str], tuple[float, str]] = {}
    for ua, ub, rel, p, *_ in rows:
        summary["by"][(rel, band(p) or ("baixo" if rel != "mesmo_grupo" else "só grupo"))] += 1
        if is_specific(rel) and p > best.get((ua, ub), (0, ""))[0]:
            best[(ua, ub)] = (p, rel)
    for p, rel in best.values():
        if band(p):
            summary["best"][(rel, band(p))] += 1
    summary["seconds"] = round(time.monotonic() - started, 1)
    if own:
        con.close()
    if not quiet:
        print_summary(summary)
    return summary


_BAND_LABEL = {
    "provável": i18n.N_("provável"),
    "talvez": i18n.N_("talvez"),
    "baixo": i18n.N_("baixo"),
    "só grupo": i18n.N_("só grupo"),
}


def _rel_label(rel: str) -> str:
    return i18n.t(LABEL[rel]) if rel in LABEL else rel


def print_summary(s: dict) -> None:
    print(i18n.t(
        "Relações entre pessoas: {pairs} pares candidatos (só quem aparece junto), {rows} linhas; "
        "{answers} respostas suas usadas para ajustar as regras; {secs}s.",
        pairs=i18n.fmt_num(s["pairs"]),
        rows=i18n.fmt_num(s["rows"]),
        answers=i18n.fmt_num(s["answers"]),
        secs=f"{s['seconds']:.0f}",
    ))
    if s.get("deduced"):
        d = s["deduced"]
        print("  " + i18n.t(
            "parentescos deduzidos por lógica: {found} (de {premises} premissas; "
            "{conflicts} discordam de uma resposta sua e só aparecem como aviso)",
            found=i18n.fmt_num(d["found"]),
            premises=i18n.fmt_num(d["premises"]),
            conflicts=i18n.fmt_num(d["conflicts"]),
        ))
    origins = ", ".join(f"{k} {i18n.fmt_num(n)}" for k, n in s["generated"].most_common())
    print("  " + i18n.t("pares por origem: {origins}", origins=origins))
    print("  " + i18n.t("relação mais provável de cada par (o que aparece no dossiê):"))
    for rel in sorted({r for r, _ in s["best"]}, key=lambda r: (r not in RELATIONS, r)):
        sure, maybe = s["best"][(rel, "provável")], s["best"][(rel, "talvez")]
        if sure or maybe:
            print("    " + i18n.t(
                "{rel} provável {sure} · talvez {maybe}",
                rel=f"{_rel_label(rel):16}",
                sure=f"{i18n.fmt_num(sure):>6}",
                maybe=f"{i18n.fmt_num(maybe):>6}",
            ))
    all_lines = "; ".join(
        f"{_rel_label(r)} {i18n.t(_BAND_LABEL[b]) if b in _BAND_LABEL else b} {i18n.fmt_num(n)}"
        for (r, b), n in sorted(s["by"].items(), key=lambda kv: (kv[0][0] not in RELATIONS, kv[0]))
    )
    print("  " + i18n.t("todas as linhas por tipo e faixa: {lines}", lines=all_lines))


def show(con, n: int = 50) -> None:
    """The likeliest relations with names, the owner's words first. For the owner's terminal."""
    name = dict(con.execute("SELECT id, name FROM people"))
    rows = _rows_by_pair(con)
    said = owner_words(con)
    cons = Constraints(con, said)
    genders = _genders(con, {p for k in set(rows) | set(said) for p in k})
    items = []
    for key in set(rows) | set(said):
        e = _effective(rows.get(key, []), said.get(key), key[0], key[1], genders, cons)
        if e and e["relation"] != "nenhuma":
            items.append((e["band"] != "dono", -e["p"], key, e))
    items.sort(key=lambda x: x[:2])
    for _, _, (a, b), e in items[:n]:
        band_lbl = i18n.t(_BAND_LABEL[e["band"]]) if e["band"] in _BAND_LABEL else e["band"]
        tag = i18n.t("você disse") if e["band"] == "dono" else f"{band_lbl}, {100 * e['p']:.0f}%"
        lbl = _rel_label(e["relation"]) if e.get("relation") in LABEL else e["label"]
        reason_str = e["reason"]
        if i18n.current() != i18n.DEFAULT:
            from .web import relations_api

            reason_str = relations_api.render_reason_codes(e.get("reason_codes"), reason_str or "")
        print(i18n.t(
            "{b} é {label} de {a} ({tag}) · {reason}",
            b=name.get(b) or "?",
            label=lbl,
            a=name.get(a) or "?",
            tag=tag,
            reason=reason_str,
        ))


# --- command line ---------------------------------------------------------------------------------

def register(sub) -> list[str]:
    p = sub.add_parser("relacoes", help="relações entre as pessoas (casais, família, colegas), por regras; "
                                        "mostra só números (--show mostra nomes: rode você mesmo)")
    p.add_argument("--show", action="store_true", help="lista os pares mais prováveis, com nomes (não recalcula)")
    p.add_argument("-n", type=int, default=50, help="quantos pares em --show (padrão: 50)")
    p = sub.add_parser("relacoes-modelo", help="pergunta ao modelo local sobre os pares em dúvida entre pessoas "
                                               "próximas de você (usa a GPU); mostra só números")
    p.add_argument("--limite", type=int, default=40, help="quantos pares, os mais próximos primeiro (padrão: 40)")
    return ["relacoes", "relacoes-modelo"]


def run(args) -> None:
    if args.cmd == "relacoes-modelo":
        ask_model(limit=args.limite)
    elif args.show:
        con = db.connect()
        ensure_schema(con)
        show(con, args.n)
        con.close()
    else:
        build()
