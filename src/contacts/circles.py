"""Relationship circles: the large groups of people in the owner's life.

A community the owner took part in, a university, a company they worked at, the parents
at a school: each is many people, seen in several WhatsApp/Telegram/Facebook
groups, e-mail lists, an organisation e-mail domain or an organisation on their cards.
A circle is a set of those *sources* that hold the same people. Found from the data alone,
with no model:

1. The sources. Each group chat, e-mail list, organisation e-mail domain (webmail apart) and
   card organisation is a set of people. A domain whose people do not meet elsewhere (an
   internet provider's customers) is left out, by `coherence`. Left out of every set: the
   owner (and whoever holds one of his identities) and whoever is not a person (the owner's
   word, else the model's `person_org`), as in the closeness ranking.
2. Circles, bottom up (`agglomerate`). The two sets of sources whose people overlap most
   join, again and again, while the cosine of their people |A∩B| / sqrt(|A|·|B|) is at least
   JOIN and they share MIN_SHARED people (someone in more than BUSY sources counts less, so
   a hub does not tie everything). The cosine is what keeps an audience from gluing worlds:
   a team of 10 inside a 1,000-person group scores 0.1, two class groups sharing 20 of 30
   score 0.67. A circle grows past CAP people only by taking in what is mostly inside it
   already (the union at most GROW times its bigger side): a big circle is one big group
   with its sub-groups.
3. Worlds. The circles join again, at a lower overlap (WORLD_JOIN, with WORLD_SHARED people
   in common) and with no cap. A world with two or more circles of MIN_SIZE people is a
   circle with sub-circles (a community and
   its groups, a company and its teams, a university and its lists); the rest stand alone.
4. Members. A person is in every circle one of their sources is in; how much is the share of
   their sources' weight (1/sqrt(size), domains and organisations less) that falls inside it.
   They are a member (`core`) where that share is at least CORE_SHARE, and of their main
   circle in any case, so a person can be in several; elsewhere they are listed apart
   (`core = 0`). Then the ties between people (ties.py) have the last word: a member keeps
   their place only with at least MIN_TIE_SHARE of their ties among the other members
   (repeated until it holds), so someone who only shares a two-person chat with one member,
   or a stray domain, is listed apart instead of filling the end of the list. Circles with
   fewer than MIN_SIZE members are dropped.
4b. The owner's word (`circle_member_overrides`, by identity, never dropped): who he took out
   of a circle is out, who he put in is in. A source of whose in-circle people he took out
   a fair share (REJECTED_SOURCE, at least REJECTED_MIN, more than he kept) stops bringing
   the people who came mostly through it into that circle:
   taking out three people of a theatre group from the family takes the rest of that group
   out too, unless he kept them.
5. Each circle is described from the data: its sources, the years it was active, how many
   members are close today. Its automatic name is its most representative source title (a
   bigger share inside, a group title before a list, groups the owner writes in first). The
   local model names it from those titles only, never message text (`contacts circulos`
   asks by default; `--sem-nomear` does not).

Stable across rebuilds: a new circle takes the key of the previous circle whose members it
shares most (Jaccard >= MATCH_JACCARD on uids). The owner's renames and hides live in
`circle_overrides`, keyed by that key, which no rebuild drops.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import itertools
import json
import math
import contextlib
import random
import secrets
import time
import zlib
from collections import Counter, defaultdict

from . import closeness, db, i18n, lexicon, mailfacts, settings, surface
from .i18n import N_, t


def _min_size() -> int:
    return settings.get("circle_min_members")


def __getattr__(name: str):
    if name == "MIN_SIZE":
        return _min_size()
    if name == "BUCKETS":
        return _buckets(_min_size())
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


JOIN = 0.25                  # two sets of sources form one circle at this cosine of their people
WORLD_JOIN = 0.12            # circles form one world (a circle with sub-circles) at this one
WORLD_SHARED = 5             # ... sharing at least this many people (two small circles sharing 2 are not one world)
CAP = 300                    # a circle grows past this many people only with what is mostly inside it
GROW = 1.2                   # ... the union at most this many times its bigger side
MIN_SHARED = 2               # two sources are related through at least this many people
BUSY = 10                    # someone in more sources than this counts BUSY/n in the overlaps
CORE_SHARE = 0.3             # a member where this share of the person's sources' weight is
AFFINITY = {"domain": 0.6, "org": 0.6}   # a domain or an organisation says less than a group or a list
MAX_GROUP = 5000             # beyond this a group says nothing about who knows whom
# Whether a domain is an organisation (see `coherence`) comes from the other ties: co-members
# of groups, lists and organisations, and, if asked, of small e-mail threads.
MAX_CLIQUE = 60              # up to this size a group ties every pair of its members
SAMPLE = 30                  # above it, each member is tied to this many others at random
THREAD_MAX = 15              # e-mail threads with up to this many recipients tie their participants
THREAD_WEIGHT = 0.3          # > 0: they do (the default of compute/build)
OWNER_THREAD_WEIGHT = 0.0    # what the owner's command uses: business threads (investors, lawyers,
                             # partners) glued unrelated companies, so e-mail threads stay out
DOMAIN_COHERENCE = 0.3       # a domain is kept at full weight when this share of its people meet elsewhere
LIFT_NONE, LIFT_FULL = 2.0, 5.0   # ... and their ties stay among them this many times more than chance
MIN_FACTOR = 0.1             # below this coherence a domain is left out
MATCH_JACCARD = 0.5          # a new circle keeps an old one's key above this member overlap
MIN_TIE_SHARE = 0.15         # a member has at least this share of their ties (ties.py) with the other members
REJECTED_SOURCE = 0.2        # a source whose in-circle people the owner took out at this share or more...
REJECTED_MIN = 2             # ... (at least this many, and more than he kept) no longer brings its people in
MAX_SOURCES = 15             # sources kept on each circle for the screens
FACES = 8
# How well each kind of group names a circle: a WhatsApp group's title is chosen by its
# members; a Facebook or LinkedIn group without a title is named after a few participants.
NAME_FACTOR = {"whatsapp": 1.0, "telegram": 1.0, "signal": 1.0, "list": 0.9, "org": 0.85, "domain": 0.8,
               "facebook": 0.6, "instagram": 0.6, "linkedin": 0.5, "twitter": 0.5}
OWN_FULL = {"chat": 50, "list": 20, "people": 10}   # the owner's involvement in a source is full here
GENERIC_SLD = {"com", "edu", "org", "gov", "net", "ac", "co", "mil", "nom", "adv", "art", "eng", "med", "ind"}
ORG_SUFFIXES = {"ltda", "sa", "s/a", "inc", "llc", "ltd", "me", "eireli", "corp", "corporation", "company", "co",
                "gmbh", "srl", "spa", "limited", "plc", "the", "group", "grupo"}
NAME_MODEL = "gemma4:26b-a4b-it-q8_0"   # the local model topics.py names topics with

SCHEMA = """
CREATE TABLE circles (
    id INTEGER PRIMARY KEY,      -- valid within one build only; use key across builds
    key TEXT NOT NULL UNIQUE,    -- stable across rebuilds (member overlap), what links and overrides use
    parent_key TEXT,             -- the circle this one is part of (a community's group, a company's team); NULL on top
    n_sub INTEGER NOT NULL DEFAULT 0,   -- its sub-circles
    name TEXT,                   -- what the screens show: the owner's name, else the model's, else auto_name
    auto_name TEXT,              -- from the data: the best group title, list, organisation or domain
    name_kind TEXT,              -- where auto_name came from: whatsapp | telegram | ... | list | org | domain
    model_name TEXT,             -- the local model's short name (contacts circulos), if asked
    model_hash TEXT,             -- of the titles it was given: a new name only when they change
    model_lang TEXT DEFAULT 'pt', -- language model_name was written in ('pt' for older rows)
    size INTEGER NOT NULL,       -- its members (core)
    n_close INTEGER NOT NULL,    -- of them, close today (closeness.CLOSE)
    n_present INTEGER NOT NULL,  -- of them, in regular contact today (closeness.PRESENT)
    presence REAL NOT NULL,      -- sum of their closeness today: how present the circle is now
    first_year INTEGER, last_year INTEGER,
    years TEXT,                  -- JSON {year: messages} in its groups and lists and with its members
    n_sources INTEGER NOT NULL DEFAULT 0,   -- the groups, lists, domains and organisations it is made of
    sources TEXT                 -- JSON, the MAX_SOURCES most telling: [{kind, ref, title, n_in, n, share, defining,
                                 -- first, last}]
);
CREATE TABLE circle_members (
    circle_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,  -- people.id of this build; screens join on uid
    uid TEXT,
    weight REAL NOT NULL,        -- share of the person's sources' weight inside the circle (0-1)
    core INTEGER NOT NULL        -- 1 = a member; 0 = in one of its sources, but more of another circle
);
CREATE INDEX idx_circle_members_circle ON circle_members(circle_id, core);
CREATE INDEX idx_circle_members_uid ON circle_members(uid);
"""

# The owner's word on circles: never dropped (backup.OWNER_TABLES).
OVERRIDES_SCHEMA = """
CREATE TABLE IF NOT EXISTS circle_overrides (
    key TEXT PRIMARY KEY,
    name TEXT,                   -- NULL = the automatic name
    hidden INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER
);
"""


MEMBER_OVERRIDES_SCHEMA = """
CREATE TABLE IF NOT EXISTS circle_member_overrides (
    key TEXT NOT NULL,           -- circles.key
    anchor INTEGER NOT NULL,     -- the person's identity (their smallest when he said it)
    member INTEGER NOT NULL,     -- 1: is of this circle; 0: is not
    updated_at INTEGER,
    PRIMARY KEY (key, anchor)
);
"""

# Every circle name the local model gave, one per (circle key, language), guarded by model_hash.
NAMES_SCHEMA = """
CREATE TABLE IF NOT EXISTS circle_names (
    key TEXT NOT NULL,
    model_lang TEXT NOT NULL,
    model_hash TEXT NOT NULL,
    model_name TEXT NOT NULL,
    model TEXT NOT NULL,
    PRIMARY KEY (key, model_lang)
);
"""


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def ensure_overrides(con) -> None:
    db.ddl(con, OVERRIDES_SCHEMA)
    db.ddl(con, MEMBER_OVERRIDES_SCHEMA)


def ensure_names(con) -> None:
    """Create `circle_names` and sync the active `circles` language rows into it (leaving
    stored names in other languages untouched) so switching pt<->en reuses stored names."""
    db.ddl(con, NAMES_SCHEMA)
    if _has(con, "circles"):
        lang_col = "COALESCE(model_lang, 'pt')" if "model_lang" in _cols(con) else "'pt'"
        con.execute(
            f"INSERT INTO circle_names(key, model_lang, model_hash, model_name, model)"
            f" SELECT key, {lang_col}, model_hash, model_name, ? FROM circles"
            " WHERE model_hash IS NOT NULL AND model_name IS NOT NULL"
            " ON CONFLICT(key, model_lang) DO UPDATE SET"
            " model_hash = excluded.model_hash, model_name = excluded.model_name, model = excluded.model",
            (NAME_MODEL,),
        )


def ensure_schema(con) -> None:
    """Ensure override/name tables exist and migrate older `circles` tables to hold `model_lang`
    without losing existing rows (older model names default to 'pt')."""
    ensure_overrides(con)
    if _has(con, "circles") and "model_lang" not in _cols(con):
        con.execute("ALTER TABLE circles ADD COLUMN model_lang TEXT DEFAULT 'pt'")
    ensure_names(con)


# --- the sources ---------------------------------------------------------------------------


def base_domain(domain: str) -> str:
    """The organisation part of an e-mail domain: dept.uni.edu.br -> uni.edu.br, mail.acme.com -> acme.com,
    dept.uni.ac.uk -> uni.ac.uk."""
    labels = [x for x in domain.lower().strip(".").split(".") if x]
    if len(labels) >= 3 and labels[-2] in GENERIC_SLD and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def org_key(org: str) -> str:
    """An organisation name made comparable: accents, case, punctuation and legal suffixes go."""
    from .evidence import plain

    words = "".join(ch if ch.isalnum() else " " for ch in plain(org or "").lower()).split()
    while words and words[-1] in ORG_SUFFIXES:
        words.pop()
    key = " ".join(words)
    # What people write when they have no organisation ("Autônomo", "Self-employed"): lexicon.
    return "" if key in lexicon.words("org.not_an_org", lexicon.langs("archive")) or len(key) < 2 else key


def _excluded(con) -> set[int]:
    """The owner, anyone holding one of his identities, and whoever is not a person
    (kinds.py: the owner's word first, else the model and the name rules; as closeness does)."""
    out = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    out |= {r[0] for r in con.execute(
        "SELECT DISTINCT pi.person_id FROM person_identities pi WHERE pi.identity_id IN"
        " (SELECT o.identity_id FROM person_identities o JOIN people p ON p.id = o.person_id AND p.is_me = 1)")}
    from . import kinds

    return out | kinds.organisations(con)


def _involvement(x: int, full: int) -> float:
    """0-1: how much the owner takes part in a source (messages he wrote there, or people of it
    he wrote to), on a log scale, full at `full`."""
    return min(1.0, math.log1p(max(0, x)) / math.log1p(full))


def collect(con) -> tuple[list[dict], list[list[int]]]:
    """-> (sources, threads). A source: {kind, ref, title, members (person ids), years, first,
    last, inv}; kind is the chat's source (whatsapp, telegram, facebook...), 'list', 'domain'
    or 'org'; inv is the owner's involvement (0-1). A thread: the people of one small e-mail
    thread (only to judge domains, see `coherence`)."""
    out = _excluded(con)
    person_of_identity = {i: p for i, p in con.execute(
        "SELECT identity_id, MIN(person_id) FROM person_identities GROUP BY identity_id") if p not in out}
    groups: list[dict] = []

    # Group chats.
    members: defaultdict[int, set] = defaultdict(set)
    for thread_id, identity_id in con.execute(
            "SELECT cm.thread_id, cm.identity_id FROM chat_members cm JOIN chat_threads t ON t.id = cm.thread_id"
            " WHERE t.is_group = 1"):
        if (pid := person_of_identity.get(identity_id)) is not None:
            members[thread_id].add(pid)
    years: defaultdict[int, Counter] = defaultdict(Counter)
    for thread_id, year, n in con.execute(
            "SELECT m.thread_id, CAST(strftime('%Y', m.ts, 'unixepoch') AS INTEGER), COUNT(*) FROM chat_messages m"
            " JOIN chat_threads t ON t.id = m.thread_id AND t.is_group = 1 WHERE m.ts > 0 GROUP BY 1, 2"):
        years[thread_id][year] = n
    own = dict(con.execute(
        "SELECT m.thread_id, COUNT(*) FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id AND t.is_group = 1"
        " WHERE m.from_me = 1 GROUP BY 1"))
    for thread_id, source, ext_id, title in con.execute(
            "SELECT id, source, ext_id, title FROM chat_threads WHERE is_group = 1"):
        if len(members.get(thread_id, ())) >= 2:
            y = years.get(thread_id, Counter())
            groups.append({"kind": source, "ref": f"{source}:{ext_id or thread_id}", "title": (title or "").strip(),
                           "members": members[thread_id], "years": y, "first": min(y) if y else None,
                           "last": max(y) if y else None, "inv": _involvement(own.get(thread_id, 0), OWN_FULL["chat"])})

    has_mail = all(_has(con, table) for table in ("messages", "message_addresses", "addresses", "message_flags"))
    threads: list[list[int]] = []
    if has_mail:
        person_of_address = {a: p for a, p in con.execute(
            "SELECT ad.id, MIN(pi.person_id) FROM addresses ad JOIN identities i ON i.kind = 'email' AND i.value = ad.email"
            " JOIN person_identities pi ON pi.identity_id = i.id GROUP BY ad.id") if p not in out}
        lists = dict(con.execute("SELECT address_id, email FROM email_lists")) if _has(con, "email_lists") else {}
        lines = mailfacts.lines(con)

        # E-mail lists: whoever wrote to them or was copied with them.
        members = defaultdict(set)
        for list_id, address_id in con.execute(
                "SELECT DISTINCT l.address_id, b.address_id FROM email_lists l"
                " JOIN message_addresses a ON a.address_id = l.address_id"
                " JOIN message_flags f ON f.message_id = a.message_id AND f.is_spam = 0"
                " JOIN message_addresses b ON b.message_id = a.message_id AND b.role IN ('from', 'to', 'cc', 'reply_to')"
                ) if lists else ():
            if address_id not in lists and (pid := person_of_address.get(address_id)) is not None:
                members[list_id].add(pid)
        years = defaultdict(Counter)
        for list_id, year, n in con.execute(
                "SELECT l.address_id, CAST(strftime('%Y', m.ts, 'unixepoch') AS INTEGER), COUNT(DISTINCT m.id)"
                " FROM email_lists l JOIN message_addresses a ON a.address_id = l.address_id"
                f" JOIN {lines} m ON m.id = a.message_id WHERE m.ts > 0 GROUP BY 1, 2") if lists else ():
            years[list_id][year] = n
        own = dict(con.execute(
            "SELECT l.address_id, COUNT(DISTINCT a.message_id) FROM email_lists l"
            " JOIN message_addresses a ON a.address_id = l.address_id"
            " JOIN message_flags f ON f.message_id = a.message_id AND f.from_me = 1 GROUP BY 1")) if lists else {}
        for list_id, email in lists.items():
            if len(members.get(list_id, ())) >= 2:
                y = years.get(list_id, Counter())
                groups.append({"kind": "list", "ref": f"list:{email}", "title": email, "members": members[list_id],
                               "years": y, "first": min(y) if y else None, "last": max(y) if y else None,
                               "inv": _involvement(own.get(list_id, 0), OWN_FULL["list"])})

        # Threads among a few people, lists apart.
        by_thread: defaultdict[str, set] = defaultdict(set)
        for thread, address_id in con.execute(
                f"SELECT COALESCE(m.gm_thrid, 'm' || m.id), a.address_id FROM message_flags f"
                f" JOIN {lines} m ON m.id = f.message_id"
                f" JOIN message_addresses a ON a.message_id = f.message_id AND a.role IN ('from', 'to', 'cc')"
                f" WHERE f.is_bulk = 0 AND f.is_spam = 0 AND f.is_draft = 0 AND f.n_rcpt <= {THREAD_MAX}"):
            if address_id not in lists and (pid := person_of_address.get(address_id)) is not None:
                by_thread[thread].add(pid)
        threads = [sorted(people) for people in by_thread.values() if 2 <= len(people) <= THREAD_MAX + 1]

    # The people the owner wrote to himself: how involved he is in a domain or an organisation.
    wrote = {pid for pid, n_out, chat_out in con.execute("SELECT id, n_out_direct, chat_out FROM people")
             if (n_out or 0) + (chat_out or 0) > 0}

    # Organisation e-mail domains (webmail apart).
    from .dossier import _free_mail

    members = defaultdict(set)
    for pid, domain in con.execute(
            "SELECT pi.person_id, lower(substr(i.value, instr(i.value, '@') + 1)) FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"):
        if pid not in out and domain and not _free_mail(domain):
            members[base_domain(domain)].add(pid)
    for domain, people in members.items():
        if len(people) >= 2 and not _free_mail(domain):
            groups.append({"kind": "domain", "ref": f"domain:{domain}", "title": domain, "members": people,
                           "years": Counter(), "first": None, "last": None,
                           "inv": _involvement(len(people & wrote), OWN_FULL["people"])})

    # Organisations on cards (LinkedIn's current company, the address book's).
    if _has(con, "person_cards") and _has(con, "cards"):
        members = defaultdict(set)
        spelled: defaultdict[str, Counter] = defaultdict(Counter)
        for pid, org in con.execute(
                "SELECT pc.person_id, k.org FROM person_cards pc JOIN cards k ON k.id = pc.card_id"
                " WHERE k.org IS NOT NULL AND k.org != ''"):
            if pid not in out and (key := org_key(org)):
                members[key].add(pid)
                spelled[key][org.strip()] += 1
        for key, people in members.items():
            if len(people) >= 2:
                groups.append({"kind": "org", "ref": f"org:{key}", "title": spelled[key].most_common(1)[0][0],
                               "members": people, "years": Counter(), "first": None, "last": None,
                               "inv": _involvement(len(people & wrote), OWN_FULL["people"])})
    return groups, threads


def _tie(neighbours: defaultdict, people: list[int], seed: str) -> None:
    """Tie each of `people` to the others: every pair for a small group, SAMPLE others at
    random (fixed per group) for a large one."""
    if len(people) < 2:
        return
    if len(people) <= MAX_CLIQUE:
        for a, b in itertools.combinations(people, 2):
            neighbours[a].add(b)
            neighbours[b].add(a)
        return
    rng = random.Random(zlib.crc32(seed.encode()))
    for a in people:
        for b in rng.sample(people, SAMPLE + 1):
            if b != a:
                neighbours[a].add(b)
                neighbours[b].add(a)


def coherence(members: set, neighbours: dict[int, set], n_nodes: int) -> float:
    """How much a domain looks like an organisation, 0-1, from the other ties (groups, lists,
    cards, threads): colleagues meet there; the customers of an internet provider that is not
    on the webmail list do not, beyond chance. Two tests, both needed:
    - the share of its people tied to another of them, full at DOMAIN_COHERENCE;
    - the lift: the share of their ties that stay among them, against the share of everyone
      they are (a provider half the archive uses keeps half of its ties by chance); none at
      LIFT_NONE, full at LIFT_FULL."""
    n = len(members)
    if n < 2 or n_nodes <= n:
        return 0.0
    tied = inside = total = 0
    for p in members:
        mine = neighbours.get(p, set())
        k = len(mine & members)
        tied += k > 0
        inside += k
        total += len(mine)
    if not total:
        return 0.0
    lift = (inside / total) / (n / n_nodes)
    return min(1.0, tied / n / DOMAIN_COHERENCE) * max(0.0, min(1.0, (lift - LIFT_NONE) / (LIFT_FULL - LIFT_NONE)))


def weigh(groups: list[dict], threads: list[list[int]], thread_weight: float = THREAD_WEIGHT) -> None:
    """Set g["factor"] on every source: 1.0, but a domain's coherence (see `coherence`), from
    the ties of the other sources and, when thread_weight > 0, of the small e-mail threads."""
    neighbours: defaultdict[int, set] = defaultdict(set)
    for g in groups:
        g["factor"] = 1.0
        if g["kind"] != "domain" and len(g["members"]) <= MAX_GROUP:
            _tie(neighbours, sorted(g["members"]), g["ref"])
    if thread_weight > 0:
        for people in threads:
            _tie(neighbours, people, "")
    for g in groups:
        if g["kind"] == "domain":
            g["factor"] = coherence(g["members"], neighbours, len(neighbours))


# --- the circles -------------------------------------------------------------------------------


def agglomerate(parts: list[set], weight: dict, join: float, cap: int | None = None,
                min_shared: int = MIN_SHARED) -> list[list[int]]:
    """Join the sets of people `parts` bottom up: the pair whose people overlap most first,
    while the cosine of their people (each counted `weight[p]`) is at least `join` and they
    share `min_shared` people. With a `cap`, a union above it is refused unless it is at most
    GROW times its bigger side. Deterministic (ties go to the lower index).
    -> the groups of part indices, each sorted, in order of their first part."""
    members = {i: set(p) for i, p in enumerate(parts)}
    joined = {i: [i] for i in members}
    mass = {i: sum(weight[x] for x in m) for i, m in members.items()}
    holders: defaultdict[int, set] = defaultdict(set)
    for i, m in members.items():
        for x in m:
            holders[x].add(i)
    version = [0] * len(parts)

    def related(i: int):
        overlap: defaultdict[int, float] = defaultdict(float)
        shared: Counter = Counter()
        for x in members[i]:
            for j in holders[x]:
                if j != i:
                    overlap[j] += weight[x]
                    shared[j] += 1
        for j, w in overlap.items():
            if shared[j] >= min_shared and (sim := w / math.sqrt(mass[i] * mass[j])) >= join:
                yield sim, j

    heap = [(-sim, i, j, 0, 0) for i in members for sim, j in related(i) if i < j]
    heapq.heapify(heap)
    while heap:
        _, i, j, vi, vj = heapq.heappop(heap)
        if i not in members or j not in members or version[i] != vi or version[j] != vj:
            continue
        a, b = members[i], members[j]
        if cap is not None and (n := len(a | b)) > cap and n > GROW * max(len(a), len(b)):
            continue
        for x in b:
            holders[x].discard(j)
            holders[x].add(i)
        a |= b
        joined[i] += joined.pop(j)
        mass[i] = sum(weight[x] for x in a)
        del members[j], mass[j]
        version[i] += 1
        for sim, k in related(i):
            x, y = (i, k) if i < k else (k, i)
            heapq.heappush(heap, (-sim, x, y, version[x], version[y]))
    return [sorted(joined[i]) for i in sorted(members)]


def _span(years: Counter, trim: float = 0.03) -> tuple[int | None, int | None]:
    """First and last year, without the thin tails (a stray old message, a late reply)."""
    total = sum(years.values())
    if not total:
        return None, None
    ordered = sorted(years)
    first = last = None
    seen = 0
    for y in ordered:
        seen += years[y]
        if first is None and seen >= total * trim:
            first = y
    seen = 0
    for y in reversed(ordered):
        seen += years[y]
        if last is None and seen >= total * trim:
            last = y
    return first, last


def _by_person(strength: dict[tuple[int, int], float]) -> dict[int, dict[int, float]]:
    """Every tie between two people (ties.compute, before pruning), by person."""
    adj: defaultdict[int, dict[int, float]] = defaultdict(dict)
    for (a, b), w in strength.items():
        adj[a][b] = w
        adj[b][a] = w
    return adj


def _supported(members: set, tie: dict[int, dict[int, float]], min_share: float = MIN_TIE_SHARE) -> set:
    """The members with at least `min_share` of their ties among the other members, repeated
    until it holds for all (someone who leaves may take another's support along)."""
    members = set(members)
    total = {p: sum(tie.get(p, {}).values()) for p in members}
    while True:
        out = {p for p in members
               if total[p] <= 0 or sum(w for q, w in tie.get(p, {}).items() if q in members and q != p) < min_share * total[p]}
        if not out:
            return members
        members -= out


def compute(con, min_size: int | None = None, thread_weight: float = THREAD_WEIGHT, join: float = JOIN,
            cap: int = CAP, tie_support: bool = True, collected=None, strength: dict | None = None) -> dict:
    """Everything `build` writes, read-only: {"circles": [...], "stats": {...}}. Each circle has
    `parent` (the index of the circle it is part of, or None) and `n_sub`; a parent comes right
    before its sub-circles. `collected` and `strength` are what `collect` and `ties.compute`
    gave, when the caller already has them."""
    if min_size is None:
        min_size = _min_size()
    started = time.monotonic()
    groups, threads = collected or collect(con)
    tie = None
    if tie_support and _has(con, "people"):
        from . import ties

        tie = _by_person(ties.compute(con, (groups, threads))[0] if strength is None else strength)
    weigh(groups, threads, thread_weight)
    sources = sorted((g for g in groups if g["factor"] >= MIN_FACTOR and len(g["members"]) <= MAX_GROUP),
                     key=lambda g: g["ref"])
    held: defaultdict[int, list[int]] = defaultdict(list)
    for k, g in enumerate(sources):
        for pid in g["members"]:
            held[pid].append(k)
    busy = {pid: min(1.0, BUSY / len(ks)) for pid, ks in held.items()}

    leaves = agglomerate([g["members"] for g in sources], busy, join, cap)
    worlds = agglomerate([set().union(*(sources[k]["members"] for k in leaf)) for leaf in leaves], busy, WORLD_JOIN,
                         min_shared=WORLD_SHARED)

    # Membership: the share of each person's sources' weight inside a set of sources.
    affinity = [AFFINITY.get(g["kind"], 1.0) * g["factor"] / math.sqrt(len(g["members"])) for g in sources]
    total = {pid: sum(affinity[k] for k in ks) for pid, ks in held.items()}

    def shares(ks) -> dict[int, float]:
        acc: defaultdict[int, float] = defaultdict(float)
        for k in ks:
            for pid in sources[k]["members"]:
                acc[pid] += affinity[k]
        return {pid: v / total[pid] for pid, v in acc.items()}

    def main_circle(candidates) -> dict[int, int]:
        best: dict[int, tuple[float, int]] = {}
        for i in candidates:
            for pid, s in leaf_share[i].items():
                if s > best.get(pid, (0.0, -1))[0]:
                    best[pid] = (s, i)
        return {pid: i for pid, (_, i) in best.items()}

    leaf_share = [shares(leaf) for leaf in leaves]
    main = main_circle(range(len(leaves)))
    core = [{pid for pid, s in leaf_share[i].items() if s >= CORE_SHARE or main[pid] == i} for i in range(len(leaves))]
    kept = [i for i in range(len(leaves)) if len(core[i]) >= min_size]
    for pid, i in main_circle(kept).items():   # whoever's main circle was too small joins their next best
        core[i].add(pid)
    if tie is not None:
        core = [_supported(c, tie) for c in core]
        kept = [i for i in kept if len(core[i]) >= min_size]

    # Parents and sub-circles: a world with two circles or more.
    plan: list[tuple[list[int], set, dict, list]] = []   # (sources, core, shares, sub-circles)
    kept_set = set(kept)
    for world in worlds:
        mine = [i for i in world if i in kept_set]
        if len(mine) >= 2:
            ks = sorted(k for i in world for k in leaves[i])
            share = shares(ks)
            members = set().union(*(core[i] for i in mine)) | {pid for pid, s in share.items() if s >= CORE_SHARE}
            if tie is not None:
                members = _supported(members, tie)
            subs = sorted(((leaves[i], core[i], leaf_share[i]) for i in mine), key=lambda c: (-len(c[1]), c[0][0]))
            plan.append((ks, members, share, subs))
        else:
            plan.extend((leaves[i], core[i], leaf_share[i], []) for i in mine)
    plan.sort(key=lambda c: (-len(c[1]), c[0][0]))

    uid_of = dict(con.execute("SELECT id, uid FROM people"))
    today = dict(con.execute("SELECT person_id, today FROM closeness")) if _has(con, "closeness") else {}
    interactions_years: defaultdict[int, Counter] = defaultdict(Counter)
    from . import interactions

    if _has(con, "interactions") and interactions.is_fresh(con):
        for pid, year, n in con.execute(
                "SELECT person_id, CAST(substr(day, 1, 4) AS INTEGER), COUNT(*) FROM interactions GROUP BY 1, 2"):
            interactions_years[pid][year] = n
    close_band, present_band, _ = closeness.thresholds()

    def describe(ks: list[int], members: set, share: dict, parent: int | None, avoid: str | None) -> dict:
        inside = set(ks)
        held_here = {pid: [sources[k]["ref"] for k in held[pid] if k in inside] for pid in set(members) | set(share)}
        listed = []
        for k in ks:
            g = sources[k]
            n_in = len(g["members"] & members)
            if not n_in:
                continue
            ratio = n_in / len(g["members"])
            listed.append({"kind": g["kind"], "ref": g["ref"], "title": g["title"], "n_in": n_in, "n": len(g["members"]),
                           "share": round(ratio, 3), "defining": True, "first": g["first"], "last": g["last"],
                           "_years": g["years"],
                           "_score": n_in * ratio * NAME_FACTOR.get(g["kind"], 0.5) * g["factor"] * (0.5 + 0.5 * g["inv"])})
        listed.sort(key=lambda s: (-s["_score"], s["ref"]))
        years: Counter = Counter()
        for s in listed:
            years.update(s["_years"])
        for pid in members:
            years.update(interactions_years.get(pid, {}))
        first, last = _span(years)
        titled = [s for s in listed if s["title"]]
        # A sub-circle is named after what sets it apart from its parent, when that is telling enough.
        named = next((s for s in titled if s["title"] != avoid and s["_score"] >= 0.25 * titled[0]["_score"]),
                     titled[0]) if titled else None
        values = [today.get(pid) or 0.0 for pid in members]
        return {
            "parent": parent, "n_sub": 0,
            "auto_name": named["title"] if named else None, "name_kind": named["kind"] if named else None,
            "size": len(members), "n_close": sum(v >= close_band for v in values),
            "n_present": sum(v >= present_band for v in values), "presence": round(sum(values), 1),
            "first_year": first, "last_year": last, "years": {str(y): n for y, n in sorted(years.items())},
            "n_sources": len(listed), "top_share": max((s["n_in"] for s in listed), default=0) / max(1, len(members)),
            "sources": [{key: v for key, v in s.items() if not key.startswith("_")} for s in listed[:MAX_SOURCES]],
            "members": [(pid, uid_of.get(pid), round(share.get(pid, 0.0), 3), 1) for pid in sorted(members)]
                       + [(pid, uid_of.get(pid), round(s, 3), 0) for pid, s in sorted(share.items()) if pid not in members],
            "_held": held_here,   # person -> this circle's sources they are in (for the owner's word, in build)
        }

    circles = []
    for ks, members, share, subs in plan:
        circles.append(describe(ks, members, share, None, None))
        top = len(circles) - 1
        circles[top]["n_sub"] = len(subs)
        for sub_ks, sub_members, sub_share in subs:
            circles.append(describe(sub_ks, sub_members, sub_share, top, circles[top]["auto_name"]))
    return {"circles": circles, "stats": {
        "groups": len(groups), "sources": len(sources), "threads": len(threads), "people": len(held),
        "seconds": round(time.monotonic() - started, 1)}}


def _match(new: list[set], old: dict[str, set]) -> list[str | None]:
    """The previous key each new circle inherits: best member overlap first, one to one."""
    pairs = []
    for i, uids in enumerate(new):
        for key, before in old.items():
            union = len(uids | before)
            if union and (j := len(uids & before) / union) >= MATCH_JACCARD:
                pairs.append((j, i, key))
    out: list[str | None] = [None] * len(new)
    taken = set()
    for j, i, key in sorted(pairs, key=lambda p: (-p[0], p[1], p[2])):
        if out[i] is None and key not in taken:
            out[i] = key
            taken.add(key)
    return out


def _new_key(used: set[str]) -> str:
    while True:
        key = "c" + secrets.token_hex(4)
        if key not in used:
            used.add(key)
            return key


def owner_members(con) -> dict[str, dict[int, bool]]:
    """The owner's word on who is of which circle: key -> {person id (this build): in?}."""
    ensure_overrides(con)
    out: dict[str, dict[int, bool]] = defaultdict(dict)
    for key, pid, member in con.execute(
            "SELECT o.key, MIN(pi.person_id), o.member FROM circle_member_overrides o"
            " JOIN person_identities pi ON pi.identity_id = o.anchor GROUP BY o.key, o.anchor"):
        out[key][pid] = bool(member)
    return out


def _apply_owner(con, found: list[dict]) -> None:
    """Put the owner's word on the circles just computed (with their keys): who he took out
    is listed apart, who he put in is a member; a source whose in-circle people he mostly took
    out no longer brings its own people in (REJECTED_SOURCE), unless he put them in."""
    said = owner_members(con)
    if not said:
        return
    today = dict(con.execute("SELECT person_id, today FROM closeness")) if _has(con, "closeness") else {}
    close_band, present_band, _ = closeness.thresholds()

    for c in found:
        word = said.get(c.get("key"))
        if not word:
            continue
        put_in = {pid for pid, inside in word.items() if inside}
        taken_out = {pid for pid, inside in word.items() if not inside}
        rows = {pid: (uid, weight, core) for pid, uid, weight, core in c["members"]}
        core = {pid for pid, (_, _, k) in rows.items() if k}
        held = c.get("_held", {})
        people_of: defaultdict[str, set] = defaultdict(set)
        for pid in core:
            for ref in held.get(pid, ()):
                people_of[ref].add(pid)
        rejected = {ref for ref, people in people_of.items()
                    if (n := len(people & taken_out)) >= REJECTED_MIN and n >= REJECTED_SOURCE * len(people)
                    and n > len(people & put_in)}
        out = set(taken_out)
        for pid in core - put_in:   # came mostly through what he rejected (a bridge with other ties stays)
            refs = held.get(pid, ())
            if rejected and refs and sum(r in rejected for r in refs) > 0.5 * len(refs):
                out.add(pid)
        members = (core - out) | put_in
        missing = [pid for pid in put_in if pid not in rows]
        if missing:
            uid_of = dict(con.execute("SELECT id, uid FROM people WHERE id IN (SELECT value FROM json_each(?))",
                                      (json.dumps(missing),)))
            for pid in missing:
                rows[pid] = (uid_of.get(pid), 1.0, 1)
        c["members"] = ([(pid, rows[pid][0], rows[pid][1], 1) for pid in sorted(members)]
                        + [(pid, rows[pid][0], rows[pid][1], 0) for pid in sorted(rows) if pid not in members])
        values = [today.get(pid) or 0.0 for pid in members]
        c.update(size=len(members), n_close=sum(v >= close_band for v in values), n_present=sum(v >= present_band for v in values),
                 presence=round(sum(values), 1), owner_out=len(out & core), owner_in=len(put_in - core))


def set_member(con, key: str, uid: str, member: bool | None) -> dict | None:
    """The owner says a person is (True) or is not (False) of a circle, or takes his word back
    (None). Kept by identity in circle_member_overrides; the circle's list changes at once, the
    people his word drags along (the rest of a source he emptied) at the next build. None if
    no such circle or person."""
    ensure_overrides(con)
    row = con.execute("SELECT id FROM circles WHERE key = ?", (key,)).fetchone() if _has(con, "circles") else None
    person = con.execute("SELECT id FROM people WHERE uid = ?", (uid,)).fetchone()
    if row is None or person is None:
        return None
    cid, pid = row[0], person[0]
    own = [r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY identity_id",
                                     (pid,))]
    if not own:
        return None
    con.execute("DELETE FROM circle_member_overrides WHERE key = ? AND anchor IN (SELECT value FROM json_each(?))",
                (key, json.dumps(own)))
    if member is not None:
        con.execute("INSERT INTO circle_member_overrides(key, anchor, member, updated_at) VALUES (?, ?, ?, ?)",
                    (key, own[0], int(member), int(time.time())))
        have = con.execute("SELECT 1 FROM circle_members WHERE circle_id = ? AND uid = ?", (cid, uid)).fetchone()
        if have:
            con.execute("UPDATE circle_members SET core = ? WHERE circle_id = ? AND uid = ?", (int(member), cid, uid))
        elif member:
            con.execute("INSERT INTO circle_members VALUES (?, ?, ?, 1.0, 1)", (cid, pid, uid))
        con.execute("UPDATE circles SET size = (SELECT COUNT(*) FROM circle_members WHERE circle_id = ? AND core = 1)"
                    " WHERE id = ?", (cid, cid))
    con.commit()
    return {"key": key, "uid": uid, "member": member}


