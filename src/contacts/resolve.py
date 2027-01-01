"""Identity resolution, second pass: people who are one person but were not merged.

people.py joins identities on hard evidence (an address-book card, the same full
name, a phone written in email signatures). What it misses is mostly across
channels: a chat contact saved only as a number or a nickname, a first-name-only
profile, an address nobody ever named. Here every pair of people that might be one
person is found by cheap blocking (never all pairs), described by features, and
scored:

- written: the person wrote an email address, a phone or an ICQ number ("ICQ# ..." in an
  old signature), in a one-to-one chat or in their own email text, that belongs to exactly
  one other person. What the owner wrote is skipped ("my email is ..." is about the owner);
- names: the same first and last name with other middle names, one full name inside
  another, a first-name-only profile whose first name opens the full name of someone
  who shares correspondents with it, an email local part that spells a name;
- context: how rare the name is in the whole base (a rare full name is strong, "Ana
  Silva" is weak), channels that complement each other (never seen on the same one),
  one-to-one chats on the same app in parallel (two people) or in sequence (a new
  number), mutual correspondents, the same organisation, a phone's country against
  an email's country domain. A generational suffix on one side only (Filho, Neto,
  Junior) means father and son, not one person.

- conflict: both sides carry what one person has only one of (two LinkedIn or Twitter
  accounts, two numbers the owner saved in two entries, one-to-one chats on one app at
  the same time; see `people.Exclusive`).

The prior is a sum of points in log-odds, kept in `features` so every number can be
explained. A local model then judges the uncertain middle on two short mini-dossiers;
its log-odds count half, since it reads the same names the prior already weighed.
Very likely pairs with a rare name or written evidence merge by themselves ('auto'),
unless they conflict or one side would join two people who conflict with each other;
the owner confirms or rejects the rest. Every verdict is kept by identity in
`link_decisions`, so it survives any rebuild: `extra_links` and `forbidden` are what
people.py applies when it builds people.

The owner can also undo what was joined without him: `merged_pairs_for_review` lists the
links people.py made by itself (weakest first) and `decide_merge` keeps or undoes one;
`split` separates identities he picks from the rest of a person. Both take effect on the
next `contacts people`.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import combinations

import phonenumbers

from . import db, i18n, kinds, lexicon, mailfacts
from .i18n import N_, fmt_num, fmt_pct
from .identity import machine_test, norm_name
from .people import (_PHONE_TEXT, EXCLUSIVE_KINDS, STALE_MAIL, Exclusive, _list_key, chat_spans, email_communities,
                     mail_is_stale, own_text, person_name, rarity_class, signature_phones, stale_mail_message,
                     via_reply_names)
from .text import reply_header

MODEL = "qwen3.8:latest"
VERSION = 2           # bump when the judge's question or dossier changes, so pairs are judged again
CTX = 8192
STORE_MIN = 0.20      # pairs less likely than this are not kept
JUDGE_MIN = STORE_MIN  # the judge reads every pending pair: its answer is what the calibration leans on most
CALIB_KEEP_MARGIN = 0.04  # a pair the calibration merged stays merged down to this much under the cutoff
AUTO = 0.92           # combined probability for a pair to merge by itself (with a rare name or written evidence)
# Written evidence whose names do not agree (clash, profile_clash, unknown) is almost always a
# third party's contact passed on ("o número da Fulana é…"), not the writer's own address; and
# two sides with saved names that clash are two people. Not stored, and hidden if stored before.
NAMES_APART_SQL = (
    "(json_extract(features, '$.written') IS NOT NULL"
    " AND COALESCE(json_extract(features, '$.names'), 'unknown') IN ('clash', 'profile_clash', 'unknown'))"
    " OR (COALESCE(json_extract(features, '$.names'), '') = 'clash'"
    " AND COALESCE(json_extract(features, '$.written.strong'), 0) != 1)"
)
UNLIKELY_SQL = ("(p_judge IS NOT NULL AND p_judge < 0.05"
                " AND COALESCE(json_extract(features, '$.names'), '') != 'agree')"
                f" OR ({NAMES_APART_SQL})")
# "Mesma pessoa?" is about people: a pair with an organisation on either side (kinds.py) waits
# for the companies' screen. Over match_candidates, aligned with review_queue's holder rule.
PERSONS_ONLY_SQL = (
    f"(SELECT k_p.kind FROM person_identities k_pi JOIN people k_p ON k_p.id = k_pi.person_id"
    f" WHERE k_pi.identity_id = ident_a ORDER BY k_p.id LIMIT 1) = '{kinds.PESSOA}'"
    f" AND (SELECT k_p.kind FROM person_identities k_pi JOIN people k_p ON k_p.id = k_pi.person_id"
    f" WHERE k_pi.identity_id = ident_b ORDER BY k_p.id LIMIT 1) = '{kinds.PESSOA}'"
)
LIKELY_DIFFERENT = 0.05  # judge below this, names not agreeing: shown last, as "provavelmente diferentes"
JUDGE_WEIGHT = 0.5    # the judge's log-odds count half: it reads the names the prior already weighed
MAX_BLOCK = 80        # a first+last name carried by more people than this is too common to compare
MAX_GROUP = 60        # bigger group chats say nothing about who knows whom
MAX_PARTIES = mailfacts.BIG_THREAD  # same for emails with more people than this
TOP_FIRST = 3         # a first-name-only profile is compared with at most this many full names
MAX_COMMUNITY = 2000        # groups or lists larger than this are audiences, not communities
CONTEXT_MIN_SHARED = 3      # people already merged across a chat group and a mail list/thread to link them
CONTEXT_MIN_LIFT = 5.0      # k * N / (|G| * |L|): how much more overlap than chance two communities need
CONTEXT_ADMIT_MIN_SHARE = 0.05  # to bring a list's members in as people, at least this share of the list
                                # must be recognisable in the chat group: 3 names say nothing of a 1,000-member list

BASE = -2.0
POINTS = {
    "written_strong": 4.0,    # they wrote it, they wrote nobody else's, nobody else wrote it
    "written_shared": 0.5,    # they write many people's contacts, or many people wrote this one
    "written_repeated": 0.5,  # written in two messages or more: a signature, not a passing mention
    "names_agree": 1.0,
    "names_clash": -2.5,
    "suffix_clash": -4.0,     # "Joao Silva" and "Joao Silva Filho": father and son
    "same_name": 2.0,
    "contained": 1.5,
    "other_middle": -1.0,     # same first and last name, other middle names: often siblings
    "local_full": 1.5,        # ana.souza@ for Ana Souza
    "local_initial": 0.8,     # asouza@ for Ana Souza
    "handle_match": 2.5,      # the @ on X is the other side's address, or its site is their domain
    "rare_name": 2.0,
    "uncommon_name": 0.7,
    "common_name": -1.0,
    "many_carry_name": -1.0,  # several people in the base carry this name
    "rare_first": 1.0,
    "common_first": -1.0,
    "context_unique": 3.0,    # the only person with that first name on the other side of the same community
    "context_some": 1.0,      # 2 or 3 people with that first name on the other side of the same community
    "context_name": 1.5,      # the only person with that full-name key on the other side of the same community
    "complementary": 0.7,     # never seen on the same channel
    "parallel_chats": -1.0,   # one-to-one chats on the same app at the same time: two people
    "sequence": 0.3,          # one stops, the other starts: a new number or account
    "mutual_some": 1.0,
    "mutual_many": 2.0,
    "same_group": -0.5,       # two accounts in one group chat are usually two people
    "same_org": 0.8,
    "same_big_org": 0.3,
    "country_match": 0.3,
    "country_clash": -0.7,
    "two_accounts": -2.0,       # each has its own LinkedIn or Twitter account: two people
    "two_agenda_phones": -1.0,  # the owner saved them as two entries with different numbers
}
CONFLICT_POINTS = {"linkedin": "two_accounts", "twitter": "two_accounts", "agenda_phone": "two_agenda_phones"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS match_candidates (
    id INTEGER PRIMARY KEY,
    uid_a TEXT, uid_b TEXT,          -- the two people when the pair was found (the UI re-resolves them)
    ident_a INTEGER NOT NULL,        -- durable: one identity of each side, ident_a < ident_b
    ident_b INTEGER NOT NULL,
    features TEXT NOT NULL,          -- JSON: the evidence and the points each piece earned
    prior REAL NOT NULL,             -- from the features alone
    p_judge REAL,                    -- the local model's yes probability (NULL = not judged)
    model TEXT,
    input_hash TEXT,                 -- what the judge read, so unchanged pairs are not judged again
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | auto | confirmed | rejected
    created_at INTEGER,
    decided_at INTEGER,
    UNIQUE (ident_a, ident_b)
);
CREATE INDEX IF NOT EXISTS idx_match_status ON match_candidates(status);
"""

# Names: particles and titles carry nothing; generational suffixes tell father from son. A name's
# words come from its culture, not from the archive's languages: every table is read (lexicon "names.*").
_DROP = lexicon.words("names.particles") | lexicon.words("names.titles")
_SUFFIX = frozenset(lexicon.mapping("names.suffix"))
_PROFILE_ORIGINS = {"facebook", "twitter", "instagram"}   # self-chosen display names
_FREE_MAIL = {"gmail", "googlemail", "hotmail", "outlook", "live", "msn", "yahoo", "ymail", "icloud", "me", "mac",
              "aol", "uol", "bol", "terra", "ig", "globo", "oi", "zipmail", "protonmail", "proton", "gmx", "libero",
              "tiscali", "virgilio", "alice", "tin", "fastwebnet", "yandex", "mail", "email", "r7", "superig",
              "pop", "click21", "globomail"}
_EMAIL_TEXT = re.compile(r"[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}", re.I)
# An ICQ number as people wrote it in a signature or a chat: "ICQ: 12345678", "ICQ# 123-456-789".
_ICQ_TEXT = re.compile(r"\bicq\b\W{0,3}(?:#|n[º°o.]*|uin|number|n[uú]mero)?\W{0,6}(\d[\d .-]{3,12}\d)\b", re.I)
# A profile link as people sign with it. A link to a post (x.com/user/status/...) is content, not a signature.
_X_LINK = re.compile(r"(?:twitter|(?<![\w.-])x)\.com/(?:#!/)?@?(\w{1,15})(?![\w/])", re.I)
_LINKEDIN_LINK = re.compile(r"linkedin\.com/in/([\w%.-]*[\w%])(?!…)", re.I)
_SITE_TEXT = re.compile(r"(?<![\w@.-])((?:[a-z0-9-]+\.)+[a-z]{2,})(?![\w-])", re.I)
SIGNATURE_TAIL = 800    # characters at the end of a sender's own text: where a signature lives
HANDLE_MIN = 6          # a shorter @handle ("ana", "jose1") is nobody in particular
_CC = {"uk": "GB"}


# --- names --------------------------------------------------------------------------------


def tokens(raw: str | None) -> tuple[tuple[str, ...], str]:
    """A name -> (its meaningful tokens in order, generational suffix or '')."""
    words = [w for w in norm_name(person_name(raw)).split() if w not in _DROP]
    suffix = ""
    while len(words) > 1 and words[-1] in _SUFFIX:
        suffix = words.pop()
    return tuple(words), suffix


def flat(value: str | None) -> str:
    """An account name down to its letters and digits: "ana.souza_80" and "AnaSouza80" are one."""
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def _same_token(x: str, y: str) -> bool:
    return x == y or (len(x) == 1 and y.startswith(x)) or (len(y) == 1 and x.startswith(y))


def inside(small: tuple[str, ...], large: tuple[str, ...]) -> bool:
    """Every token of `small` matches a token of `large`, in order (initials match whole words)."""
    i = 0
    for token in small:
        while i < len(large) and not _same_token(token, large[i]):
            i += 1
        if i == len(large):
            return False
        i += 1
    return True


def relation(a: tuple[str, ...], b: tuple[str, ...]) -> str | None:
    """How two full names relate: same | contained | other_middle | None."""
    if len(a) < 2 or len(b) < 2 or not _same_token(a[0], b[0]):
        return None
    if len(a) == len(b) and inside(a, b):
        return "same"
    if inside(a, b) or inside(b, a):
        return "contained"
    if a[0] == b[0] and a[-1] == b[-1]:
        return "other_middle"
    return None


_RANK = {"same": 0, "contained": 1, "other_middle": 2}


def local_forms(name: tuple[str, ...]) -> dict[str, str]:
    """The ways a full name is spelled in an email local part (letters only)."""
    first, last = name[0], name[-1]
    if len(first) < 2 or len(last) < 2:
        return {}
    forms = {first + last: "full", last + first: "full", first[0] + last: "initial", first + last[0]: "initial"}
    if len(name) > 2:
        forms[first + name[1] + last] = "full"
        forms[first[0] + name[1][0] + last] = "initial"
    return {k: v for k, v in forms.items() if len(k) >= 6}


# --- a snapshot of the current people ------------------------------------------------------


@dataclass
class Person:
    pid: int
    uid: str
    is_me: bool
    idents: list[int] = field(default_factory=list)
    names: dict[tuple[str, ...], tuple[str, str]] = field(default_factory=dict)  # tokens -> (suffix, source)
    singles: set[str] = field(default_factory=set)        # first-name-only names
    sources: set[str] = field(default_factory=set)        # channels the person was seen on
    chats: dict[str, tuple[int, int]] = field(default_factory=dict)  # app -> (first ts, last ts), one-to-one
    locals: set[str] = field(default_factory=set)
    domains: set[str] = field(default_factory=set)
    orgs: set[str] = field(default_factory=set)
    countries: set[str] = field(default_factory=set)       # from phone numbers
    cctlds: set[str] = field(default_factory=set)          # from email domains
    groups: set[int] = field(default_factory=set)
    contacts: set[int] = field(default_factory=set)        # people seen with them in groups and emails
    accounts: dict[str, set[int]] = field(default_factory=dict)  # what one person has one of (people.Exclusive)
    spans: list[tuple] = field(default_factory=list)       # (app, first ts, last ts, identity): one-to-one chats
    handles: set[str] = field(default_factory=set)         # @names on X, flattened
    slugs: set[str] = field(default_factory=set)           # LinkedIn addresses, flattened, without the random tail
    sites: set[str] = field(default_factory=set)           # domains the person's X profile points to

    @property
    def full(self) -> list[tuple[str, ...]]:
        return [n for n in self.names if len(n) >= 2]

    def saved(self) -> bool:
        return any(src != "profile" for n, (_, src) in self.names.items())


def _region(phone: str) -> str | None:
    try:
        return phonenumbers.region_code_for_number(phonenumbers.parse(phone, None))
    except phonenumbers.NumberParseException:
        return None


def _add_name(p: Person, raw: str | None, source: str) -> None:
    name, suffix = tokens(raw)
    if len(name) >= 2:
        old = p.names.get(name)
        if old is None or (old[1] == "profile" and source != "profile"):
            p.names[name] = (suffix, source)
    elif len(name) == 1 and len(name[0]) >= 3:
        p.singles.add(name[0])


def load(con) -> dict[int, Person]:
    """Everything the matcher needs about each current person, in one pass per table."""
    people = {pid: Person(pid, uid, bool(is_me)) for pid, uid, is_me in con.execute("SELECT id, uid, is_me FROM people")}
    for pid, iid, kind, value in con.execute(
        "SELECT pi.person_id, i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
    ):
        p = people[pid]
        p.idents.append(iid)
        if kind == "email":
            local, _, domain = value.partition("@")
            p.locals.add(local.split("+")[0])
            p.domains.add(domain)
            tld = domain.rsplit(".", 1)[-1]
            if len(tld) == 2:
                p.cctlds.add(_CC.get(tld, tld.upper()))
        elif kind == "phone" and (region := _region(value)):
            p.countries.add(region)
        elif kind in EXCLUSIVE_KINDS:
            p.accounts.setdefault(kind, set()).add(iid)
            if kind == "linkedin" and len(slug := flat(re.sub(r"-[0-9a-f]{6,}$", "", value))) >= HANDLE_MIN:
                p.slugs.add(slug)
    spans = chat_spans(con)
    for p in people.values():
        p.spans = [(app, first, last, iid) for iid in p.idents for app, first, last in spans.get(iid, ())]
    for (pid,) in con.execute("SELECT id FROM people WHERE COALESCE(n_in_personal, 0) + COALESCE(n_out, 0) > 0"):
        people[pid].sources.add("email")
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'person_cards'").fetchone() and \
            con.execute("SELECT 1 FROM sqlite_master WHERE name = 'cards'").fetchone():
        for pid, iid in con.execute(
            "SELECT pc.person_id, ci.identity_id FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
            " AND c.origin = 'agenda' JOIN card_identities ci ON ci.card_id = c.id"
            " JOIN identities i ON i.id = ci.identity_id AND i.kind = 'phone'"
        ):
            if iid in people[pid].idents:  # an entry split in two lists the other side's number too
                people[pid].accounts.setdefault("agenda_phone", set()).add(iid)
        for pid, origin, source, name, nickname, org in con.execute(
            "SELECT pc.person_id, c.origin, c.source, c.name, c.nickname, c.org"
            " FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
        ):
            p = people[pid]
            p.sources.add(origin)
            # The address book the owner uploaded to Facebook holds names he saved himself.
            chosen = origin in _PROFILE_ORIGINS and source != "contacts_uploaded"
            _add_name(p, name, "profile" if chosen else "saved")
            _add_name(p, nickname, "profile")
            if org and len(norm_name(org)) >= 3:
                p.orgs.add(norm_name(org))
            if origin == "twitter" and len(flat(nickname)) >= HANDLE_MIN:
                p.handles.add(flat(nickname))
    if _has(con, "twitter_profiles"):
        for pid, bio, website in con.execute(
            "SELECT pi.person_id, x.bio, x.website FROM twitter_profiles x"
            " JOIN person_identities pi ON pi.identity_id = x.identity_id"
        ):
            hosts = {h.lower().removeprefix("www.") for h in _SITE_TEXT.findall(f"{bio or ''} {website or ''}")}
            people[pid].sites |= hosts

    address_person = dict(con.execute(
        "SELECT ad.id, pi.person_id FROM addresses ad JOIN identities i ON i.kind = 'email' AND i.value = ad.email"
        " JOIN person_identities pi ON pi.identity_id = i.id"))
    shown: Counter[int] = Counter()
    # Names shown as often as each other come in a fixed order, so the same mail always gives the same pairs.
    for address_id, name, *_ in mailfacts.rows(
        con, "mail_names", "WHERE name != '' ORDER BY address_id, n DESC, name DESC"
    ):
        pid = address_person.get(address_id)
        if pid is not None and shown[address_id] < 3:  # the three names an address is shown with most
            shown[address_id] += 1
            _add_name(people[pid], name, "email")
    via_names, _ = via_reply_names(con)
    for address_id, (pn, _cnt) in via_names.items():
        pid = address_person.get(address_id)
        if pid is not None and shown[address_id] < 3:
            shown[address_id] += 1
            _add_name(people[pid], pn, "email")

    for pid, source, first, last in con.execute(
        """
        SELECT pi.person_id, t.source, MIN(m.ts), MAX(m.ts)
        FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id
        JOIN person_identities pi ON pi.identity_id = cm.identity_id
        JOIN chat_messages m ON m.thread_id = t.id
        WHERE t.is_group = 0 AND m.ts IS NOT NULL GROUP BY 1, 2
        """
    ):
        people[pid].chats[source] = (first, last)
        people[pid].sources.add(source)
    # The owner, and anyone holding one of his identities (his number on a contact saved under
    # another name), is no one's mutual contact: he is everybody's.
    mine = {i for p in people.values() if p.is_me for i in p.idents}
    me = {pid for pid, p in people.items() if p.is_me or mine.intersection(p.idents)}
    members: defaultdict[int, set[int]] = defaultdict(set)
    for tid, source, pid in con.execute(
        "SELECT t.id, t.source, pi.person_id FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id"
        " JOIN person_identities pi ON pi.identity_id = cm.identity_id WHERE t.is_group = 1"
    ):
        if pid not in me:
            members[tid].add(pid)
            people[pid].groups.add(tid)
            people[pid].sources.add(source)
    for group in members.values():
        if len(group) <= MAX_GROUP:
            for pid in group:
                people[pid].contacts |= group - {pid}
    for pid, source in con.execute(
        "SELECT DISTINCT pi.person_id, s.source FROM social_events s JOIN person_identities pi ON pi.identity_id = s.identity_id"
    ):
        people[pid].sources.add(source)

    for (addresses,) in mailfacts.rows(con, "mail_parties"):
        parties = {address_person.get(int(a)) for a in addresses.split(",")} - me - {None}
        if 2 <= len(parties) <= MAX_PARTIES:
            for pid in parties:
                people[pid].contacts |= parties - {pid}
    return people


