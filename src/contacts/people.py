"""Turn identities (email addresses, phone numbers, address-book entries) into people.

Evidence, strongest first:
- owner: the owner said two identities are one person (`link_decisions`) or added an
  identity by hand to a person (`owner_identities`, anchored to an identity they already
  held so it follows splits and enters the person even with no messages);
- card: an address-book entry lists the identities together;
- signature, written: the person wrote their own number or address (see `resolve`);
- name: the same full name on different email addresses or entries, when the name is
  rare in the whole base, has no initials and does not touch the owner;
- approx, judge: a rare near name bridging an email and a phone; a local model compared the two (`resolve`).
Name matches can be homonyms, so every person records the weakest evidence that was
needed to assemble them (`merged_by`), and every link made is kept in `person_merges`
with the identities on each side, so the owner can undo it (see `resolve.separate`).

Two vetoes: a union that would join two identities the owner kept apart is refused
(always); a union on weak evidence (name, approx, judge) is refused when both sides carry
something one person has only one of (`Exclusive`: two LinkedIn accounts, two numbers the
owner saved in two entries of his address book, two one-to-one chats on one app at the
same time) or when it would join someone to the owner. Those pairs are left to `resolve`,
which proposes them to the judge and the owner. Only his own addresses (`identity.MINE`) and
the entries that list them make up the owner: no link from `resolve` or a signature joins
anyone to him, and his number or address on someone else's entry stays his alone.

Stable ids: `people.uid` survives rebuilds (`assign_uids`). A merge keeps the uid the owner
acted on (campaigns, contact log), else the bigger side's; the other uid is recorded in
`uid_alias` (see `live_uid`), and comes back if a split frees its identities again.
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from itertools import combinations

from . import db, i18n, lexicon, surface
from .identity import MINE, norm_name

# A full name on more addresses than this is a generic sender ("Atendimento Loja"),
# not a person. Real people do pile up a dozen addresses over decades.
MAX_ADDRESSES_PER_NAME = 20

_PAREN = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]\s*")


def person_name(raw: str | None) -> str:
    """Display name as written in a header or address book -> a tidy name."""
    name = _PAREN.sub(" ", raw or "").strip(" \"'<>")
    if "@" in name:
        return ""
    if name.count(",") == 1:  # "Family, Given"
        family, given = (p.strip() for p in name.split(","))
        if given and family and len(given.split()) <= 3 and len(family.split()) <= 3:
            name = f"{given} {family}"
    name = " ".join(name.split())
    return name.title() if name.isupper() or name.islower() else name


def name_key(raw: str | None) -> str:
    """Matching key: accent-free lowercase full name, or '' if it is not a full name."""
    key = norm_name(person_name(raw))
    return key if len(key.split()) >= 2 else ""


def _compatible(a: str, b: str) -> bool:
    """Could two names belong to one person? (Shared landlines link family members.)"""
    ta, tb = set(norm_name(a).split()), set(norm_name(b).split())
    return not ta or not tb or ta <= tb or tb <= ta


MAX_NODES = 60  # a union by inferred evidence never builds a person from more nodes than this
EVIDENCE = ("owner", "card", "signature", "written", "name", "approx", "calib", "judge")  # strongest to weakest
WEAK = EVIDENCE.index("name")  # from here on a union can be vetoed (see Exclusive)

# How rare a full name is: the expected number of people carrying it by chance, from how
# many people carry its first name and its last name. One threshold for people.py and resolve.
RARE_EXPECTED = 0.05


def rarity_class(expected: float) -> str:
    return ("rare" if expected < RARE_EXPECTED else "uncommon" if expected < 0.5
            else "common" if expected >= 3 else "usual")


# --- what one person has only one of ---------------------------------------------------------

EXCLUSIVE_KINDS = ("linkedin", "twitter")  # networks that give one account per person
PARALLEL_SECONDS = 90 * 86400               # one-to-one chats on one app overlapping this long: two people


def chat_spans(con) -> dict[int, list[tuple[str, int, int]]]:
    """identity -> [(app, first ts, last ts)] of its one-to-one chats."""
    out: defaultdict[int, list] = defaultdict(list)
    for iid, source, first, last in con.execute(
        """
        SELECT cm.identity_id, t.source, MIN(m.ts), MAX(m.ts) FROM chat_threads t
        JOIN chat_members cm ON cm.thread_id = t.id JOIN chat_messages m ON m.thread_id = t.id
        WHERE t.is_group = 0 AND m.ts IS NOT NULL GROUP BY 1, 2
        """
    ):
        out[iid].append((source, first, last))
    return out


class Exclusive:
    """What one person has only one of: an account on a network that gives one per person
    (EXCLUSIVE_KINDS), a phone number in the owner's own address book (two entries he saved
    with different numbers are two people), a one-to-one chat on an app at a given time
    (nobody keeps two in parallel). Two parts that each carry a different one are two
    people unless strong evidence (the owner, a card, what they wrote) joins them.
    Keyed by union-find root (people.py) or by person id (resolve)."""

    def __init__(self) -> None:
        self.accounts: dict = {}   # key -> {category: identity ids}
        self.chats: dict = {}      # key -> [(app, first ts, last ts, identity id)]

    def mark(self, key, accounts: dict[str, set[int]] | None = None, chats=()) -> None:
        for category, ids in (accounts or {}).items():
            if ids:
                self.accounts.setdefault(key, {}).setdefault(category, set()).update(ids)
        if chats:
            self.chats.setdefault(key, []).extend(chats)

    def clash(self, ka, kb) -> str | None:
        """Why the two cannot be one person ('linkedin', 'twitter', 'agenda_phone',
        'parallel_chats'), or None."""
        a, b = self.accounts.get(ka), self.accounts.get(kb)
        if a and b:
            for category in sorted(a.keys() & b.keys()):
                if not a[category] & b[category]:
                    return category
        ca, cb = self.chats.get(ka), self.chats.get(kb)
        if ca and cb:
            for app, first, last, iid in ca:
                for app2, first2, last2, iid2 in cb:
                    if app == app2 and iid != iid2 and min(last, last2) - max(first, first2) > PARALLEL_SECONDS:
                        return "parallel_chats"
        return None

    def joined(self, ka, kb) -> None:
        """kb was merged into ka."""
        for category, ids in self.accounts.pop(kb, {}).items():
            self.accounts.setdefault(ka, {}).setdefault(category, set()).update(ids)
        if kb in self.chats:
            self.chats.setdefault(ka, []).extend(self.chats.pop(kb))


# --- signatures -----------------------------------------------------------------------------

SIGNATURE_SCHEMA = """
CREATE TABLE IF NOT EXISTS signature_phones (
    address_id INTEGER NOT NULL,  -- who wrote the mail
    phone TEXT NOT NULL,          -- E.164 found at the end of their own text
    n INTEGER NOT NULL,           -- in how many of their messages
    PRIMARY KEY (address_id, phone)
);
"""
_PHONE_TEXT = re.compile(r"\+?\d[\d\s().-]{7,18}\d")


def own_text(body: str, langs: tuple[str, ...] | None = None) -> str:
    """The sender's own part of a mail, signature included: everything before the
    quoted reply, without "> " lines. (Quoted parts carry other people's signatures.)"""
    from .text import reply_header

    m = reply_header(langs).search(body)
    if m:
        body = body[: m.start()]
    return "\n".join(line for line in body.split("\n") if not line.startswith(">"))


def signature_phones(con, min_n: int = 2) -> dict[int, dict[str, int]]:
    """Phone numbers people wrote at the end of their own emails (signatures,
    "me liga no ..."), per sender address, written in at least `min_n` messages.
    Computed once per mailbox ingest: every ingest renumbers the addresses, so rows
    from another one would tie the phones to other senders; nor is it computed from the
    flags of another ingest (stops until `identify` runs). Never commits: a rebuild
    lands with the caller's work or not at all."""
    from . import settings
    from .phones import normalize_phone

    region = settings.get("default_region")
    langs = lexicon.langs("archive")
    stamp = f"{db.get_meta(con, 'ingested_at') or ''}|{region}"
    if langs != lexicon.LANGS + lexicon.EXTRA:   # other quote headers: other signatures (the default adds nothing)
        stamp += "|" + ",".join(langs)
    exists = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'signature_phones'").fetchone()
    if not exists or db.get_meta(con, "signature_phones_version") != "2" or \
            db.get_meta(con, "signature_phones_ingest", "") != stamp:
        if _flags_stale(con):  # who wrote each message (from_me) is another ingest's: wait for identify
            raise SystemExit(stale_mail_message())
        if not con.in_transaction:  # sqlite3 opens transactions only before DML: DROP would autocommit
            con.execute("BEGIN")
        con.execute("DROP TABLE IF EXISTS signature_phones")  # another ingest, or built from quoted text too
        db.ddl(con, SIGNATURE_SCHEMA)
        db.set_meta(con, "signature_phones_version", "2")
        db.set_meta(con, "signature_phones_ingest", stamp)
        found: dict[tuple[int, str], int] = defaultdict(int)
        for address_id, body in con.execute(
            """
            SELECT a.address_id, m.body FROM messages m JOIN message_flags f ON f.message_id = m.id
            JOIN message_addresses a ON a.message_id = m.id AND a.role = 'from'
            WHERE f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0 AND m.body GLOB '*[0-9][0-9][0-9][0-9]*'
            """
        ):
            for raw in set(_PHONE_TEXT.findall(own_text(body or "", langs)[-1500:])):
                if phone := normalize_phone(raw, region):
                    found[(address_id, phone)] += 1
        con.executemany("INSERT INTO signature_phones VALUES (?, ?, ?)", [(a, ph, n) for (a, ph), n in found.items()])
    out: dict[int, dict[str, int]] = defaultdict(dict)
    for address_id, phone, n in con.execute("SELECT address_id, phone, n FROM signature_phones WHERE n >= ?",
                                            (min_n,)):
        out[address_id][phone] = n
    return out


# --- stable ids -----------------------------------------------------------------------------

UID_SCHEMA = """
CREATE TABLE IF NOT EXISTS uid_alias (
    old_uid TEXT PRIMARY KEY,     -- a uid no person carries now: a merge absorbed it
    uid TEXT NOT NULL             -- the person that took most of its identities (chains already followed)
);
CREATE TABLE IF NOT EXISTS uid_former (
    identity_id INTEGER NOT NULL, -- an identity whose person a merge absorbed
    uid TEXT NOT NULL,            -- that person's uid: it comes back when a split frees the identity
    seq INTEGER NOT NULL,         -- which build recorded it (the lowest is where the identity began)
    PRIMARY KEY (identity_id, uid)
);
"""
# The owner's actions, keyed by uid: a merge keeps the uid they point at.
ACTION_TABLES = ("campaign_people", "contact_log")


def _acted_on(con) -> set[str]:
    out: set[str] = set()
    for table in ACTION_TABLES:
        if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone():
            out |= {r[0] for r in con.execute(f"SELECT DISTINCT uid FROM {table}") if r[0]}
    return out


def assign_uids(con, idents_by_person: dict[int, set[int]], seeds: dict[int, str] | None = None) -> dict[int, str]:
    """Stable ids: each rebuilt person takes a uid its identities carried last time. When
    several meet in one person (a merge), the one the owner acted on wins (campaign entries,
    contact log), else the one most of its identities carried; the others are recorded in
    `uid_alias`. When one uid is claimed by several parts (a split), the part whose
    identities began with it keeps it, and a part left without one takes back the uid its
    identities had before a merge absorbed them (`uid_former`), else gets a fresh one,
    derived from its smallest identity or, for a person with none (an address-book entry
    with only a name), from `seeds` (what their entries say), so it comes out the same on
    every build. Updates person_registry."""
    import hashlib

    db.ddl(con, db.REGISTRY_SCHEMA + UID_SCHEMA)
    previous = dict(con.execute("SELECT identity_id, uid FROM person_registry"))
    acted = _acted_on(con)
    began: dict[int, str] = {}  # identity -> the uid of the person it was in before any merge
    for iid, uid in con.execute("SELECT identity_id, uid FROM uid_former ORDER BY seq DESC"):
        began[iid] = uid

    def native(i: int) -> str | None:
        return began.get(i, previous.get(i))

    claims = []
    for pid, idents in idents_by_person.items():
        natives = Counter(native(i) for i in idents)
        for uid, votes in Counter(previous[i] for i in idents if i in previous).items():
            claims.append((uid not in acted, -natives[uid], -votes, uid, pid))
    claims.sort()
    uid_of: dict[int, str] = {}
    taken: set[str] = set()
    for *_rank, uid, pid in claims:
        if pid not in uid_of and uid not in taken:
            uid_of[pid] = uid
            taken.add(uid)
    back = []
    for pid, idents in idents_by_person.items():
        if pid not in uid_of:
            natives = Counter(u for i in idents if (u := native(i)) is not None and u not in taken)
            back.extend((-votes, uid, pid) for uid, votes in natives.items())
    for _votes, uid, pid in sorted(back):
        if pid not in uid_of and uid not in taken:
            uid_of[pid] = uid
            taken.add(uid)

    alias = dict(con.execute("SELECT old_uid, uid FROM uid_alias"))
    used = taken | set(previous.values()) | set(alias) | set(began.values())
    seed_of = {pid: str(min(idents)) if idents else (seeds or {}).get(pid, f"person{pid}")
               for pid, idents in idents_by_person.items() if pid not in uid_of}
    for pid in sorted(seed_of, key=lambda p: (seed_of[p], p)):
        seed, salt = seed_of[pid], 0
        while True:
            uid = "p" + hashlib.sha1(f"{seed}:{salt}".encode()).hexdigest()[:9]
            if uid not in used:
                break
            salt += 1
        uid_of[pid] = uid
        used.add(uid)

    # Uids that no person carries now: where their identities went.
    current = set(uid_of.values())
    moved: defaultdict[str, Counter] = defaultdict(Counter)
    absorbed = []
    for pid, idents in idents_by_person.items():
        for i in idents:
            old = previous.get(i)
            if old is not None and old != uid_of[pid] and old not in current:
                moved[old][uid_of[pid]] += 1
                absorbed.append((i, old))
    for old, where in moved.items():
        alias[old] = min(where, key=lambda u: (-where[u], u))

    def follow(uid: str) -> str:
        seen = {uid}
        while uid not in current and uid in alias and alias[uid] not in seen:
            uid = alias[uid]
            seen.add(uid)
        return uid

    con.execute("DELETE FROM uid_alias")
    con.executemany("INSERT INTO uid_alias(old_uid, uid) VALUES (?, ?)",
                    sorted((old, follow(new)) for old, new in alias.items() if old not in current))
    seq = con.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM uid_former").fetchone()[0]
    con.executemany("INSERT OR IGNORE INTO uid_former(identity_id, uid, seq) VALUES (?, ?, ?)",
                    [(i, old, seq) for i, old in absorbed])
    con.executemany(
        "INSERT OR REPLACE INTO person_registry(identity_id, uid) VALUES (?, ?)",
        [(i, uid_of[pid]) for pid, idents in idents_by_person.items() for i in idents],
    )
    return uid_of


def uid_aliases(con) -> dict[str, str]:
    """Absorbed uid -> the uid that carries its identities now ({} before any merge)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'uid_alias'").fetchone():
        return {}
    return dict(con.execute("SELECT old_uid, uid FROM uid_alias"))


def live_uid(con, uid: str) -> str | None:
    """The uid a person carries now for a uid seen before (a link, a campaign entry): itself
    while it is live, else the person a merge put its identities in, else None."""
    if con.execute("SELECT 1 FROM people WHERE uid = ?", (uid,)).fetchone():
        return uid
    target = uid_aliases(con).get(uid)
    if target and con.execute("SELECT 1 FROM people WHERE uid = ?", (target,)).fetchone():
        return target
    return None


# --- building people ------------------------------------------------------------------------

MERGES_SCHEMA = """
CREATE TABLE person_merges (
    person_id INTEGER NOT NULL,   -- people.id of this build
    seq INTEGER NOT NULL,         -- order of the link in the build
    evidence TEXT NOT NULL,       -- what joined the two sides (see EVIDENCE)
    ident_a INTEGER,              -- the identity that matched on each side (NULL: the owner's own node)
    ident_b INTEGER,
    side_a TEXT NOT NULL,         -- JSON: every identity on each side of this link
    side_b TEXT NOT NULL
);
CREATE INDEX idx_merges_person ON person_merges(person_id);
"""


class _Groups:
    def __init__(self, guard=None, exclusive: Exclusive | None = None) -> None:
        self.parent: dict = {}
        self.weakest: dict = {}  # root -> index into EVIDENCE of the weakest link used
        self.guard = guard       # resolve.Guard: refuses unions the owner forbade
        self.exclusive = exclusive
        self.me = None           # the owner's node: weak evidence never joins anyone to it
        self.edges: list = []    # (node a, node b, evidence, identity a, identity b): the unions made
        self.vetoed: Counter = Counter()
        self.size: dict = {}  # nodes under each root

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def clash(self, ra, rb) -> str | None:
        """Why weak evidence may not join these two components."""
        if self.me is not None and self.me in self.parent and self.find(self.me) in (ra, rb):
            return "me"
        return self.exclusive.clash(ra, rb) if self.exclusive else None

    def union(self, a, b, evidence: str = "card", idents: tuple = (None, None)) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if self.guard and not self.guard.allows(ra, rb):
            return False
        if EVIDENCE.index(evidence) >= WEAK and (why := self.clash(ra, rb)):
            self.vetoed[why] += 1
            return False
        if evidence not in ("owner", "card") and self.size.get(ra, 1) + self.size.get(rb, 1) > MAX_NODES:
            self.vetoed["grande demais"] += 1  # one person is never hundreds of addresses: a hub, not a person
            return False
        self.size[ra] = self.size.get(ra, 1) + self.size.pop(rb, 1)
        level = max(EVIDENCE.index(evidence), self.weakest.get(ra, 0), self.weakest.pop(rb, 0))
        self.parent[rb] = ra
        self.weakest[ra] = level
        if self.guard:
            self.guard.joined(ra, rb)
        if self.exclusive:
            self.exclusive.joined(ra, rb)
        self.edges.append((a, b, evidence, *idents))
        return True

    def evidence(self, root) -> str:
        return EVIDENCE[self.weakest.get(root, 0)]


def _merge_rows(pid: int, nodes: list, edges: list, node_idents) -> list[tuple]:
    """One row per link inside one person: the identities on each side of it. The links of a
    person form a tree over its nodes, so removing one splits them in exactly two sides."""
    adjacent: defaultdict = defaultdict(list)
    for n, (a, b, *_rest) in enumerate(edges):
        adjacent[a].append((b, n))
        adjacent[b].append((a, n))
    # Depth-first preorder: the nodes below any node are the ones right after it.
    start = nodes[0]
    child_of, order, seen, stack = {}, [], {start}, [start]
    while stack:
        node = stack.pop()
        order.append(node)
        for other, n in adjacent[node]:
            if other not in seen:
                seen.add(other)
                child_of[n] = other
                stack.append(other)
    at = {node: k for k, node in enumerate(order)}
    size = dict.fromkeys(order, 1)
    for node in reversed(order):
        for other, n in adjacent[node]:
            if child_of.get(n) == other:
                size[node] += size[other]
    idents = [node_idents(node) for node in order]
    rows = []
    for n, (a, b, evidence, ia, ib) in enumerate(edges):
        child = child_of[n]
        lo, hi = at[child], at[child] + size[child]
        inner = {i for part in idents[lo:hi] for i in part}
        outer = {i for part in idents[:lo] + idents[hi:] for i in part}
        side_a, side_b = (outer, inner) if child == b else (inner, outer)
        rows.append((pid, n, evidence, ia, ib, json.dumps(sorted(side_a)), json.dumps(sorted(side_b))))
    return rows


STALE_MAIL = i18n.N_("Rode `contacts identify` antes (o e-mail foi reindexado).")
STALE_MAIL_SCREEN = i18n.N_(
    "O e-mail foi reindexado: abra a tela Fontes e atualize a etapa Identificar seus endereços antes."
)


def stale_mail_message() -> str:
    return surface.say(terminal=STALE_MAIL, screen=STALE_MAIL_SCREEN)


def _flags_stale(con) -> bool:
    """Were the message flags derived from another ingest than the mailbox indexed now?"""
    ingested, identified = db.get_meta(con, "ingested_at"), db.get_meta(con, "identified_at")
    if ingested is None:
        return False
    if identified is not None:
        return identified != ingested
    # Derived before `identify` recorded its ingest: the flags must cover the messages indexed now.
    n_flags = con.execute("SELECT COUNT(*) FROM message_flags").fetchone()[0]
    return db.get_meta(con, "ingested_messages") != str(n_flags)


def mail_is_stale(con) -> bool:
    """Were the message flags and address stats computed from another ingest than the
    mailbox indexed now? Every ingest renumbers messages and addresses, so they would
    give each address another one's counts."""
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "addresses" not in tables:
        return False
    if "address_stats" not in tables or "message_flags" not in tables:
        return True
    return _flags_stale(con)


# A list-like local part (professores@, todos@, staff@), in the archive's languages (lexicon).
LIST_WORDS = r"(^|[._-])({mail.list_local})([._-]|\d|$)"
LIST_DOMAINS = re.compile(r"(^|\.)(googlegroups\.com|yahoogroups\.com|groups\.io)$|^(lists|listas|listserv|grupos|groups)\.")
LIST_MIN_SENDERS = 10   # never wrote anyone a mail of their own, yet this many people wrote to it


def email_lists(con) -> dict[int, str]:
    """Addresses that are mailing lists, not people: like a WhatsApp group, many write to them.
    -> {address id: why}. Signals, any one enough:
    - a List-Id header names the address (Mailman, Google Groups: "name.domain");
    - mail "from" it carries other people's names "X via <list>" (Google Groups rewriting);
    - nobody ever got a mail from it, yet LIST_MIN_SENDERS different people wrote to it;
    - a list-like local part (professores@, todos@, equipe@...) and 5 or more senders."""
    emails = dict(con.execute("SELECT email, id FROM addresses"))
    out: dict[int, str] = {}
    for (lid,) in con.execute("SELECT DISTINCT list_id FROM messages WHERE list_id IS NOT NULL"):
        m = re.search(r"<([^>]+)>", lid or "")
        parts = (m.group(1) if m else (lid or "")).strip().lower().split(".")
        for i in range(1, len(parts)):
            if (aid := emails.get(".".join(parts[:i]) + "@" + ".".join(parts[i:]))) is not None:
                out[aid] = "List-Id"
    for aid, n in con.execute(
            "SELECT address_id, COUNT(DISTINCT name) FROM message_addresses WHERE role = 'from'"
            " AND name LIKE '% via %' GROUP BY 1"):
        if n >= 2:
            out.setdefault(aid, "via")
    senders = dict(con.execute(
        "SELECT t.address_id, COUNT(DISTINCT f.address_id) FROM message_addresses t"
        " JOIN message_addresses f ON f.message_id = t.message_id AND f.role = 'from'"
        " JOIN message_flags fl ON fl.message_id = t.message_id"
        " WHERE t.role IN ('to', 'cc') AND fl.from_me = 0 GROUP BY 1 HAVING COUNT(DISTINCT f.address_id) >= 5"))
    sent = {r[0] for r in con.execute("SELECT DISTINCT address_id FROM message_addresses WHERE role = 'from'")}
    local = dict(con.execute("SELECT id, substr(email, 1, instr(email, '@') - 1) FROM addresses"))
    list_words = lexicon.compile(LIST_WORDS, lexicon.langs("archive"))
    # An address someone's own contact card lists is theirs (often an old work address they
    # read but answered from another): the weak "nobody got mail from it" sign does not apply.
    # Nor one the owner wrote to alone: a list does not get one-to-one mail.
    direct = {r[0] for r in con.execute("SELECT address_id FROM address_stats WHERE n_out_direct >= 3")} \
        if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'address_stats'").fetchone() else set()
    carded = {r[0] for r in con.execute(
        "SELECT ad.id FROM addresses ad JOIN identities i ON i.kind = 'email' AND i.value = ad.email"
        " JOIN card_identities ci ON ci.identity_id = i.id")} if con.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'card_identities'").fetchone() else set()
    for aid, n in senders.items():
        if n >= LIST_MIN_SENDERS and aid not in sent and aid not in carded and aid not in direct:
            out.setdefault(aid, "muitos escrevem, nunca escreveu")
        elif list_words.search(local.get(aid) or ""):
            out.setdefault(aid, "nome de lista")
    # Mail that carries a List-Id header was sent through a list: an address that only ever
    # receives such mail (and never writes one) is the list itself, whatever its List-Id says.
    listed = dict(con.execute(
        "SELECT ma.address_id, COUNT(DISTINCT ma.message_id) FROM message_addresses ma JOIN messages m ON m.id = ma.message_id"
        " WHERE ma.role IN ('to', 'cc') AND m.list_id IS NOT NULL GROUP BY 1 HAVING COUNT(DISTINCT ma.message_id) >= 5"))
    for aid, n in listed.items():
        if aid not in sent and aid not in carded:
            out.setdefault(aid, "recebe mensagens de lista e nunca escreveu")
    for aid, email, domain in con.execute("SELECT id, email, domain FROM addresses"):
        if domain and LIST_DOMAINS.search(domain.lower()):
            out.setdefault(aid, "servidor de listas")
        elif re.search(r"[a-z0-9]-l@", email or ""):   # mailman's "curso-l@": a list by name
            out.setdefault(aid, "nome de lista")
    return out


# The owner's identity decisions (link_decisions) as the last build of people read them: a
# decision added, changed or taken back since then is waiting to be applied.
APPLIED_SCHEMA = """DROP TABLE IF EXISTS applied_decisions;
CREATE TABLE applied_decisions (a INTEGER NOT NULL, b INTEGER NOT NULL, same INTEGER NOT NULL, PRIMARY KEY (a, b));"""

_LIST_ID_ANGLE = re.compile(r"<([^>]+)>")
_VIA_SPLIT = re.compile(r"\s+via\s+", re.I)


def _list_key(raw: str) -> str:
    m = _LIST_ID_ANGLE.search(raw)
    return (m.group(1) if m else raw).strip().lower()


def _owner_identity_verdicts(con) -> tuple[set[int], set[int]]:
    """(not_person_idents, yes_person_idents) stated by the owner on identities."""
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    not_person: set[int] = set()
    yes_person: set[int] = set()
    if "owner_kind" in tables:
        for iid, kind in con.execute("SELECT identity_id, kind FROM owner_kind"):
            (yes_person if kind == "pessoa" else not_person).add(iid)
    if "profile_overrides" in tables:
        from . import tags

        for anchor, rel, roles_raw in con.execute(
            "SELECT anchor, relation, roles FROM profile_overrides WHERE roles IS NOT NULL OR relation IS NOT NULL"
        ):
            if anchor in yes_person or anchor in not_person:
                continue
            roles = tags._merge_said([(rel, roles_raw, None, None)])["roles"]
            if roles:
                (not_person if any(t in tags.NOT_A_PERSON for t in roles) else yes_person).add(anchor)
    return not_person, yes_person


def via_reply_names(
    con,
    *,
    list_addrs: set[int] | None = None,
    allowed: set[int] | None = None,
    email_of: dict[int, str] | None = None,
) -> tuple[dict[int, tuple[str, int]], dict[int, set[int]]]:
    """Rewritten 'X via Group' list headers -> ({reply_aid: (person_name, count)}, {mid: blocked_reply_aids})."""
    from . import orgs

    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"message_addresses", "addresses", "message_flags"} <= tables:
        return {}, {}
    if email_of is None:
        email_of = dict(con.execute("SELECT id, email FROM addresses"))
    if list_addrs is None:
        list_addrs = (
            {r[0] for r in con.execute("SELECT address_id FROM email_lists")}
            if "email_lists" in tables
            else set(email_lists(con))
        )
        if "messages" in tables:
            addr_by_email = {e: a for a, e in email_of.items()}
            for (lid,) in con.execute("SELECT DISTINCT list_id FROM messages WHERE list_id IS NOT NULL AND list_id != ''"):
                parts = _list_key(lid).split(".")
                for idx in range(1, len(parts)):
                    if (aid := addr_by_email.get(".".join(parts[:idx]) + "@" + ".".join(parts[idx:]))) is not None:
                        list_addrs.add(aid)
    not_person_iids, yes_person_iids = _owner_identity_verdicts(con)
    email_iid = dict(con.execute("SELECT value, id FROM identities WHERE kind = 'email'")) if "identities" in tables else {}
    extra_biz = orgs._extra("org_name_words")
    biz_re = orgs._builtin(orgs.BUSINESS_WORDS)

    def is_org_name(n: str) -> bool:
        return bool(biz_re.search(n) or (extra_biz and extra_biz.search(n)) or orgs.domain_name(n))

    via_rows: defaultdict[int, list[tuple[str, int, str | None]]] = defaultdict(list)
    for mid, f_aid, f_name, r_aid, r_name in con.execute(
        "SELECT f_a.message_id, f_a.address_id, f_a.name, r_a.address_id, r_a.name"
        " FROM message_addresses f_a"
        " JOIN message_addresses r_a ON r_a.message_id = f_a.message_id AND r_a.role = 'reply_to'"
        " JOIN message_flags fl ON fl.message_id = f_a.message_id"
        " WHERE f_a.role = 'from' AND f_a.name LIKE '% via %'"
        "   AND fl.is_spam = 0 AND COALESCE(fl.is_draft, 0) = 0"
    ):
        if f_aid in list_addrs and f_name and _VIA_SPLIT.search(f_name):
            via_rows[mid].append((f_name, r_aid, r_name))

    via_counts: Counter[tuple[int, str]] = Counter()
    blocked: defaultdict[int, set[int]] = defaultdict(set)
    for mid, items in via_rows.items():
        raw_before = _VIA_SPLIT.split(items[0][0].strip(" \"'<>"), maxsplit=1)[0]
        before_pn = person_name(raw_before)
        valid_replies: set[int] = set()
        for _f_name, r_aid, r_name in items:
            if allowed is not None and r_aid not in allowed:
                continue
            if r_aid in list_addrs:
                continue
            iid = email_iid.get(email_of.get(r_aid, ""))
            if iid in not_person_iids:
                blocked[mid].add(r_aid)
                continue
            r_pn = person_name(r_name) if r_name else ""
            if iid not in yes_person_iids and (
                (before_pn and is_org_name(before_pn)) or (r_pn and is_org_name(r_pn))
            ):
                blocked[mid].add(r_aid)
            else:
                valid_replies.add(r_aid)
        if len(valid_replies) == 1 and before_pn:
            via_counts[(next(iter(valid_replies)), before_pn)] += 1

    via_best: dict[int, tuple[str, int]] = {}
    for (aid, pn), cnt in via_counts.items():
        prev = via_best.get(aid)
        if prev is None or (cnt, len(pn)) > (prev[1], len(prev[0])):
            via_best[aid] = (pn, cnt)
    return via_best, dict(blocked)


def email_communities(
    con,
    *,
    lists: set[int] | dict | None = None,
    me: set[int] | None = None,
    raw_names: dict[int, tuple[str, int, int]] | None = None,
    max_parties: int = 8,
    with_names: bool = True,
) -> tuple[list[set[int]], list[set[int]], dict[int, str], dict[int, tuple[str, int]]]:
    """Email communities built from addresses (shared by `people.py` and `resolve.communities`):
    -> (list_comms, thread_comms, addr_names, via_best).
    Excludes mailing-list addresses, machine and desk addresses, organisations, and the owner;
    rewritten 'X via Group' list headers map to the message's Reply-To when it is a person."""
    from . import orgs
    from .identity import _HEXISH, _PLUS_TOKEN, _list_domains, _relay_domains, machine_local

    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"messages", "message_addresses", "addresses", "message_flags"} <= tables:
        return [], [], {}, {}

    email_of = dict(con.execute("SELECT id, email FROM addresses"))
    addr_by_email = {email: aid for aid, email in email_of.items()}

    me_addrs: set[int] = set(me) if me is not None else (
        {r[0] for r in con.execute(f"SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email WHERE {MINE}")}
        if "me" in tables else set()
    )
    if "me_identities" in tables and "identities" in tables:
        me_addrs |= {
            addr_by_email[v]
            for (v,) in con.execute(
                "SELECT i.value FROM me_identities m JOIN identities i ON i.id = m.identity_id AND i.kind = 'email'"
            )
            if v in addr_by_email
        }
    if "people" in tables and "person_identities" in tables and "identities" in tables:
        me_addrs |= {
            addr_by_email[v]
            for (v,) in con.execute(
                "SELECT i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
                " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email' WHERE p.is_me = 1"
            )
            if v in addr_by_email
        }

    if lists is not None:
        list_addrs = set(lists) - me_addrs
    else:
        list_addrs = (
            {r[0] for r in con.execute("SELECT address_id FROM email_lists")}
            if "email_lists" in tables
            else set(email_lists(con))
        )
        for (lid,) in con.execute("SELECT DISTINCT list_id FROM messages WHERE list_id IS NOT NULL AND list_id != ''"):
            parts = _list_key(lid).split(".")
            for idx in range(1, len(parts)):
                if (aid := addr_by_email.get(".".join(parts[:idx]) + "@" + ".".join(parts[idx:]))) is not None:
                    list_addrs.add(aid)
        for aid, n in con.execute(
            "SELECT address_id, COUNT(DISTINCT name) FROM message_addresses WHERE role = 'from'"
            " AND name LIKE '% via %' GROUP BY 1"
        ):
            if n >= 2:
                list_addrs.add(aid)
        for aid, email in email_of.items():
            domain = email.partition("@")[2].lower()
            if (domain and LIST_DOMAINS.search(domain)) or re.search(r"[a-z0-9]-l@", email):
                list_addrs.add(aid)
        list_addrs -= me_addrs

    mach_re = machine_local()
    relay_doms = _relay_domains()
    list_doms = _list_domains()
    desk_re = orgs._builtin(orgs.GENERIC_LOCAL)
    extra_desk = orgs._extra("org_desk_addresses")
    stat_mach = (
        {aid for (aid,) in con.execute("SELECT address_id FROM address_stats WHERE is_machine = 1")}
        if "address_stats" in tables else set()
    )
    not_person_iids, yes_person_iids = _owner_identity_verdicts(con)
    org_iids = (
        {r[0] for r in con.execute("SELECT anchor FROM person_org WHERE p >= ?", (orgs.THRESHOLD,))}
        if "person_org" in tables else set()
    )
    email_iid = dict(con.execute("SELECT value, id FROM identities WHERE kind = 'email'")) if "identities" in tables else {}

    allowed: set[int] = set()
    for aid, email in email_of.items():
        if aid in me_addrs or aid in list_addrs or not email:
            continue
        iid = email_iid.get(email)
        if iid in not_person_iids:
            continue
        if iid not in yes_person_iids:
            if iid in org_iids or aid in stat_mach:
                continue
            local, _, domain = email.partition("@")
            if (
                desk_re.search(local)
                or (extra_desk and extra_desk.match(local))
                or any(domain == d or domain.endswith("." + d) for d in relay_doms)
                or mach_re.search(local)
                or "=" in local
                or _HEXISH.search(local)
                or _PLUS_TOKEN.search(local.lower())
                or len(local) > 48
                or domain.endswith(list_doms)
                or domain.startswith(("lists.", "listas.", "liste.", "list.", "bounce.", "bounces."))
            ):
                continue
        allowed.add(aid)

    via_best, blocked_via = via_reply_names(con, list_addrs=list_addrs, allowed=allowed, email_of=email_of)
    blocked_json = json.dumps(sorted(blocked_via)) if blocked_via else None

    by_list: defaultdict[str, set[int]] = defaultdict(set)
    key_cache: dict[str, str] = {}

    def add_list_hit(lid: str, aid: int) -> None:
        if aid not in allowed:
            return
        k = key_cache.get(lid)
        if k is None:
            k = _list_key(lid)
            key_cache[lid] = k
        if k:
            by_list[k].add(aid)

    if not blocked_via:
        for lid, aid in con.execute(
            "SELECT DISTINCT m.list_id, a.address_id FROM messages m"
            " JOIN message_flags f ON f.message_id = m.id"
            " JOIN message_addresses a ON a.message_id = m.id"
            " WHERE m.list_id IS NOT NULL AND m.list_id != ''"
            "   AND f.is_spam = 0 AND COALESCE(f.is_draft, 0) = 0"
            "   AND a.role IN ('from', 'to', 'cc', 'reply_to')"
        ):
            add_list_hit(lid, aid)
    else:
        for lid, aid in con.execute(
            "SELECT DISTINCT m.list_id, a.address_id FROM messages m"
            " JOIN message_flags f ON f.message_id = m.id"
            " JOIN message_addresses a ON a.message_id = m.id"
            " WHERE m.list_id IS NOT NULL AND m.list_id != ''"
            "   AND f.is_spam = 0 AND COALESCE(f.is_draft, 0) = 0"
            "   AND a.role IN ('from', 'to', 'cc', 'reply_to')"
            "   AND m.id NOT IN (SELECT value FROM json_each(?))",
            (blocked_json,),
        ):
            add_list_hit(lid, aid)
        for mid, lid, aid, role in con.execute(
            "SELECT m.id, m.list_id, a.address_id, a.role FROM messages m"
            " JOIN message_flags f ON f.message_id = m.id"
            " JOIN message_addresses a ON a.message_id = m.id"
            " WHERE m.id IN (SELECT value FROM json_each(?))"
            "   AND m.list_id IS NOT NULL AND m.list_id != ''"
            "   AND f.is_spam = 0 AND COALESCE(f.is_draft, 0) = 0"
            "   AND a.role IN ('from', 'to', 'cc', 'reply_to')",
            (blocked_json,),
        ):
            if role == "reply_to" and aid in blocked_via.get(mid, ()):
                continue
            add_list_hit(lid, aid)

    by_thread: defaultdict[str, set[int]] = defaultdict(set)
    thread_sql = """
        WITH multi_thrid AS (
            SELECT gm_thrid FROM messages
            WHERE gm_thrid IS NOT NULL AND gm_thrid != ''
            GROUP BY gm_thrid HAVING COUNT(*) > 1
        )
        SELECT {cols}
        FROM messages m
        JOIN message_flags f ON f.message_id = m.id
        JOIN message_addresses a ON a.message_id = m.id
        WHERE (m.list_id IS NULL OR m.list_id = '')
          AND f.is_spam = 0 AND COALESCE(f.is_draft, 0) = 0
          AND a.role IN ('from', 'to', 'cc', 'reply_to')
          AND (COALESCE(f.n_rcpt, 0) >= ?
               OR m.gm_thrid IN (SELECT gm_thrid FROM multi_thrid)
               OR (SELECT COUNT(*) FROM message_addresses x WHERE x.message_id = m.id) > ?)
    """
    if not blocked_via:
        for tk, aid in con.execute(
            thread_sql.format(cols="COALESCE(NULLIF(m.gm_thrid, ''), 'm' || m.id), a.address_id"),
            (max_parties, max_parties),
        ):
            if aid in allowed:
                by_thread[tk].add(aid)
    else:
        for mid, tk, aid, role in con.execute(
            thread_sql.format(cols="m.id, COALESCE(NULLIF(m.gm_thrid, ''), 'm' || m.id), a.address_id, a.role"),
            (max_parties, max_parties),
        ):
            if aid not in allowed or (role == "reply_to" and aid in blocked_via.get(mid, ())):
                continue
            by_thread[tk].add(aid)

    addr_names: dict[int, str] = {}
    if with_names or raw_names is not None:
        all_comm_addrs: set[int] = set()
        for s in by_list.values():
            if len(s) >= 2:
                all_comm_addrs |= s
        for s in by_thread.values():
            if len(s) > max_parties:
                all_comm_addrs |= s
        if all_comm_addrs:
            if raw_names is None:
                raw_names = {}
                for aid, name, n_from, n in con.execute(
                    "SELECT address_id, name, SUM(role = 'from'), COUNT(*) FROM message_addresses"
                    " WHERE name IS NOT NULL GROUP BY address_id, name"
                ):
                    if aid in all_comm_addrs and (pn := person_name(name)):
                        if aid not in raw_names or (n_from, n) > raw_names[aid][1:]:
                            raw_names[aid] = (pn, n_from, n)
            extra_biz = orgs._extra("org_name_words")
            biz_re = orgs._builtin(orgs.BUSINESS_WORDS)
            org_addrs: set[int] = set()
            for aid in all_comm_addrs:
                direct = raw_names.get(aid)
                via = via_best.get(aid)
                if direct and direct[1] > 0:
                    chosen = direct[0]
                elif via:
                    chosen = via[0]
                elif direct:
                    chosen = direct[0]
                else:
                    chosen = ""
                if chosen:
                    iid = email_iid.get(email_of.get(aid, ""))
                    if iid not in yes_person_iids and (
                        biz_re.search(chosen) or (extra_biz and extra_biz.search(chosen)) or orgs.domain_name(chosen)
                    ):
                        org_addrs.add(aid)
                        continue
                    addr_names[aid] = chosen
            if org_addrs:
                for s in by_list.values():
                    s -= org_addrs
                for s in by_thread.values():
                    s -= org_addrs

    list_comms = [s for s in by_list.values() if len(s) >= 2]
    thread_comms = [s for s in by_thread.values() if len(s) > max_parties]
    return list_comms, thread_comms, addr_names, via_best