def build(con, min_size: int | None = None, thread_weight: float = THREAD_WEIGHT, name_with_model: bool = False,
          join: float = JOIN, cap: int = CAP, lang: str | None = None, on_progress=None) -> dict:
    """Recompute the circles and write them (circles, circle_members) in one transaction.
    Keys follow the previous build's circles; the owner's overrides are never touched.
    With name_with_model, the local model names each circle whose titles (or output language)
    changed; previously generated names in each language are reused from `circle_names` without
    calling the model again; if the model does not answer, existing model names in another
    language are preserved and the rest keep their names from the data (`model_down` in result)."""
    if min_size is None:
        min_size = _min_size()
    out_lang = _output_lang(lang)
    collected = collect(con)
    strength = None
    if _has(con, "people"):   # the ties between people (the graph screen's, and what members need)
        from . import ties

        computed = ties.compute(con, collected)
        ties.build(con, computed)
        strength = computed[0]
    result = compute(con, min_size, thread_weight, join, cap, collected=collected, strength=strength)
    found = result["circles"]
    old_members: dict[str, set] = {}
    old_model: dict[str, tuple] = {}
    if _has(con, "circles") and _has(con, "circle_members"):
        for key, uid in con.execute(
                "SELECT c.key, m.uid FROM circle_members m JOIN circles c ON c.id = m.circle_id"
                " WHERE m.core = 1 AND m.uid IS NOT NULL"):
            old_members.setdefault(key, set()).add(uid)
        lang_col = "model_lang" if "model_lang" in _cols(con) else "'pt'"
        old_model = {
            key: (name, h, (mlang or i18n.DEFAULT) if name else None)
            for key, name, h, mlang in con.execute(f"SELECT key, model_name, model_hash, {lang_col} FROM circles")
        }
    ensure_overrides(con)
    ensure_names(con)
    known_names = _stored_names(con)
    keys = _match([{m[1] for m in c["members"] if m[3] and m[1]} for c in found], old_members)
    used = set(old_members) | {k for k in keys if k} | {key for (key,) in con.execute("SELECT key FROM circle_overrides")}
    for c, key in zip(found, keys):
        c["key"] = key or _new_key(used)
        c["kept"] = key is not None
    for c in found:
        parent = found[c["parent"]] if c["parent"] is not None else None
        c["parent_key"] = parent["key"] if parent else None
        target_hash = _model_hash(c, parent, out_lang)
        by_lang = known_names.get(c["key"], {})
        cached = by_lang.get(out_lang)
        before = old_model.get(c["key"])
        if cached and cached[0] == target_hash:
            c["model_name"], c["model_hash"], c["model_lang"] = cached[1], target_hash, out_lang
            c["_needs_model"] = False
        elif before and before[0] and before[1] == target_hash:
            c["model_name"], c["model_hash"], c["model_lang"] = before[0], target_hash, out_lang
            c["_needs_model"] = False
        else:
            fallback = None
            for cand in (i18n.DEFAULT, *i18n.SUPPORTED):
                if cand == out_lang:
                    continue
                alt = by_lang.get(cand)
                if alt and alt[0] == _model_hash(c, parent, cand):
                    fallback = (alt[1], alt[0], cand)
                    break
            if fallback is not None:
                c["model_name"], c["model_hash"], c["model_lang"] = fallback
                c["_needs_model"] = True
            elif before and before[0] and before[2] and before[1] == _model_hash(c, parent, before[2]):
                # Same titles, different output language: keep existing name until renamed by the model.
                c["model_name"], c["model_hash"], c["model_lang"] = before[0], before[1], before[2]
                c["_needs_model"] = True
            else:
                c["model_name"], c["model_hash"], c["model_lang"] = None, target_hash, None
                c["_needs_model"] = True
    model_down = False
    if name_with_model:
        from . import ollama

        todo = [c for c in found if c["_needs_model"] and c["sources"]]
        con.commit()   # nothing is held while the model thinks, and a name it gave is kept at once
        if on_progress and todo:
            on_progress(0, len(todo))
        with (ollama.logged_step("circulos", con) if todo else contextlib.nullcontext()):
            for idx, c in enumerate(todo, start=1):
                parent = found[c["parent"]] if c["parent"] is not None else None
                try:
                    named = ask_name(c, parent, lang=out_lang) or None
                except (OSError, ValueError, KeyError):   # the local model is not answering: keep prior or data name
                    model_down = True
                    break
                if named:
                    th = _model_hash(c, parent, out_lang)
                    c["model_name"] = named
                    c["model_hash"] = th
                    c["model_lang"] = out_lang
                    con.execute(
                        "INSERT OR REPLACE INTO circle_names(key, model_lang, model_hash, model_name, model)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (c["key"], out_lang, th, named, NAME_MODEL),
                    )
                    con.commit()
                    known_names.setdefault(c["key"], {})[out_lang] = (th, named)
                if on_progress:
                    on_progress(idx, len(todo))
    for c in found:
        c.pop("_needs_model", None)
    con.commit()
    _apply_owner(con, found)   # after the naming, which takes minutes: his word may have changed meanwhile
    owner = {key: (name, hidden) for key, name, hidden in con.execute("SELECT key, name, hidden FROM circle_overrides")}
    db.reset(con, ("circles", "circle_members"), SCHEMA)
    for n, c in enumerate(found, start=1):
        said = owner.get(c["key"], (None, 0))[0]
        con.execute("INSERT INTO circles(id, key, parent_key, n_sub, name, auto_name, name_kind, model_name, model_hash,"
                    " model_lang, size, n_close, n_present, presence, first_year, last_year, years, n_sources, sources)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (n, c["key"], c["parent_key"], c["n_sub"], said or c["model_name"] or c["auto_name"], c["auto_name"],
                     c["name_kind"], c["model_name"], c["model_hash"], c["model_lang"], c["size"], c["n_close"],
                     c["n_present"], c["presence"], c["first_year"], c["last_year"], json.dumps(c["years"]),
                     c["n_sources"], json.dumps(c["sources"], ensure_ascii=False)))
        con.executemany("INSERT INTO circle_members VALUES (?, ?, ?, ?, ?)",
                        [(n, pid, uid, weight, core) for pid, uid, weight, core in c["members"]])
    db.set_meta(con, "circles_built_at", int(time.time()))
    con.commit()
    hidden = sum(1 for c in found if owner.get(c["key"], (None, 0))[1])
    return {**result["stats"], "circles": found, "hidden": hidden, "model_down": model_down}