def communities(con, people: dict[int, Person] | None = None) -> tuple[list[set[int]], list[set[int]]]:
    """(chat_communities, email_communities): sets of current person ids (excluding the owner,
    organisations, and machine or desk addresses) for group chats up to MAX_COMMUNITY, mailing
    lists (`messages.list_id`), and email threads (`gm_thrid`) larger than MAX_PARTIES."""
    from . import orgs

    if people is None:
        people = load(con)
    if not people:
        return [], []

    mine = {i for p in people.values() if p.is_me for i in p.idents}
    excluded = {pid for pid, p in people.items() if p.is_me or mine.intersection(p.idents)}
    decided = kinds.decide_all(con)
    excluded |= {pid for pid, (k, _) in decided.items() if k != kinds.PESSOA}
    if _has(con, "people") and "kind" in {r[1] for r in con.execute("PRAGMA table_info(people)")}:
        for (pid,) in con.execute("SELECT id FROM people WHERE kind != ?", (kinds.PESSOA,)):
            if decided.get(pid) == (kinds.PESSOA, None):
                excluded.add(pid)

    if _has(con, "person_cards") and _has(con, "cards"):
        is_business = functools.lru_cache(maxsize=None)(orgs.business_test())
        for pid, c_name in con.execute(
            "SELECT pc.person_id, c.name FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
            " WHERE c.name IS NOT NULL AND c.name != ''"
        ):
            if pid in excluded or decided.get(pid) == (kinds.PESSOA, kinds.OWNER):
                continue
            if is_business(c_name):
                excluded.add(pid)

    desk, machine = orgs.desk_test(), machine_test()
    bad_email_idents: set[int] = set()
    bad_emails: set[str] = set()
    if _has(con, "identities"):
        for iid, val in con.execute("SELECT id, value FROM identities WHERE kind = 'email'"):
            if val:
                if desk(val.partition("@")[0]) or machine(val):
                    bad_email_idents.add(iid)
                    bad_emails.add(val)
    for pid, p in people.items():
        if pid not in excluded and p.idents and decided.get(pid) != (kinds.PESSOA, kinds.OWNER):
            if all(iid in bad_email_idents for iid in p.idents):
                excluded.add(pid)

    chat_comms: list[set[int]] = []
    if _has(con, "chat_threads") and _has(con, "chat_members") and _has(con, "person_identities"):
        by_group: defaultdict[int, set[int]] = defaultdict(set)
        for tid, pid in con.execute(
            "SELECT t.id, pi.person_id FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id"
            " JOIN person_identities pi ON pi.identity_id = cm.identity_id WHERE t.is_group = 1"
        ):
            if pid in people and pid not in excluded:
                by_group[tid].add(pid)
        chat_comms = [g for g in by_group.values() if 2 <= len(g) <= MAX_COMMUNITY]

    mail_comms: list[set[int]] = []
    if all(_has(con, t) for t in ("messages", "message_addresses", "addresses", "message_flags", "person_identities")):
        person_of_addr: dict[int, int] = {}
        for aid, email, pid in con.execute(
            "SELECT ad.id, ad.email, MIN(pi.person_id) FROM addresses ad"
            " JOIN identities i ON i.kind = 'email' AND i.value = ad.email"
            " JOIN person_identities pi ON pi.identity_id = i.id GROUP BY ad.id"
        ):
            if pid in people and pid not in excluded and email not in bad_emails:
                person_of_addr[aid] = pid
        list_addr_comms, thread_addr_comms, _, _ = email_communities(con, with_names=False)
        for addr_set in list_addr_comms:
            p_set = {person_of_addr[aid] for aid in addr_set if aid in person_of_addr}
            if 2 <= len(p_set) <= MAX_COMMUNITY:
                mail_comms.append(p_set)
        for addr_set in thread_addr_comms:
            p_set = {person_of_addr[aid] for aid in addr_set if aid in person_of_addr}
            if MAX_PARTIES < len(p_set) <= MAX_COMMUNITY:
                mail_comms.append(p_set)
        for s in mail_comms:
            for pid in s:
                people[pid].sources.add("email")

    return chat_comms, mail_comms


# --- written evidence ---------------------------------------------------------------------


def _region_default() -> str:
    from . import settings

    return settings.get("default_region")


_MAIL_WORTH_READING = ("m.body LIKE '%@%' OR m.body LIKE '%icq%' OR m.body LIKE '%twitter.com/%'"
                       " OR m.body LIKE '%x.com/%' OR m.body LIKE '%linkedin.com/in/%'")


def _contacts_in(text: str) -> dict[str, list[str]]:
    """The e-mail addresses and ICQ numbers written in a text, in order."""
    out = {}
    if "@" in text and (found := [m.lower().strip(".") for m in _EMAIL_TEXT.findall(text)]):
        out["email"] = list(dict.fromkeys(found))
    if "icq" in text.lower() and (found := [re.sub(r"\D", "", m) for m in _ICQ_TEXT.findall(text)]):
        out["icq"] = list(dict.fromkeys(found))
    return out


def _links_in(text: str) -> dict[str, list[str]]:
    """The X and LinkedIn profiles a text links to, in order."""
    return {how: list(dict.fromkeys(map(str.lower, found)))
            for how, rule in (("x", _X_LINK), ("linkedin", _LINKEDIN_LINK)) if (found := rule.findall(text))}


def _told_in_mail(_subject: str | None, body: str | None) -> dict[str, list[str]] | None:
    """What the sender's own part of a mail says of contacts, and the profiles it is signed with."""
    own = own_text(body or "")
    return (_contacts_in(own) | _links_in(own[-SIGNATURE_TAIL:])) or None


def mentions(con) -> Counter:
    """(writer identity, written identity, 'chat'|'email'|'link'|'profile') -> times: emails, phone and
    ICQ numbers that someone other than the owner wrote in a one-to-one chat or in their own email
    text; the X or LinkedIn profile they sign their emails with ('link'); and whatever of these their
    own public X profile shows ('profile')."""
    from .phones import normalize_phone

    emails = dict(con.execute("SELECT value, id FROM identities WHERE kind = 'email'"))
    phones = dict(con.execute("SELECT value, id FROM identities WHERE kind = 'phone'"))
    icqs = dict(con.execute("SELECT value, id FROM identities WHERE kind = 'icq'"))
    slugs = dict(con.execute("SELECT value, id FROM identities WHERE kind = 'linkedin'"))
    handles = {nick.lower(): iid for nick, iid in con.execute(
        "SELECT k.nickname, ci.identity_id FROM cards k JOIN card_identities ci ON ci.card_id = k.id"
        " WHERE k.origin = 'twitter' AND k.nickname != ''")} if _has(con, "card_identities") else {}
    region = _region_default()
    found: Counter = Counter()

    def links(said: dict) -> set[int]:
        return ({handles[h] for h in said.get("x", ()) if h in handles}
                | {slugs[v] for v in said.get("linkedin", ()) if v in slugs})

    def contacts(said: dict, text: str = "") -> set[int]:
        out = set()
        out |= {emails[v] for v in said.get("email", ()) if v in emails}
        out |= {icqs[v] for v in said.get("icq", ()) if v in icqs}
        for raw in _PHONE_TEXT.findall(text):
            if (phone := normalize_phone(raw, region)) and phone in phones:
                out.add(phones[phone])
        return out

    for writer, text in con.execute(
        """
        SELECT cm.identity_id, m.text FROM chat_messages m
        JOIN chat_threads t ON t.id = m.thread_id AND t.is_group = 0
        JOIN chat_members cm ON cm.thread_id = t.id
        WHERE m.from_me = 0 AND m.text IS NOT NULL
          AND (m.text LIKE '%@%' OR m.text GLOB '*[0-9][0-9][0-9][0-9]*')
        """
    ):
        for iid in contacts(_contacts_in(text), text):
            found[(writer, iid, "chat")] += 1

    address_ident = dict(con.execute(
        "SELECT ad.id, i.id FROM addresses ad JOIN identities i ON i.kind = 'email' AND i.value = ad.email"))
    rules = (_EMAIL_TEXT, _ICQ_TEXT, _X_LINK, _LINKEDIN_LINK, reply_header())
    rule = "|".join((str(SIGNATURE_TAIL), *(r.pattern for r in rules)))
    for address_id, said in mailfacts.told(
            con, mailfacts.CONTACTS, _told_in_mail, text="m.body", worth=_MAIL_WORTH_READING, rule=rule, cols="a.address_id",
            of=f"message_flags f CROSS JOIN {mailfacts.lines(con)} m ON m.id = f.message_id"
               " CROSS JOIN message_addresses a ON a.message_id = m.id AND a.role = 'from'",
            where="f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0"):
        writer = address_ident.get(address_id)
        if writer is not None:
            for iid in contacts(said):  # phones: people.py's signature scan
                found[(writer, iid, "email")] += 1
            for iid in links(said):
                found[(writer, iid, "link")] += 1
    if _has(con, "twitter_profiles"):
        for writer, bio, website in con.execute("SELECT identity_id, bio, website FROM twitter_profiles"):
            text = f"{bio or ''} {website or ''}"
            for iid in contacts(_contacts_in(text), text) | links(_links_in(text)):
                if iid != writer:
                    found[(writer, iid, "profile")] += 1
    # Reply-To: someone whose mails all say "answer me at this other address" wrote their own
    # contact in the header. Only personal mail, and only addresses a single sender points to
    # (a list or a shared support address gathers many senders).
    reply_rows = mailfacts.rows(con, "mail_replies", "ORDER BY from_id, reply_id").fetchall()
    senders: Counter = Counter(r for _, r, _ in reply_rows)
    for from_id, reply_id, n in reply_rows:
        writer, iid = address_ident.get(from_id), address_ident.get(reply_id)
        if writer is not None and iid is not None and senders[reply_id] == 1:
            found[(writer, iid, "email")] += n
    # Through people.py, which redoes the scan when the mailbox was ingested again (new address ids).
    for address_id, written in signature_phones(con, min_n=1).items():
        for phone, n in written.items():
            if (writer := address_ident.get(address_id)) is not None and phone in phones:
                found[(writer, phones[phone], "email")] += n
    return found


# --- candidate pairs and their features ----------------------------------------------------


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def _logit(p: float) -> float:
    p = min(0.99, max(0.01, p))
    return math.log(p / (1 - p))


def combined(prior: float, p_judge: float | None) -> float:
    """The prior moved by the judge, whose log-odds count JUDGE_WEIGHT."""
    if p_judge is None:
        return prior
    return _sigmoid(_logit(prior) + JUDGE_WEIGHT * _logit(p_judge))


def name_check(a: Person, b: Person) -> str:
    """agree: some name of one sits inside a name of the other; clash: both have names the
    owner or the mail saw (not only self-chosen profiles) and none fits; else unknown."""
    na = list(a.names) + [(s,) for s in a.singles]
    nb = list(b.names) + [(s,) for s in b.singles]
    if not na or not nb:
        return "unknown"
    def fits(small, large) -> bool:
        # A single word is a first name or a nickname: it must be the other's first name. A
        # surname alone ("Souza") is shared by a whole family, a wife and her husband.
        if len(small) == 1:
            return bool(large) and _same_token(small[0], large[0])
        return inside(small, large)
    if any(fits(x, y) or fits(y, x) for x in na for y in nb):
        return "agree"
    if a.saved() and b.saved():
        return "clash"
    # Names people chose for their own profile (WhatsApp, Telegram) still say something: two
    # different first names are two people far more often than one person with two profiles.
    def near(x: str, y: str) -> bool:
        """Nicknames start alike: Paula/Paulinha, Carla/Carlinha, Ana/Aninha, Zé/José aside."""
        k = min(3, len(x), len(y))   # Lu/Luciana, Ju/Juliana: a two-letter nickname is a prefix too
        if k >= 2 and x[:k] == y[:k]:
            return True
        small = ("inha", "inho", "ita", "ito", "zinha", "zinho")
        return x[:2] == y[:2] and (x.endswith(small) or y.endswith(small))
    if any(near(x[0], y[0]) for x in na for y in nb):
        return "unknown"
    return "profile_clash"