def _admit_community_addresses(
    con,
    *,
    universe: set[int],
    me: set[int],
    not_mine: set[int],
    me_idents: set[int],
    lists: dict[int, str],
    email_of: dict[int, str],
    address_of: dict[str, int],
    stats: dict[int, tuple],
    best_name: dict[int, tuple],
    owner_names: set[str],
    reviewed: set[int],
    cards: dict[int, str],
    nicknames: dict[int, str],
    card_idents: dict[int, list[int]],
    ident_cards: dict[int, list[int]],
    ident: dict[int, tuple],
    written: dict[int, dict[str, int]],
    valid_mail_comms: list[set[int]],
    comm_addr_names: dict[int, str],
    via_best: dict[int, tuple[str, int]],
) -> set[int]:
    """Addresses in email communities that complete a chat group of the owner (Item 2 & 3)."""
    from . import orgs, resolve, settings

    if not valid_mail_comms or not settings.get("community_list_people"):
        return set()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"chat_threads", "chat_members"} <= tables:
        return set()

    group_rows = con.execute(
        "SELECT t.id, cm.identity_id FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id"
        " WHERE t.is_group = 1"
    ).fetchall()
    if not group_rows:
        return set()

    email_iid = dict(con.execute("SELECT value, id FROM identities WHERE kind = 'email'")) if "identities" in tables else {}
    ident_email = {iid: val for val, iid in email_iid.items()}
    mine_ids = {email_iid[email_of[a]] for a in me if email_of[a] in email_iid} | me_idents
    pairs = set(resolve.forbidden(con))
    pairs |= {
        frozenset((m, n))
        for m in mine_ids
        for a in not_mine
        if (n := email_iid.get(email_of[a])) is not None and n != m
    }
    pre_guard = resolve.Guard(pairs)
    pre_groups = _Groups(pre_guard)

    for aid in me | universe:
        node = ("a", aid)
        pre_groups.find(node)
        if (iid := email_iid.get(email_of[aid])) is not None:
            pre_guard.mark(node, [iid])
    for cid, ids in card_idents.items():
        node = ("c", cid)
        pre_groups.find(node)
        pre_guard.mark(node, ids)
    for _, iid in group_rows:
        if iid not in ident_cards:
            node = ("i", iid)
            pre_groups.find(node)
            pre_guard.mark(node, [iid])

    ME_NODE = ("me", 0)
    if me or me_idents:
        pre_groups.find(ME_NODE)
        for aid in me:
            pre_groups.union(ME_NODE, ("a", aid), "card")
        if me_idents:
            pre_guard.mark(pre_groups.find(ME_NODE), me_idents)
            for cid, ids in card_idents.items():
                if ids and set(ids) <= mine_ids:
                    pre_groups.union(ME_NODE, ("c", cid), "owner")
        pre_groups.me = ME_NODE

    for iid, cids in ident_cards.items():
        kind_val = ident.get(iid)
        if kind_val and kind_val[0] == "email" and kind_val[1] in address_of:
            aid = address_of[kind_val[1]]
            contested = aid not in me and any(not _compatible(cards[x], cards[y]) for x, y in combinations(cids, 2))
            if not contested and (aid in me or aid in universe):
                for cid in cids:
                    pre_groups.union(("a", aid), ("c", cid), "card")
        if len(cids) > 1:
            names_d = [norm_name(cards[c]) for c in cids if norm_name(cards[c])]
            if len(names_d) <= 1 or all(_compatible(x, y) for x, y in combinations(names_d, 2)):
                for other in cids[1:]:
                    pre_groups.union(("c", cids[0]), ("c", other), "card")

    def pre_nodes_of(iid: int) -> list:
        aid = address_of.get(ident_email.get(iid, ""))
        if aid is not None and ("a", aid) in pre_groups.parent:
            return [("a", aid)]
        if iid in ident_cards:
            return [("c", c) for c in ident_cards[iid]]
        if ("i", iid) in pre_groups.parent:
            return [("i", iid)]
        return []

    me_root = pre_groups.find(ME_NODE) if ME_NODE in pre_groups.parent else None
    for a_i, b_i, ev in resolve.extra_links(con):
        if a_i in mine_ids or b_i in mine_ids:
            continue
        na, nb = pre_nodes_of(a_i), pre_nodes_of(b_i)
        if na and nb:
            ra, rb = pre_groups.find(na[0]), pre_groups.find(nb[0])
            if ra != rb and me_root not in (ra, rb):
                pre_groups.union(na[0], nb[0], ev if ev in EVIDENCE else "judge")

    if cards and written:
        phone_cids = {
            val: ident_cards[iid]
            for iid, (k, val) in ident.items()
            if k == "phone" and iid not in mine_ids
        }
        writers: defaultdict[str, set[int]] = defaultdict(set)
        for aid, phones in written.items():
            if aid in universe:
                for ph in phones:
                    writers[ph].add(aid)
        for aid, phones in written.items():
            if aid not in universe:
                continue
            own_ph = [ph for ph in phones if ph in phone_cids and len(writers[ph]) == 1]
            if len(own_ph) == 1:
                for cid in phone_cids[own_ph[0]]:
                    if _compatible(best_name.get(aid, ("",))[0], cards[cid]):
                        pre_groups.union(("a", aid), ("c", cid), "signature")

    me_root = pre_groups.find(ME_NODE) if ME_NODE in pre_groups.parent else None
    not_person_iids, yes_person_iids = _owner_identity_verdicts(con)
    org_iids = (
        {r[0] for r in con.execute("SELECT anchor FROM person_org WHERE p >= ?", (orgs.THRESHOLD,))}
        if "person_org" in tables else set()
    )
    extra_biz = orgs._extra("org_name_words")
    biz_re = orgs._builtin(orgs.BUSINESS_WORDS)

    def is_org_name(n: str) -> bool:
        return bool(biz_re.search(n) or (extra_biz and extra_biz.search(n)) or orgs.domain_name(n))

    comp_nodes: defaultdict = defaultdict(list)
    for node in pre_groups.parent:
        comp_nodes[pre_groups.find(node)].append(node)

    excluded_roots: set = {me_root} if me_root is not None else set()
    for root, nodes in comp_nodes.items():
        if root in excluded_roots:
            continue
        iids_r: set[int] = set()
        for kind_n, x in nodes:
            if kind_n == "a" and (ii := email_iid.get(email_of[x])) is not None:
                iids_r.add(ii)
            elif kind_n == "c":
                iids_r.update(card_idents[x])
            elif kind_n == "i":
                iids_r.add(x)
        if iids_r & mine_ids:
            excluded_roots.add(root)
            continue
        if iids_r & yes_person_iids:
            continue
        if (iids_r & not_person_iids) or (iids_r & org_iids):
            excluded_roots.add(root)
            continue
        if any(kind_n == "c" and cards.get(x) and is_org_name(cards[x]) for kind_n, x in nodes):
            excluded_roots.add(root)

    def member_of_ident(iid: int):
        if iid in ident_cards:
            r = pre_groups.find(("c", ident_cards[iid][0]))
        elif ("i", iid) in pre_groups.parent:
            r = pre_groups.find(("i", iid))
        else:
            return None
        return None if r in excluded_roots else ("p", r)

    by_chat: defaultdict[int, set] = defaultdict(set)
    for tid, iid in group_rows:
        if (m := member_of_ident(iid)) is not None:
            by_chat[tid].add(m)
    chat_comms = [g for g in by_chat.values() if 2 <= len(g) <= resolve.MAX_COMMUNITY]
    if not chat_comms:
        return set()

    mail_entries: list[tuple[set[int], set]] = []
    for addr_set in valid_mail_comms:
        m_set: set = set()
        for aid in addr_set:
            if ("a", aid) in pre_groups.parent:
                r = pre_groups.find(("a", aid))
                if r not in excluded_roots:
                    m_set.add(("p", r))
            else:
                m_set.add(("u", aid))
        if 2 <= len(m_set) <= resolve.MAX_COMMUNITY:
            mail_entries.append((addr_set, m_set))
    if not mail_entries:
        return set()

    fk_cache: dict[str, tuple[str, str] | None] = {}

    def full_key(raw: str | None) -> tuple[str, str] | None:
        if not raw:
            return None
        if raw in fk_cache:
            return fk_cache[raw]
        if is_org_name(raw):
            fk_cache[raw] = None
            return None
        toks, _ = resolve.tokens(raw)
        res = (toks[0], toks[-1]) if len(toks) >= 2 and len(toks[0]) > 1 and len(toks[-1]) > 1 else None
        fk_cache[raw] = res
        return res

    chat_members_all: set = set()
    for g in chat_comms:
        chat_members_all |= g
    g_keys_of: dict[tuple, set[tuple[str, str]]] = {}
    for m in chat_members_all:
        if m[0] != "p":
            continue
        ks: set[tuple[str, str]] = set()
        for kind_n, x in comp_nodes.get(m[1], ()):
            if kind_n == "c":
                if fk := full_key(cards.get(x)):
                    ks.add(fk)
                if fk := full_key(nicknames.get(x)):
                    ks.add(fk)
            elif kind_n == "a" and x in best_name:
                if fk := full_key(best_name[x][0]):
                    ks.add(fk)
        if ks:
            g_keys_of[m] = ks

    l_keys_of: defaultdict[tuple, set[tuple[str, str]]] = defaultdict(set)
    mail_by_member: defaultdict[tuple, list[int]] = defaultdict(list)
    mail_by_key: defaultdict[tuple[str, str], list[int]] = defaultdict(list)
    all_members: set = set(chat_members_all)

    for li, (addr_set, m_set) in enumerate(mail_entries):
        all_members |= m_set
        li_keys: set[tuple[str, str]] = set()
        for aid in addr_set:
            if fk := full_key(comm_addr_names.get(aid)):
                m = ("p", pre_groups.find(("a", aid))) if ("a", aid) in pre_groups.parent else ("u", aid)
                if m in m_set:
                    l_keys_of[m].add(fk)
                    li_keys.add(fk)
        for m in m_set:
            mail_by_member[m].append(li)
        for fk in li_keys:
            mail_by_key[fk].append(li)

    n_comm = len(all_members)
    if not n_comm:
        return set()

    completing_indices: set[int] = set()
    for g in chat_comms:
        if len(g) < resolve.CONTEXT_MIN_SHARED:
            continue
        ub: Counter[int] = Counter()
        for m in g:
            for li in mail_by_member.get(m, ()):
                ub[li] += 1
        g_all_keys = {fk for m in g for fk in g_keys_of.get(m, ())}
        for fk in g_all_keys:
            for li in mail_by_key.get(fk, ()):
                ub[li] += 1
        for li, bound in ub.items():
            if bound < resolve.CONTEXT_MIN_SHARED or li in completing_indices:
                continue
            _, m_set = mail_entries[li]
            joined = g & m_set
            used_keys = {
                fk for m in joined for fk in (g_keys_of.get(m, set()) | l_keys_of.get(m, set()))
            }
            gk = {fk for m in (g - joined) for fk in g_keys_of.get(m, ())} - used_keys
            lk = {fk for m in (m_set - joined) for fk in l_keys_of.get(m, ())} - used_keys
            k = min(len(g), len(m_set), len(joined) + len(gk & lk))
            if (
                k >= resolve.CONTEXT_MIN_SHARED
                and (k * n_comm) / (len(g) * len(m_set)) >= resolve.CONTEXT_MIN_LIFT
                and k / len(m_set) >= resolve.CONTEXT_ADMIT_MIN_SHARE
            ):
                completing_indices.add(li)

    if not completing_indices:
        return set()

    admitted: set[int] = set()
    for li in completing_indices:
        for aid in mail_entries[li][0]:
            if aid in universe or aid in me or aid in lists:
                continue
            pname = comm_addr_names.get(aid, "")
            if len(pname.split()) < 2 or not name_key(pname) or is_org_name(pname):
                continue
            if aid not in reviewed and name_key(pname) in owner_names:
                continue
            iid = email_iid.get(email_of.get(aid, ""))
            if iid in not_person_iids:
                continue
            admitted.add(aid)
    return admitted