# --- naming with the local model ------------------------------------------------------------

KIND_PT = {"whatsapp": "grupo de WhatsApp", "telegram": "grupo de Telegram", "signal": "grupo de Signal",
           "facebook": "grupo do Facebook", "linkedin": "conversa em grupo no LinkedIn", "twitter": "grupo no Twitter",
           "instagram": "grupo do Instagram", "list": "lista de e-mail", "org": "empresa ou organização",
           "domain": "domínio de e-mail"}
KIND_EN = {"whatsapp": "WhatsApp group", "telegram": "Telegram group", "signal": "Signal group",
           "facebook": "Facebook group", "linkedin": "LinkedIn group chat", "twitter": "Twitter group",
           "instagram": "Instagram group", "list": "mailing list", "org": "company or organization",
           "domain": "email domain"}
# Display labels for CLI --show (marked with N_, translated only when printed).
_KIND_LABEL = {
    "whatsapp": N_("grupo de WhatsApp"), "telegram": N_("grupo de Telegram"), "signal": N_("grupo de Signal"),
    "facebook": N_("grupo do Facebook"), "linkedin": N_("conversa em grupo no LinkedIn"),
    "twitter": N_("grupo no Twitter"), "instagram": N_("grupo do Instagram"), "list": N_("lista de e-mail"),
    "org": N_("empresa ou organização"), "domain": N_("domínio de e-mail"),
}
NAME_SYSTEM = "Você dá nomes curtos a grupos de pessoas. Responda só com o nome, em português."
NAME_PROMPT = (
    "As pessoas de um círculo da vida de alguém aparecem juntas nestes lugares (com quantas pessoas do "
    "círculo há em cada um):\n{lines}\n{parent}\n"
    "Dê a este círculo um nome curto, de 1 a 4 palavras, que diga o que ele é: uma comunidade, uma empresa, "
    "uma escola, uma turma, uma família, um bairro. Use o nome próprio quando houver um. Responda só com o nome.")