class Matcher:
    """Finds candidate pairs by blocking and describes each with features and a prior."""

    def __init__(self, people: dict[int, Person], written: Counter | None = None,
                 communities: tuple[list[set[int]], list[set[int]]] | None = None) -> None:
        self.people = people
        self.communities = communities or ([], [])
        self.me = {pid for pid, p in people.items() if p.is_me}
        self.by_ends: defaultdict[tuple[str, str], set[int]] = defaultdict(set)  # (first, any later token)
        self.by_first: defaultdict[str, set[int]] = defaultdict(set)
        self.first_count: Counter[str] = Counter()
        self.token_count: Counter[str] = Counter()
        self.domain_count: Counter[str] = Counter()
        for pid, p in people.items():
            if p.is_me:
                continue
            firsts, later = set(p.singles), set()
            for name in p.full:
                firsts.add(name[0])
                later.update(name[1:])
                for token in name[1:]:
                    self.by_ends[(name[0], token)].add(pid)
                self.by_first[name[0]].add(pid)
            self.first_count.update(firsts)
            self.token_count.update(later)
            self.domain_count.update(p.domains)
        self.n_named = sum(1 for p in people.values() if p.full) or 1
        self.n_social = sum(1 for p in people.values() if p.contacts) or 1
        self.pairs: dict[tuple[int, int], dict] = {}
        self.skipped_blocks: set[tuple[str, str]] = set()
        self.written = self._written(written or Counter())
        self.exclusive = Exclusive()  # what one person has only one of, by person id
        for pid, p in people.items():
            self.exclusive.mark(pid, p.accounts, p.spans)

    def _pair(self, a: int, b: int) -> dict | None:
        if a == b or a in self.me or b in self.me or not self.people[a].idents or not self.people[b].idents:
            return None  # an entry with no phone or address cannot be pointed at durably
        return self.pairs.setdefault((min(a, b), max(a, b)), {})

    # blocking ------------------------------------------------------------------------------

    def _written(self, found: Counter) -> dict:
        """Mentions -> per pair of people, with how specific they are."""
        owner_of: defaultdict[int, set[int]] = defaultdict(set)
        for pid, p in self.people.items():
            for iid in p.idents:
                owner_of[iid].add(pid)
        links: defaultdict[tuple[int, int], dict] = defaultdict(lambda: {"n": 0, "channels": set()})
        spread: defaultdict[int, set[int]] = defaultdict(set)   # writer -> people they wrote about
        writers: defaultdict[int, set[int]] = defaultdict(set)  # written identity -> who wrote it
        for (writer, written, channel), n in found.items():
            if len(owner_of[writer]) != 1 or len(owner_of[written]) != 1:
                continue  # unknown, or shared by two people (a family landline)
            (pw,), (pt,) = owner_of[writer], owner_of[written]
            if pw == pt or pw in self.me or pt in self.me:
                continue
            link = links[(pw, pt)]
            link["n"] += n
            link["channels"].add(channel)
            link.setdefault("idents", (writer, written))
            spread[pw].add(pt)
            writers[written].add(pw)
        out = {}
        for (pw, pt), link in links.items():
            if len(spread[pw]) >= 3 and not (self.people[pt].names or self.people[pt].singles):
                continue  # someone who writes many addresses (a professor, a secretary) passes them on
            strong = len(spread[pw]) == 1 and len(writers[link["idents"][1]]) == 1
            out[(pw, pt)] = {"n": link["n"], "channels": sorted(link["channels"]), "strong": strong,
                             "ident": link["idents"][1], "idents": link["idents"]}
        return out

    def generate(self) -> None:
        for (pw, pt), link in self.written.items():
            if (pair := self._pair(pw, pt)) is not None:
                pair["written"] = {k: v for k, v in link.items() if k != "idents"}
                pair["_writer"] = pw
                pair["_idents"] = dict(zip((pw, pt), link["idents"]))
        for pid, p in self.people.items():
            if p.is_me:
                continue
            for name in p.full:
                block = self.by_ends.get((name[0], name[-1]), set())
                if len(block) > MAX_BLOCK:
                    self.skipped_blocks.add((name[0], name[-1]))
                    continue
                for other in block:
                    for theirs in self.people[other].full:
                        if (rel := relation(name, theirs)) and (pair := self._pair(pid, other)) is not None:
                            if "relation" not in pair or _RANK[rel] < _RANK[pair["relation"]]:
                                pair["relation"] = rel
                                pair["_names"] = {pid: name, other: theirs}
        self._first_names()
        self._local_parts()
        self._handles()
        self._communities()

    def _first_names(self) -> None:
        """A first-name-only profile next to full names with that first name, among the
        people who share correspondents with it."""
        for pid, p in self.people.items():
            if p.is_me or p.full or not p.singles:
                continue
            for first in p.singles:
                block = self.by_first.get(first, set())
                scored = []
                for other in block:
                    mutual = len(p.contacts & self.people[other].contacts)
                    if mutual >= 2 or (mutual >= 1 and self.first_count[first] <= 3):
                        scored.append((mutual, other))
                if not scored and len(block) == 1 and self.first_count[first] <= 2:
                    scored = [(0, next(iter(block)))]  # a first name nobody else carries
                for _mutual, other in sorted(scored, reverse=True)[:TOP_FIRST]:
                    if (pair := self._pair(pid, other)) is not None and "relation" not in pair:
                        pair["relation"] = "first_only"
                        pair["_first"] = first

    def _local_parts(self) -> None:
        forms: defaultdict[str, set[tuple[int, str, tuple]]] = defaultdict(set)
        for pid, p in self.people.items():
            if not p.is_me:
                for name in p.full:
                    for form, how in local_forms(name).items():
                        forms[form].add((pid, how, name))
        for pid, p in self.people.items():
            if p.is_me:
                continue
            for local in p.locals:
                letters = re.sub(r"[^a-z]", "", local.lower())
                hits = forms.get(letters, set())
                if not hits or len({h[0] for h in hits}) > 3:
                    continue  # no name spelled, or too many people spell it
                for other, how, name in hits:
                    if (pair := self._pair(pid, other)) is not None and "relation" not in pair:
                        pair["relation"] = "local_part"
                        pair["local_form"] = how
                        pair["_local_name"] = name

    def _handles(self) -> None:
        """An X account next to the one other person whose email address or LinkedIn address is
        the same as its @ ("ana_souza80" and ana.souza80@), or whose own domain is the site on
        its profile. A company's account is not the employee who writes from its domain: an @
        that is the domain's name links nobody, and a site needs the names to agree."""
        from . import orgs

        holders: defaultdict[tuple[str, str], set[int]] = defaultdict(set)
        desk = orgs.desk_test()
        for pid, p in self.people.items():
            for local in p.locals:
                if len(flat(local)) >= HANDLE_MIN and not desk(local):
                    holders[("email", flat(local))].add(pid)
            for slug in p.slugs:
                holders[("linkedin", slug)].add(pid)
            for domain in p.domains:
                if domain.split(".")[0] not in _FREE_MAIL:
                    holders[("site", domain)].add(pid)
        handle_count = Counter(h for p in self.people.values() for h in p.handles)
        for pid, p in self.people.items():
            if p.is_me:
                continue
            keys = [(how, h) for h in p.handles if handle_count[h] == 1 for how in ("email", "linkedin")]
            keys += [("site", s) for s in p.sites]
            for how, key in keys:
                hits = holders.get((how, key), set())
                if len(hits) != 1 or pid in hits:
                    continue   # nobody, several people, or already known
                (other,) = hits
                theirs = self.people[other]
                if how == "site":
                    if name_check(p, theirs) != "agree":
                        continue
                elif any(flat(d.split(".")[0]) == key for d in theirs.domains):
                    continue
                if (pair := self._pair(pid, other)) is not None:
                    match = pair.setdefault("handle", {"by": []})
                    match["by"] = sorted({*match["by"], how})
                    pair["_handle_of"] = pid

    def _communities(self) -> None:
        """Members of a chat group matched against full names in the email lists and large
        email threads that complete that group (first-name-only profiles and unique full names)."""
        chat_comms, mail_comms = self.communities
        if not chat_comms or not mail_comms:
            return
        all_pids: set[int] = set()
        for g in chat_comms:
            all_pids |= g
        for m in mail_comms:
            all_pids |= m
        n_comm = len(all_pids)
        if not n_comm:
            return

        full_keys: dict[int, set[tuple[str, str]]] = {}
        for pid in all_pids:
            if pid in self.me:
                continue
            p = self.people.get(pid)
            if p is not None and p.full:
                ks = {(n[0], n[-1]) for n in p.full if len(n) >= 2 and len(n[0]) > 1 and len(n[-1]) > 1}
                if ks:
                    full_keys[pid] = ks

        mail_of: defaultdict[int, list[int]] = defaultdict(list)
        mail_by_key: defaultdict[tuple[str, str], list[int]] = defaultdict(list)
        for li, m_set in enumerate(mail_comms):
            li_keys: set[tuple[str, str]] = set()
            for pid in m_set:
                mail_of[pid].append(li)
                if pid in full_keys:
                    li_keys |= full_keys[pid]
            for fk in li_keys:
                mail_by_key[fk].append(li)

        best_ctx: dict[tuple[int, int], tuple[dict, int, tuple]] = {}
        for g_set in chat_comms:
            if len(g_set) < CONTEXT_MIN_SHARED:
                continue
            singles = [
                pid for pid in g_set
                if pid not in self.me and (p := self.people.get(pid)) is not None
                and not p.full and p.singles and p.idents
            ]
            fulls = [
                pid for pid in g_set
                if pid not in self.me and (p := self.people.get(pid)) is not None
                and p.full and p.idents
            ]
            if not singles and not fulls:
                continue
            ub: Counter[int] = Counter()
            for pid in g_set:
                for li in mail_of.get(pid, ()):
                    ub[li] += 1
            for fk in {fk for pid in g_set for fk in full_keys.get(pid, ())}:
                for li in mail_by_key.get(fk, ()):
                    ub[li] += 1

            completing: list[tuple[int, int]] = []
            for li, bound in ub.items():
                if bound < CONTEXT_MIN_SHARED:
                    continue
                m_set = mail_comms[li]
                joined = g_set & m_set
                used_keys = {fk for pid in joined for fk in full_keys.get(pid, ())}
                gk = {fk for pid in (g_set - joined) for fk in full_keys.get(pid, ())} - used_keys
                lk = {fk for pid in (m_set - joined) for fk in full_keys.get(pid, ())} - used_keys
                k = min(len(g_set), len(m_set), len(joined) + len(gk & lk))
                if k >= CONTEXT_MIN_SHARED and (k * n_comm) / (len(g_set) * len(m_set)) >= CONTEXT_MIN_LIFT:
                    completing.append((li, k))
            if not completing:
                continue

            u_all: set[int] = set()
            best_k: dict[int, int] = {}
            for li, k in completing:
                u_all |= mail_comms[li]
                for pid in mail_comms[li]:
                    if pid in g_set or pid in self.me:
                        continue
                    pb = self.people.get(pid)
                    if pb is None or not pb.full or not pb.idents:
                        continue
                    if k > best_k.get(pid, 0):
                        best_k[pid] = k
            if not best_k:
                continue

            u_by_first: defaultdict[str, set[int]] = defaultdict(set)
            for pid in best_k:
                for name in self.people[pid].full:
                    u_by_first[name[0]].add(pid)

            for pid_a in singles:
                if pid_a in u_all:
                    continue
                for first in sorted(self.people[pid_a].singles):
                    raw = u_by_first.get(first, set()) | u_by_first.get(first[0], set())
                    cands = [
                        pid_b for pid_b in raw
                        if pid_b != pid_a
                        and any(_same_token(first, name[0]) for name in self.people[pid_b].full)
                    ]
                    if not (1 <= len(cands) <= TOP_FIRST):
                        continue
                    n_cands = len(cands)
                    unique = n_cands == 1
                    for pid_b in cands:
                        ctx = {"shared": best_k[pid_b], "candidates": n_cands, "unique": unique}
                        key = (min(pid_a, pid_b), max(pid_a, pid_b))
                        prev = best_ctx.get(key)
                        rank = (unique, -n_cands, ctx["shared"])
                        if prev is None or rank > (prev[0]["unique"], -prev[0]["candidates"], prev[0]["shared"]):
                            best_ctx[key] = (ctx, pid_a, ("first", first))

            if fulls:
                u_all_by_ends: defaultdict[tuple[str, str], set[int]] = defaultdict(set)
                for pid in u_all:
                    if pid in self.me:
                        continue
                    pu = self.people.get(pid)
                    if pu is not None and pu.full:
                        for name in pu.full:
                            for tok in name[1:]:
                                u_all_by_ends[(name[0], tok)].add(pid)

                for pid_a in fulls:
                    if pid_a in u_all:
                        continue
                    pa = self.people[pid_a]
                    for na in pa.full:
                        raw = u_by_first.get(na[0], set()) | u_by_first.get(na[0][0], set())
                        matched: list[tuple[int, str, tuple[str, ...]]] = []
                        for pid_b in raw:
                            if pid_b == pid_a:
                                continue
                            pb = self.people[pid_b]
                            best_rel = None
                            best_nb = None
                            for nb in pb.full:
                                rel = relation(na, nb)
                                if rel in ("same", "contained") and pa.names[na][0] == pb.names[nb][0]:
                                    if best_rel is None or _RANK[rel] < _RANK[best_rel]:
                                        best_rel, best_nb = rel, nb
                            if best_rel is not None and best_nb is not None:
                                matched.append((pid_b, best_rel, best_nb))
                        if len(matched) != 1:
                            continue
                        pid_b, rel, nb = matched[0]
                        small = na if len(na) <= len(nb) else nb
                        holders = u_all_by_ends.get((small[0], small[-1]), set()) | {pid_b}
                        if len(holders) != 1:
                            continue
                        ctx = {"shared": best_k[pid_b], "candidates": 1, "unique": True}
                        key = (min(pid_a, pid_b), max(pid_a, pid_b))
                        prev = best_ctx.get(key)
                        rank = (True, -1, ctx["shared"])
                        if prev is None or rank > (prev[0]["unique"], -prev[0]["candidates"], prev[0]["shared"]):
                            best_ctx[key] = (ctx, pid_a, ("full", rel, pid_a, na, pid_b, nb))

        for (x, y), (ctx, chat_pid, info) in best_ctx.items():
            if (pair := self._pair(x, y)) is None:
                continue
            if info[0] == "first":
                if "relation" not in pair:
                    pair["relation"] = "first_only"
                    pair["_first"] = info[1]
            else:
                _, rel, pid_a, na, pid_b, nb = info
                if "relation" not in pair or (pair["relation"] in _RANK and _RANK[rel] < _RANK[pair["relation"]]):
                    pair["relation"] = rel
                    pair["_names"] = {pid_a: na, pid_b: nb}
            pair["context"] = ctx
            pair["_context_chat"] = chat_pid

    # features ------------------------------------------------------------------------------

    def _rarity(self, name: tuple[str, ...]) -> dict:
        first, last = name[0], name[-1]
        expected = self.first_count[first] * self.token_count[last] / self.n_named
        carriers = len(self.by_ends.get((first, last), ()))
        return {"expected": round(expected, 3), "carriers": carriers, "class": rarity_class(expected)}

    def features(self, a: int, b: int, pair: dict) -> dict:
        """Features of the pair (a, b), in that order, with the points each one earned."""
        pa, pb = self.people[a], self.people[b]
        f: dict = {k: v for k, v in pair.items() if not k.startswith("_")}
        pts: dict[str, float] = {"base": BASE}
        f["names"] = name_check(pa, pb)
        rel = f.get("relation")
        if written := f.get("written"):
            f["written"] = {**written, "writer": "a" if pair["_writer"] == a else "b"}
            # One mention, by someone with no name to check against, is how an office or a
            # colleague passes on a contact ("fale com o professor em ..."), as often as how a
            # person gives their own new address: it counts as a shared mention until repeated.
            unnamed = not (pa.names or pa.singles) or not (pb.names or pb.singles)
            weak_once = written["n"] < 2 and unnamed
            key = "written_strong" if written["strong"] and not weak_once else "written_shared"
            if weak_once:   # every reader (auto_ok, extra_links, the page) sees the same weak mention
                f["written"]["strong"] = False
            pts[key] = POINTS[key]
            if written["n"] >= 2:
                pts["written_repeated"] = POINTS["written_repeated"]
        if rel == "other_middle":
            f["names"] = "other_middle"  # a clash of middle names, weighed by the relation itself
        if match := f.get("handle"):
            f["handle"] = {**match, "side": "a" if pair["_handle_of"] == a else "b"}
            pts["handle_match"] = POINTS["handle_match"]
        if f["names"] == "agree" and (written or match):
            pts["names_agree"] = POINTS["names_agree"]
        if f["names"] == "clash":
            pts["names_clash"] = POINTS["names_clash"]
        elif f["names"] == "profile_clash" and written:
            # A number written in a chat under another first name is, most of the time, a
            # contact passed on ("here is Pedro's number"), not the writer's own new number.
            pts["names_clash"] = POINTS["names_clash"] + POINTS["written_strong"] / 2
        if rel in ("same", "contained", "other_middle"):
            pts["same_name" if rel == "same" else rel] = POINTS["same_name" if rel == "same" else rel]
            na, nb = pair["_names"][a], pair["_names"][b]
            small = na if len(na) <= len(nb) else nb
            f["rarity"] = self._rarity(small)
            if pa.names[na][0] != pb.names[nb][0]:
                f["suffix_clash"] = True
                pts["suffix_clash"] = POINTS["suffix_clash"]
            f["name_source"] = sorted({pa.names[na][1], pb.names[nb][1]})
        elif rel == "local_part":
            pts["local_" + f["local_form"]] = POINTS["local_" + f["local_form"]]
            f["rarity"] = self._rarity(pair["_local_name"])
        elif rel == "first_only":
            count = self.first_count[pair["_first"]]
            f["first_count"] = count
            if not f.get("context"):
                if count <= 2:
                    pts["rare_first"] = POINTS["rare_first"]
                elif count > 50:
                    pts["common_first"] = POINTS["common_first"]
        if ctx := f.get("context"):
            if "_context_chat" in pair:
                ctx = {**ctx, "chat": "a" if pair["_context_chat"] == a else "b"}
                f["context"] = ctx
            if rel in ("same", "contained"):
                if ctx.get("unique"):
                    pts["context_name"] = POINTS["context_name"]
            else:
                pts["context_unique" if ctx.get("unique") else "context_some"] = (
                    POINTS["context_unique" if ctx.get("unique") else "context_some"]
                )
        if rarity := f.get("rarity"):
            key = {"rare": "rare_name", "uncommon": "uncommon_name", "common": "common_name"}.get(rarity["class"])
            if key:
                pts[key] = POINTS[key]
            if rarity["carriers"] >= 5:
                pts["many_carry_name"] = POINTS["many_carry_name"]

        f["sources"] = [sorted(pa.sources), sorted(pb.sources)]
        if pa.sources and pb.sources and not pa.sources & pb.sources:
            f["complementary"] = True
            pts["complementary"] = POINTS["complementary"]
        timing = {}
        for app in set(pa.chats) & set(pb.chats):
            (fa, la), (fb, lb) = pa.chats[app], pb.chats[app]
            overlap = min(la, lb) - max(fa, fb)
            if overlap > 90 * 86400:
                timing[app] = "parallel"
            elif -overlap <= 730 * 86400:
                timing[app] = "sequence"
        if timing:
            f["same_app"] = timing
            if "parallel" in timing.values():
                pts["parallel_chats"] = POINTS["parallel_chats"]
            else:
                pts["sequence"] = POINTS["sequence"]

        mutual = len((pa.contacts & pb.contacts) - {a, b})
        expected = len(pa.contacts) * len(pb.contacts) / self.n_social
        f["mutual"], f["mutual_expected"] = mutual, round(expected, 2)
        if mutual >= 5 and mutual >= 5 * expected + 2:
            pts["mutual_many"] = POINTS["mutual_many"]
        elif mutual >= 2 and mutual >= 3 * expected + 1:
            pts["mutual_some"] = POINTS["mutual_some"]
        if shared := len(pa.groups & pb.groups):
            f["shared_groups"] = shared
            pts["same_group"] = POINTS["same_group"]

        org = None
        domains = {d for d in pa.domains & pb.domains if d.split(".")[0] not in _FREE_MAIL}
        if domains:
            org = "domain"
            big = min(self.domain_count[d] for d in domains) > 50
            pts["same_big_org" if big else "same_org"] = POINTS["same_big_org" if big else "same_org"]
        elif pa.orgs & pb.orgs or any(
            len(label) >= 4 and label in o.replace(" ", "")
            for x, y in ((pa, pb), (pb, pa)) for o in x.orgs for d in y.domains
            if (label := d.split(".")[0]) not in _FREE_MAIL
        ):
            org = "org"
            pts["same_org"] = POINTS["same_org"]
        if org:
            f["same_org"] = org
        if (pa.countries & pb.cctlds) or (pb.countries & pa.cctlds):
            f["country"] = "match"
            pts["country_match"] = POINTS["country_match"]
        elif (pa.countries and pb.cctlds) or (pb.countries and pa.cctlds):
            f["country"] = "clash"
            pts["country_clash"] = POINTS["country_clash"]
        if conflict := self.exclusive.clash(a, b):
            f["conflict"] = conflict  # parallel chats already weigh as "parallel_chats"
            if conflict in CONFLICT_POINTS:
                pts[CONFLICT_POINTS[conflict]] = POINTS[CONFLICT_POINTS[conflict]]
        f["evidence"] = ("written" if written else "name" if rel in ("same", "contained", "other_middle")
                         else rel or ("handle" if match else "other"))
        f["points"] = pts
        return f


def names_apart(features: dict) -> bool:
    """NAMES_APART_SQL on one pair's features: written evidence with non-matching names
    (clash, profile_clash, unknown), or clashing saved names."""
    names = features.get("names")
    if features.get("written") is not None:
        return (names or "unknown") in ("clash", "profile_clash", "unknown")
    return names == "clash"


def prior_of(features: dict) -> float:
    return _sigmoid(sum(features["points"].values()))


def auto_ok(features: dict, prior: float, p_judge: float | None) -> bool:
    """Merge without asking: very likely, nothing against it, and a rare name or written
    evidence (theirs alone, and their names agree, or the judge, who read the sentence, is
    confident, or they wrote it in their own emails more than once while both sides have
    names). Repetition does not stand in for the judge when a side has no name or in chats:
    "my email is ..." and "the accountant's email is ..." look the same until someone reads
    them. Never when the two carry what one person has only one of, nor when one side would
    also join someone who conflicts with the other: those wait for the owner. An account whose
    @ is the other side's address counts when the full names agree and are not common ones, or
    when what agrees is less (a first name) and the judge is confident."""
    if combined(prior, p_judge) < AUTO or (p_judge is not None and p_judge < 0.5):
        return False
    if features.get("names") in ("clash", "profile_clash") or features.get("suffix_clash"):
        return False
    if features.get("conflict") or features.get("ambiguous"):
        return False
    written = features.get("written") or {}
    repeated = (written.get("n", 0) >= 2 and features.get("names") != "unknown"
                and "chat" not in written.get("channels", ()))
    if written.get("strong") and (features.get("names") == "agree" or repeated or (p_judge or 0) >= 0.8):
        return True
    if (features.get("context") or {}).get("unique") and p_judge is not None and p_judge >= 0.8:
        if ("parallel" not in (features.get("same_app") or {}).values()
                and "parallel_chats" not in (features.get("points") or {})):
            return True
    rarity, same_name = features.get("rarity", {}).get("class"), features.get("relation") in ("same", "contained")
    if features.get("handle") and features.get("names") == "agree" and (
            (same_name and rarity != "common") or (p_judge or 0) >= 0.8):
        return True
    return rarity == "rare" and same_name


# --- storing --------------------------------------------------------------------------------


def ensure_schema(con) -> None:
    version = db.get_meta(con, "match_candidates_version")
    if version not in (None, "1"):
        con.execute("DROP TABLE IF EXISTS match_candidates")
    con.executescript(SCHEMA)
    if version != "1":
        db.set_meta(con, "match_candidates_version", "1")
        con.commit()


def _anchor(p: Person, shared: set[int]) -> int:
    """A durable identity for one side: the smallest one nobody else holds."""
    own = [i for i in p.idents if i not in shared]
    return min(own or p.idents)