def decisions_waiting(con) -> int:
    """How many of the owner's identity decisions the people on screen do not follow yet: those
    added, changed or taken back since the last build. Before the first build that keeps the
    record, the decisions the people contradict (two identities he joined still apart, or two he
    split still together)."""
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    pending_me = 0
    if "me_identities" in tables:
        if "people" in tables and "person_identities" in tables:
            pending_me = con.execute(
                "SELECT COUNT(*) FROM me_identities m WHERE NOT EXISTS ("
                "  SELECT 1 FROM person_identities pi JOIN people p ON p.id = pi.person_id"
                "  WHERE pi.identity_id = m.identity_id AND p.is_me = 1)").fetchone()[0]
        else:
            pending_me = con.execute("SELECT COUNT(*) FROM me_identities").fetchone()[0]
    if "link_decisions" not in tables:
        return pending_me
    if "applied_decisions" in tables:
        return pending_me + con.execute(
            "SELECT (SELECT COUNT(*) FROM link_decisions d LEFT JOIN applied_decisions s ON s.a = d.a AND s.b = d.b"
            "        WHERE s.same IS NOT d.same)"
            "     + (SELECT COUNT(*) FROM applied_decisions s LEFT JOIN link_decisions d ON d.a = s.a AND d.b = s.b"
            "        WHERE d.a IS NULL)").fetchone()[0]
    if "person_identities" not in tables:
        return pending_me + con.execute("SELECT COUNT(*) FROM link_decisions").fetchone()[0]
    return pending_me + con.execute(
        "SELECT COUNT(*) FROM link_decisions d WHERE d.a != d.b AND d.same = (NOT EXISTS ("
        "  SELECT 1 FROM person_identities x JOIN person_identities y ON y.person_id = x.person_id"
        "  WHERE x.identity_id = d.a AND y.identity_id = d.b))").fetchone()[0]