NAME_PARENT = ("Ele é uma parte de um círculo maior, que aparece em: {titles}. O nome deve dizer que parte é esta "
               "(um time, um grupo, uma turma, um ano), junto com o nome do círculo maior se couber.\n")
_NAME_PROMPT_EN = (
    "The people in a circle of someone's life appear together in these places (with how many people from "
    "the circle are in each):\n{lines}\n{parent}\n"
    "Give this circle a short name, 1 to 4 words, that says what it is: a community, a company, "
    "a school, a class, a family, a neighborhood. Use the proper name when there is one. Reply with the name only."
)
_NAME_PARENT_EN = (
    "It is part of a larger circle, which appears in: {titles}. The name should say which part this is "
    "(a team, a group, a class, a year), along with the larger circle's name if it fits.\n"
)
# Output prompts per interface language: PT stays byte-for-byte identical; IT and ES start from
# English with an explicit instruction to write in that language (docs/I18N.md).
NAME_PROMPTS: dict[str, dict] = {
    "pt": {"system": NAME_SYSTEM, "prompt": NAME_PROMPT, "parent": NAME_PARENT, "kinds": KIND_PT, "unit": "pessoas"},
    "en": {
        "system": "You give short names to groups of people. Reply with the name only, in English.",
        "prompt": _NAME_PROMPT_EN, "parent": _NAME_PARENT_EN, "kinds": KIND_EN, "unit": "people",
    },
    "it": {
        "system": "You give short names to groups of people. Write in Italian. Reply with the name only, in Italian.",
        "prompt": _NAME_PROMPT_EN + " Write in Italian.", "parent": _NAME_PARENT_EN, "kinds": KIND_EN, "unit": "people",
    },
    "es": {
        "system": "You give short names to groups of people. Write in Spanish. Reply with the name only, in Spanish.",
        "prompt": _NAME_PROMPT_EN + " Write in Spanish.", "parent": _NAME_PARENT_EN, "kinds": KIND_EN, "unit": "people",
    },
}