def generate(con) -> Counter:
    """Find candidates in the current people and store them. Owner verdicts are kept;
    pending pairs not found again are dropped. Returns aggregate counts."""
    ensure_schema(con)
    mailfacts.refresh(con)
    written = mentions(con)
    con.commit()   # what was read of the mail is kept, and nothing is held while the pairs are weighed
    people = load(con)
    matcher = Matcher(people, written, communities(con, people))
    matcher.generate()

    person_of: dict[int, int] = {}
    seen: Counter[int] = Counter()
    for pid, p in people.items():
        for iid in p.idents:
            person_of[iid] = pid
            seen[iid] += 1
    shared = {i for i, n in seen.items() if n > 1}

    def people_pair(x: int, y: int) -> tuple[int, int] | None:
        px, py = person_of.get(x), person_of.get(y)
        return (min(px, py), max(px, py)) if px is not None and py is not None and px != py else None

    verdicts = {key: same for a, b, same in con.execute("SELECT a, b, same FROM link_decisions")
                if (key := people_pair(a, b))}
    by_people = {key: row for row in con.execute("SELECT id, ident_a, ident_b, status, p_judge FROM match_candidates")
                 if (key := people_pair(row[1], row[2]))}

    now = int(time.time())
    kept: set[int] = set()
    counts: Counter = Counter()
    staged = []
    for (x, y), pair in matcher.pairs.items():
        old = by_people.get((x, y))
        if old:  # keep the identities the pair was first stored with
            ia, ib = old[1], old[2]
            a, b = person_of[ia], person_of[ib]
        else:
            ids = pair.get("_idents", {})
            ia, ib = ids.get(x) or _anchor(people[x], shared), ids.get(y) or _anchor(people[y], shared)
            a, b = x, y
            if ia > ib:
                ia, ib, a, b = ib, ia, y, x
        f = matcher.features(a, b, pair)
        prior = prior_of(f)
        if prior < STORE_MIN or (names_apart(f) and (x, y) not in verdicts and not (old and old[3] in ("confirmed", "rejected"))):
            continue
        verdict = verdicts.get((x, y))
        if verdict is not None:
            status = "confirmed" if verdict else "rejected"
        elif old and old[3] in ("confirmed", "rejected"):
            status = old[3]
        else:
            status = "auto" if auto_ok(f, prior, old[4] if old else None) else "pending"
        staged.append([old, a, b, ia, ib, f, prior, status])
    # One person cannot be the same as two others who are two people themselves (two LinkedIn
    # accounts, two numbers...): such pairs do not merge by themselves, the owner picks.
    partners: defaultdict[int, list] = defaultdict(list)
    for n, (_old, a, b, *_rest, status) in enumerate(staged):
        if status == "auto":
            partners[a].append((b, n))
            partners[b].append((a, n))
    for found in partners.values():
        for (p1, n1), (p2, n2) in combinations(found, 2):
            if matcher.exclusive.clash(p1, p2):
                for n in (n1, n2):
                    staged[n][5]["ambiguous"] = True
                    staged[n][7] = "pending"
    for old, a, b, ia, ib, f, prior, status in staged:
        if old:
            # An answer the owner gave since the candidates were read (`old`) stays.
            con.execute("UPDATE match_candidates SET uid_a = ?, uid_b = ?, features = ?, prior = ?,"
                        " status = CASE WHEN status = ? THEN ? ELSE status END WHERE id = ?",
                        (people[a].uid, people[b].uid, json.dumps(f), prior, old[3], status, old[0]))
            kept.add(old[0])
        else:
            cur = con.execute(
                "INSERT OR IGNORE INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (people[a].uid, people[b].uid, ia, ib, json.dumps(f), prior, status, now))
            if cur.rowcount:
                kept.add(cur.lastrowid)
        counts[("evidence", f["evidence"])] += 1
        counts[("band", _band(prior))] += 1
        counts[("status", status)] += 1
        counts["conflict"] += bool(f.get("conflict"))
        counts["ambiguous"] += bool(f.get("ambiguous"))
    # Pending pairs not found again are stale; an 'auto' pair that already merged stays (it is
    # why the two are one person now), one whose two sides are still apart lost its evidence.
    # A merged one that the rule for merging alone no longer allows goes back to pending: the
    # next `contacts people` sets its sides apart again and the judge reads it.
    for cid, ia, ib, status, features, prior, p_judge in con.execute(
            "SELECT id, ident_a, ident_b, status, features, prior, p_judge FROM match_candidates").fetchall():
        if cid in kept or status in ("confirmed", "rejected"):
            continue
        apart = person_of.get(ia) is not None and person_of.get(ib) is not None and person_of[ia] != person_of[ib]
        if status == "pending" or apart:
            con.execute("DELETE FROM match_candidates WHERE id = ?", (cid,))
            counts["dropped"] += 1
        elif status == "auto" and not (json.loads(features).get("calib_auto") or auto_ok(json.loads(features), prior, p_judge)):
            con.execute("UPDATE match_candidates SET status = 'pending' WHERE id = ?", (cid,))
            counts["reopened"] += 1
    con.commit()
    cal_summary = apply_calibration(con)
    counts["calib_active"] = int(bool(cal_summary.get("active")))
    counts["calib_auto"] = int(cal_summary.get("auto_promoted", 0))
    counts["skipped_blocks"] = len(matcher.skipped_blocks)
    counts["written_pairs"] = len(matcher.written)
    counts["written_strong"] = sum(1 for w in matcher.written.values() if w["strong"])
    counts["written_chat"] = sum(1 for w in matcher.written.values() if "chat" in w["channels"])
    counts["written_email"] = sum(1 for w in matcher.written.values() if "email" in w["channels"])
    return counts


def _calib_auto_safe(f: dict, p_judge: float | None) -> bool:
    """Safety gate before a calibrated high-confidence pair may auto-merge."""
    if p_judge is not None and p_judge < 0.5:
        return False
    if f.get("names") in ("clash", "profile_clash") or f.get("suffix_clash"):
        return False
    if f.get("conflict") or f.get("ambiguous"):
        return False
    return True


def apply_calibration(con, force: bool = False) -> dict:
    """Train/update the owner-calibrated model (incremental by hash) and, when the owner
    turned on `review_calib_auto_merge`, promote safe high-confidence pairs to `auto`.

    The cutoff and the scores move a little at every training, with no new word from the
    owner. A pair already merged is only undone when its score falls CALIB_KEEP_MARGIN below
    the cutoff (or something now speaks against it), so people do not come apart and together
    again from one update to the next."""
    from . import resolve_calib, settings

    summary = resolve_calib.train_and_score(con, force=force)
    if not _has(con, "match_candidates"):
        return summary
    cal = resolve_calib.scores(con)
    auto_on = bool(settings.get("review_calib_auto_merge"))
    cutoff = (resolve_calib.state(con) or {}).get("high_cutoff") if cal else None
    keep_from = cutoff - CALIB_KEEP_MARGIN if cutoff is not None else math.inf
    promoted = 0
    reopened = 0
    rows = con.execute(
        "SELECT id, features, prior, p_judge, status FROM match_candidates WHERE status IN ('pending', 'auto')"
    ).fetchall()
    for cid, features_json, prior, p_judge, status in rows:
        try:
            f = json.loads(features_json) if features_json else {}
        except ValueError:
            f = {}
        entry = cal.get(cid)
        if status == "pending":
            if auto_on and entry and entry[1] == "high" and _calib_auto_safe(f, p_judge):
                f["calib_auto"] = True
                f["calib_reason"] = entry[2]
                # Only if it still waits: the owner may have answered since the pairs were read.
                promoted += con.execute("UPDATE match_candidates SET features = ?, status = 'auto'"
                                        " WHERE id = ? AND status = 'pending'",
                                        (json.dumps(f, ensure_ascii=False), cid)).rowcount
        elif status == "auto" and f.get("calib_auto"):
            keep = auto_on and entry and entry[0] >= keep_from and _calib_auto_safe(f, p_judge)
            if not keep and not auto_ok(f, prior, p_judge):
                f.pop("calib_auto", None)
                f.pop("calib_reason", None)
                reopened += con.execute("UPDATE match_candidates SET features = ?, status = 'pending'"
                                        " WHERE id = ? AND status = 'auto'",
                                        (json.dumps(f, ensure_ascii=False), cid)).rowcount
    con.commit()
    summary["auto_promoted"] = promoted
    summary["calib_reopened"] = reopened
    return summary


def _band(p: float) -> str:
    for edge, label in ((0.25, "<25%"), (0.5, "25-50%"), (0.75, "50-75%"), (AUTO, f"75-{AUTO:.0%}")):
        if p < edge:
            return label
    return f">={AUTO:.0%}"


# --- what people.py applies -----------------------------------------------------------------

STRENGTH = ("owner", "written", "name", "calib", "judge")


def extra_links(con) -> list[tuple[int, int, str]]:
    """(identity a, identity b, evidence) that people.py must join: the owner's 'same person'
    verdicts and the candidates that merged by themselves. Strongest first."""
    links: dict[tuple[int, int], str] = {}
    for a, b, same in con.execute("SELECT a, b, same FROM link_decisions"):
        if same and a != b:
            links[(min(a, b), max(a, b))] = "owner"
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'match_candidates'").fetchone():
        for a, b, status, features, p_judge in con.execute(
            "SELECT ident_a, ident_b, status, features, p_judge FROM match_candidates WHERE status IN ('auto', 'confirmed')"
        ):
            f = json.loads(features)
            evidence = ("owner" if status == "confirmed" else "calib" if f.get("calib_auto")
                        else "written" if f.get("written", {}).get("strong")
                        else "judge" if p_judge is not None else "name")
            links.setdefault((a, b), evidence)
    banned = forbidden(con)
    return sorted(((a, b, ev) for (a, b), ev in links.items() if frozenset((a, b)) not in banned),
                  key=lambda x: (STRENGTH.index(x[2]), x[0], x[1]))


def forbidden(con) -> set[frozenset]:
    """Pairs of identities that must never end up in one person: the owner said so."""
    out = {frozenset((a, b)) for a, b, same in con.execute("SELECT a, b, same FROM link_decisions")
           if not same and a != b}
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'match_candidates'").fetchone():
        out |= {frozenset((a, b)) for a, b in con.execute(
            "SELECT ident_a, ident_b FROM match_candidates WHERE status = 'rejected'")}
    return out


class Guard:
    """Refuses a union that would put two identities the owner kept apart into one person.

    people.py marks each node with the identity ids it carries before any union, asks
    `allows(ra, rb)` before joining two components and calls `joined(ra, rb)` after
    (rb merged into ra). Only identities named in a forbidden pair are tracked."""

    def __init__(self, pairs) -> None:
        self.enemies: defaultdict[int, set[int]] = defaultdict(set)
        for pair in pairs:
            if len(pair) == 2:
                a, b = tuple(pair)
                self.enemies[a].add(b)
                self.enemies[b].add(a)
        self.inside: dict = {}   # root -> guarded identities in its component
        self.refused = 0

    def mark(self, root, identity_ids) -> None:
        guarded = {i for i in identity_ids if i in self.enemies}
        if guarded:
            self.inside.setdefault(root, set()).update(guarded)

    def allows(self, ra, rb) -> bool:
        a, b = self.inside.get(ra), self.inside.get(rb)
        if a and b and any(self.enemies[i] & b for i in a):
            self.refused += 1
            return False
        return True

    def joined(self, ra, rb) -> None:
        if rb in self.inside:
            self.inside.setdefault(ra, set()).update(self.inside.pop(rb))


# --- the owner decides ----------------------------------------------------------------------


def decide(con, candidate_id: int | None, same: bool, idents: tuple[int, int] | None = None, *,
           commit: bool = True) -> None:
    """Record the owner's verdict, by identity (durable), and on the candidate. The page sends
    the two identities too: `contacts matches` renumbers candidates while a page is open, and
    the owner's word must land on the pair he saw, whatever its number now. With `commit`
    False the caller commits: an answer about many pairs is kept whole or not at all."""
    row = con.execute("SELECT ident_a, ident_b FROM match_candidates WHERE id = ?", (candidate_id,)).fetchone() \
        if candidate_id is not None else None
    if idents and all(isinstance(i, int) for i in idents) and idents[0] != idents[1]:
        row = idents
    if row is None:
        raise KeyError(candidate_id)
    a, b = min(row), max(row)
    con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ?", (b, a))
    con.execute("INSERT OR REPLACE INTO link_decisions(a, b, same) VALUES (?, ?, ?)", (a, b, int(same)))
    con.execute("UPDATE match_candidates SET status = ?, decided_at = ? WHERE (ident_a = ? AND ident_b = ?)"
                " OR (ident_a = ? AND ident_b = ?)",
                ("confirmed" if same else "rejected", int(time.time()), a, b, b, a))
    # The same two people may be asked about through other identities of theirs (A's e-mail
    # with B's phone, then B's e-mail with A's phone): one answer is about the people.
    side = {a: None, b: None}
    for iid in (a, b) if _has(con, "person_identities") else ():
        row = con.execute("SELECT MIN(person_id) FROM person_identities WHERE identity_id = ?", (iid,)).fetchone()
        side[iid] = row[0] if row else None
    if side[a] is not None and side[b] is not None and side[a] != side[b]:
        con.execute(
            "UPDATE match_candidates SET status = ?, decided_at = ? WHERE status = 'pending' AND id IN ("
            " SELECT c.id FROM match_candidates c"
            " JOIN person_identities x ON x.identity_id = c.ident_a JOIN person_identities y ON y.identity_id = c.ident_b"
            " WHERE (x.person_id = ? AND y.person_id = ?) OR (x.person_id = ? AND y.person_id = ?))",
            ("confirmed" if same else "rejected", int(time.time()), side[a], side[b], side[b], side[a]))
    if commit:
        con.commit()


def _decided_people(con) -> set[frozenset]:
    """The pairs of people (this build) the owner already answered about, through any of
    their identities."""
    if not _has(con, "person_identities"):
        return set()
    person = "(SELECT MIN(person_id) FROM person_identities WHERE identity_id = {})"
    return {frozenset((a, b)) for a, b in con.execute(
        f"SELECT {person.format('d.a')}, {person.format('d.b')} FROM link_decisions d")
        if a is not None and b is not None and a != b}


def _include_distant(include_distant: bool | None) -> bool:
    if include_distant is not None:
        return include_distant
    from . import settings

    return bool(settings.get("review_include_distant"))


def _closeness_map(con) -> dict[int, float]:
    """person_id -> max(today, peak * 0.6); empty dict when closeness was not computed yet."""
    if not _has(con, "closeness"):
        return {}
    return dict(con.execute(
        "SELECT person_id, MAX(COALESCE(today, 0), COALESCE(peak, 0) * 0.6) FROM closeness"
    ))


def _queue_items(con, statuses: tuple[str, ...] = ("pending",),
                 include_unlikely: bool = False, include_distant: bool | None = None) -> list[dict]:
    """All eligible candidate items in queue order (before slicing to limit)."""
    from . import resolve_calib

    ensure_schema(con)
    kinds.ensure(con)
    marks = ",".join("?" * len(statuses))
    near = _closeness_map(con)
    skip_distant = bool(near) and not _include_distant(include_distant)
    cal = resolve_calib.scores(con)
    holder: dict[int, tuple[int, str, str, str]] = {}
    if _has(con, "person_identities") and _has(con, "people"):
        for iid, pid, uid, name, kind in con.execute(
            "SELECT pi.identity_id, p.id, p.uid, p.name, p.kind FROM person_identities pi"
            " JOIN people p ON p.id = pi.person_id WHERE pi.identity_id IN"
            f" (SELECT ident_a FROM match_candidates WHERE status IN ({marks})"
            f" UNION SELECT ident_b FROM match_candidates WHERE status IN ({marks}))"
            " ORDER BY pi.identity_id, p.id", (*statuses, *statuses)
        ):
            holder.setdefault(iid, (pid, uid, name, kind))
    rows = con.execute(
        f"SELECT id, ident_a, ident_b, features, prior, p_judge, model, status FROM match_candidates"
        f" WHERE status IN ({marks})", statuses).fetchall()
    out = []
    for cid, ia, ib, features, prior, p_judge, model, status in rows:
        ra, rb = holder.get(ia), holder.get(ib)
        if not ra or not rb or ra[0] == rb[0]:
            continue
        if ra[3] != kinds.PESSOA or rb[3] != kinds.PESSOA:
            continue   # an organisation on either side: not a question about people
        weight = max(near.get(ra[0], 0.0), near.get(rb[0], 0.0))
        if skip_distant and weight <= 0:
            continue   # neither side has any closeness: excluded by default
        f = json.loads(features)
        cal_entry = cal.get(cid)
        p_cal = cal_entry[0] if cal_entry else None
        cal_band = cal_entry[1] if cal_entry else None
        cal_reason = resolve_calib.localize_reason(cal_entry[2]) if cal_entry else None
        p = p_cal if p_cal is not None else combined(prior, p_judge)
        unlikely = (
            (p_judge is not None and p_judge < LIKELY_DIFFERENT and f.get("names") != "agree")
            or names_apart(f)
            or cal_band == "low"
        )
        if unlikely and p_judge is not None and p_cal is None:
            p = min(p, p_judge * 2)  # the judge and the names against one rule: show it as unlikely
        out.append({
            "id": cid, "status": status, "prior": prior, "p_judge": p_judge, "p_calibrated": p_cal,
            "calib_band": cal_band, "calib_reason": cal_reason, "model": model, "p": p,
            "likely_different": unlikely, "evidence": f.get("evidence"), "features": f,
            "a": {"person_id": ra[0], "uid": ra[1], "name": ra[2], "identity_id": ia},
            "b": {"person_id": rb[0], "uid": rb[1], "name": rb[2], "identity_id": ib},
            "_near": weight,
        })
    if not include_unlikely:  # the judge and the names both say two people: not worth the owner's time
        out = [c for c in out if not c["likely_different"]]
    out.sort(key=lambda c: (c["likely_different"], -round(c["_near"] / 5), abs(c["p"] - 0.5), -(c["p_calibrated"] if c["p_calibrated"] is not None else c["prior"])))
    # One question per pair of people, whichever side each is on, and none he already answered.
    seen = _decided_people(con) if "pending" in statuses else set()
    unique = []
    for c in out:
        pair = frozenset((c["a"]["person_id"], c["b"]["person_id"]))
        if pair not in seen:
            seen.add(pair)
            unique.append(c)
    for c in unique:
        del c["_near"]
    return unique


def queue_count(con, include_unlikely: bool = False, include_distant: bool | None = None) -> int:
    """Exact count of pairs waiting in `review_queue` under the current preferences."""
    if not _has(con, "match_candidates"):
        return 0
    return len(_queue_items(con, statuses=("pending",), include_unlikely=include_unlikely,
                            include_distant=include_distant))


LIKELY_BATCH = 0.75     # pairs at least this likely are offered in a list, marked "same person"
UNLIKELY_BATCH = 0.15   # and pairs at most this likely, marked "different people"


def likely_pairs(con, limit: int = 30, include_distant: bool | None = None) -> tuple[list[dict], int]:
    """The queue's surest pairs, surest first, for deciding in bulk ("Em lote"): (the first
    `limit`, how many there are). Each item carries `start`, the answer its row starts with:
    "same" from LIKELY_BATCH up, "diff" from UNLIKELY_BATCH down. Pairs that carry what one
    person has only one of, or that would join one side to two people, are left to be seen
    one at a time."""
    items = [c for c in _queue_items(con, include_distant=include_distant)
             if (c["p"] >= LIKELY_BATCH or c["p"] <= UNLIKELY_BATCH)
             and not c["features"].get("conflict") and not c["features"].get("ambiguous")]
    for c in items:
        c["start"] = "same" if c["p"] >= LIKELY_BATCH else "diff"
    items.sort(key=lambda c: -abs(c["p"] - 0.5))
    return items[:limit], len(items)


def review_queue(con, limit: int = 50, statuses: tuple[str, ...] = ("pending",),
                 include_unlikely: bool = False, include_distant: bool | None = None) -> list[dict]:
    """Candidates for the owner, with both sides as they are now. Order: first the pairs
    the rules and the judge do not contradict, the people closest to the owner (today or at
    their peak) first and, among equals, the most uncertain; last the pairs the judge reads
    as two people (p_judge < LIKELY_DIFFERENT) while the names do not agree, flagged
    `likely_different` (a rule alone, against the judge and the names, is weak).
    Pairs where neither side has any closeness leave the queue by default (preference
    `review_include_distant`). Pairs whose two identities already sit in one person are left
    out: those are reviewed as links of that person (`merged_pairs_for_review`)."""
    return _queue_items(con, statuses=statuses, include_unlikely=include_unlikely,
                        include_distant=include_distant)[:limit]


# --- grouped review: stars ("Quem é esta?") and homonym piles -------------------------------


def star_questions(con, limit: int = 30, include_distant: bool | None = None) -> list[dict]:
    """Single-name profiles with >= 2 pending candidate pairs: one question per profile
    ("Quem é esta?") instead of N separate pairs."""
    if not _has(con, "match_candidates"):
        return []
    items = _queue_items(con, statuses=("pending",), include_unlikely=False, include_distant=include_distant)
    if not items:
        return []
    near = _closeness_map(con)
    word_count = {side["person_id"]: len(tokens(side["name"])[0]) for c in items for side in (c["a"], c["b"])}

    stars: defaultdict[int, list[tuple[dict, dict, dict]]] = defaultdict(list)
    for c in items:
        pa, pb = c["a"]["person_id"], c["b"]["person_id"]
        wa, wb = word_count[pa], word_count[pb]
        is_first = c["features"].get("relation") == "first_only"
        if not (is_first or (wa == 1) != (wb == 1)):
            continue
        if wa == 1 and wb != 1:
            hub, other = c["a"], c["b"]
        elif wb == 1 and wa != 1:
            hub, other = c["b"], c["a"]
        elif is_first:
            hub, other = (c["a"], c["b"]) if wa <= wb else (c["b"], c["a"])
        else:
            continue
        stars[hub["person_id"]].append((hub, other, c))

    out = []
    for hub_pid, edges in stars.items():
        if len(edges) < 2:
            continue
        # Deduplicate candidates by person_id, keeping highest probability edge.
        by_other: dict[int, tuple[dict, dict, dict]] = {}
        for hub, other, c in edges:
            opid = other["person_id"]
            if opid not in by_other or c["p"] > by_other[opid][2]["p"]:
                by_other[opid] = (hub, other, c)
        if len(by_other) < 2:
            continue
        ranked = sorted(by_other.values(), key=lambda t: (-t[2]["p"], -near.get(t[1]["person_id"], 0.0)))
        hub_side = ranked[0][0]
        max_near = max([near.get(hub_pid, 0.0), *(near.get(t[1]["person_id"], 0.0) for t in ranked)])
        out.append({
            "key": hub_side["uid"],
            "hub": dict(hub_side),
            "n_pairs": len(ranked),
            "candidates": [
                {
                    "candidate_id": c["id"],
                    "hub_identity_id": hub["identity_id"],
                    "person_id": other["person_id"],
                    "uid": other["uid"],
                    "name": other["name"],
                    "identity_id": other["identity_id"],
                    "p": c["p"],
                    "prior": c["prior"],
                    "p_calibrated": c.get("p_calibrated"),
                    "calib_reason": c.get("calib_reason"),
                    "evidence": c.get("evidence"),
                    "facts": pair_fact_msgs(c["features"]),
                }
                for hub, other, c in ranked
            ],
            "_near": max_near,
        })
    out.sort(key=lambda s: (-round(s["_near"] / 5), -s["n_pairs"], s["key"]))
    for s in out:
        del s["_near"]
    return out[:limit]


def decide_star(con, pairs: list[tuple[int, int]],
                chosen_ident: int | list[int] | tuple[int, ...] | set[int] | None) -> dict:
    """Resolve a whole star in one shot: `chosen_ident` may be None (reject every pair),
    a single candidate identity_id, or a sequence of 1+ chosen candidate identity_ids
    (confirming every chosen candidate with the hub and every pair among the chosen
    candidates, while rejecting all unchosen candidates with the hub)."""
    clean: list[tuple[int, int]] = []
    for item in pairs:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("pares inválidos")
        a, b = int(item[0]), int(item[1])
        if a == b:
            raise ValueError("identidades iguais")
        clean.append((a, b))
    if not clean:
        raise ValueError("nenhum par na estrela")
    if chosen_ident is None:
        chosen_list: list[int] = []
    elif isinstance(chosen_ident, bool):
        raise ValueError("candidato inválido")
    elif isinstance(chosen_ident, int):
        chosen_list = [int(chosen_ident)]
    elif isinstance(chosen_ident, (list, tuple, set)):
        chosen_list = []
        seen_c: set[int] = set()
        for raw in chosen_ident:
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ValueError("candidato inválido")
            val = int(raw)
            if val not in seen_c:
                seen_c.add(val)
                chosen_list.append(val)
    else:
        raise ValueError("candidato inválido")

    for cid in chosen_list:
        if not any(cid in p for p in clean):
            raise ValueError("candidato escolhido não pertence à estrela")

    chosen_set = set(chosen_list)
    confirmed = 0
    rejected = 0
    written: set[tuple[int, int]] = set()
    for a, b in clean:
        key = (min(a, b), max(a, b))
        if key in written:
            continue
        written.add(key)
        same = (a in chosen_set) or (b in chosen_set)
        decide(con, None, same, (a, b), commit=False)
        if same:
            confirmed += 1
        else:
            rejected += 1
    for c1, c2 in combinations(chosen_list, 2):
        key = (min(c1, c2), max(c1, c2))
        if key in written:
            continue
        written.add(key)
        decide(con, None, True, (c1, c2), commit=False)
        confirmed += 1
    con.commit()
    return {"confirmed": confirmed, "rejected": rejected, "decided": len(written)}


def _joined(pairs) -> dict[int, int]:
    """Each node of `pairs` -> the node standing for the group the pairs join it to."""
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in pairs:
        parent[find(b)] = find(a)
    return {x: find(x) for x in list(parent)}


def homonym_groups(con, limit: int = 30, include_distant: bool | None = None) -> list[dict]:
    """Connected groups of >= 3 pending profiles sharing the same full name: sort into piles
    once instead of deciding N*(N-1)/2 individual pairs."""
    if not _has(con, "match_candidates"):
        return []
    items = _queue_items(con, statuses=("pending",), include_unlikely=False, include_distant=include_distant)
    if not items:
        return []
    near = _closeness_map(con)
    full_key = {side["person_id"]: words for c in items for side in (c["a"], c["b"])
                if len(words := tokens(side["name"])[0]) >= 2}

    edges: list[dict] = []
    for c in items:
        if c["features"].get("relation") != "same":
            continue
        pa, pb = c["a"]["person_id"], c["b"]["person_id"]
        ka, kb = full_key.get(pa), full_key.get(pb)
        if ka is not None and kb is not None and ka != kb:
            continue
        edges.append(c)

    group = _joined((c["a"]["person_id"], c["b"]["person_id"]) for c in edges)
    comp_edges: defaultdict[int, list[dict]] = defaultdict(list)
    comp_profiles: defaultdict[int, dict[int, dict]] = defaultdict(dict)
    for c in edges:
        r = group[c["a"]["person_id"]]
        comp_edges[r].append(c)
        for side in (c["a"], c["b"]):
            comp_profiles[r].setdefault(side["person_id"], dict(side))

    out = []
    for r, prof_map in comp_profiles.items():
        if len(prof_map) < 3:
            continue
        profiles = sorted(prof_map.values(), key=lambda p: (-near.get(p["person_id"], 0.0), p["uid"]))
        group_name = next((p["name"] for p in profiles if p.get("name")), "")
        max_near = max(near.get(p["person_id"], 0.0) for p in profiles)
        g_edges = [
            {
                "candidate_id": c["id"],
                "a": c["a"]["uid"], "b": c["b"]["uid"],
                "ident_a": c["a"]["identity_id"], "ident_b": c["b"]["identity_id"],
                "p": c["p"],
            }
            for c in comp_edges[r]
        ]
        out.append({
            "key": f"h-{min(prof_map)}",
            "name": group_name,
            "n_profiles": len(profiles),
            "n_pairs": len(g_edges),
            "profiles": profiles,
            "edges": g_edges,
            "_near": max_near,
        })
    out.sort(key=lambda g: (-round(g["_near"] / 5), -g["n_pairs"], g["key"]))
    for g in out:
        del g["_near"]
    return out[:limit]


def decide_homonyms(con, piles: list[list[int]]) -> dict:
    """Turn a partition of homonym profiles into link decisions: profiles in the same pile
    become same=1, and profiles in different piles become same=0."""
    if not isinstance(piles, list) or not piles:
        raise ValueError("envie ao menos uma pilha")
    clean_piles: list[list[int]] = []
    seen: set[int] = set()
    for pile in piles:
        if not isinstance(pile, list) or not pile:
            continue
        ids = []
        for raw in pile:
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ValueError("identidade inválida na pilha")
            if raw in seen:
                raise ValueError("uma ficha não pode estar em duas pilhas")
            seen.add(raw)
            ids.append(raw)
        clean_piles.append(ids)
    if len(seen) < 2:
        raise ValueError("escolha ao menos duas fichas")

    same_pairs: list[tuple[int, int]] = []
    diff_pairs: list[tuple[int, int]] = []
    for pile in clean_piles:
        for a, b in combinations(pile, 2):
            same_pairs.append((min(a, b), max(a, b)))
    for i in range(len(clean_piles)):
        for j in range(i + 1, len(clean_piles)):
            for a in clean_piles[i]:
                for b in clean_piles[j]:
                    diff_pairs.append((min(a, b), max(a, b)))

    for same, pairs in ((True, same_pairs), (False, diff_pairs)):
        for pair in pairs:
            decide(con, None, same, pair, commit=False)
    con.commit()
    return {"same_pairs": len(same_pairs), "diff_pairs": len(diff_pairs),
            "decided": len(same_pairs) + len(diff_pairs)}


# --- undoing what was joined without the owner ------------------------------------------------

# Links people.py makes by itself, weakest first: what the owner may want to undo.
REVIEWABLE = ("calib", "judge", "approx", "name", "written", "signature")


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _ids(values) -> set[int]:
    try:
        return {int(v) for v in values}
    except (TypeError, ValueError):
        raise ValueError("identidades devem ser números") from None


def separate(con, keep, apart) -> int:
    """The owner: the identities in `apart` are not the same person as those in `keep`.
    Every pair across is kept apart (`link_decisions` same=0, which `forbidden` and the
    Guard honour), so no other link can bridge the two sides again, and candidates across
    are rejected. Returns how many pairs were written; takes effect on the next `contacts people`."""
    keep, apart = _ids(keep), _ids(apart)
    if not keep or not apart or keep & apart:
        raise ValueError("dois lados disjuntos e não vazios")
    rows = sorted({(min(x, y), max(x, y)) for x in keep for y in apart})
    con.executemany("DELETE FROM link_decisions WHERE a = ? AND b = ?", [(b, a) for a, b in rows])
    con.executemany("INSERT OR REPLACE INTO link_decisions(a, b, same) VALUES (?, ?, 0)", rows)
    if _has(con, "match_candidates"):
        across, now = set(rows), int(time.time())
        for cid, ia, ib in con.execute(
                "SELECT id, ident_a, ident_b FROM match_candidates WHERE status != 'rejected'").fetchall():
            if (min(ia, ib), max(ia, ib)) in across:
                con.execute("UPDATE match_candidates SET status = 'rejected', decided_at = ? WHERE id = ?", (now, cid))
    con.commit()
    return len(rows)


def split(con, uid: str, identity_ids) -> dict:
    """The owner, on a person's page: these identities are someone else. `uid` is the person's
    (an old uid that a merge absorbed is followed); `identity_ids` must be some, not all, of
    the person's identities. Takes effect on the next `contacts people`."""
    from .people import live_uid

    current = live_uid(con, uid)
    row = con.execute("SELECT id FROM people WHERE uid = ?", (current,)).fetchone() if current else None
    if row is None:
        raise KeyError(uid)
    mine = {r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (row[0],))}
    apart = _ids(identity_ids)
    if not apart or not apart < mine:
        raise ValueError("escolha algumas, não todas, das identidades desta pessoa")
    n = separate(con, mine - apart, apart)
    return {"uid": current, "pairs": n, "keep": len(mine - apart), "apart": len(apart)}