def build_people() -> None:
    from . import identity as identity_mod

    con = db.connect()
    existing_tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "messages" not in existing_tables and "addresses" not in existing_tables:
        db.ddl(
            con,
            re.sub(r"CREATE TABLE (\w+)", r"CREATE TABLE IF NOT EXISTS \1", db.RAW_SCHEMA)
            + identity_mod._DERIVED_SCHEMA,
        )
    if mail_is_stale(con):
        con.close()
        raise SystemExit(stale_mail_message())
    has_cards = bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = 'cards'").fetchone())
    # Before the reset: a cache rebuilt here lands with the people, or neither does.
    written = signature_phones(con) if has_cards else {}
    db.reset(con, db.PEOPLE_TABLES, db.PEOPLE_SCHEMA)
    db.reset(con, ("person_merges",), MERGES_SCHEMA)
    # Keyed by people.id, which this build renumbers: gone with the old people, redone below.
    con.execute("DROP TABLE IF EXISTS person_language")
    con.execute("DROP TABLE IF EXISTS person_gender")
    con.execute("DROP TABLE IF EXISTS person_place_evidence")
    con.execute("DROP TABLE IF EXISTS person_place")

    me = {r[0] for r in con.execute(
        f"SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email WHERE {MINE}")}
    not_mine = {r[0] for r in con.execute(
        "SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email WHERE me.confirmed = 0")}
    me_idents = {r[0] for r in con.execute("SELECT identity_id FROM me_identities")} \
        if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'me_identities'").fetchone() else set()
    email_of = dict(con.execute("SELECT id, email FROM addresses"))
    address_of = {email: aid for aid, email in email_of.items()}
    stats = {r[0]: r[1:] for r in con.execute(
        "SELECT address_id, n_in_personal, n_out, n_out_small, n_out_direct, first_ts, last_ts, is_machine"
        " FROM address_stats")}
    # People come from addresses with real exchange; machines and cc-only strangers stay out.
    universe = {a for a, s in stats.items() if not s[6] and (s[0] >= 1 or s[1] >= 1)}
    lists = email_lists(con)
    lists = {a: why for a, why in lists.items() if a not in me}
    universe -= set(lists)
    db.ddl(con, "DROP TABLE IF EXISTS email_lists;"
                " CREATE TABLE email_lists (address_id INTEGER PRIMARY KEY, email TEXT, why TEXT);")
    con.executemany("INSERT INTO email_lists VALUES (?, ?, ?)", [(a, email_of[a], w) for a, w in lists.items()])
    # Reply-To: a person whose personal mails say "answer me at this other address" told us
    # that address is theirs (often their main one, which then never shows up as a sender).
    # Only addresses a single sender points to: a list or a shared desk gathers many.
    reply_senders: defaultdict[int, set] = defaultdict(set)
    relayed: set[int] = set()
    for from_id, reply_id in con.execute(
        "SELECT DISTINCT f.address_id, r.address_id FROM message_addresses f"
        " JOIN message_addresses r ON r.message_id = f.message_id AND r.role = 'reply_to'"
        " JOIN message_flags fl ON fl.message_id = f.message_id"
        " WHERE f.role = 'from' AND r.address_id != f.address_id"
        "   AND fl.from_me = 0 AND fl.is_bulk = 0 AND fl.is_spam = 0"
    ):
        if from_id in universe:
            reply_senders[reply_id].add(from_id)
        elif (stats.get(from_id) or (0,) * 7)[6]:
            relayed.add(reply_id)  # "Name (via Google Docs)", Calendly...: the Reply-To is the person

    raw_names: dict[int, tuple[str, int, int]] = {}
    for aid, name, n_from, n in con.execute(
        "SELECT address_id, name, SUM(role = 'from'), COUNT(*) FROM message_addresses"
        " WHERE name IS NOT NULL GROUP BY address_id, name"
    ):
        if (pn := person_name(name)) and (aid not in raw_names or (n_from, n) > raw_names[aid][1:]):
            raw_names[aid] = (pn, n_from, n)
    best_name: dict[int, tuple] = {aid: raw for aid in universe if (raw := raw_names.get(aid)) is not None}

    reply_names = {aid: pn for aid, name in con.execute(
        "SELECT address_id, name FROM message_addresses WHERE role = 'reply_to' AND name IS NOT NULL")
        if (pn := person_name(name))}
    reply_to_all: dict[int, set] = {}
    # A sender whose Reply-To changes from mail to mail (a mailing tool that answers to each
    # recipient, a forwarder) speaks for many: only senders with one or two Reply-To count.
    per_sender: Counter = Counter(a for senders in reply_senders.values() for a in senders)
    for reply_id, senders in reply_senders.items():
        if any(per_sender[a] > 2 for a in senders):
            continue
        if reply_id in me or reply_id in lists or (stats.get(reply_id) or (0,) * 7)[6]:
            continue
        # An assistant answering for the boss, a parent for a child: the Reply-To carries
        # another person's name. Only a compatible (or absent) name is the sender's own.
        rname = reply_names.get(reply_id, "")
        if rname and any(a in best_name and not _compatible(best_name[a][0], rname) for a in senders):
            continue
        # Two or three addresses of one person (work and project, same domain, same name)
        # may point to the same personal address; a shared desk spans names or domains.
        domains = {email_of[a].rsplit("@", 1)[-1] for a in senders}
        names = {best_name[a][0] for a in senders if a in best_name}
        if len(senders) == 1 or (len(senders) <= 3 and len(domains) == 1 and len(names) <= 1):
            reply_to_all[reply_id] = senders
    universe |= set(reply_to_all)
    # A person who wrote only through a relay (comments in Google Docs, invitations) is known by
    # the Reply-To alone: it becomes a person of its own, named from the relay's "Name (via X)".
    relayed = {a for a in relayed - universe - me - set(lists) if not (stats.get(a) or (0,) * 7)[6]}
    for aid, name, n in con.execute(
        "SELECT f_r.address_id, f.name, COUNT(*) FROM message_addresses f_r"
        " JOIN message_addresses f ON f.message_id = f_r.message_id AND f.role = 'from'"
        " WHERE f_r.role = 'reply_to' AND f.name LIKE '% (via %' GROUP BY 1, 2"
    ):
        if aid in relayed and (pn := person_name(name.split(" (via ")[0])) and (aid not in best_name or n > best_name[aid][2]):
            best_name[aid] = (pn, 0, n)
    universe |= {a for a in relayed if a in best_name}
    # A system that writes "as you" (a notification signed with your name, a support ticket's
    # relay address, an old social network's "<your name> commented"): an address whose own
    # sender name is the owner's full name (>= 2 words) is never another person. Unless the
    # owner confirmed it as his (then it is one of his addresses, through `me`).
    owner_names = {key for (n,) in con.execute(
        "SELECT DISTINCT a.name FROM message_addresses a JOIN addresses ad ON ad.id = a.address_id"
        f" JOIN me ON me.email = ad.email WHERE a.role = 'from' AND a.name IS NOT NULL AND {MINE}")
        if (key := name_key(n))}
    # Addresses `contacts identify` put up for the owner's review (a possible namesake) or that he
    # said are not his stay people: only the ones nobody listed are systems.
    reviewed = {aid for (aid,) in con.execute("SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email")}
    as_owner = {a for a in universe if a not in me and a not in reviewed and a in best_name
                and name_key(best_name[a][0]) in owner_names}
    universe -= as_owner
    for a in as_owner:   # the name pass would bring it back as a node of its own
        best_name.pop(a, None)

    cards: dict[int, str] = {}
    agenda: set[int] = set()
    nicknames: dict[int, str] = {}  # self-chosen profile names: shown, never used for matching
    card_idents: defaultdict[int, list] = defaultdict(list)
    ident_cards: defaultdict[int, list] = defaultdict(list)
    ident: dict[int, tuple] = {}
    card_seed: dict[int, str] = {}  # what an entry says, for the uid of a person who has nothing else
    if has_cards:
        cards = {cid: name or "" for cid, name in con.execute("SELECT id, name FROM cards")}
        card_seed = {cid: f"{origin}|{norm_name(person_name(name))}|{nickname or ''}|{birthday or ''}"
                     for cid, origin, name, nickname, birthday in con.execute(
                         "SELECT id, origin, name, nickname, birthday FROM cards")}
        nicknames = dict(con.execute("SELECT id, nickname FROM cards WHERE nickname != ''"))
        agenda = {r[0] for r in con.execute("SELECT id FROM cards WHERE origin = 'agenda'")}
        for cid, iid, kind, value in con.execute(
            "SELECT ci.card_id, ci.identity_id, i.kind, i.value FROM card_identities ci"
            " JOIN identities i ON i.id = ci.identity_id"
        ):
            card_idents[cid].append(iid)
            ident_cards[iid].append(cid)
            ident[iid] = (kind, value)

    if me_idents:
        found_me = {}
        for iid, kind, value in con.execute(
            "SELECT id, kind, value FROM identities WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(me_idents)),),
        ):
            found_me[iid] = (kind, value)
            ident.setdefault(iid, (kind, value))
        me_idents = set(found_me)

    # What the owner kept apart is never joined: every node says which identities it
    # carries before the first union, and unions that would join a forbidden pair are refused.
    # An address he said is not his is kept apart from his own addresses the same way.
    from . import resolve, settings

    admitted: set[int] = set()
    if settings.get("community_list_people"):
        list_comms, thread_comms, comm_addr_names, via_best = email_communities(
            con, lists=lists, me=me, raw_names=raw_names, max_parties=resolve.MAX_PARTIES
        )
        valid_mail_comms = (
            [s for s in list_comms if 2 <= len(s) <= resolve.MAX_COMMUNITY]
            + [s for s in thread_comms if resolve.MAX_PARTIES < len(s) <= resolve.MAX_COMMUNITY]
        )
        admitted = _admit_community_addresses(
            con,
            universe=universe,
            me=me,
            not_mine=not_mine,
            me_idents=me_idents,
            lists=lists,
            email_of=email_of,
            address_of=address_of,
            stats=stats,
            best_name=best_name,
            owner_names=owner_names,
            reviewed=reviewed,
            cards=cards,
            nicknames=nicknames,
            card_idents=card_idents,
            ident_cards=ident_cards,
            ident=ident,
            written=written,
            valid_mail_comms=valid_mail_comms,
            comm_addr_names=comm_addr_names,
            via_best=via_best,
        )
        for aid in admitted:
            pname = comm_addr_names[aid]
            direct = raw_names.get(aid)
            via = via_best.get(aid)
            if direct and direct[1] > 0:
                best_name[aid] = direct
            elif via:
                best_name[aid] = (pname, 0, via[1])
            elif direct:
                best_name[aid] = direct
            else:
                best_name[aid] = (pname, 0, 1)
        universe |= admitted

    for aid in me | universe:  # every address node is an identity, so it can be guarded and shown
        db.identity_id(con, "email", email_of[aid])
    email_ident = dict(con.execute("SELECT value, id FROM identities WHERE kind = 'email'"))
    applied = con.execute("SELECT a, b, same FROM link_decisions").fetchall()  # what this build follows
    # "Same person" on one identity both sides hold (a number two entries share): the owner
    # says the entries that carry it are one person, even when their names do not fit.
    shared_same = {a for a, b, same in applied if a == b and same}
    pairs = set(resolve.forbidden(con))
    mine_ids = {email_ident[email_of[a]] for a in me if email_of[a] in email_ident} | me_idents
    pairs |= {frozenset((m, n)) for m in mine_ids for a in not_mine
              if (n := email_ident.get(email_of[a])) is not None and n != m}
    guard = resolve.Guard(pairs)

    # Identities added by the owner by hand (`owner_identities`): each acts as a virtual
    # address-book entry `[anchor, identity]` with owner evidence, passing through Guard like
    # any real card so "different people" decisions stay respected and splits follow `anchor`.
    owner_cards: set[int] = set()
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'owner_identities'").fetchone():
        pending_owner = con.execute("SELECT kind, value, anchor FROM owner_identities").fetchall()
        if pending_owner:
            live_idents = set(ident_cards) | {
                email_ident[email_of[a]] for a in universe if email_of[a] in email_ident
            }
            anchor_ids = sorted({a for _, _, a in pending_owner})
            for iid_row, k_row, v_row in con.execute(
                "SELECT id, kind, value FROM identities WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(anchor_ids),),
            ):
                ident.setdefault(iid_row, (k_row, v_row))
            next_owner_cid = max(cards, default=0)
            added_rows: set[tuple[str, str]] = set()
            changed = True
            while changed:
                changed = False
                for kind, value, anchor_iid in pending_owner:
                    if (kind, value) in added_rows or anchor_iid not in live_idents:
                        continue
                    if anchor_iid not in ident or anchor_iid in mine_ids:
                        continue
                    if kind == "email" and address_of.get(value) in lists:
                        continue
                    iid = db.identity_id(con, kind, value)
                    if iid == anchor_iid or iid in mine_ids:
                        continue
                    if kind == "email":
                        email_ident[value] = iid
                    ident.setdefault(iid, (kind, value))
                    next_owner_cid += 1
                    cards[next_owner_cid] = ""
                    card_idents[next_owner_cid] = [anchor_iid, iid]
                    ident_cards[anchor_iid].append(next_owner_cid)
                    ident_cards[iid].append(next_owner_cid)
                    owner_cards.add(next_owner_cid)
                    live_idents.add(iid)
                    added_rows.add((kind, value))
                    changed = True

    # An entry listing both sides of a pair the owner kept apart (a family card, a shared
    # line) cannot say who either is: each clashing identity gets a stand-in entry of its own.
    real_card: dict[int, int] = {}
    next_cid = max(cards, default=0)
    n_split_cards = 0
    for cid in list(card_idents):
        keep: list[int] = []
        for i in card_idents[cid]:
            if guard.enemies.get(i) and guard.enemies[i] & set(keep):
                next_cid += 1
                cards[next_cid], card_idents[next_cid], real_card[next_cid] = cards.get(cid, ""), [i], cid
                if cid in agenda:
                    agenda.add(next_cid)
                if cid in nicknames:
                    nicknames[next_cid] = nicknames[cid]
                ident_cards[i] = [next_cid if c == cid else c for c in ident_cards[i]]
            else:
                keep.append(i)
        if len(keep) < len(card_idents[cid]):
            n_split_cards += 1
            card_idents[cid] = keep

    exclusive = Exclusive()
    spans = chat_spans(con)
    groups = _Groups(guard, exclusive)
    for aid in me | universe:
        iid = email_ident.get(email_of[aid])
        guard.mark(groups.find(("a", aid)), [iid])
        exclusive.mark(("a", aid), chats=[(app, f, last, iid) for app, f, last in spans.get(iid, ())])
    for cid in cards:
        guard.mark(groups.find(("c", cid)), card_idents[cid])
        accounts: defaultdict[str, set] = defaultdict(set)
        for i in card_idents[cid]:
            kind = ident[i][0]
            if kind in EXCLUSIVE_KINDS:
                accounts[kind].add(i)
            elif kind == "phone" and cid in agenda:
                accounts["agenda_phone"].add(i)
        exclusive.mark(("c", cid), accounts,
                       [(app, f, last, i) for i in card_idents[cid] for app, f, last in spans.get(i, ())])
    ME = ("me", 0)
    if me or me_idents:
        groups.find(ME)
    for aid in me:
        groups.union(ME, ("a", aid), "card", (None, email_ident.get(email_of[aid])))
    if me_idents:
        guard.mark(groups.find(ME), me_idents)
    groups.me = ME

    def anchor(node) -> int | None:
        """The identity that stands for a node in `person_merges`."""
        if node[0] == "a":
            return email_ident.get(email_of[node[1]])
        if node[0] == "c":
            return min(card_idents[node[1]], default=None)
        return None

    # An entry naming an address the address cannot join (the owner kept them apart) does not
    # carry that address: the address is a person of its own, never in two people. Nor does
    # an address that entries with different names all list (a family address): like a shared
    # line, it says who none of them is. (The owner's own addresses join every entry that
    # lists them, as before.)
    dropped: defaultdict[int, set] = defaultdict(set)
    claimed_me_cards: set[int] = set()
    if me_idents:
        for cid, ids in card_idents.items():
            if not ids:
                continue
            hit = me_idents.intersection(ids)
            if not hit:
                continue
            if set(ids) <= mine_ids:
                if groups.union(ME, ("c", cid), "owner", (None, min(hit))):
                    claimed_me_cards.add(cid)
                else:
                    dropped[cid] |= hit
            else:
                dropped[cid] |= hit
    n_contested = 0
    for iid, cids in ident_cards.items():
        kind, value = ident[iid]
        owner_said = iid in shared_same
        if kind == "email" and value in address_of:  # the entry names an address from the mailbox
            aid = address_of[value]
            contested = (aid not in me and not owner_said
                         and any(not _compatible(cards[x], cards[y]) for x, y in combinations(cids, 2)))
            if contested and aid in universe:
                for cid in cids:
                    dropped[cid].add(iid)
                n_contested += 1
                continue
            for cid in () if contested else cids:  # an address that is no person: as an email outside the mailbox
                ev = "owner" if owner_said or real_card.get(cid, cid) in owner_cards else "card"
                if not groups.union(("a", aid), ("c", cid), ev, (iid, iid)):
                    dropped[cid].add(iid)
        active = sorted(
            (c for c in cids if iid not in dropped.get(c, ())),
            key=lambda c: real_card.get(c, c) in owner_cards,
        )
        if len(active) > 1:  # two or more entries share a phone/email
            by_norm: defaultdict[str, list[int]] = defaultdict(list)
            for c in active:
                by_norm[norm_name(cards[c])].append(c)
            distinct = [n for n in by_norm if n]
            if owner_said or len(distinct) <= 1 or all(_compatible(a, b) for a, b in combinations(distinct, 2)):
                for other in active[1:]:
                    ev = "owner" if (
                        owner_said
                        or real_card.get(active[0], active[0]) in owner_cards
                        or real_card.get(other, other) in owner_cards
                    ) else "card"
                    if not groups.union(("c", active[0]), ("c", other), ev, (iid, iid)):
                        if real_card.get(other, other) in owner_cards:
                            dropped[other].add(iid)
            else:
                # Contested identity: never let an unnamed or ambiguous short card bridge
                # two cards with mutually incompatible names.
                unambiguous = [
                    n for n in distinct
                    if all(_compatible(x, y)
                           for x, y in combinations((o for o in distinct if _compatible(n, o)), 2))
                ]
                clusters: list[list[str]] = []
                for n in unambiguous:
                    for cl in clusters:
                        if all(_compatible(n, m) for m in cl):
                            for c in by_norm[n]:
                                groups.union(("c", by_norm[cl[0]][0]), ("c", c), "card", (iid, iid))
                            cl.append(n)
                            break
                    else:
                        head = by_norm[n][0]
                        for c in by_norm[n][1:]:
                            groups.union(("c", head), ("c", c), "card", (iid, iid))
                        clusters.append([n])

    def node_idents(node) -> list[int]:
        if node[0] == "a":
            iid = email_ident.get(email_of[node[1]])
            return [iid] if iid is not None else []
        if node[0] == "c":
            return [i for i in card_idents[node[1]] if i not in dropped.get(node[1], ())]
        if node[0] == "me":
            return sorted(me_idents)
        return []

    def owned_now() -> set[int]:
        """The identities the owner's own node holds so far."""
        if ME not in groups.parent:
            return set()
        root = groups.find(ME)
        return {i for node in list(groups.parent) if groups.find(node) == root for i in node_idents(node)}

    # Links found by `resolve`: the owner's "same person", contacts people wrote about
    # themselves, rare names, the judge. An identity is its address node when the mailbox
    # has it, else the entries that (still) carry it. Nothing here joins anyone to the owner:
    # a link from one of his identities to someone else's (a candidate shown for a contact
    # that held his number) is not followed; only `contacts me` makes an address his.
    ident_email = {iid: value for value, iid in email_ident.items()}

    def nodes_of(iid: int) -> list:
        aid = address_of.get(ident_email.get(iid))
        if aid is not None and ("a", aid) in groups.parent:
            return [("a", aid)]
        return [("c", cid) for cid in ident_cards.get(iid, ()) if iid not in dropped.get(cid, ())]

    n_links: defaultdict[str, int] = defaultdict(int)
    owned = owned_now()
    for a, b, evidence in resolve.extra_links(con):
        if (a in owned) != (b in owned):
            n_links["juntariam a você"] += 1
            continue
        na, nb = nodes_of(a), nodes_of(b)
        if na and nb and groups.find(na[0]) != groups.find(nb[0]):
            n_links[evidence if groups.union(na[0], nb[0], evidence, (a, b)) else "recusadas"] += 1

    # A phone number someone keeps writing in their own emails is their phone, unless
    # several senders write it (a company switchboard) or one sender writes several,
    # or it is the owner's (someone passing his number on).
    n_signature = 0
    if has_cards:
        owned = owned_now()
        phone_cards = {value: [c for c in ident_cards[iid] if iid not in dropped.get(c, ())]
                       for iid, (kind, value) in ident.items() if kind == "phone" and iid not in owned}
        writers: defaultdict[str, set] = defaultdict(set)
        for address_id, phones in written.items():
            if address_id in universe:
                for phone in phones:
                    writers[phone].add(address_id)
        for address_id, phones in written.items():
            if address_id not in universe:
                continue
            mine = [ph for ph in phones if ph in phone_cards and len(writers[ph]) == 1]
            if len(mine) == 1:
                for cid in phone_cards[mine[0]]:
                    if groups.find(("a", address_id)) != groups.find(("c", cid)) and _compatible(
                        best_name.get(address_id, ("",))[0], cards[cid]
                    ):
                        groups.union(("a", address_id), ("c", cid), "signature",
                                     (anchor(("a", address_id)), anchor(("c", cid))))
                        n_signature += 1

    n_reply_to = 0
    for reply_id, senders in reply_to_all.items():
        for sender in sorted(senders):
            if groups.find(("a", reply_id)) != groups.find(("a", sender)) and groups.union(
                    ("a", reply_id), ("a", sender), "written", (anchor(("a", reply_id)), anchor(("a", sender)))):
                n_reply_to += 1

    # Exact full names. They join only when the name is rare in the whole base (else two
    # people carrying it is likely), has no initials, does not touch the owner, and no two
    # of the parts carry what one person has only one of. The rest is left to `resolve`,
    # which weighs rarity, suffixes, channels and the judge, and asks the owner.
    # A company's name ("Atendimento Exemplo.com.br") joins only addresses on one domain:
    # someone else writing under it (an impersonator, a reseller) is not the company, and a
    # contact saved under a company's name is not its mailbox.
    from .orgs import org_like_name
    from .whatsapp_export import wa_key

    # A WhatsApp phone chat export without ContactsV2.sqlite writes the sender's name straight
    # from the phone's address book (`agenda`). Join a name-only WhatsApp card to `agenda` when
    # `agenda` has a single entry (or component) carrying that normalized name; when `agenda` has
    # two or more distinct entries under that name, leave them apart.
    me_root = groups.find(ME) if ME in groups.parent else None
    n_name_joined = 0
    ambiguous_wa_cids: set[int] = set()
    if agenda:
        agenda_by_wa_key: defaultdict[str, list[int]] = defaultdict(list)
        for cid in agenda:
            if cid not in owner_cards and cards.get(cid) and not org_like_name(cards[cid]):
                if wk := wa_key(cards[cid]):
                    agenda_by_wa_key[wk].append(cid)
        for cid, name in cards.items():
            if cid in agenda or cid in owner_cards or not name or org_like_name(name):
                continue
            c_iids = node_idents(("c", cid))
            if not any(ident.get(i, ("", ""))[0] == "whatsapp" and ident[i][1].startswith("name:") for i in c_iids):
                continue
            wk = wa_key(name)
            ag_cids = agenda_by_wa_key.get(wk) or ()
            if not ag_cids:
                continue
            ag_roots = list(dict.fromkeys(groups.find(("c", c)) for c in ag_cids))
            if len(ag_roots) == 1:
                if ag_roots[0] != me_root and groups.find(("c", cid)) != ag_roots[0]:
                    if groups.union(("c", ag_cids[0]), ("c", cid), "name",
                                    (anchor(("c", ag_cids[0])), anchor(("c", cid)))):
                        n_name_joined += 1
            else:
                ambiguous_wa_cids.add(cid)

    by_name: defaultdict[str, list] = defaultdict(list)
    for aid, (name, *_rest) in best_name.items():
        if key := name_key(name):
            if org_like_name(name):
                key += "\0" + email_of[aid].rsplit("@", 1)[-1]
            by_name[key].append(("a", aid))
    for cid, name in cards.items():
        if cid not in ambiguous_wa_cids and (key := name_key(name)) and not org_like_name(name):
            by_name[key].append(("c", cid))
    named: defaultdict = defaultdict(set)  # root -> its full names, as resolve tokenises them
    name_tokens = {key: resolve.tokens(key.split("\0")[0])[0] for key in by_name}
    for key, members in by_name.items():
        if len(name_tokens[key]) >= 2:
            for m in members:
                named[groups.find(m)].add(name_tokens[key])
    first_n: Counter = Counter()
    later_n: Counter = Counter()
    for root, names in named.items():
        if root != me_root:
            first_n.update({t[0] for t in names})
            later_n.update({w for t in names for w in t[1:]})
    n_named = len(named) or 1
    skipped_names = 0
    left: Counter = Counter()  # name groups left to resolve, by reason
    for key, members in by_name.items():
        if sum(1 for kind, _ in members if kind == "a") > MAX_ADDRESSES_PER_NAME:
            skipped_names += 1
            continue
        roots = list(dict.fromkeys(groups.find(m) for m in members))
        if len(roots) < 2:
            continue
        toks, k = name_tokens[key], len(roots) - 1  # k: parts that would stop counting apart
        if me_root is not None and groups.find(ME) in roots:
            left["me"] += 1
        elif len(toks) < 2 or any(len(t) == 1 for t in toks):
            left["initial"] += 1
        elif rarity_class((first_n[toks[0]] - k) * (later_n[toks[-1]] - k) / max(n_named - k, 1)) != "rare":
            left["not_rare"] += 1
        elif why := next((w for x, y in combinations(roots, 2) if (w := exclusive.clash(x, y))), None):
            left[why] += 1
        else:
            for other in members[1:]:
                if groups.find(members[0]) != groups.find(other) and groups.union(
                        members[0], other, "name", (anchor(members[0]), anchor(other))):
                    n_name_joined += 1

    # Approximate names: same first and last name, the rest compatible
    # ("Ana Souza" / "Ana Maria Souza"). Used only to bridge a group that has a phone and
    # no email with one that has an email, only when the pairing is unambiguous and the
    # first and last name are rare together (as in the name step). The rest is left to
    # `resolve`, with the rarity among the facts.
    names: defaultdict = defaultdict(set)
    kinds: defaultdict = defaultdict(set)
    for node in list(groups.parent):
        root = groups.find(node)
        if node[0] == "a":
            kinds[root].add("email")
            raw = best_name.get(node[1], ("",))[0]
        elif node[0] == "c":
            kinds[root].update(ident[i][0] for i in node_idents(node))
            raw = cards[node[1]]
        else:
            kinds[root].add("me")
            continue
        if ((key := name_key(raw)) and len(key.split()[0]) > 1 and len(key.split()[-1]) > 1  # "Ana S." says too little
                and not org_like_name(raw)):   # a company's name bridges no phone to anyone's e-mail
            names[root].add(frozenset(key.split()))
            names[root].add(("ends", key.split()[0], key.split()[-1]))
    by_ends: defaultdict = defaultdict(list)
    for root, keys in names.items():
        if "me" not in kinds[root]:
            for key in keys:
                if isinstance(key, tuple):
                    by_ends[key].append(root)
    n_approx = 0
    for (_ends, first, last), roots in by_ends.items():
        if len(roots) != 2:
            continue  # nobody else, or too many candidates to choose from
        a, b = roots
        if groups.find(a) == groups.find(b):
            continue
        no_email = [r for r in (a, b) if "email" not in kinds[r]]
        if len(no_email) != 1 or "phone" not in kinds[no_email[0]]:
            continue  # not a phone on one side and an email on the other
        if not first_n[first] or not later_n[last] or \
                rarity_class(first_n[first] * later_n[last] / n_named) != "rare":
            continue  # a usual name (or a title or suffix at either end): left to `resolve`
        tokens_a = [k for k in names[a] if isinstance(k, frozenset)]
        tokens_b = [k for k in names[b] if isinstance(k, frozenset)]
        if any(x <= y or y <= x for x in tokens_a for y in tokens_b):
            if groups.union(a, b, "approx", (anchor(a), anchor(b))):
                n_approx += 1

    # The owner's own number or address on an entry outside him (a chat contact saved under
    # another name, a shared line) stays his alone: the entry no longer carries it, and a
    # part left with nothing at all was only ever him.
    emptied: set[int] = set(claimed_me_cards)  # entries that held only the owner's identities: they never name anyone
    n_owner_cards = 0
    if ME in groups.parent:
        owned, me_root = owned_now(), groups.find(ME)
        took = set()
        for cid in cards:
            if groups.find(("c", cid)) != me_root and (theirs := owned.intersection(node_idents(("c", cid)))):
                dropped[cid] |= theirs
                took.add(cid)
        parts: defaultdict = defaultdict(list)
        for node in list(groups.parent):
            parts[groups.find(node)].append(node)
        n_owner_cards = len(took)
        for root, part in parts.items():
            if all(kind == "c" and x in took for kind, x in part) and not any(node_idents(n) for n in part):
                for _kind, cid in part:
                    if groups.union(ME, ("c", cid), "card", (None, min(card_idents[cid]))):
                        emptied.add(cid)

    components: defaultdict = defaultdict(list)
    for node in list(groups.parent):
        components[groups.find(node)].append(node)
    edges_of: defaultdict = defaultdict(list)
    for edge in groups.edges:
        edges_of[groups.find(edge[0])].append(edge)

    # An entry split in two (see above) still carries the name the owner gave the whole of it,
    # which may be the other side's: a person is named by their own entries first.
    lent = set(real_card) | set(real_card.values())
    people, person_idents, person_cards, merges = [], [], [], []
    seeds: dict[int, str] = {}
    pid = 0
    for root, members in components.items():
        if owner_cards and all(kind == "c" and real_card.get(x, x) in owner_cards for kind, x in members):
            continue
        pid += 1
        addrs = [x for kind, x in members if kind == "a"]
        cids = [x for kind, x in members if kind == "c"]
        is_me = any(kind == "me" for kind, _ in members)
        idents = {db.identity_id(con, "email", email_of[a]) for a in addrs}
        idents.update(i for c in cids for i in card_idents[c] if i not in dropped.get(c, ()))
        if is_me:
            idents.update(me_idents)
        kinds = [ident.get(i, ("email",))[0] for i in idents]
        n_phones, n_emails = kinds.count("phone"), kinds.count("email")
        s = [stats[a] for a in addrs if a in stats]
        by_volume = sorted((a for a in addrs if a in best_name), key=lambda a: -sum((stats.get(a) or (0, 0))[:2]))
        naming = [c for c in cids if c not in emptied]
        name = (
            max((person_name(cards[c]) for c in naming if c not in lent), key=len, default="")
            or (best_name[by_volume[0]][0] if by_volume else "")
            or max((person_name(cards[c]) for c in naming if c in lent), key=len, default="")
            or (email_of[addrs[0]].split("@")[0] if addrs else "")
            or next((nicknames[c] for c in naming if c in nicknames), "")
            or max((person_name(cards[c]) for c in cids), key=len, default="")
        )
        merged_by = None if len(members) == 1 else groups.evidence(root)
        real = sorted({rc for c in cids if (rc := real_card.get(c, c)) not in owner_cards})
        if not idents:  # only entries with a name: a uid from what they say, not from the build order
            seeds[pid] = "card:" + min((card_seed.get(c, "") for c in real), default="")
        people.append((
            pid, name, int(is_me), n_emails, n_phones, len(real), int(any(c in agenda for c in cids)),
            merged_by,
            sum(x[0] for x in s), sum(x[1] for x in s), sum(x[2] for x in s), sum(x[3] for x in s),
            min((x[4] for x in s if x[4]), default=None), max((x[5] for x in s if x[5]), default=None),
        ))
        person_idents.extend((pid, i) for i in idents)
        person_cards.extend((pid, c) for c in real)
        if edges_of.get(root):
            merges.extend(_merge_rows(pid, members, edges_of[root], node_idents))

    idents_by_person: defaultdict[int, set[int]] = defaultdict(set)
    for pid, i in person_idents:
        idents_by_person[pid].add(i)
    for row in people:
        idents_by_person.setdefault(row[0], set())
    uid_of = assign_uids(con, idents_by_person, seeds)
    con.executemany(
        "INSERT INTO people(id, uid, name, name_auto, is_me, n_emails, n_phones, n_cards, in_agenda, merged_by,"
        " n_in_personal, n_out, n_out_small, n_out_direct, first_ts, last_ts)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(row[0], uid_of[row[0]], row[1], row[1], *row[2:]) for row in people],
    )
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", person_idents)
    con.executemany("INSERT INTO person_cards VALUES (?, ?)", person_cards)
    con.executemany("INSERT INTO person_merges VALUES (?, ?, ?, ?, ?, ?, ?)", merges)
    from . import interactions, names_owner

    names_owner.apply(con)

    db.ddl(con, 
        """
        -- One-to-one chats count toward the person on the other side.
        CREATE TEMP TABLE direct AS
            SELECT pi.person_id, SUM(m.from_me = 0) AS chat_in, SUM(m.from_me = 1) AS chat_out,
                   MIN(m.ts) AS first_ts, MAX(m.ts) AS last_ts
            FROM ({CHAT_PAIRS}) pi   -- each chat goes to one person only (see interactions.chat_pairs)
            JOIN chat_messages m ON m.thread_id = pi.thread_id
            GROUP BY pi.person_id;
        UPDATE people SET (chat_in, chat_out, chat_first_ts, chat_last_ts) =
            (SELECT chat_in, chat_out, first_ts, last_ts FROM direct WHERE person_id = people.id)
            WHERE id IN (SELECT person_id FROM direct);
        CREATE TEMP TABLE shared AS
            SELECT pi.person_id, COUNT(DISTINCT t.id) AS n
            FROM chat_threads t JOIN chat_members cm ON cm.thread_id = t.id
            JOIN person_identities pi ON pi.identity_id = cm.identity_id
            WHERE t.is_group = 1 GROUP BY pi.person_id;
        UPDATE people SET n_groups = (SELECT n FROM shared WHERE person_id = people.id)
            WHERE id IN (SELECT person_id FROM shared);
        """.replace("{CHAT_PAIRS}", interactions.chat_pairs(con))
    )
    db.ddl(con, APPLIED_SCHEMA)
    con.executemany("INSERT OR REPLACE INTO applied_decisions VALUES (?, ?, ?)", applied)
    db.analyze(con)   # people and person_identities are new: statistics before the big joins
    con.commit()
    from . import closeness, gender, interactions, kinds, languages, orgs, places

    # Person or organisation (kinds.py): the name and desk-address rules for whoever has no
    # verdict yet, the guard for common person names, then the decision, which the closeness
    # ranking stores and uses.
    orgs.name_rules(con)
    orgs.person_name_guard(con)
    closeness.build(con)
    interactions.build(con)
    languages.build(con)   # the language of each exchange, for "Perguntar" and the dossier
    gender.build(con)      # each person's gender (names, messages, greetings, cards, kinship)
    places.build(con)      # each person's country and city (cards, enrichments, phone prefixes)
    built_at = int(time.time())
    db.set_meta(con, "people_built_at", built_at)
    db.record_seen(con, built_at, allow_init=True)
    con.commit()
    layers = kinds.summary(con)
    con.close()
    vetoed = dict(groups.vetoed)
    print(i18n.t(
        "Contatos reunidos (pessoas e empresas): {people} (a partir de {addresses} endereços,"
        " {admitted} admitido(s) só de listas de uma mesma comunidade, e {cards} contatos da agenda). "
        "{name_joined} junção(ões) por nome completo raro; nomes deixados para `contacts matches`: "
        "{left}; {skipped_names} nome(s) com endereços demais não foram fundidos; "
        "{approx} ponte(s) telefone-e-mail por nome aproximado; "
        "{signature} por telefone escrito na assinatura de e-mails; "
        "ligações de `contacts matches`: {links}; "
        "uniões fracas vetadas (duas contas, dois números, conversas em paralelo, você): {vetoed}; "
        "{refused} união(ões) recusada(s) por decisão sua"
        " ({split_cards} contato(s) com duas pessoas que você separou, divididos); "
        "{contested} e-mail(s) listado(s) em contatos com nomes diferentes ficaram fora deles; "
        "{owner_cards} contato(s) com um número ou e-mail seu sob outro nome deixaram de levá-lo.",
        people=i18n.fmt_num(len(people)),
        addresses=i18n.fmt_num(len(universe)),
        admitted=i18n.fmt_num(len(admitted)),
        cards=i18n.fmt_num(len(cards)),
        name_joined=i18n.fmt_num(n_name_joined),
        left=dict(left) or 0,
        skipped_names=i18n.fmt_num(skipped_names),
        approx=i18n.fmt_num(n_approx),
        signature=i18n.fmt_num(n_signature),
        links=dict(n_links) or 0,
        vetoed=vetoed or 0,
        refused=i18n.fmt_num(guard.refused),
        split_cards=i18n.fmt_num(n_split_cards),
        contested=i18n.fmt_num(n_contested),
        owner_cards=i18n.fmt_num(n_owner_cards),
    ))
    print(layers)