def _output_lang(lang: str | None = None) -> str:
    """The language for generated circle names: explicit `lang`, else the interface language."""
    if lang is None:
        return i18n.current()
    return i18n.negotiate(lang, among=i18n.SUPPORTED)


def _name_lines(circle: dict, lang: str | None = None) -> list[str]:
    spec = NAME_PROMPTS[_output_lang(lang)]
    kinds_map, unit = spec["kinds"], spec["unit"]
    return [f"- {kinds_map.get(s['kind'], s['kind'])}: {s['title']} ({s['n_in']} {unit})"
            for s in circle["sources"][:10] if s["title"]]


def _parent_line(parent: dict | None, lang: str | None = None) -> str:
    spec = NAME_PROMPTS[_output_lang(lang)]
    titles = [s["title"] for s in (parent or {}).get("sources", [])[:4] if s["title"]]
    return spec["parent"].format(titles="; ".join(titles)) if titles else ""


def _model_hash(circle: dict, parent: dict | None = None, lang: str | None = None) -> str:
    code = _output_lang(lang)
    parts = [*_name_lines(circle, code), _parent_line(parent, code)]
    if code != i18n.DEFAULT:
        parts.append(code)
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def ask_name(circle: dict, parent: dict | None = None, lang: str | None = None) -> str:
    """A short name from the local model, given only the titles of the circle's groups, lists,
    organisations and domains (and of its parent's): never a message, never a person's name
    from the data."""
    if "cloud" in NAME_MODEL.lower():
        raise SystemExit(t("Modelo '{model}' roda fora desta máquina; recusado.", model=NAME_MODEL))
    code = _output_lang(lang)
    lines = _name_lines(circle, code)
    if not lines:
        return ""
    from . import topics

    spec = NAME_PROMPTS[code]
    text = topics.generate(
        NAME_MODEL, spec["system"],
        spec["prompt"].format(lines="\n".join(lines), parent=_parent_line(parent, code)),
        num_predict=24, temperature=0,
    )
    return topics.clean_label(text)