def person_links(con, person_id: int) -> list[dict]:
    """How one person was assembled by the last `contacts people`: every link in order, with its
    evidence, the identity that matched on each side and every identity on each side."""
    if not _has(con, "person_merges"):
        return []
    return [{"evidence": ev, "ident_a": ia, "ident_b": ib, "a": json.loads(sa), "b": json.loads(sb)}
            for ev, ia, ib, sa, sb in con.execute(
                "SELECT evidence, ident_a, ident_b, side_a, side_b FROM person_merges WHERE person_id = ?"
                " ORDER BY seq", (person_id,))]


_MESSENGER_ORIGINS = ("whatsapp", "telegram", "signal")


def _side_period(con, packed: str) -> dict | None:
    """First and last ISO date and total message count across a side's identities: emails
    from/to them, one-to-one chat messages where the identity is a member, and group messages
    sent by that identity."""
    first_ts: int | None = None
    last_ts: int | None = None
    total = 0

    def acc(f_ts, l_ts, n) -> None:
        nonlocal first_ts, last_ts, total
        if not n:
            return
        total += int(n)
        if f_ts is not None:
            first_ts = f_ts if first_ts is None else min(first_ts, f_ts)
        if l_ts is not None:
            last_ts = l_ts if last_ts is None else max(last_ts, l_ts)

    if _has(con, "messages") and _has(con, "message_addresses") and _has(con, "addresses"):
        lines = mailfacts.lines(con)
        if _has(con, "message_flags"):
            row = con.execute(
                f"""
                SELECT MIN(m.ts), MAX(m.ts), COUNT(DISTINCT m.id)
                FROM identities i
                JOIN addresses ad ON ad.email = i.value
                JOIN message_addresses a ON a.address_id = ad.id
                JOIN message_flags f ON f.message_id = a.message_id
                JOIN {lines} m ON m.id = a.message_id
                WHERE i.kind = 'email' AND i.id IN (SELECT value FROM json_each(?))
                  AND m.ts IS NOT NULL AND f.is_spam = 0 AND f.is_draft = 0
                  AND ((a.role = 'from' AND f.from_me = 0 AND f.is_bulk = 0)
                    OR (a.role IN ('to', 'cc', 'bcc') AND f.from_me = 1))
                """,
                (packed,),
            ).fetchone()
        else:
            row = con.execute(
                f"""
                SELECT MIN(m.ts), MAX(m.ts), COUNT(DISTINCT m.id)
                FROM identities i
                JOIN addresses ad ON ad.email = i.value
                JOIN message_addresses a ON a.address_id = ad.id
                JOIN {lines} m ON m.id = a.message_id
                WHERE i.kind = 'email' AND i.id IN (SELECT value FROM json_each(?))
                  AND m.ts IS NOT NULL AND a.role IN ('from', 'to', 'cc', 'bcc')
                """,
                (packed,),
            ).fetchone()
        if row:
            acc(*row)

    if _has(con, "chat_members") and _has(con, "chat_threads") and _has(con, "chat_messages"):
        row = con.execute(
            """
            SELECT MIN(m.ts), MAX(m.ts), COUNT(DISTINCT m.id)
            FROM chat_members cm
            JOIN chat_threads t ON t.id = cm.thread_id
            JOIN chat_messages m ON m.thread_id = t.id
              AND (t.is_group = 0 OR m.sender_id = cm.identity_id)
            WHERE cm.identity_id IN (SELECT value FROM json_each(?)) AND m.ts IS NOT NULL
            """,
            (packed,),
        ).fetchone()
        if row:
            acc(*row)

    if not total or first_ts is None or last_ts is None:
        return None
    return {
        "first": datetime.fromtimestamp(first_ts, timezone.utc).strftime("%Y-%m-%d"),
        "last": datetime.fromtimestamp(last_ts, timezone.utc).strftime("%Y-%m-%d"),
        "n": total,
    }


def _side(con, ids: list[int], person_id: int) -> dict:
    """One side of a link, for the owner's eyes (local page only): identities, entries, names,
    messenger profile names, and activity period."""
    packed = json.dumps(ids)
    idents = [{"id": i, "kind": k, "value": v} for i, k, v in con.execute(
        "SELECT id, kind, value FROM identities WHERE id IN (SELECT value FROM json_each(?)) ORDER BY kind, value",
        (packed,))]
    from .sources_twitter import handles

    for i in idents:
        if i["kind"] == "twitter" and (handle := handles(con, [i["id"]]).get(i["id"])):
            i["handle"] = handle
    cards = []
    profile_names = []
    if _has(con, "cards"):
        seen_cards: set[tuple[str, str, str, str]] = set()
        seen_prof: set[tuple[str, str]] = set()
        for o, n, nick, org, t in con.execute(
            "SELECT DISTINCT c.origin, c.name, c.nickname, c.org, c.title FROM person_cards pc"
            " JOIN cards c ON c.id = pc.card_id JOIN card_identities ci ON ci.card_id = c.id"
            " WHERE pc.person_id = ? AND ci.identity_id IN (SELECT value FROM json_each(?))",
            (person_id, packed),
        ):
            ck = (o, n or "", org or "", t or "")
            if ck not in seen_cards:
                seen_cards.add(ck)
                cards.append({"origin": o, "name": n or "", "org": org or "", "title": t or ""})
            clean_nick = (nick or "").strip()
            if o in _MESSENGER_ORIGINS and clean_nick and (o, clean_nick) not in seen_prof:
                seen_prof.add((o, clean_nick))
                profile_names.append({"origin": o, "name": clean_nick})
    names = list(dict.fromkeys(person_name(c["name"]) for c in cards if person_name(c["name"])))
    if _has(con, "message_addresses"):
        for (raw,) in con.execute(
            "SELECT a.name FROM identities i JOIN addresses ad ON ad.email = i.value"
            " JOIN message_addresses a ON a.address_id = ad.id WHERE i.kind = 'email'"
            " AND i.id IN (SELECT value FROM json_each(?)) AND a.name IS NOT NULL AND a.name != ''"
            " GROUP BY a.name ORDER BY COUNT(*) DESC LIMIT 3", (packed,)):
            if (name := person_name(raw)) and name not in names:
                names.append(name)
    return {
        "identities": idents,
        "cards": cards,
        "names": names[:5],
        "profile_names": profile_names,
        "period": _side_period(con, packed),
    }


def _shared_group_titles(con, ids_a: list[int], ids_b: list[int], limit: int = 3) -> list[str]:
    """Up to `limit` group-chat titles in which both sides hold a member identity."""
    if not ids_a or not ids_b or not (_has(con, "chat_threads") and _has(con, "chat_members")):
        return []
    pa, pb = json.dumps(ids_a), json.dumps(ids_b)
    rows = con.execute(
        """
        SELECT t.title
        FROM chat_threads t
        WHERE t.is_group = 1 AND t.title IS NOT NULL AND trim(t.title) != ''
          AND EXISTS (SELECT 1 FROM chat_members ca WHERE ca.thread_id = t.id AND ca.identity_id IN (SELECT value FROM json_each(?)))
          AND EXISTS (SELECT 1 FROM chat_members cb WHERE cb.thread_id = t.id AND cb.identity_id IN (SELECT value FROM json_each(?)))
        ORDER BY (SELECT COUNT(*) FROM chat_members cm WHERE cm.thread_id = t.id), t.id
        """,
        (pa, pb),
    ).fetchall()
    return list(dict.fromkeys(r[0].strip() for r in rows if r[0] and r[0].strip()))[:limit]


def _org_side_sets(con, pids: set[int], ids: set[int]):
    """Batch-load the four organisation signals across `ids` (and `pids` for cards) once per call."""
    from . import orgs

    if not ids:
        return lambda _pid, _side_ids: False
    packed_ids = json.dumps(sorted(ids))
    org_anchors = {
        r[0] for r in con.execute(
            "SELECT anchor FROM person_org WHERE p >= ? AND anchor IN (SELECT value FROM json_each(?))",
            (orgs.THRESHOLD, packed_ids),
        )
    } if _has(con, "person_org") else set()
    owner_orgs = {
        r[0] for r in con.execute(
            "SELECT identity_id FROM owner_kind WHERE kind IN (?, ?) AND identity_id IN (SELECT value FROM json_each(?))",
            (kinds.ORGANIZACAO, kinds.OUTRO, packed_ids),
        )
    } if _has(con, "owner_kind") else set()
    biz_card_pairs: set[tuple[int, int]] = set()
    if _has(con, "cards") and _has(con, "card_identities") and _has(con, "person_cards") and pids:
        is_business = functools.lru_cache(maxsize=None)(orgs.business_test())
        packed_pids = json.dumps(sorted(pids))
        for c_pid, c_iid, c_name in con.execute(
            "SELECT pc.person_id, ci.identity_id, c.name FROM person_cards pc"
            " JOIN cards c ON c.id = pc.card_id JOIN card_identities ci ON ci.card_id = c.id"
            " WHERE pc.person_id IN (SELECT value FROM json_each(?))"
            " AND ci.identity_id IN (SELECT value FROM json_each(?))"
            " AND c.name IS NOT NULL AND c.name != ''",
            (packed_pids, packed_ids),
        ):
            if is_business(c_name):
                biz_card_pairs.add((c_pid, c_iid))
    desk_or_machine_ids: set[int] = set()
    if _has(con, "identities"):
        desk, machine = orgs.desk_test(), machine_test()
        for iid, kind, val in con.execute(
            "SELECT id, kind, value FROM identities WHERE id IN (SELECT value FROM json_each(?))",
            (packed_ids,),
        ):
            if kind == "email" and val:
                if desk(val.partition("@")[0]) or machine(val):
                    desk_or_machine_ids.add(iid)

    def side_is_org(pid: int, side_ids: set[int]) -> bool:
        if not side_ids:
            return False
        if side_ids & org_anchors or side_ids & owner_orgs:
            return True
        if biz_card_pairs and any((pid, iid) in biz_card_pairs for iid in side_ids):
            return True
        return side_ids <= desk_or_machine_ids

    return side_is_org


def _calib_doubts(con, cal: dict | None = None) -> dict[frozenset[int], tuple[float, str | None]]:
    """Pairs whose calibration band is 'low' ("provavelmente diferentes"): frozenset((a, b)) -> (p_cal, reason)."""
    from . import resolve_calib

    cal = resolve_calib.scores(con) if cal is None else cal
    if not cal or not _has(con, "match_candidates"):
        return {}
    low_ids = [cid for cid, (_p, band, _r) in cal.items() if band == "low"]
    if not low_ids:
        return {}
    doubt: dict[frozenset[int], tuple[float, str | None]] = {}
    for cid, ia, ib in con.execute(
        "SELECT id, ident_a, ident_b FROM match_candidates WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(low_ids),),
    ):
        p_cal, _band, reason = cal[cid]
        key = frozenset((ia, ib))
        if key not in doubt or p_cal < doubt[key][0]:
            doubt[key] = (p_cal, reason)
    return doubt


def _unruled_links(con, evidence: tuple[str, ...]) -> list[tuple]:
    """Links of the last build made on `evidence` that the owner has not ruled on and that
    leave something on each side: (person_id, uid, name, evidence, ident_a, ident_b, side_a,
    side_b, closeness `MAX(today, peak*0.6)`, is one side an organisation)."""
    if not _has(con, "person_merges") or not evidence:
        return []
    ruled = {frozenset((a, b)) for a, b, _same in con.execute("SELECT a, b, same FROM link_decisions")}
    close, join = "0", ""
    if _has(con, "closeness"):
        close = "MAX(COALESCE(c.today, 0), COALESCE(c.peak, 0) * 0.6)"
        join = "LEFT JOIN closeness c ON c.person_id = p.id"

    kinds.ensure(con)
    marks = ",".join("?" * len(evidence))
    raw_rows = con.execute(   # links inside an organisation are not a question about people
        f"SELECT m.person_id, p.uid, p.name, m.evidence, m.ident_a, m.ident_b, m.side_a, m.side_b, {close}"
        f" FROM person_merges m JOIN people p ON p.id = m.person_id {join}"
        f" WHERE m.evidence IN ({marks}) AND m.ident_a IS NOT NULL AND m.ident_b IS NOT NULL"
        f" AND {kinds.PERSON_ONLY}", evidence).fetchall()
    parsed = []
    all_pids: set[int] = set()
    all_ids: set[int] = set()
    for pid, uid, name, ev, ia, ib, side_a, side_b, close_val in raw_rows:
        if frozenset((ia, ib)) in ruled:
            continue
        a, b = json.loads(side_a), json.loads(side_b)
        sa, sb = set(a) - set(b), set(b) - set(a)
        if not sa or not sb:
            continue  # one side holds nothing of its own to separate
        parsed.append((pid, uid, name, ev, ia, ib, a, b, float(close_val or 0.0), sa, sb))
        all_pids.add(pid)
        all_ids.update(sa)
        all_ids.update(sb)
    side_is_org = _org_side_sets(con, all_pids, all_ids)
    return [(*row, side_is_org(row[0], sa) or side_is_org(row[0], sb)) for *row, sa, sb in parsed]


def _open_links(con, evidence: tuple[str, ...] = REVIEWABLE, *, only_orgs: bool = False) -> list[tuple]:
    """The links of `_unruled_links` in the order they are shown, without the last column.
    Links where one side is an organisation are left out by default (`only_orgs=True` gives
    only those). Closest people first; ties put calibration doubts first (lowest `p_cal`
    first), then weakest evidence first."""
    links = [row[:-1] for row in _unruled_links(con, evidence) if row[-1] == bool(only_orgs)]
    if not links:
        return []
    order = {ev: n for n, ev in enumerate(evidence)}
    doubt = _calib_doubts(con)

    def _link_key(r):
        pid, _uid, _name, ev, ia, ib, _a, _b, close_val = r
        d = doubt.get(frozenset((ia, ib)))
        return (-close_val, 0 if d is not None else 1, d[0] if d is not None else 1.0, order[ev], pid, ia, ib)

    return sorted(links, key=_link_key)


def merged_counts(con, evidence: tuple[str, ...] = REVIEWABLE) -> tuple[dict[str, int], int]:
    """({evidence: links waiting for the owner}, links left out because one side is an
    organisation), in one reading of the links."""
    bands, with_org = dict.fromkeys(evidence, 0), 0
    for row in _unruled_links(con, evidence):
        if row[-1]:
            with_org += 1
        else:
            bands[row[3]] += 1
    return bands, with_org


def merged_pairs_count(con, evidence: tuple[str, ...] = REVIEWABLE, *, only_orgs: bool = False) -> int:
    """How many links `merged_pairs_for_review` would list (cheap: no sides are described)."""
    bands, with_org = merged_counts(con, evidence)
    return with_org if only_orgs else sum(bands.values())


def merged_orgs_count(con, evidence: tuple[str, ...] = REVIEWABLE) -> int:
    """How many unruled links in `person_merges` were left out because one side is an organisation."""
    return merged_counts(con, evidence)[1]


def merged_pairs_for_review(con, limit: int = 50, evidence: tuple[str, ...] = REVIEWABLE, *,
                            only_orgs: bool = False) -> list[dict]:
    """Links the last `contacts people` made by itself and the owner has not ruled on: each
    joined two sides into one person (the same rare name, a near name, the judge, a contact
    they wrote). Closest people come first; ties put calibration doubts first, then weakest
    evidence. Links with an organisation on one side stay out unless `only_orgs=True`.
    The owner keeps one (`decide_merge(con, ident_a, ident_b, True)`) or undoes it (False)."""
    from . import closeness as closeness_mod, resolve_calib

    page = _open_links(con, evidence, only_orgs=only_orgs)[:max(0, limit)]
    if not page:
        return []
    circle_of: dict[int, str | None] = {}
    if _has(con, "closeness"):
        pids_json = json.dumps(sorted({r[0] for r in page}))
        for c_pid, today_val, peak_val in con.execute(
            "SELECT person_id, today, peak FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))",
            (pids_json,),
        ):
            circle_of[c_pid] = closeness_mod.circle(today_val, peak_val)
    cal = resolve_calib.scores(con)
    candidates = {}
    if _has(con, "match_candidates"):
        for cid, mc_ia, mc_ib, features, prior, p_judge, status in con.execute(
                "SELECT id, ident_a, ident_b, features, prior, p_judge, status FROM match_candidates"):
            candidates[frozenset((mc_ia, mc_ib))] = (cid, mc_ia, mc_ib, features, prior, p_judge, status)
    out = []
    for pid, uid, name, ev, ia, ib, a, b, closeness in page:
        sa = sorted(set(a) - set(b))
        sb = sorted(set(b) - set(a))
        side_a = {"identity_id": ia, **_side(con, a, pid)}
        side_b = {"identity_id": ib, **_side(con, b, pid)}
        item = {
            "key": f"{ia}-{ib}", "uid": uid, "name": name or "", "person_id": pid, "evidence": ev,
            "ident_a": ia, "ident_b": ib, "closeness": closeness, "circle": circle_of.get(pid),
            "shared_groups": _shared_group_titles(con, sa, sb),
            "calib_doubt": False, "a": side_a, "b": side_b, "candidate": None,
        }
        if found := candidates.get(frozenset((ia, ib))):
            cid, mc_ia, _mc_ib, features, prior, p_judge, status = found
            feat = json.loads(features)
            cal_entry = cal.get(cid)
            is_doubt = bool(cal_entry and cal_entry[1] == "low")
            raw_reason = feat.get("calib_reason") or (cal_entry[2] if cal_entry else None)
            loc_reason = resolve_calib.localize_reason(raw_reason)
            item["calib_doubt"] = is_doubt
            if is_doubt:
                item["p_calibrated"] = cal_entry[0]
                item["calib_reason"] = resolve_calib.localize_reason(cal_entry[2])
            feat_a, feat_b = (side_a, side_b) if ia == mc_ia else (side_b, side_a)
            item["candidate"] = {
                "id": cid, "status": status, "prior": prior, "p_judge": p_judge,
                "p_calibrated": cal_entry[0] if cal_entry else None,
                "calib_band": cal_entry[1] if cal_entry else None,
                "calib_doubt": is_doubt,
                "calib_reason": loc_reason,
                "p": cal_entry[0] if cal_entry else combined(prior, p_judge),
                "facts": pair_fact_msgs(
                    feat, side_a=feat_a, side_b=feat_b,
                    has_group_titles=bool(item["shared_groups"]),
                ),
            }
        out.append(item)
    return out


def decide_merge(con, ident_a: int, ident_b: int, same: bool) -> dict:
    """The owner on one link of `merged_pairs_for_review`: keep it (the two are one person, as
    if he had joined them himself) or undo it (the two sides are different people: every pair
    across is kept apart). Takes effect on the next `contacts people`."""
    ident_a, ident_b = int(ident_a), int(ident_b)
    row = con.execute(
        "SELECT side_a, side_b FROM person_merges WHERE (ident_a = ? AND ident_b = ?) OR (ident_a = ? AND ident_b = ?)"
        " LIMIT 1", (ident_a, ident_b, ident_b, ident_a)).fetchone() if _has(con, "person_merges") else None
    if row is None:
        raise KeyError((ident_a, ident_b))
    if not same:
        side_a, side_b = set(json.loads(row[0])), set(json.loads(row[1]))
        return {"same": False, "pairs": separate(con, side_a - side_b, side_b - side_a)}
    a, b = min(ident_a, ident_b), max(ident_a, ident_b)
    con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ?", (b, a))
    con.execute("INSERT OR REPLACE INTO link_decisions(a, b, same) VALUES (?, ?, 1)", (a, b))
    if _has(con, "match_candidates"):
        con.execute("UPDATE match_candidates SET status = 'confirmed', decided_at = ? WHERE ident_a = ? AND ident_b = ?",
                    (int(time.time()), a, b))
    con.commit()
    return {"same": True, "pairs": 1}