def said(roles, relation: str | None) -> str:
    """The owner's own verdict, as text: "amigo, ex-socio". `roles` is the stored JSON or
    the dict itself ({role: "atual"|"passado"|weight})."""
    if isinstance(roles, str):
        roles = json.loads(roles) if roles else {}
    roles = roles or {}
    if isinstance(roles, list):
        roles = {r: "atual" for r in roles}
    if not roles and relation:
        roles = {relation: "atual"}
    parts = []
    for role, when in roles.items():
        if when == "passado":
            parts.append("ex-" + role)
        elif isinstance(when, (int, float)):
            parts.append(f"{role} {when:.0f}%")
        else:
            parts.append(role)
    return ", ".join(parts)


def print_top(limit: int = 50, by: str = "today") -> None:
    """List people by how present they are today (or were at their peak), with
    their addresses and what the owner said of them (`tags.owner_said`, over all their
    identities). Prints names and addresses: run it yourself."""
    from . import tags

    con = db.connect()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    if "closeness" not in tables:
        from . import closeness

        closeness.build(con)
    rows = con.execute(
        f"""
        SELECT p.id, p.name, c.today, c.peak, c.peak_from, c.peak_to, c.last_day
        FROM people p JOIN closeness c ON c.person_id = p.id
        ORDER BY {'c.peak' if by == 'peak' else 'c.today'} DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
    print(f"{'#':>3}  {i18n.t('hoje'):>4}  {i18n.t('auge'):>4}  {i18n.t('período do auge'):<15}  {i18n.t('último'):<10}  {i18n.t('nome')}  [{i18n.t('o que você disse')}]  <{i18n.t('contatos')}>")
    for rank, (pid, name, today, peak, peak_from, peak_to, last_day) in enumerate(rows, start=1):
        idents = con.execute(
            "SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " WHERE pi.person_id = ? AND i.kind IN ('email', 'phone') ORDER BY i.kind, i.value",
            (pid,),
        ).fetchall()
        told = tags.owner_said(con, pid)
        yours = ", ".join(
            i18n.t("ex-{role}", role=tags.role_label(tag)) if when == "passado" else tags.role_label(tag)
            for tag, when in (told or {}).get("roles", {}).items()
        )
        print(f"{rank:>3}  {today:>4.0f}  {peak:>4.0f}  {peak_from}/{peak_to[:4]:<7}  {last_day:<10}  "
              f"{name or i18n.t('(sem nome)')}  [{yours or '?'}]  <{', '.join(v for (v,) in idents)}>")
    con.close()