# --- what the screens read -----------------------------------------------------------------


def _shown_name(name, auto, model, said) -> str | None:
    return said or model or auto or name


SUMMARY_SQL = """
SELECT c.id, c.key, c.name, c.auto_name, c.name_kind, c.model_name, {lang}, o.name, COALESCE(o.hidden, 0), c.size,
       c.n_close, c.n_present, c.presence, c.first_year, c.last_year, c.years, c.sources, {extra}
FROM circles c LEFT JOIN circle_overrides o ON o.key = c.key
"""
NEWER = ("parent_key", "n_sub", "n_sources")   # columns a table built by an older version lacks


def _cols(con) -> set[str]:
    return {r[1] for r in con.execute("PRAGMA table_info(circles)")}


def _newer(con) -> bool:
    """Whether the circles table has the columns this version writes (else an older build's)."""
    return set(NEWER) <= _cols(con)


def _summary_sql(con) -> str:
    cols = _cols(con)
    extra = ", ".join(f"c.{col}" for col in NEWER) if set(NEWER) <= cols else "NULL, NULL, NULL"
    lang_col = "c.model_lang" if "model_lang" in cols else "'pt'"
    return SUMMARY_SQL.format(lang=lang_col, extra=extra)


def _stored_names(con) -> dict[str, dict[str, tuple[str, str]]]:
    """key -> {model_lang: (model_hash, model_name)} from `circle_names`, if present (read-only)."""
    if not _has(con, "circle_names"):
        return {}
    out: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
    for key, mlang, mhash, mname in con.execute("SELECT key, model_lang, model_hash, model_name FROM circle_names"):
        out[key][mlang or i18n.DEFAULT] = (mhash, mname)
    return out


def _resolve_lang_names(items: list[dict], want: str, stored: dict[str, dict[str, tuple[str, str]]],
                        parents_by_key: dict[str, dict] | None = None) -> None:
    """When a model-named circle already has a cached name in `want` inside `circle_names`,
    serve that name directly so switching pt<->en needs no rebuild or model call."""
    if not stored:
        return
    parents = parents_by_key or {}
    for c in items:
        if not c.get("model_name") or c.get("model_lang") == want:
            continue
        cached = stored.get(c["key"], {}).get(want)
        if not cached:
            continue
        parent = parents.get(c.get("parent_key")) if c.get("parent_key") else None
        if cached[0] == _model_hash(c, parent, want):
            c["model_name"] = cached[1]
            c["model_lang"] = want
            c["other_language"] = False
            if not c.get("renamed"):
                c["name"] = cached[1]


def _summary(row, lang: str | None = None) -> dict:
    (cid, key, name, auto, kind, model, model_lang, said, hidden, size, n_close, n_present, presence, first, last,
     years, sources, parent_key, n_sub, n_sources) = row
    sources = json.loads(sources or "[]")
    want = _output_lang(lang)
    effective_lang = (model_lang or i18n.DEFAULT) if model else None
    other_language = bool(model and not said and effective_lang != want)
    return {"id": cid, "key": key, "name": _shown_name(name, auto, model, said), "auto_name": auto,
            "model_name": model, "model_lang": effective_lang, "other_language": other_language,
            "name_kind": kind, "renamed": bool(said), "hidden": bool(hidden), "size": size,
            "n_close": n_close, "n_present": n_present, "presence": presence, "first_year": first, "last_year": last,
            "years": json.loads(years or "{}"), "sources": sources, "parent_key": parent_key, "n_sub": n_sub or 0,
            "n_sources": n_sources if n_sources is not None else len(sources)}


def _brief(c: dict) -> dict:
    return {k: c[k] for k in ("key", "name", "size", "n_close", "hidden", "other_language")}


def _person_rows(con, where: str, args, limit: str = "") -> list[dict]:
    from . import kinds

    has_closeness = _has(con, "closeness")
    cols = "cl.today, cl.peak, cl.peak_from, cl.last_day" if has_closeness else "NULL, NULL, NULL, NULL"
    join = "LEFT JOIN closeness cl ON cl.person_id = p.id" if has_closeness else ""
    rows = con.execute(
        f"SELECT m.circle_id, p.id, p.uid, p.name, m.weight, {cols} FROM circle_members m"
        f" JOIN people p ON p.uid = m.uid {join} WHERE {kinds.PERSON_ONLY} AND ({where})"
        f" ORDER BY m.circle_id, {'cl.today IS NULL, cl.today DESC, ' if has_closeness else ''}m.weight DESC, p.id {limit}",
        args).fetchall()
    return [{"circle_id": cid, "pid": pid, "uid": uid, "name": name or "", "weight": weight, "today": today,
             "peak": peak, "peak_year": (peak_from or "")[:4] or None, "last": last}
            for cid, pid, uid, name, weight, today, peak, peak_from, last in rows]


def _apply_live_counts(con, items: list[dict]) -> None:
    """Recompute `n_close` and `n_present` live on read from each circle's effective members
    (core members + owner member overrides, persons only) using `closeness.thresholds()`."""
    if not items or not _has(con, "circle_members") or not _has(con, "people") or not _has(con, "closeness"):
        return
    from . import kinds

    close_band, present_band, _ = closeness.thresholds()
    cids = [c["id"] for c in items]
    members_by_cid: defaultdict[int, set[int]] = defaultdict(set)
    for cid, pid in con.execute(
        f"SELECT m.circle_id, p.id FROM circle_members m JOIN people p ON p.uid = m.uid"
        f" WHERE {kinds.PERSON_ONLY} AND m.core = 1 AND m.circle_id IN (SELECT value FROM json_each(?))",
        (json.dumps(cids),),
    ):
        members_by_cid[cid].add(pid)
    said = owner_members(con)
    added_pids = {pid for c in items for pid, is_in in said.get(c["key"], {}).items() if is_in}
    valid_added: set[int] = set()
    if added_pids:
        valid_added = {r[0] for r in con.execute(
            f"SELECT p.id FROM people p WHERE {kinds.PERSON_ONLY} AND p.id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(added_pids)),),
        )}
    for c in items:
        word = said.get(c["key"])
        if not word:
            continue
        mset = members_by_cid[c["id"]]
        for pid, is_in in word.items():
            if is_in:
                if pid in valid_added:
                    mset.add(pid)
            else:
                mset.discard(pid)
    all_pids = set().union(*members_by_cid.values()) if members_by_cid else set()
    today: dict[int, float] = {}
    if all_pids:
        today = {pid: float(val) for pid, val in con.execute(
            "SELECT person_id, today FROM closeness WHERE today IS NOT NULL"
            " AND person_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(all_pids)),),
        )}
    for c in items:
        mset = members_by_cid[c["id"]]
        c["n_close"] = sum(1 for pid in mset if today.get(pid, 0.0) >= close_band)
        c["n_present"] = sum(1 for pid in mset if today.get(pid, 0.0) >= present_band)