# --- the local judge ------------------------------------------------------------------------

QUESTION = (
    "A PESSOA A e a PESSOA B são a mesma pessoa no mundo real (a mesma pessoa usando outro e-mail, outro número, "
    "outra conta ou um apelido)? Pese o que combina (nome completo igual e raro, empresa, cargo, endereço de e-mail "
    "com o nome, épocas que se encaixam) contra o que separa (nomes do meio diferentes, empresas ou países que não "
    "combinam na mesma época, as duas aparecendo juntas na mesma conversa). Parentes (pai e filho, irmãos) ou colegas "
    "da mesma empresa com nomes parecidos NÃO são a mesma pessoa."
)
_CHANNEL = {"email": "e-mail", "whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram",
            "linkedin": "LinkedIn", "facebook": "Facebook", "twitter": "Twitter", "instagram": "Instagram",
            "agenda": "agenda do celular"}


def _year(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y") if ts else "?"


def _clip(text: str, size: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= size else text[:size] + "…"


def _spread(rows: list, k: int) -> list:
    if len(rows) <= k:
        return rows
    step = len(rows) / k
    return [rows[int(i * step)] for i in range(k)]


def anchor_side(con, iid: int) -> list[int]:
    """One side of a pair as the judge reads it: the pair's identity and the identities that
    share an address-book entry with it. Not the whole current person: once the owner says
    "same person" the two sides are one person, and the judge's answers on decided pairs teach
    the calibration (`resolve_calib`) what its answers on waiting pairs mean."""
    found = {iid}
    if _has(con, "card_identities"):
        found.update(i for (i,) in con.execute(
            "SELECT DISTINCT b.identity_id FROM card_identities a JOIN card_identities b ON b.card_id = a.card_id"
            " WHERE a.identity_id = ?", (iid,)))
    return sorted(found)


_SINCE = re.compile(r"(Conexão no LinkedIn|Amizade no Facebook) desde (\d{4})")


def side_text(con, ids: list[int], label: str) -> str:
    """A short dossier of one side (`anchor_side`), for the local judge only: names, kinds of
    identity, e-mail addresses (never phone numbers), since when they are a LinkedIn or
    Facebook contact, years per channel, organisations, a few lines they wrote."""
    marks = ",".join("?" * len(ids))
    lines = [f"PESSOA {label}"]
    names, since = [], []
    for origin, name, nickname, org, title, note in con.execute(
        f"SELECT DISTINCT c.origin, c.name, c.nickname, c.org, c.title, c.note FROM card_identities ci"
        f" JOIN cards c ON c.id = ci.card_id WHERE ci.identity_id IN ({marks})", ids
    ) if _has(con, "card_identities") else ():
        where = _CHANNEL.get(origin, origin)
        if name:
            names.append(f'"{person_name(name)}" ({where})')
        if nickname:
            names.append(f'"{nickname}" (nome que a própria pessoa escolheu no {where})')
        if org or title:
            lines.append(f"- empresa/cargo ({where}): {' / '.join(x for x in (org, title) if x)}")
        if note and (m := _SINCE.match(note)):
            since.append(f"- {'conexão no LinkedIn' if m.group(1).startswith('Conexão') else 'amizade no Facebook'}"
                         f" desde {m.group(2)}")
    if _has(con, "twitter_profiles"):
        for handle, bio, place, site in con.execute(
                f"SELECT handle, bio, location, website FROM twitter_profiles WHERE identity_id IN ({marks})", ids):
            said = "; ".join(x for x in (f"sobre: {_clip(bio, 200)}" if bio else "", f"lugar: {place}" if place else "",
                                         f"site: {site}" if site else "") if x)
            lines.append(f"- perfil público no Twitter: @{handle}" + (f" ({said})" if said else ""))
    kinds, emails, countries = Counter(), [], set()
    for kind, value in con.execute(f"SELECT kind, value FROM identities WHERE id IN ({marks})", ids):
        kinds[kind] += 1
        if kind == "email":
            emails.append(value)
        elif kind == "phone" and (region := _region(value)):
            countries.add(region)
    emarks = ",".join("?" * len(emails))
    if emails:
        for (name,) in con.execute(
            f"SELECT a.name FROM addresses ad JOIN message_addresses a ON a.address_id = ad.id"
            f" WHERE ad.email IN ({emarks}) AND a.name IS NOT NULL AND a.name != ''"
            f" GROUP BY a.name ORDER BY COUNT(*) DESC LIMIT 3", emails,
        ):
            names.append(f'"{person_name(name)}" (nome no e-mail)')
    lines.append("- nomes: " + ("; ".join(dict.fromkeys(names)) or "nenhum (só número ou endereço)"))
    lines.append("- contas: " + ", ".join(f"{n} {_CHANNEL.get(k, k) if k != 'phone' else 'telefone'}"
                                          for k, n in sorted(kinds.items()))
                 + (f" (telefone de: {', '.join(sorted(countries))})" if countries else ""))
    if emails:
        lines.append("- endereços de e-mail: " + ", ".join(sorted(emails)[:4]))
    lines.extend(dict.fromkeys(since))
    active = []
    if emails:
        first, last, n = con.execute(
            f"SELECT MIN(m.ts), MAX(m.ts), COUNT(DISTINCT m.id) FROM addresses ad"
            f" JOIN message_addresses a ON a.address_id = ad.id"
            f" JOIN message_flags f ON f.message_id = a.message_id AND f.is_bulk = 0 AND f.is_spam = 0"
            f" JOIN messages m ON m.id = a.message_id WHERE ad.email IN ({emarks})", emails).fetchone()
        if n:
            active.append(f"e-mail {_year(first)}–{_year(last)} ({n} mensagens)")
    for source, is_group, first, last, n in con.execute(
        f"""
        SELECT t.source, t.is_group, MIN(m.ts), MAX(m.ts), COUNT(*) FROM chat_members cm
        JOIN chat_threads t ON t.id = cm.thread_id
        JOIN chat_messages m ON m.thread_id = t.id AND (t.is_group = 0 OR m.sender_id = cm.identity_id)
        WHERE cm.identity_id IN ({marks}) GROUP BY 1, 2
        """, ids,
    ):
        what = "mensagens dela em grupos" if is_group else "mensagens na conversa individual"
        active.append(f"{_CHANNEL.get(source, source)} {_year(first)}–{_year(last)} ({n} {what})")
    lines.append("- atividade: " + ("; ".join(active) or "nenhuma conversa registrada"))
    said = [(ts, f"[{_year(ts)} chat] {_clip(text)}") for ts, text in con.execute(
        f"""
        SELECT m.ts, m.text FROM chat_members cm JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 0
        JOIN chat_messages m ON m.thread_id = t.id AND m.from_me = 0
        WHERE cm.identity_id IN ({marks}) AND m.kind = 'text' AND length(m.text) BETWEEN 15 AND 400 ORDER BY m.ts
        """, ids,
    )]
    mails = con.execute(
        f"""
        SELECT m.id, m.ts FROM addresses ad JOIN message_addresses a ON a.address_id = ad.id AND a.role = 'from'
        JOIN message_flags f ON f.message_id = a.message_id AND f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0
        JOIN messages m ON m.id = a.message_id WHERE ad.email IN ({emarks}) ORDER BY m.ts
        """, emails,
    ).fetchall() if emails else []
    for message_id, ts in _spread(mails, 3):
        body = con.execute("SELECT body FROM messages WHERE id = ?", (message_id,)).fetchone()[0]
        mine = [x.strip() for x in own_text(body or "").split("\n") if x.strip()]
        if len(mine) > 4:  # the opening and the signature say most about who wrote it
            said.append((ts, f"[{_year(ts)} e-mail] {_clip(mine[0], 120)} … {_clip(' / '.join(mine[-3:]), 160)}"))
        elif mine:
            said.append((ts, f"[{_year(ts)} e-mail] {_clip(' / '.join(mine), 240)}"))
    said.sort()
    if said:
        lines.append("- algumas linhas que a pessoa escreveu:")
        lines.extend("  " + text for _, text in _spread(said, 5))
    return "\n".join(lines)


def more_text(con, ids: list[int], label: str, both: list[int]) -> str:
    """What surrounds one side, for the local judge only, and only what there is: the titles of
    its groups, how its emails usually end (a repeated ending is a signature: job, company),
    who else is in its emails and what they are about. `both` is the two sides' identities:
    the people holding them are never listed as company, so a pair reads the same before and
    after the owner joins it."""
    marks = ",".join("?" * len(ids))
    lines = []
    if _has(con, "chat_threads"):
        titles = [title for (title,) in con.execute(
            f"SELECT DISTINCT t.title FROM chat_members cm JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 1"
            f" WHERE cm.identity_id IN ({marks}) AND t.title IS NOT NULL AND t.title != '' ORDER BY t.id LIMIT 8", ids)]
        if titles:
            lines.append("- grupos de que participa: " + "; ".join(_clip(x, 50) for x in titles))
    addresses = [aid for (aid,) in con.execute(
        f"SELECT ad.id FROM identities i JOIN addresses ad ON ad.email = i.value WHERE i.kind = 'email'"
        f" AND i.id IN ({marks}) ORDER BY ad.id LIMIT 4", ids)] if _has(con, "addresses") else []
    if addresses:
        amarks = ",".join("?" * len(addresses))
        endings: Counter[str] = Counter()
        for (body,) in con.execute(
            f"SELECT m.body FROM message_addresses a JOIN message_flags f ON f.message_id = a.message_id AND f.from_me = 0"
            f" AND f.is_bulk = 0 AND f.is_spam = 0 JOIN messages m ON m.id = a.message_id"
            f" WHERE a.role = 'from' AND a.address_id IN ({amarks}) ORDER BY m.ts DESC, m.id LIMIT 60", addresses):
            mine = [x.strip() for x in own_text(body or "").split("\n") if x.strip()][-4:]
            if len(mine) > 1:
                endings[" / ".join(mine)[-220:]] += 1
        if endings:
            lines.append("- fim dos e-mails dela: " + " || ".join(_clip(x, 220) for x, _ in endings.most_common(3)))
        bmarks = ",".join("?" * len(both))
        company = [name for (name,) in con.execute(
            f"SELECT p.name FROM message_addresses x JOIN message_flags f ON f.message_id = x.message_id AND f.is_bulk = 0"
            f" AND f.is_spam = 0 JOIN message_addresses y ON y.message_id = x.message_id AND y.address_id != x.address_id"
            f" JOIN addresses ad ON ad.id = y.address_id JOIN identities i ON i.kind = 'email' AND i.value = ad.email"
            f" JOIN person_identities pi ON pi.identity_id = i.id JOIN people p ON p.id = pi.person_id AND p.is_me = 0"
            f" WHERE x.address_id IN ({amarks}) AND p.name IS NOT NULL AND p.id NOT IN"
            f" (SELECT person_id FROM person_identities WHERE identity_id IN ({bmarks}))"
            f" GROUP BY p.id ORDER BY COUNT(DISTINCT x.message_id) DESC, p.uid LIMIT 7", (*addresses, *both))]
        if company:
            lines.append("- aparece nos mesmos e-mails que: " + "; ".join(_clip(x, 50) for x in company))
        subjects = list(dict.fromkeys(_clip(subject, 60) for (subject,) in con.execute(
            f"SELECT m.subject FROM message_addresses a JOIN message_flags f ON f.message_id = a.message_id"
            f" AND f.is_bulk = 0 AND f.is_spam = 0 JOIN messages m ON m.id = a.message_id"
            f" WHERE a.address_id IN ({amarks}) AND m.subject != '' ORDER BY m.ts, m.id LIMIT 400", addresses)))
        if len(subjects) >= 3:
            lines.append("- alguns assuntos: " + "; ".join(_spread(subjects, 7)))
    return f"\n\nMAIS SOBRE {label}:\n" + "\n".join(lines) if lines else ""


def rivals_text(names, side_a: list[int], side_b: list[int]) -> str:
    """How many other people in the base could answer to each side's name (`resolve_calib.Names`),
    in rough steps: an exact count would change, and the pair be judged again, at every import."""
    own = names.people(set(side_a) | set(side_b))
    said = []
    for label, ids in (("A", side_a), ("B", side_b)):
        n = names.rivals(names.of(set(ids)), own) if names.of(set(ids)) else None
        if n is not None:
            many = "nenhuma outra pessoa" if n == 0 else "mais uma ou duas pessoas" if n <= 2 else "várias outras pessoas"
            said.append(f"para o nome de {label}, {many}")
    return "\n\nQuem mais no arquivo de EU tem um nome que serviria: " + "; ".join(said) + "." if said else ""


CONFLICT_FACTS = {
    "linkedin": "A e B têm, cada um, a sua própria conta no LinkedIn.",
    "twitter": "A e B têm, cada um, a sua própria conta no Twitter.",
    "agenda_phone": "O dono salvou A e B na agenda dele como dois contatos, com números diferentes.",
}


HANDLE_FACTS = {
    "email": "O @ de {who} no Twitter é igual ao começo do endereço de e-mail de {other}.",
    "linkedin": "O @ de {who} no Twitter é igual ao endereço do perfil de {other} no LinkedIn.",
    "site": "O site no perfil de {who} no Twitter é o domínio do e-mail de {other}.",
}


def _context_sides(ctx: dict) -> tuple[str, str]:
    return ("B", "A") if ctx.get("chat") == "b" else ("A", "B")


def pair_facts(f: dict) -> list[str]:
    facts = []
    if w := f.get("written"):
        who, other = ("A", "B") if w["writer"] == "a" else ("B", "A")
        where = " e ".join({"chat": "numa conversa individual", "email": "no texto dos próprios e-mails"}[c]
                           for c in w["channels"] if c in ("chat", "email"))
        if where:
            facts.append(f"{who} escreveu {where} um e-mail ou telefone que pertence a {other} ({w['n']} vez(es)).")
        if "link" in w["channels"]:
            facts.append(f"{who} assina os próprios e-mails com o link do perfil de {other}.")
        if "profile" in w["channels"]:
            facts.append(f"O perfil público de {who} no Twitter mostra um contato que pertence a {other}.")
    if h := f.get("handle"):
        who, other = ("A", "B") if h["side"] == "a" else ("B", "A")
        facts += [HANDLE_FACTS[how].format(who=who, other=other) for how in h["by"]]
    if f.get("mutual"):
        facts.append(f"A e B têm {f['mutual']} contato(s) em comum (pessoas que aparecem com os dois em grupos ou e-mails).")
    if f.get("shared_groups"):
        facts.append(f"A e B estão juntos em {f['shared_groups']} grupo(s) de conversa.")
    if ctx := f.get("context"):
        chat_who, mail_who = _context_sides(ctx)
        shared = int(ctx.get("shared") or 0)
        cands = int(ctx.get("candidates") or 1)
        people_txt = "1 pessoa em comum" if shared == 1 else f"{shared} pessoas em comum"
        what = "esse nome" if f.get("relation") in ("same", "contained") else "esse primeiro nome"
        if ctx.get("unique") or cands <= 1:
            tail = f"ninguém mais tem {what}."
        elif cands == 2:
            tail = f"outra pessoa tem {what}."
        else:
            tail = f"outras {cands - 1} pessoas têm {what}."
        facts.append(
            f"{chat_who} está num grupo de conversa e {mail_who} numa lista ou conversa de e-mail"
            f" que têm {people_txt}; do lado de {mail_who}, {tail}"
        )
    if f.get("complementary"):
        facts.append("A e B nunca aparecem no mesmo canal.")
    for app, how in (f.get("same_app") or {}).items():
        facts.append(f"No {_CHANNEL.get(app, app)}, as conversas de A e de B acontecem "
                     + ("ao mesmo tempo." if how == "parallel" else "uma depois da outra."))
    if conflict := CONFLICT_FACTS.get(f.get("conflict")):
        facts.append(conflict)
    rarity = f.get("rarity", {}).get("class")
    if rarity:
        facts.append({"rare": "O nome é raro neste arquivo.", "uncommon": "O nome é pouco comum neste arquivo.",
                      "usual": "O nome é razoavelmente comum neste arquivo.",
                      "common": "O nome é muito comum neste arquivo."}[rarity])
    return facts


_APP_NAME = {
    "whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram",
    "linkedin": "LinkedIn", "facebook": "Facebook", "twitter": "Twitter", "instagram": "Instagram",
}
_PROFILE_APP_ORDER = ("whatsapp", "telegram", "signal", "facebook", "twitter", "instagram")


def _app_param(app: str):
    if app == "email":
        return i18n.msg("e-mail")
    if app == "agenda":
        return i18n.msg("agenda do celular")
    return _APP_NAME.get(app, app)


def _side_has_phone(side: dict | None) -> bool:
    return any(i.get("kind") == "phone" for i in (side or {}).get("identities") or ())


def _side_first_iso(side: dict | None) -> str | None:
    if not side:
        return None
    per = side.get("period")
    if isinstance(per, dict) and per.get("first"):
        return str(per["first"])
    return str(side["first"]) if side.get("first") else None


def _side_last_iso(side: dict | None) -> str | None:
    if not side:
        return None
    per = side.get("period")
    if isinstance(per, dict) and per.get("last"):
        return str(per["last"])
    return str(side["last"]) if side.get("last") else None


def _name_fact_msg(f: dict, side_a: dict | None, side_b: dict | None) -> dict | None:
    rel = f.get("relation")
    if rel not in ("same", "contained"):
        if rel == "other_middle":
            return i18n.msg("Mesmo primeiro e último nome, mas outro nome do meio.")
        if rel == "local_part":
            return (i18n.msg("O endereço de e-mail forma o nome completo do outro lado.")
                    if f.get("local_form") == "full"
                    else i18n.msg("O endereço de e-mail combina inicial e sobrenome do outro lado."))
        if rel == "first_only":
            return i18n.msg("Um dos lados tem só o primeiro nome, igual ao primeiro nome do outro.")
        return None

    same = rel == "same"
    ns = set(f.get("name_source") or ())
    srcs = f.get("sources") or [[], []]
    sa = set(srcs[0]) if len(srcs) > 0 else set()
    sb = set(srcs[1]) if len(srcs) > 1 else set()
    if side_a:
        sa |= {c["origin"] for c in (side_a.get("cards") or ()) if c.get("origin")}
    if side_b:
        sb |= {c["origin"] for c in (side_b.get("cards") or ()) if c.get("origin")}

    def saved_origins(side: dict | None, s_set: set[str]) -> set[str]:
        if side and "cards" in side:
            found = {c["origin"] for c in (side.get("cards") or ()) if c.get("name") and c.get("origin") not in _PROFILE_ORIGINS}
            if found:
                return found
        return {o for o in ("agenda", "linkedin") if o in s_set}

    def pick_prof_app(side: dict | None, s_set: set[str]) -> str | None:
        if side:
            for pn in side.get("profile_names") or ():
                if pn.get("origin") in _APP_NAME:
                    return _APP_NAME[pn["origin"]]
            for c in side.get("cards") or ():
                if c.get("name") and c.get("origin") in _PROFILE_ORIGINS and c["origin"] in _APP_NAME:
                    return _APP_NAME[c["origin"]]
        for code in _PROFILE_APP_ORDER:
            if code in s_set:
                return _APP_NAME[code]
        return None

    sav_a, sav_b = saved_origins(side_a, sa), saved_origins(side_b, sb)

    if ns == {"profile", "saved"}:
        saved_who = prof_who = None
        if sav_a and not sav_b:
            saved_who, prof_who = "A", "B"
        elif sav_b and not sav_a:
            saved_who, prof_who = "B", "A"
        elif "email" in sa and "email" not in sb and pick_prof_app(side_b, sb) and len(sb) == 1:
            saved_who, prof_who = "A", "B"
        elif "email" in sb and "email" not in sa and pick_prof_app(side_a, sa) and len(sa) == 1:
            saved_who, prof_who = "B", "A"
        if saved_who and prof_who:
            p_side, p_srcs = (side_b, sb) if prof_who == "B" else (side_a, sa)
            s_sav = sav_a if saved_who == "A" else sav_b
            app = pick_prof_app(p_side, p_srcs)
            if app:
                if "agenda" in s_sav:
                    return (
                        i18n.msg("Mesmo nome completo: o nome de {prof} é o do perfil no {app}; o de {saved}, o que você salvou na agenda.",
                                 prof=prof_who, app=app, saved=saved_who)
                        if same else
                        i18n.msg("Nomes parecidos (um contido no outro): o nome de {prof} é o do perfil no {app}; o de {saved}, o que você salvou na agenda.",
                                 prof=prof_who, app=app, saved=saved_who)
                    )
                if "linkedin" in s_sav:
                    return (
                        i18n.msg("Mesmo nome completo: o nome de {prof} é o do perfil no {app}; o de {saved}, do perfil no LinkedIn.",
                                 prof=prof_who, app=app, saved=saved_who)
                        if same else
                        i18n.msg("Nomes parecidos (um contido no outro): o nome de {prof} é o do perfil no {app}; o de {saved}, do perfil no LinkedIn.",
                                 prof=prof_who, app=app, saved=saved_who)
                    )
                return (
                    i18n.msg("Mesmo nome completo: o nome de {prof} é o do perfil no {app}; o de {saved}, salvo nos contatos.",
                             prof=prof_who, app=app, saved=saved_who)
                    if same else
                    i18n.msg("Nomes parecidos (um contido no outro): o nome de {prof} é o do perfil no {app}; o de {saved}, salvo nos contatos.",
                             prof=prof_who, app=app, saved=saved_who)
                )
        return (
            i18n.msg("Mesmo nome completo: de um lado vem do perfil no aplicativo; do outro, dos contatos salvos.")
            if same else
            i18n.msg("Nomes parecidos (um contido no outro): de um lado vem do perfil no aplicativo; do outro, dos contatos salvos.")
        )

    if ns == {"profile", "email"}:
        mail_who = prof_who = None
        if "email" in sa and "email" not in sb:
            mail_who, prof_who = "A", "B"
        elif "email" in sb and "email" not in sa:
            mail_who, prof_who = "B", "A"
        if mail_who and prof_who:
            p_side, p_srcs = (side_b, sb) if prof_who == "B" else (side_a, sa)
            app = pick_prof_app(p_side, p_srcs)
            if app:
                return (
                    i18n.msg("Mesmo nome completo: o nome de {prof} é o do perfil no {app}; o de {mail}, dos e-mails.",
                             prof=prof_who, app=app, mail=mail_who)
                    if same else
                    i18n.msg("Nomes parecidos (um contido no outro): o nome de {prof} é o do perfil no {app}; o de {mail}, dos e-mails.",
                             prof=prof_who, app=app, mail=mail_who)
                )
        return (
            i18n.msg("Mesmo nome completo: de um lado vem do perfil no aplicativo; do outro, dos e-mails.")
            if same else
            i18n.msg("Nomes parecidos (um contido no outro): de um lado vem do perfil no aplicativo; do outro, dos e-mails.")
        )

    if ns == {"saved", "email"}:
        if "agenda" in sav_a and "agenda" not in sav_b and "email" in sb:
            return (
                i18n.msg("Mesmo nome completo: o nome de {saved} é o que você salvou na agenda; o de {mail}, dos e-mails.",
                         saved="A", mail="B")
                if same else
                i18n.msg("Nomes parecidos (um contido no outro): o nome de {saved} é o que você salvou na agenda; o de {mail}, dos e-mails.",
                         saved="A", mail="B")
            )
        if "agenda" in sav_b and "agenda" not in sav_a and "email" in sa:
            return (
                i18n.msg("Mesmo nome completo: o nome de {saved} é o que você salvou na agenda; o de {mail}, dos e-mails.",
                         saved="B", mail="A")
                if same else
                i18n.msg("Nomes parecidos (um contido no outro): o nome de {saved} é o que você salvou na agenda; o de {mail}, dos e-mails.",
                         saved="B", mail="A")
            )
        return (
            i18n.msg("Mesmo nome completo: de um lado salvo nos contatos; do outro, dos e-mails.")
            if same else
            i18n.msg("Nomes parecidos (um contido no outro): de um lado salvo nos contatos; do outro, dos e-mails.")
        )

    if ns == {"saved"}:
        return (i18n.msg("Mesmo nome completo, salvo nos contatos dos dois lados.")
                if same else i18n.msg("Nomes parecidos (um contido no outro), salvos nos contatos dos dois lados."))
    if ns == {"profile"}:
        return (i18n.msg("Mesmo nome completo, vindo do perfil nos dois lados.")
                if same else i18n.msg("Nomes parecidos (um contido no outro), vindos do perfil nos dois lados."))
    if ns == {"email"}:
        return (i18n.msg("Mesmo nome completo nos e-mails dos dois lados.")
                if same else i18n.msg("Nomes parecidos (um contido no outro) nos e-mails dos dois lados."))
    return (i18n.msg("Mesmo nome completo nos dois lados.")
            if same else i18n.msg("Nomes parecidos (um está contido no outro)."))


def pair_fact_msgs(f: dict, *, side_a: dict | None = None, side_b: dict | None = None,
                   phones: tuple[bool, bool] | None = None, has_group_titles: bool = False) -> list[dict]:
    """Structured `i18n.msg` / `i18n.msgn` facts for the review screens (translated on render).
    `pair_facts` above remains untouched in Portuguese for the local judge's prompt."""
    out: list[dict] = []
    if name_msg := _name_fact_msg(f, side_a, side_b):
        out.append(name_msg)
    if f.get("suffix_clash"):
        out.append(i18n.msg("Apenas um dos lados traz sufixo de geração (Filho, Neto, Júnior): costumam ser pai e filho."))

    if w := f.get("written"):
        who, other = ("A", "B") if w["writer"] == "a" else ("B", "A")
        ch = set(w.get("channels") or ())
        n = int(w.get("n") or 1)
        if "chat" in ch and "email" in ch:
            out.append(i18n.msgn(
                n,
                "{who} escreveu numa conversa individual e no texto dos próprios e-mails um e-mail ou telefone que pertence a {other} ({n} vez).",
                "{who} escreveu numa conversa individual e no texto dos próprios e-mails um e-mail ou telefone que pertence a {other} ({n} vezes).",
                who=who, other=other,
            ))
        elif "email" in ch:
            out.append(i18n.msgn(
                n,
                "{who} escreveu no texto dos próprios e-mails um e-mail ou telefone que pertence a {other} ({n} vez).",
                "{who} escreveu no texto dos próprios e-mails um e-mail ou telefone que pertence a {other} ({n} vezes).",
                who=who, other=other,
            ))
        elif "chat" in ch:
            out.append(i18n.msgn(
                n,
                "{who} escreveu numa conversa individual um e-mail ou telefone que pertence a {other} ({n} vez).",
                "{who} escreveu numa conversa individual um e-mail ou telefone que pertence a {other} ({n} vezes).",
                who=who, other=other,
            ))

        if "link" in ch:
            out.append(i18n.msg("{who} assina os próprios e-mails com o link do perfil de {other}.", who=who, other=other))
        if "profile" in ch:
            out.append(i18n.msg("O perfil público de {who} no X mostra um contato que pertence a {other}.",
                                who=who, other=other))
    if h := f.get("handle"):
        who, other = ("A", "B") if h["side"] == "a" else ("B", "A")
        if "email" in h["by"]:
            out.append(i18n.msg("O @ de {who} no X é igual ao começo do endereço de e-mail de {other}.", who=who, other=other))
        if "linkedin" in h["by"]:
            out.append(i18n.msg("O @ de {who} no X é igual ao endereço do perfil de {other} no LinkedIn.", who=who, other=other))
        if "site" in h["by"]:
            out.append(i18n.msg("O site no perfil de {who} no X é o domínio do e-mail de {other}.", who=who, other=other))

    if f.get("mutual"):
        out.append(i18n.msgn(
            int(f["mutual"]),
            "A e B têm {n} contato em comum (pessoas que aparecem com os dois em grupos ou e-mails).",
            "A e B têm {n} contatos em comum (pessoas que aparecem com os dois em grupos ou e-mails).",
        ))
    if f.get("shared_groups") and not has_group_titles:
        out.append(i18n.msgn(
            int(f["shared_groups"]),
            "A e B estão juntos em {n} grupo de conversa.",
            "A e B estão juntos em {n} grupos de conversa.",
        ))
    if ctx := f.get("context"):
        chat_who, mail_who = _context_sides(ctx)
        shared = int(ctx.get("shared") or 0)
        cands = int(ctx.get("candidates") or 1)
        full_ctx = f.get("relation") in ("same", "contained")
        if full_ctx:
            if ctx.get("unique") or cands <= 1:
                out.append(i18n.msgn(
                    shared,
                    "{chat} está num grupo de conversa e {mail} numa lista ou conversa de e-mail que têm {n} pessoa em comum; do lado de {mail}, ninguém mais tem esse nome.",
                    "{chat} está num grupo de conversa e {mail} numa lista ou conversa de e-mail que têm {n} pessoas em comum; do lado de {mail}, ninguém mais tem esse nome.",
                    chat=chat_who, mail=mail_who,
                ))
            else:
                out.append(i18n.msgn(
                    cands - 1,
                    "{chat} está num grupo de conversa e {mail} numa lista ou conversa de e-mail que têm {shared} pessoas em comum; do lado de {mail}, outra pessoa tem esse nome.",
                    "{chat} está num grupo de conversa e {mail} numa lista ou conversa de e-mail que têm {shared} pessoas em comum; do lado de {mail}, outras {n} pessoas têm esse nome.",
                    chat=chat_who, mail=mail_who, shared=shared,
                ))
        elif ctx.get("unique") or cands <= 1:
            out.append(i18n.msgn(
                shared,
                "{chat} está num grupo de conversa e {mail} numa lista ou conversa de e-mail que têm {n} pessoa em comum; do lado de {mail}, ninguém mais tem esse primeiro nome.",
                "{chat} está num grupo de conversa e {mail} numa lista ou conversa de e-mail que têm {n} pessoas em comum; do lado de {mail}, ninguém mais tem esse primeiro nome.",
                chat=chat_who, mail=mail_who,
            ))
        else:
            out.append(i18n.msgn(
                cands - 1,
                "{chat} está num grupo de conversa e {mail} numa lista ou conversa de e-mail que têm {shared} pessoas em comum; do lado de {mail}, outra pessoa tem esse primeiro nome.",
                "{chat} está num grupo de conversa e {mail} numa lista ou conversa de e-mail que têm {shared} pessoas em comum; do lado de {mail}, outras {n} pessoas têm esse primeiro nome.",
                chat=chat_who, mail=mail_who, shared=shared,
            ))
    if f.get("complementary"):
        out.append(i18n.msg("A e B nunca aparecem no mesmo canal."))

    phone_seq_emitted = False
    for app, how in (f.get("same_app") or {}).items():
        if how == "parallel":
            out.append(i18n.msg("No {app}, as conversas de A e de B acontecem ao mesmo tempo.", app=_app_param(app)))
        else:
            if phones is not None:
                both_phones = bool(phones[0] and phones[1])
            elif side_a is not None and side_b is not None and ("identities" in side_a or "identities" in side_b):
                both_phones = _side_has_phone(side_a) and _side_has_phone(side_b)
            else:
                both_phones = app == "whatsapp"
            if both_phones:
                if not phone_seq_emitted:
                    phone_seq_emitted = True
                    la, fa = _side_last_iso(side_a), _side_first_iso(side_a)
                    lb, fb = _side_last_iso(side_b), _side_first_iso(side_b)
                    b_first = bool(lb and fa and (lb <= fa or (fb and fa and fb < fa)))
                    old_who, new_who = ("B", "A") if b_first else ("A", "B")
                    out.append(i18n.msg(
                        "As conversas pelo número de {old} param e as pelo número de {new} começam: parece troca de número.",
                        old=old_who, new=new_who,
                    ))
            else:
                out.append(i18n.msg("No {app}, as conversas de A e de B acontecem uma depois da outra.", app=_app_param(app)))

    conflict = f.get("conflict")
    if conflict == "linkedin":
        out.append(i18n.msg("A e B têm, cada um, a sua própria conta no LinkedIn."))
    elif conflict == "twitter":
        out.append(i18n.msg("A e B têm, cada um, a sua própria conta no Twitter."))
    elif conflict == "agenda_phone":
        out.append(i18n.msg("Você salvou A e B na agenda como dois contatos, com números diferentes."))

    rarity = (f.get("rarity") or {}).get("class")
    if rarity == "rare":
        out.append(i18n.msg("O nome é raro neste arquivo."))
    elif rarity == "uncommon":
        out.append(i18n.msg("O nome é pouco comum neste arquivo."))
    elif rarity == "usual":
        out.append(i18n.msg("O nome é razoavelmente comum neste arquivo."))
    elif rarity == "common":
        out.append(i18n.msg("O nome é muito comum neste arquivo."))
    return out


def written_lines(con, writer: list[int], iid: int, other: str, limit: int = 2) -> list[str]:
    """Where the writer wrote the other side's contact, with the contact itself masked:
    "meu email é ..." and "o email do contador é ..." are what tell the two apart."""
    from .phones import normalize_phone

    kind, value = con.execute("SELECT kind, value FROM identities WHERE id = ?", (iid,)).fetchone()
    mask, region = f"[contato de {other}]", _region_default()
    if kind == "twitter":   # the link carries the @, not the account number
        from .sources_twitter import handles

        value = handles(con, [iid]).get(iid, value)
    verbatim = kind in ("email", "twitter", "linkedin")

    def masked(text: str) -> str | None:
        if verbatim:
            hit = re.search(re.escape(value), text, re.I)
        else:
            hit = next((m for m in _PHONE_TEXT.finditer(text) if normalize_phone(m.group(0), region) == value), None)
        if not hit:
            return None
        start = max(0, hit.start() - 140)
        return ("…" if start else "") + _clip(text[start:hit.start()] + mask + text[hit.end():hit.end() + 140], 300)

    pattern = f"%{value if verbatim else value[-4:]}%"
    found = []
    for ts, text in con.execute(
        """
        SELECT m.ts, m.text FROM chat_members cm
        JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 0
        JOIN chat_messages m ON m.thread_id = t.id AND m.from_me = 0
        WHERE cm.identity_id IN ({marks}) AND m.text LIKE ? ORDER BY m.ts
        """.format(marks=",".join("?" * len(writer))),
        (*writer, pattern),
    ):
        if line := masked(text):
            found.append(f"[{_year(ts)} chat] {line}")
    for ts, body in con.execute(
        """
        SELECT m.ts, m.body FROM identities i
        JOIN addresses ad ON ad.email = i.value JOIN message_addresses a ON a.address_id = ad.id AND a.role = 'from'
        JOIN messages m ON m.id = a.message_id
        WHERE i.kind = 'email' AND i.id IN ({marks}) AND m.body LIKE ? ORDER BY m.ts LIMIT 50
        """.format(marks=",".join("?" * len(writer))),
        (*writer, pattern),
    ):
        if line := masked(own_text(body or "")):
            found.append(f"[{_year(ts)} e-mail] {line}")
    return _spread(found, limit)


def pair_state(con, ident_a: int, ident_b: int, features: dict, names=None) -> str:
    """What the judge reads about one pair: both sides (`anchor_side`), the facts, what
    surrounds each side and, given `names` (`resolve_calib.Names`), who else has such a name."""
    side_a, side_b = anchor_side(con, ident_a), anchor_side(con, ident_b)
    facts = pair_facts(features)
    if (w := features.get("written")) and "ident" in w:
        writer, label, other = (side_a, "A", "B") if w["writer"] == "a" else (side_b, "B", "A")
        facts += [f"Onde {label} escreveu o contato de {other}: {line}"
                  for line in written_lines(con, writer, w["ident"], other)]
    return ("Duas fichas do arquivo de EU que talvez sejam da mesma pessoa.\n\n"
            + side_text(con, side_a, "A") + "\n\n" + side_text(con, side_b, "B")
            + ("\n\nFATOS SOBRE O PAR:\n" + "\n".join("- " + x for x in facts) if facts else "")
            + more_text(con, side_a, "A", side_a + side_b) + more_text(con, side_b, "B", side_a + side_b)
            + (rivals_text(names, side_a, side_b) if names else ""))


def judge(model: str = MODEL, limit: int = 100, con=None) -> Counter:
    """Ask the local model about the pairs the owner already decided, which the calibration
    learns from, then about pending pairs (most likely first): the dossier reads each pair's
    two identities, not the people they are in now, so an answer means the same before and
    after his verdict. Resumable: a pair whose dossier and model are unchanged is not asked
    again. Only a pending pair's status follows the answer."""
    from .evaluate import noul
    from .resolve_calib import Names

    if "cloud" in model.lower():
        raise SystemExit(i18n.t("Modelo '{model}' roda fora desta máquina; recusado.", model=model))
    own = con is None
    con = con or db.connect()
    ensure_schema(con)
    kinds.ensure(con)
    rows = con.execute(
        "SELECT id, ident_a, ident_b, features, prior, p_judge, input_hash, status FROM match_candidates"
        " WHERE (status = 'pending' AND prior >= ?) OR status IN ('confirmed', 'rejected')"
        " ORDER BY status = 'pending', prior DESC", (JUDGE_MIN,)).fetchall()
    names = Names(con)
    counts: Counter = Counter()
    started = time.monotonic()
    for cid, ia, ib, features, prior, p_old, old_hash, status in rows:
        if counts["judged"] >= limit:
            break
        pending = status == "pending"
        if pending:
            found = []
            for iid in (ia, ib):
                row = con.execute(
                    "SELECT p.id, p.kind FROM person_identities pi JOIN people p ON p.id = pi.person_id"
                    " WHERE pi.identity_id = ? ORDER BY p.id LIMIT 1", (iid,)).fetchone()
                found.append(row)
            if None in found or found[0][0] == found[1][0]:
                counts["gone"] += 1
                continue
            if any(r[1] != kinds.PESSOA for r in found):
                counts["org"] += 1
                continue
        f = json.loads(features)
        state = pair_state(con, ia, ib, f, names)
        digest = hashlib.sha256(f"{VERSION}|{model}|{state}".encode()).hexdigest()[:16]
        if digest == old_hash and p_old is not None:
            counts["unchanged"] += 1
            continue
        try:
            p = noul(model, state, QUESTION, CTX)
        except SystemExit:
            raise
        except Exception as exc:
            counts["failed"] += 1
            if counts["failed"] <= 3:
                print("  " + i18n.t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
            continue
        if pending:
            status = "auto" if auto_ok(f, prior, p) else "pending"
        # The owner may have answered this very pair while the model was reading it: his word stays.
        con.execute("UPDATE match_candidates SET p_judge = ?, model = ?, input_hash = ?,"
                    " status = CASE WHEN ? AND status = 'pending' THEN ? ELSE status END"
                    " WHERE id = ? AND ident_a = ? AND ident_b = ?",
                    (p, model, digest, pending, status, cid, ia, ib))
        con.commit()
        counts["judged"] += 1
        counts["decided"] += not pending
        counts["auto"] += status == "auto"
        counts["yes"] += p >= 0.5
        if counts["judged"] % 10 == 0:
            rate = (time.monotonic() - started) / counts["judged"]
            print("  " + i18n.t("{n} julgados, {seconds} s cada", n=fmt_num(counts["judged"]), seconds=fmt_num(rate)), flush=True)
    counts["seconds"] = round(time.monotonic() - started)
    if own:
        con.close()
    return counts


# --- queue x-ray (counts only, never names or addresses) -----------------------------------

_KIND_PT = {
    "email": "e-mail", "phone": "telefone", "whatsapp": "WhatsApp", "signal": "Signal",
    "telegram": "Telegram", "linkedin": "LinkedIn", "facebook": "Facebook",
    "twitter": "Twitter/X", "instagram": "Instagram", "sms": "SMS",
}
_EVIDENCE_PT = {
    "written": N_("contato escrito"),
    "name": N_("mesmo nome / parecido"),
    "first_only": N_("só primeiro nome"),
    "local_part": N_("nome no e-mail"),
    "handle": N_("@ igual ao endereço"),
    "other": N_("outro"),
}
_WRITTEN_NAMES_PT = {
    "agree": N_("nomes batem (agree)"),
    "unknown": N_("um lado sem nome (unknown)"),
    "profile_clash": N_("nome de perfil diferente (profile_clash)"),
    "clash": N_("nomes diferentes (clash)"),
}
_PRIOR_BANDS = (
    ("<25%", 0.25), ("25-35%", 0.35), ("35-50%", 0.50), ("50-65%", 0.65),
    ("65-80%", 0.80), ("80-90%", 0.90), (">=90%", 2.0),
)
_JUDGE_BANDS = (
    ("<5%", 0.05), ("5-20%", 0.20), ("20-50%", 0.50),
    ("50-80%", 0.80), ("80-95%", 0.95), (">=95%", 2.0),
)
_CLOSENESS_PT = {
    "ambos zero": N_("ambos zero"),
    "um lado (<8)": N_("um lado (menos de 8)"),
    "um lado (>=8)": N_("um lado (8 ou mais)"),
    "ambos > 0": N_("ambos acima de zero"),
    "já juntos (>0)": N_("já juntos (acima de zero)"),
}
_CLOSENESS_ORDER = tuple(_CLOSENESS_PT)


def ident_kind_pair(kind_a: str | None, kind_b: str | None) -> str:
    """Canonical sorted pair of identity kinds, e.g. 'email+phone'."""
    a, b = sorted((kind_a or "?", kind_b or "?"))
    return f"{a}+{b}"


def _kind_pair_label(key: str) -> str:
    a, _, b = key.partition("+")
    return f"{_KIND_PT.get(a, a)} × {_KIND_PT.get(b, b)}"


def _xray_band(value: float, bands: tuple[tuple[str, float], ...]) -> str:
    for label, edge in bands:
        if value < edge:
            return label
    return bands[-1][0]


def _bucket_inc(table: dict[str, dict[str, int]], key: str, field: str) -> None:
    row = table.setdefault(key, {"pending": 0, "same": 0, "diff": 0})
    row[field] += 1


def queue_xray(con, include_distant: bool | None = None) -> dict:
    """Aggregate-only diagnostic of the duplicate-review queue and owner agreement per slice.

    Returns only counts and rates — never names, emails, phones, handles, or message text.
    """
    summary: dict[str, int] = {
        "candidates_total": 0,
        "pending_raw": 0,
        "auto": 0,
        "confirmed": 0,
        "rejected": 0,
        "queue": 0,
        "pending_duplicate_pairs": 0,
        "pending_unlikely": 0,
        "pending_distant": 0,
        "pending_orgs": 0,
        "pending_same_or_gone": 0,
        "pending_already_decided": 0,
        "decisions_total": 0,
        "decisions_same": 0,
        "decisions_diff": 0,
        "decided_candidates": 0,
        "decided_candidates_same": 0,
        "decided_candidates_diff": 0,
    }
    by_evidence: dict[str, dict[str, int]] = {}
    by_written_names: dict[str, dict[str, int]] = {}
    by_kind_pair: dict[str, dict[str, int]] = {}
    by_prior: dict[str, dict[str, int]] = {label: {"pending": 0, "same": 0, "diff": 0} for label, _ in _PRIOR_BANDS}
    by_judge: dict[str, dict[str, int]] = {
        "sem juiz": {"pending": 0, "same": 0, "diff": 0},
        **{label: {"pending": 0, "same": 0, "diff": 0} for label, _ in _JUDGE_BANDS},
    }
    by_closeness: dict[str, dict[str, int]] = {k: {"pending": 0, "same": 0, "diff": 0} for k in _CLOSENESS_ORDER}

    if not _has(con, "match_candidates"):
        return {
            "available": False, "summary": summary, "by_evidence": [], "by_written_names": [],
            "by_kind_pair": [], "by_prior": [], "by_judge": [], "by_closeness": [],
            "stars": {}, "homonyms": {},
        }

    kinds.ensure(con)
    holder: dict[int, int] = dict(con.execute(
        "SELECT identity_id, MIN(person_id) FROM person_identities GROUP BY identity_id"
    )) if _has(con, "person_identities") else {}
    person_kind: dict[int, str] = {}
    person_word_count: dict[int, int] = {}
    person_full_key: dict[int, tuple[str, ...]] = {}
    if _has(con, "people"):
        for pid, name, kind in con.execute("SELECT id, name, kind FROM people"):
            person_kind[pid] = kind
            words, _ = tokens(name)
            person_word_count[pid] = len(words)
            if len(words) >= 2:
                person_full_key[pid] = words
    ident_kind: dict[int, str] = dict(con.execute("SELECT id, kind FROM identities")) if _has(con, "identities") else {}
    near: dict[int, float] = _closeness_map(con)
    skip_distant = bool(near) and not _include_distant(include_distant)

    decisions: dict[tuple[int, int], bool] = {}
    decided_people: set[frozenset[int]] = set()
    if _has(con, "link_decisions"):
        for a, b, same in con.execute("SELECT a, b, same FROM link_decisions"):
            key = (min(a, b), max(a, b))
            decisions[key] = bool(same)
            pa, pb = holder.get(a), holder.get(b)
            if pa is not None and pb is not None and pa != pb:
                decided_people.add(frozenset((pa, pb)))
        summary["decisions_total"] = len(decisions)
        summary["decisions_same"] = sum(1 for v in decisions.values() if v)
        summary["decisions_diff"] = summary["decisions_total"] - summary["decisions_same"]

    def closeness_bucket(pa: int | None, pb: int | None) -> str:
        na = near.get(pa, 0.0) if pa is not None else 0.0
        nb = near.get(pb, 0.0) if pb is not None else 0.0
        if pa is not None and pb is not None and pa == pb:
            return "ambos zero" if na == 0 else "já juntos (>0)"
        lo, hi = min(na, nb), max(na, nb)
        if hi == 0:
            return "ambos zero"
        if lo == 0:
            return "um lado (<8)" if hi < 8 else "um lado (>=8)"
        return "ambos > 0"

    from . import resolve_calib

    cal = resolve_calib.scores(con)
    cal_state = resolve_calib.state(con)
    seen_pending: set[tuple[int, int]] = set()
    seen_decided: set[tuple] = set()
    pending_degree: Counter[int] = Counter()
    single_hub_degree: Counter[int] = Counter()
    same_name_edges: list[tuple[int, int]] = []

    rows = con.execute(
        "SELECT id, ident_a, ident_b, features, prior, p_judge, status FROM match_candidates"
    ).fetchall()
    summary["candidates_total"] = len(rows)

    for cid, ia, ib, features_json, prior, p_judge, status in rows:
        if status == "pending":
            summary["pending_raw"] += 1
        elif status in ("auto", "confirmed", "rejected"):
            summary[status] += 1
        try:
            f = json.loads(features_json) if features_json else {}
        except ValueError:
            f = {}
        pa, pb = holder.get(ia), holder.get(ib)
        kpair = ident_kind_pair(ident_kind.get(ia), ident_kind.get(ib))
        evidence = f.get("evidence") or "other"
        names_status = f.get("names") or "unknown"
        pband = _xray_band(float(prior or 0.0), _PRIOR_BANDS)
        jband = "sem juiz" if p_judge is None else _xray_band(float(p_judge), _JUDGE_BANDS)
        cband = closeness_bucket(pa, pb)

        dec = decisions.get((min(ia, ib), max(ia, ib)))
        if dec is not None:
            verdict: bool | None = dec
        elif status in ("confirmed", "rejected"):
            verdict = status == "confirmed"
        else:
            verdict = None

        if verdict is not None:
            dkey = ("p", min(pa, pb), max(pa, pb)) if (pa is not None and pb is not None and pa != pb) else ("i", min(ia, ib), max(ia, ib))
            if dkey not in seen_decided:
                seen_decided.add(dkey)
                field = "same" if verdict else "diff"
                summary["decided_candidates"] += 1
                summary["decided_candidates_" + field] += 1
                _bucket_inc(by_evidence, evidence, field)
                if evidence == "written":
                    _bucket_inc(by_written_names, names_status, field)
                _bucket_inc(by_kind_pair, kpair, field)
                _bucket_inc(by_prior, pband, field)
                _bucket_inc(by_judge, jband, field)
                _bucket_inc(by_closeness, cband, field)
            continue

        if status != "pending":
            continue
        if pa is None or pb is None or pa == pb:
            summary["pending_same_or_gone"] += 1
            continue
        if person_kind.get(pa) != kinds.PESSOA or person_kind.get(pb) != kinds.PESSOA:
            summary["pending_orgs"] += 1
            continue
        if frozenset((pa, pb)) in decided_people:
            summary["pending_already_decided"] += 1
            continue
        cal_entry = cal.get(cid)
        unlikely = (
            (p_judge is not None and p_judge < LIKELY_DIFFERENT and names_status != "agree")
            or names_apart(f)
            or (cal_entry is not None and cal_entry[1] == "low")
        )
        if unlikely:
            summary["pending_unlikely"] += 1
            continue
        if skip_distant and max(near.get(pa, 0.0), near.get(pb, 0.0)) <= 0:
            summary["pending_distant"] += 1
            continue
        pkey = (min(pa, pb), max(pa, pb))
        if pkey in seen_pending:
            summary["pending_duplicate_pairs"] += 1
            continue
        seen_pending.add(pkey)
        summary["queue"] += 1
        _bucket_inc(by_evidence, evidence, "pending")
        if evidence == "written":
            _bucket_inc(by_written_names, names_status, "pending")
        _bucket_inc(by_kind_pair, kpair, "pending")
        _bucket_inc(by_prior, pband, "pending")
        _bucket_inc(by_judge, jband, "pending")
        _bucket_inc(by_closeness, cband, "pending")

        pending_degree[pa] += 1
        pending_degree[pb] += 1
        wa, wb = person_word_count.get(pa, 0), person_word_count.get(pb, 0)
        if f.get("relation") == "first_only" or (wa == 1) != (wb == 1):
            hub = pa if wa == 1 and wb != 1 else pb if wb == 1 and wa != 1 else (pa if wa <= wb else pb)
            single_hub_degree[hub] += 1
        if f.get("relation") == "same":
            ka_full, kb_full = person_full_key.get(pa), person_full_key.get(pb)
            if ka_full is None or kb_full is None or ka_full == kb_full:
                same_name_edges.append(pkey)

    def _rows(buckets: dict[str, dict[str, int]], order: list[str], labels: dict[str, str] | None = None,
              keep_empty: bool = False) -> list[dict]:
        out = []
        for k in order:
            c = buckets.get(k, {"pending": 0, "same": 0, "diff": 0})
            dec_n = c["same"] + c["diff"]
            if not keep_empty and c["pending"] == 0 and dec_n == 0:
                continue
            out.append({
                "key": k,
                "label": (labels or {}).get(k, k),
                "pending": c["pending"],
                "decided": dec_n,
                "same": c["same"],
                "diff": c["diff"],
                "agree_rate": round(c["same"] / dec_n, 4) if dec_n else None,
            })
        return out

    ev_order = [k for k in ("written", "name", "first_only", "local_part", "handle", "other") if k in by_evidence] + [
        k for k in sorted(by_evidence) if k not in ("written", "name", "first_only", "local_part", "handle", "other")]
    wn_order = [k for k in ("agree", "unknown", "profile_clash", "clash") if k in by_written_names] + [
        k for k in sorted(by_written_names) if k not in ("agree", "unknown", "profile_clash", "clash")]
    kp_order = sorted(by_kind_pair, key=lambda k: (-by_kind_pair[k]["pending"], -(by_kind_pair[k]["same"] + by_kind_pair[k]["diff"]), k))

    # Stars (single-name profiles and overall high-degree hubs in the pending queue).
    single_multi = [d for d in single_hub_degree.values() if d >= 2]
    star_bands = {
        "2-4": sum(1 for d in single_multi if 2 <= d <= 4),
        "5-9": sum(1 for d in single_multi if 5 <= d <= 9),
        "10-19": sum(1 for d in single_multi if 10 <= d <= 19),
        "20+": sum(1 for d in single_multi if d >= 20),
    }
    stars = {
        "single_name_hubs": len(single_multi),
        "single_name_pairs": sum(single_multi),
        "single_name_max_degree": max(single_multi, default=0),
        "single_name_bands": star_bands,
        "any_hubs_5plus": sum(1 for d in pending_degree.values() if d >= 5),
        "any_hubs_10plus": sum(1 for d in pending_degree.values() if d >= 10),
        "any_hubs_20plus": sum(1 for d in pending_degree.values() if d >= 20),
        "any_max_degree": max(pending_degree.values(), default=0),
    }

    # Homonym groups: connected components of >= 3 people sharing the same full name in pending pairs.
    group = _joined(same_name_edges)
    comp_nodes: defaultdict[int, set[int]] = defaultdict(set)
    comp_edges: Counter[int] = Counter()
    for a, b in same_name_edges:
        r = group[a]
        comp_nodes[r].update((a, b))
        comp_edges[r] += 1
    big_comps = [r for r, nodes in comp_nodes.items() if len(nodes) >= 3]
    homonyms = {
        "groups_3plus": len(big_comps),
        "profiles_in_groups": sum(len(comp_nodes[r]) for r in big_comps),
        "pairs_in_groups": sum(comp_edges[r] for r in big_comps),
        "max_group_size": max((len(comp_nodes[r]) for r in big_comps), default=0),
    }

    return {
        "available": True,
        "summary": summary,
        "by_evidence": _rows(by_evidence, ev_order, _EVIDENCE_PT),
        "by_written_names": _rows(by_written_names, wn_order, _WRITTEN_NAMES_PT),
        "by_kind_pair": _rows(by_kind_pair, kp_order, {k: _kind_pair_label(k) for k in kp_order}),
        "by_prior": _rows(by_prior, [label for label, _ in _PRIOR_BANDS], keep_empty=True),
        "by_judge": _rows(by_judge, ["sem juiz", *(label for label, _ in _JUDGE_BANDS)], keep_empty=True),
        "by_closeness": _rows(by_closeness, list(_CLOSENESS_ORDER), _CLOSENESS_PT),
        "stars": stars,
        "homonyms": homonyms,
        "calibration": cal_state,
    }


def _xray_label(label: str) -> str:
    """A row's label in the interface language ("e-mail × telefone": each side by itself)."""
    return " × ".join(i18n.t(part) for part in label.split(" × "))


def _print_xray_table(title: str, rows: list[dict], queue_total: int) -> None:
    if not rows:
        return
    print(f"\n{title}")
    headers = (i18n.t("recorte"), i18n.t("pendentes"), i18n.t("% fila"), i18n.t("decididos"), i18n.t("sim"), i18n.t("não"), i18n.t("% sim"))
    table = [(
        _xray_label(r["label"]),
        fmt_num(r["pending"]),
        fmt_pct(r["pending"] / queue_total) if queue_total else "—",
        fmt_num(r["decided"]),
        fmt_num(r["same"]),
        fmt_num(r["diff"]),
        fmt_pct(r["agree_rate"]) if r["agree_rate"] is not None else "—",
    ) for r in rows]
    widths = [max(len(h), *(len(row[i]) for row in table)) for i, h in enumerate(headers)]
    for row in (headers, *table):
        print("  " + "  ".join(v.ljust(widths[0]) if i == 0 else v.rjust(widths[i]) for i, v in enumerate(row)))


def print_xray(con) -> dict:
    """Print the aggregate-only queue x-ray (`contacts revisar --raio-x`)."""
    report = queue_xray(con)
    if not report["available"]:
        print(i18n.t("Nenhum candidato na base ainda (rode contacts matches)."))
        return report

    def line(text: str) -> None:
        print("  " + text)

    s = {k: fmt_num(v) for k, v in report["summary"].items() if isinstance(v, (int, float))}
    dec_n = report["summary"]["decided_candidates"]
    rate = fmt_pct(report["summary"]["decided_candidates_same"] / dec_n) if dec_n else "—"
    print(i18n.t("RAIO-X DA FILA DE DUPLICATAS (só contagens)"))
    line(i18n.t("fila ativa (pares de pessoas pendentes): {n}", n=s["queue"]))
    line(i18n.t("candidatos no banco: {total} (pendentes: {pending} · automáticos: {auto} · confirmados: {confirmed} ·"
           " rejeitados: {rejected})", total=s["candidates_total"], pending=s["pending_raw"], auto=s["auto"],
           confirmed=s["confirmed"], rejected=s["rejected"]))
    line(i18n.t("fora da fila ativa entre os pendentes: {distant} sem proximidade · {unlikely} provav. diferentes ·"
           " {orgs} empresas/outros · {gone} já juntos/sumidos · {decided} já decididos · {repeated} pares repetidos",
           distant=s["pending_distant"], unlikely=s["pending_unlikely"], orgs=s["pending_orgs"],
           gone=s["pending_same_or_gone"], decided=s["pending_already_decided"], repeated=s["pending_duplicate_pairs"]))
    line(i18n.t("decisões do dono (link_decisions): {total} ({same} sim · {diff} não)",
           total=s["decisions_total"], same=s["decisions_same"], diff=s["decisions_diff"]))
    line(i18n.t("decisões com candidato registrado: {total} ({same} sim · {diff} não · {rate} sim)",
           total=s["decided_candidates"], same=s["decided_candidates_same"], diff=s["decided_candidates_diff"], rate=rate))

    queue = report["summary"]["queue"]
    _print_xray_table(i18n.t("POR EVIDÊNCIA"), report["by_evidence"], queue)
    _print_xray_table(i18n.t("EVIDÊNCIA ESCRITA, POR BATEÇÃO DE NOMES"), report["by_written_names"], queue)
    _print_xray_table(i18n.t("POR PAR DE TIPOS DE IDENTIDADE"), report["by_kind_pair"], queue)
    _print_xray_table(i18n.t("POR FAIXA DE PRIOR (REGRAS)"), report["by_prior"], queue)
    _print_xray_table(i18n.t("POR FAIXA DO JUIZ LOCAL"), report["by_judge"], queue)
    _print_xray_table(i18n.t("POR PROXIMIDADE DOS DOIS LADOS"), report["by_closeness"], queue)

    st = {k: fmt_num(v) for k, v in report["stars"].items() if isinstance(v, (int, float))}
    hm = {k: fmt_num(v) for k, v in report["homonyms"].items() if isinstance(v, (int, float))}
    b = {k: fmt_num(v) for k, v in report["stars"]["single_name_bands"].items()}
    print("\n" + i18n.t("ESTRELAS E HOMÔNIMOS (na fila ativa)"))
    line(i18n.t("perfis com um nome só (>=2 pares): {profiles} perfis somam {pairs} pares (máx. {most} pares/perfil;"
           " 2-4: {b2} · 5-9: {b5} · 10-19: {b10} · 20+: {b20})", profiles=st["single_name_hubs"],
           pairs=st["single_name_pairs"], most=st["single_name_max_degree"],
           b2=b["2-4"], b5=b["5-9"], b10=b["10-19"], b20=b["20+"]))
    line(i18n.t("qualquer perfil na fila com muitos pares: >=5: {n5} · >=10: {n10} · >=20: {n20} (máx. {most})",
           n5=st["any_hubs_5plus"], n10=st["any_hubs_10plus"], n20=st["any_hubs_20plus"], most=st["any_max_degree"]))
    line(i18n.t("grupos de homônimos (>=3 perfis com o mesmo nome completo): {groups} grupos, {profiles} perfis,"
           " {pairs} pares (maior grupo: {most} perfis)", groups=hm["groups_3plus"], profiles=hm["profiles_in_groups"],
           pairs=hm["pairs_in_groups"], most=hm["max_group_size"]))
    cal = report.get("calibration")
    if cal and cal.get("active"):
        m = cal.get("metrics") or {}
        print("\n" + i18n.t("CALIBRAÇÃO NAS SUAS DECISÕES"))
        line(i18n.t("treino: {same} sim · {diff} não · AUC {auc} · Brier {brier}", same=fmt_num(cal["n_pos"]),
               diff=fmt_num(cal["n_neg"]), auc=fmt_num(cal["auc"], 2), brier=fmt_num(cal["brier"], 3)))
        line(i18n.t("limiares (validação cruzada): abaixo de {low} → provav. diferentes ({n_low}); acima de {high} →"
               " alta certeza ({n_high}); fila calibrada: {n_mid}",
               low=fmt_pct(cal["low_cutoff"]) if cal.get("low_cutoff") is not None else "—",
               high=fmt_pct(cal["high_cutoff"]) if cal.get("high_cutoff") is not None else "—",
               n_low=fmt_num(m.get("low", 0)), n_high=fmt_num(m.get("high", 0)), n_mid=fmt_num(m.get("mid", 0))))
    return report


# --- command line ---------------------------------------------------------------------------


def register(sub) -> list[str]:
    sub.add_parser("matches", help="procura pessoas que talvez sejam a mesma em canais diferentes (só números)")
    p = sub.add_parser("judge", help="o modelo local opina sobre os pares duvidosos (retomável)")
    p.add_argument("--limit", type=int, default=100, help="quantos pares julgar nesta rodada (padrão: 100)")
    p.add_argument("--model", default=MODEL)
    r = sub.add_parser("revisar", help="raio-x da fila de revisão de duplicatas (só contagens)")
    r.add_argument("--raio-x", action="store_true",
                   help="mostra contagens da fila por evidência, tipo de identidade, prior, juiz, proximidade e concordância")
    return ["matches", "judge", "revisar"]


def run(args) -> None:
    if args.cmd == "revisar":
        con = db.connect()
        try:
            print_xray(con)
        finally:
            con.close()
        return
    if args.cmd == "matches":
        con = db.connect()
        if mail_is_stale(con):  # who wrote what, and how much, would be another ingest's
            con.close()
            raise SystemExit(stale_mail_message())
        counts = generate(con)
        con.close()
        total = sum(n for key, n in counts.items() if isinstance(key, tuple) and key[0] == "status")
        n = {key: fmt_num(counts[key]) for key in ("dropped", "reopened", "skipped_blocks", "conflict", "ambiguous",
                                                   "written_pairs", "written_chat", "written_email", "written_strong")}
        status = {key: fmt_num(counts[("status", key)]) for key in ("auto", "pending", "confirmed", "rejected")}
        found = {key: fmt_num(counts[("evidence", key)]) for key in ("written", "name", "first_only", "local_part", "handle")}
        print(i18n.t("Candidatos: {total} pares (escritos: {written}, nome: {name}, só o primeiro nome: {first_only},"
                " nome no endereço de e-mail: {local_part}, @ do X igual ao endereço: {handle}).",
                total=fmt_num(total), **found))
        bands = ["<25%", "25-50%", "50-75%", f"75-{AUTO:.0%}", f">={AUTO:.0%}"]
        print(i18n.t("Por probabilidade: {bands}.", bands=" · ".join(f"{b}: {fmt_num(counts[('band', b)])}" for b in bands)))
        print(i18n.t("Estado: {auto} automáticos, {pending} a revisar, {confirmed} confirmados, {rejected} rejeitados;"
                " {dropped} pares antigos descartados; {reopened} junções automáticas voltaram a esperar o juiz;"
                " {skipped} nomes comuns demais não foram comparados.",
                **status, dropped=n["dropped"], reopened=n["reopened"], skipped=n["skipped_blocks"]))
        print(i18n.t("Para você decidir: {conflict} pares em que cada lado tem o que uma pessoa só tem um (duas contas,"
                " dois números da agenda, conversas em paralelo); {ambiguous} que juntariam uma pessoa a duas outras"
                " que não podem ser a mesma.", conflict=n["conflict"], ambiguous=n["ambiguous"]))
        print(i18n.t("Contatos escritos: {pairs} pares de pessoas ({chat} em conversas, {email} em e-mails), {strong} fortes"
                " (quem escreveu só citou essa pessoa, e só ela foi citada com esse contato).",
                pairs=n["written_pairs"], chat=n["written_chat"], email=n["written_email"], strong=n["written_strong"]))
    elif args.cmd == "judge":
        counts = judge(args.model, args.limit)
        n = {key: fmt_num(counts[key]) for key in ("judged", "seconds", "yes", "auto", "unchanged", "gone", "failed")}
        print(i18n.t("Juiz ({model}): {judged} pares julgados em {seconds} s ({yes} 'mesma pessoa', {auto} viraram"
                " automáticos); {unchanged} já em dia, {gone} já juntos ou sumidos, {failed} falhas.", model=args.model, **n))