def listing(con, include_hidden: bool = False, lang: str | None = None) -> dict:
    """The circles at the top (sub-circles inside their parent's `subs`), each with its closest
    FACES people, most present today first. `pid` in each face is for the server (roles); the
    page never sees it. `n_people`: how many people are in the circles shown (each once)."""
    if not _has(con, "circles"):
        return {"built": False, "circles": [], "n_hidden": 0, "n_people": 0, "n_other_language": 0}
    ensure_overrides(con)
    want = _output_lang(lang)
    rows = [_summary(r, want) for r in con.execute(_summary_sql(con) + " ORDER BY c.presence DESC, c.size DESC, c.id")]
    _resolve_lang_names(rows, want, _stored_names(con), {c["key"]: c for c in rows})
    _apply_live_counts(con, rows)
    keys = {c["key"] for c in rows}
    top = [c for c in rows if c["parent_key"] not in keys]
    shown = [c for c in top if include_hidden or not c["hidden"]]
    subs: defaultdict[str, list] = defaultdict(list)
    for c in sorted(rows, key=lambda c: (-c["size"], c["id"])):
        if c["parent_key"] in keys and (include_hidden or not c["hidden"]):
            subs[c["parent_key"]].append(_brief(c))
    faces: defaultdict[int, list] = defaultdict(list)
    if shown and _has(con, "people"):
        for person in _person_rows(con, "m.core = 1 AND m.circle_id IN (SELECT value FROM json_each(?))",
                                   (json.dumps([c["id"] for c in shown]),)):
            if len(faces[person["circle_id"]]) < FACES:
                faces[person["circle_id"]].append(person)
    for c in shown:
        c["faces"] = faces.get(c["id"], [])
        c["subs"] = subs.get(c["key"], [])
        c["sources"] = c["sources"][:5]
        c.pop("years")
    visible = [c["id"] for c in top if not c["hidden"]]
    if _has(con, "people"):
        from . import kinds

        n_people = con.execute(
            f"SELECT COUNT(DISTINCT m.uid) FROM circle_members m JOIN people p ON p.uid = m.uid"
            f" WHERE {kinds.PERSON_ONLY} AND m.core = 1 AND m.circle_id IN (SELECT value FROM json_each(?))",
            (json.dumps(visible),)).fetchone()[0]
    else:
        n_people = con.execute("SELECT COUNT(DISTINCT uid) FROM circle_members WHERE core = 1 AND circle_id IN"
                               " (SELECT value FROM json_each(?))", (json.dumps(visible),)).fetchone()[0]
    built = db.get_meta(con, "circles_built_at")
    return {"built": True, "built_at": int(built) if built else None, "circles": shown,
            "n_hidden": sum(c["hidden"] for c in rows), "n_people": n_people,
            "n_other_language": sum(1 for c in rows if not c["hidden"] and c["other_language"])}


def _member_years(con, pids: list[int]) -> dict[int, list[int]]:
    """Active years (sorted ints) for each person in `pids`, from interactions and group chats."""
    if not pids:
        return {}
    packed = json.dumps(sorted(set(pids)))
    by_pid: dict[int, set[int]] = defaultdict(set)
    if _has(con, "interactions"):
        for pid, year in con.execute(
            "SELECT DISTINCT person_id, CAST(substr(day, 1, 4) AS INTEGER) FROM interactions"
            " WHERE person_id IN (SELECT value FROM json_each(?)) AND day IS NOT NULL",
            (packed,),
        ):
            if year:
                by_pid[pid].add(year)
    if _has(con, "chat_messages") and _has(con, "person_identities"):
        for pid, year in con.execute(
            "SELECT DISTINCT pi.person_id, CAST(strftime('%Y', m.ts, 'unixepoch') AS INTEGER)"
            " FROM chat_messages m JOIN person_identities pi ON pi.identity_id = m.sender_id"
            " WHERE pi.person_id IN (SELECT value FROM json_each(?)) AND m.ts > 0",
            (packed,),
        ):
            if year:
                by_pid[pid].add(year)
    # Minimal fallback when interactions has not been built: use people's own first/last timestamps.
    missing = [pid for pid in pids if pid not in by_pid]
    if missing and _has(con, "people"):
        for pid, y1, y2, y3, y4 in con.execute(
            "SELECT id,"
            " CAST(strftime('%Y', NULLIF(first_ts, 0), 'unixepoch') AS INTEGER),"
            " CAST(strftime('%Y', NULLIF(last_ts, 0), 'unixepoch') AS INTEGER),"
            " CAST(strftime('%Y', NULLIF(chat_first_ts, 0), 'unixepoch') AS INTEGER),"
            " CAST(strftime('%Y', NULLIF(chat_last_ts, 0), 'unixepoch') AS INTEGER)"
            " FROM people WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(set(missing))),),
        ):
            for y in (y1, y2, y3, y4):
                if y:
                    by_pid[pid].add(y)
    return {pid: sorted(ys) for pid, ys in by_pid.items()}


def _member_emails(con, members: list[dict]) -> list[dict]:
    """Contactable members' best live e-mails (`deliverability.best_emails`), in `members`' order,
    skipping anyone without a live address or excluded from contact (`campaigns.excluded_people_codes`)."""
    pids = [m["pid"] for m in members]
    if not pids:
        return []
    from . import campaigns, deliverability

    # No fallback on errors: an export that silently skipped "do not contact" would be worse than none.
    excluded = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    excluded |= set(campaigns.excluded_people_codes(con, only=set(pids)))
    candidates = [pid for pid in pids if pid not in excluded]
    if not candidates:
        return []
    best = deliverability.best_emails(con, candidates)
    out: list[dict] = []
    for m in members:
        pid = m["pid"]
        if pid in excluded:
            continue
        found = best.get(pid)
        if found:
            out.append({"uid": m["uid"], "name": m["name"], "email": found[0]})
    return out


def member_emails(con, key: str) -> list[dict] | None:
    """Contactable core members' best live e-mails for circle `key`, closest today first;
    None when no such circle exists."""
    if not _has(con, "circles"):
        return None
    ensure_overrides(con)
    row = con.execute("SELECT id FROM circles WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    if not _has(con, "people"):
        return []
    cid = row[0]
    said = owner_members(con).get(key, {})
    members = [p for p in _person_rows(con, "m.circle_id = ? AND m.core = 1", (cid,))
               if said.get(p["pid"]) is not False]
    return _member_emails(con, members)


def detail(con, key: str, lang: str | None = None) -> dict | None:
    """One circle: its members ranked by closeness today, the people of its sources who are
    more of another circle (`nearby`), its groups, lists, domains and organisations, its years,
    the circle it is part of (`parent`) and its sub-circles (`subs`)."""
    if not _has(con, "circles"):
        return None
    ensure_overrides(con)
    want = _output_lang(lang)
    sql = _summary_sql(con)
    row = con.execute(sql + " WHERE c.key = ?", (key,)).fetchone()
    if row is None:
        return None
    out = _summary(row, want)
    stored = _stored_names(con)
    parent_row = con.execute(sql + " WHERE c.key = ?", (out["parent_key"],)).fetchone() if out["parent_key"] else None
    parent_summary = _summary(parent_row, want) if parent_row else None
    if parent_summary:
        _resolve_lang_names([parent_summary], want, stored)
    _resolve_lang_names([out], want, stored, {parent_summary["key"]: parent_summary} if parent_summary else None)
    people = _person_rows(con, "m.circle_id = ?", (out["id"],)) if _has(con, "people") else []
    core = {r[0] for r in con.execute("SELECT uid FROM circle_members WHERE circle_id = ? AND core = 1", (out["id"],))}
    said = owner_members(con).get(key, {})
    years_of = _member_years(con, [p["pid"] for p in people if p["uid"] in core and said.get(p["pid"]) is not False])
    for p in people:
        p["said"] = said.get(p["pid"])
        if p["uid"] in core and p["said"] is not False:
            p["years"] = years_of.get(p["pid"], [])
    out["members"] = [p for p in people if p["uid"] in core and p["said"] is not False]
    out["nearby"] = [p for p in people if p["uid"] not in core and p["said"] is not False]
    out["taken_out"] = [p for p in people if p["said"] is False]
    out["emails"] = _member_emails(con, out["members"])
    out["parent"] = ({k: v for k, v in _brief(parent_summary).items() if k in ("key", "name", "hidden")}
                     if parent_summary else None)
    sub_rows = [_summary(r, want) for r in con.execute(sql + " WHERE c.parent_key = ? ORDER BY c.size DESC, c.id",
                                                       (key,))] if _newer(con) else []
    _resolve_lang_names(sub_rows, want, stored, {out["key"]: out})
    _apply_live_counts(con, [out, *sub_rows])
    out["subs"] = [_brief(s) for s in sub_rows]
    return out


def set_override(con, key: str, name=..., hidden=...) -> dict | None:
    """The owner's name for a circle (None or "" = the automatic one again) and whether it is
    hidden. Kept by key in circle_overrides, which no rebuild drops. None if no such circle."""
    if not _has(con, "circles"):
        return None
    ensure_overrides(con)
    if not con.execute("SELECT 1 FROM circles WHERE key = ?", (key,)).fetchone():
        return None
    if name is not ...:
        if name is not None and not isinstance(name, str):
            raise ValueError(t("nome inválido"))
        name = " ".join((name or "").split()) or None
        if name and len(name) > 80:
            raise ValueError(t("nome longo demais (até 80 letras)"))
    if hidden is not ... and not isinstance(hidden, bool):
        raise ValueError(t("oculto deve ser sim ou não"))
    con.execute("INSERT OR IGNORE INTO circle_overrides(key, hidden, updated_at) VALUES (?, 0, ?)", (key, int(time.time())))
    if name is not ...:
        con.execute("UPDATE circle_overrides SET name = ?, updated_at = ? WHERE key = ?", (name, int(time.time()), key))
    if hidden is not ...:
        con.execute("UPDATE circle_overrides SET hidden = ?, updated_at = ? WHERE key = ?", (int(hidden), int(time.time()), key))
    con.execute("UPDATE circles SET name = COALESCE((SELECT name FROM circle_overrides WHERE key = ?), model_name, auto_name)"
                " WHERE key = ?", (key, key))
    con.commit()
    sql = _summary_sql(con)
    row = con.execute(sql + " WHERE c.key = ?", (key,)).fetchone()
    want = _output_lang()
    out = _summary(row, want)
    stored = _stored_names(con)
    parent_row = con.execute(sql + " WHERE c.key = ?", (out["parent_key"],)).fetchone() if out["parent_key"] else None
    parents = {out["parent_key"]: _summary(parent_row, want)} if parent_row else None
    _resolve_lang_names([out], want, stored, parents)
    return {k: out[k] for k in ("key", "name", "auto_name", "model_name", "model_lang", "other_language", "renamed", "hidden")}


def of_person(con, person_id: int) -> list[dict]:
    """The circles a person is a member of (the strongest first), then those whose sources
    they are in; hidden ones apart."""
    from . import kinds

    if not _has(con, "circles") or not _has(con, "circle_members"):
        return []
    ensure_overrides(con)
    uid = con.execute(f"SELECT p.uid FROM people p WHERE p.id = ? AND {kinds.PERSON_ONLY}", (person_id,)).fetchone()
    if not uid or not uid[0]:
        return []
    want = _output_lang()
    stored = _stored_names(con)
    by_key: dict[str, dict] = {}
    if stored:
        all_rows = [_summary(r, want) for r in con.execute(_summary_sql(con))]
        by_key = {c["key"]: c for c in all_rows}
        _resolve_lang_names(all_rows, want, stored, by_key)
    rows = con.execute(
        "SELECT c.key, c.name, c.auto_name, c.model_name, o.name, c.size, MAX(m.core), MAX(m.weight) FROM circle_members m"
        " JOIN circles c ON c.id = m.circle_id LEFT JOIN circle_overrides o ON o.key = c.key"
        " WHERE m.uid = ? AND COALESCE(o.hidden, 0) = 0 GROUP BY c.id"
        " ORDER BY MAX(m.core) DESC, MAX(m.weight) DESC, c.size DESC, c.id",
        (uid[0],)).fetchall()
    return [
        {
            "key": key,
            "name": by_key[key]["name"] if key in by_key else _shown_name(name, auto, model, said),
            "size": size,
            "core": bool(core),
        }
        for key, name, auto, model, said, size, core, _ in rows
    ]


# --- command line ------------------------------------------------------------------------


def register(sub) -> list[str]:
    p = sub.add_parser("circulos", help=t("descobre os círculos de relacionamento (comunidades, escolas, empresas) "
                                          "nos grupos, listas de e-mail e domínios em comum; só números, salvo --show"))
    p.add_argument("--show", action="store_true", help=t("mostra os nomes dos círculos (só para você)"))
    p.add_argument("--sem-nomear", action="store_true",
                   help=t("não pede nomes ao modelo local; ficam os nomes tirados dos títulos dos grupos"))
    p.add_argument("--nomear", action="store_true", help=argparse.SUPPRESS)   # the default now; kept for old commands
    p.add_argument("--min", type=int, default=None,
                   help=t("pessoas para ser um círculo (padrão: preferência circle_min_members)"))
    p.add_argument("--juntar", type=float, default=JOIN,
                   help=t("quanto dois grupos precisam ter das mesmas pessoas para ficar no mesmo círculo, de 0 a 1 "
                          "(padrão: {default}; maior dá círculos menores)", default=JOIN))
    p.add_argument("--teto", type=int, default=CAP,
                   help=t("acima deste tamanho um círculo só cresce com o que já está quase todo dentro dele "
                          "(padrão: {default})", default=CAP))
    p.add_argument("--fios", type=float, default=OWNER_THREAD_WEIGHT,
                   help=t("maior que 0: conversas de e-mail entre poucas pessoas ajudam a ver se um domínio é de uma "
                          "organização (padrão: {default}: não ajudam)", default=OWNER_THREAD_WEIGHT))
    return ["circulos"]


def _buckets(min_size: int | None = None) -> tuple[tuple[int | None, str], ...]:
    low = _min_size() if min_size is None else min_size
    return ((19, f"{low}-19"), (49, "20-49"), (149, "50-149"), (299, "150-299"), (None, "300+"))


def _bucket(n: int, buckets=None) -> str:
    buckets = _buckets() if buckets is None else buckets
    return next(label for top, label in buckets if top is None or n <= top)


def _sizes(found: list[dict], min_size: int | None = None) -> str:
    buckets = _buckets(min_size)
    sizes = Counter(_bucket(c["size"], buckets) for c in found)
    return ", ".join(f"{label}: {sizes[label]}" for _, label in buckets if sizes[label]) or t("nenhum")


def no_people_message() -> str:
    return surface.say(
        terminal=N_("Rode `contacts people` antes: os círculos são feitos de pessoas."),
        screen=N_(
            "As pessoas ainda não foram reunidas: abra a tela Fontes e atualize a etapa Pessoas "
            "antes de calcular os círculos."
        ),
    )


def run(args) -> None:
    con = db.connect()
    try:
        if not _has(con, "people"):
            raise SystemExit(no_people_message())
        named = not args.sem_nomear
        min_size = max(2, args.min if args.min is not None else _min_size())
        out = build(con, min_size=min_size, thread_weight=args.fios, name_with_model=named,
                    join=args.juntar, cap=args.teto)
        found = out["circles"]
        top = [c for c in found if c["parent"] is None]
        subs = [c for c in found if c["parent"] is not None]
        in_any = len({m[0] for c in found for m in c["members"] if m[3]})
        print(t(
            "Círculos: {top} com {min_size}+ pessoas, {with_sub} deles divididos em {subs} subcírculos; "
            "{people} pessoas em algum ({sources} grupos, listas, domínios e empresas; {sec} s).",
            top=i18n.fmt_num(len(top)), min_size=min_size, with_sub=sum(1 for c in top if c["n_sub"]),
            subs=i18n.fmt_num(len(subs)), people=i18n.fmt_num(in_any),
            sources=i18n.fmt_num(out["sources"]), sec=f"{out['seconds']:.0f}",
        ))
        if subs:
            print("  " + t("tamanhos: {top}; subcírculos: {subs}",
                           top=_sizes(top, min_size), subs=_sizes(subs, min_size)))
        else:
            print("  " + t("tamanhos: {top}", top=_sizes(top, min_size)))
        whole = [c for c in found if c["size"] > args.teto and not c["n_sub"]]
        if whole:
            print("  " + t("acima de {cap} sem subcírculos: {n}, {single} deles quase todo num grupo só",
                           cap=args.teto, n=len(whole), single=sum(c["top_share"] >= 0.8 for c in whole)))
        kinds_count = Counter(c["name_kind"] or "_none" for c in found)
        groups = sum(v for k, v in kinds_count.items() if k not in ("list", "org", "domain", "_none"))
        auto_args = dict(groups=groups, lists=kinds_count["list"], orgs=kinds_count["org"],
                         domains=kinds_count["domain"], unnamed=kinds_count["_none"])
        if not named:
            print("  " + t("nome automático: {groups} por título de grupo, {lists} por lista, {orgs} por empresa, "
                           "{domains} por domínio, {unnamed} sem nome", **auto_args))
        elif out["model_down"]:
            print("  " + t("nome automático: {groups} por título de grupo, {lists} por lista, {orgs} por empresa, "
                           "{domains} por domínio, {unnamed} sem nome; {model} com nome do modelo local; "
                           "o modelo local não respondeu, os outros ficam com o nome dos dados",
                           **auto_args, model=sum(1 for c in found if c["model_name"])))
        else:
            print("  " + t("nome automático: {groups} por título de grupo, {lists} por lista, {orgs} por empresa, "
                           "{domains} por domínio, {unnamed} sem nome; {model} com nome do modelo local",
                           **auto_args, model=sum(1 for c in found if c["model_name"])))
        print("  " + t(
            "{kept} mantidos da rodada anterior, {new} novos; {hidden} ocultos por você; {close} com alguém próximo hoje.",
            kept=sum(c["kept"] for c in found), new=sum(not c["kept"] for c in found),
            hidden=out["hidden"], close=sum(c["n_close"] > 0 for c in found),
        ))
        if args.show:
            want = _output_lang()
            said = dict(con.execute("SELECT key, name FROM circle_overrides WHERE name IS NOT NULL"))
            for c in found:
                owner_name = said.get(c["key"])
                name = owner_name or c["model_name"] or c["auto_name"] or t("(sem nome)")
                period = f"{c['first_year']}–{c['last_year']}" if c["first_year"] else t("sem datas")
                indent = "    " if c["parent"] is not None else ""
                other = bool(not owner_name and c.get("model_name") and (c.get("model_lang") or i18n.DEFAULT) != want)
                suffix = f"  [{t('outra língua')}: {c.get('model_lang') or i18n.DEFAULT}]" if other else ""
                if c["n_sub"]:
                    line = t("{name}  [{key}]  {size} pessoas, {period}, {close} próximas hoje, {subs} subcírculos",
                             name=name, key=c["key"], size=c["size"], period=period, close=c["n_close"], subs=c["n_sub"])
                else:
                    line = t("{name}  [{key}]  {size} pessoas, {period}, {close} próximas hoje",
                             name=name, key=c["key"], size=c["size"], period=period, close=c["n_close"])
                print(f"\n{indent}{line}{suffix}")
                for s in c["sources"][:4]:
                    kind_text = t(_KIND_LABEL[s["kind"]]) if s["kind"] in _KIND_LABEL else s["kind"]
                    print(f"{indent}    " + t("{kind}: {title} ({n_in} de {n})",
                                              kind=kind_text, title=s["title"], n_in=s["n_in"], n=s["n"]))
    finally:
        con.close()
