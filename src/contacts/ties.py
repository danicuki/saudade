"""Ties between the people of the owner's life, as his own archive shows them.

The owner sees only his side: who was in the same group chats, e-mail lists, small e-mail
threads and organisations with whom, and the relations he (or the model) named between two
people. That is enough to tell that two people are tied to each other, and how strongly, as
seen from the owner's messages: a couple copied together on hundreds of family e-mails, two
actors on every rehearsal thread of a theatre group. It says nothing of what they do without
him.

Each shared place adds to a pair, and a place shared by many adds less to each pair
(Newman's 1/(n-1): every member spreads one unit over the others; big audiences less than
one). Small e-mail threads add a little each and add up over the years. A relation between
two people adds its weight; and the people the owner named as his own family are tied to one
another. The sum goes through log1p so that thousands of messages do not drown everything.

`build` writes the strongest ties of each person (`ties`, recomputable); `graph`, `neighbours`
and `path` read them for the screens; circles.py finds the communities in the same graph.
"""

from __future__ import annotations

import bisect
import heapq
import itertools
import json
import math
import random
import time
import zlib
from collections import defaultdict

from . import db

MAX_GROUP = 5000          # beyond this a place says nothing about who knows whom
MAX_CLIQUE = 60           # up to this size every pair of a place is tied
SAMPLE = 30               # above it, each member is tied to this many others, at random (fixed per place)
FULL_SIZE = 30            # a place up to this size gives each member a full unit; bigger ones less
KIND_WEIGHT = {"domain": 0.5, "org": 0.5, "list": 0.8}   # group chats 1.0
THREAD_UNIT = 0.25        # what one small e-mail thread gives each participant
RELATION_UNIT = 2.0       # a named relation between two people (times relations.TYPE_WEIGHT × p)
FAMILY_UNIT = 1.0         # among the people the owner named as his family
TOP_PER_PERSON = 40       # ties kept for each person (the strongest)
MIN_TIE = 0.02            # weaker ties are not kept

SCHEMA = """
CREATE TABLE ties (
    a INTEGER NOT NULL,        -- people.id of this build, a < b
    b INTEGER NOT NULL,
    w REAL NOT NULL,           -- strength: log1p of the summed contributions
    places INTEGER NOT NULL,   -- groups, lists and organisations they share
    threads INTEGER NOT NULL,  -- small e-mail threads with both of them
    relation TEXT,             -- a relation named between them (relations.edges), if any
    PRIMARY KEY (a, b)
);
CREATE INDEX idx_ties_b ON ties(b);
"""


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _place_unit(kind: str, n: int, factor: float = 1.0) -> float:
    """What a place of `n` people gives each member to spread over the others."""
    return KIND_WEIGHT.get(kind, 1.0) * factor * min(1.0, math.sqrt(FULL_SIZE / n))


def _spread(acc: dict, people: list[int], unit: float, seed: str, count: dict | None = None) -> None:
    """Add unit/(n-1) to every pair of `people`, which is sorted (a sample of pairs above MAX_CLIQUE)."""
    n = len(people)
    if n < 2:
        return
    if n <= MAX_CLIQUE:
        each = unit / (n - 1)
        for pair in itertools.combinations(people, 2):
            acc[pair] += each
            if count is not None:
                count[pair] += 1
        return
    rng = random.Random(zlib.crc32(seed.encode()))
    each = unit / SAMPLE / 2     # every member picks SAMPLE others and is picked about as often
    for a in people:
        for b in rng.sample(people, SAMPLE + 1):
            if b != a:
                key = (a, b) if a < b else (b, a)
                acc[key] += each
                if count is not None:
                    count[key] += 1


def compute(con, collected=None) -> tuple[dict[tuple[int, int], float], dict, dict, dict]:
    """-> (strength, places, threads, relation) per pair (a < b), every pair, before pruning.
    `collected` is what `circles.collect` gave, when the caller already has it."""
    from . import circles

    groups, threads = collected or circles.collect(con)
    circles.weigh(groups, threads, circles.THREAD_WEIGHT)
    raw: defaultdict[tuple[int, int], float] = defaultdict(float)
    places: defaultdict[tuple[int, int], int] = defaultdict(int)
    for g in groups:
        n = len(g["members"])
        if n > MAX_GROUP or g.get("factor", 1.0) < circles.MIN_FACTOR:
            continue
        _spread(raw, sorted(g["members"]), _place_unit(g["kind"], n, g.get("factor", 1.0)), g["ref"], places)
    n_threads: defaultdict[tuple[int, int], int] = defaultdict(int)
    for people in threads:
        _spread(raw, people, THREAD_UNIT, "", n_threads)
    relation: dict[tuple[int, int], str] = {}
    excluded = circles._excluded(con)
    if _has(con, "people"):
        from . import relations

        me = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
        family: set[int] = set()
        try:
            found = relations.edges(con)
        except Exception:   # relations never built, or an older table: ties without them
            found = []
        for a, b, kind, p, weight in found:
            if a in me or b in me:
                other = b if a in me else a
                if kind in ("conjuge", "familia") and p >= 0.9 and other not in excluded:
                    family.add(other)
                continue
            if a in excluded or b in excluded:
                continue
            key = (a, b) if a < b else (b, a)
            raw[key] += RELATION_UNIT * weight
            relation[key] = kind
        for a, b in itertools.combinations(sorted(family), 2):
            raw[(a, b)] += FAMILY_UNIT
    strength = {k: math.log1p(v) for k, v in raw.items() if k[0] not in excluded and k[1] not in excluded}
    return strength, places, n_threads, relation


def prune(strength: dict[tuple[int, int], float]) -> dict[tuple[int, int], float]:
    """The ties worth keeping: each person's TOP_PER_PERSON strongest above MIN_TIE."""
    by_person: defaultdict[int, list] = defaultdict(list)
    for (a, b), w in strength.items():
        if w >= MIN_TIE:
            by_person[a].append((w, b))
            by_person[b].append((w, a))
    keep: set[tuple[int, int]] = set()
    for a, items in by_person.items():
        for w, b in heapq.nlargest(TOP_PER_PERSON, items):
            keep.add((a, b) if a < b else (b, a))
    return {k: strength[k] for k in keep}


def build(con, computed=None) -> dict:
    """Recompute the ties and write the strongest (`ties`). -> counts. `computed` is what
    `compute` gave, when the caller already has it."""
    started = time.monotonic()
    strength, places, threads, relation = computed or compute(con)
    kept = prune(strength)
    db.reset(con, ("ties",), SCHEMA)
    con.executemany("INSERT INTO ties VALUES (?, ?, ?, ?, ?, ?)",
                    [(a, b, round(w, 4), places.get((a, b), 0), threads.get((a, b), 0), relation.get((a, b)))
                     for (a, b), w in kept.items()])
    db.set_meta(con, "ties_built_at", int(time.time()))
    con.commit()
    people = {p for k in kept for p in k}
    return {"pairs": len(strength), "kept": len(kept), "people": len(people),
            "seconds": round(time.monotonic() - started, 1)}


# --- what the screens read -----------------------------------------------------------------


def built(con) -> bool:
    return _has(con, "ties")


def _closeness(con) -> dict[int, tuple[float, float]]:
    if not _has(con, "closeness"):
        return {}
    return {pid: (t or 0.0, p or 0.0) for pid, t, p in con.execute("SELECT person_id, today, peak FROM closeness")}


def _people(con, ids) -> dict[int, tuple[str, str]]:
    return {pid: (uid, name or "") for pid, uid, name in con.execute(
        "SELECT id, uid, name FROM people WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(ids)),))}


def _pid(con, uid: str) -> int | None:
    row = con.execute("SELECT id FROM people WHERE uid = ?", (uid,)).fetchone()
    return row[0] if row else None


def _near(today, peak) -> float:
    """How close someone is to the owner, as every list ranks people: today, or 0.6 × the peak."""
    return max(today or 0.0, 0.6 * (peak or 0.0))


# --- the owner next to a person's other ties -----------------------------------------------
#
# A tie between two people (w) and a person's closeness to the owner (0-100) are different
# measures: the owner sees his own messages with someone, but only the shared places of two
# other people. So they are compared by position, not by number. A person who is closer to
# the owner than q of the tied people has, as their tie to him, the strength at the same
# position q among the strongest tie of each person. Ranked with the person's own ties, that
# tells "for this person you come 3rd": the ones above are more tied to them than the owner.
# Each person's strongest tie (not every tie) is the scale on purpose: it is the owner's tie
# that is compared, and he is the tie everyone in his archive has, so he is measured against
# the best of each, never against the many weak ones.

_SCALE: tuple | None = None   # (what it was made from, the rulers), replaced whole: several screens read it at once


def _scale(con) -> dict:
    """The two rulers of the comparison, read once per build of ties and closeness: `near`,
    the closeness to the owner of everyone with a tie (sorted); `best`, each one's strongest
    tie (sorted); `all`, every tie (sorted); `weights`, each person's ties strongest first;
    `partner`, who holds each one's strongest tie; `close`, each one's closeness."""
    global _SCALE
    path = con.execute("PRAGMA database_list").fetchone()[2]
    stamp = con.execute("SELECT COUNT(*), TOTAL(today), TOTAL(peak) FROM closeness").fetchone() \
        if _has(con, "closeness") else None
    key = (path, db.get_meta(con, "ties_built_at"), con.execute("SELECT COUNT(*), TOTAL(w) FROM ties").fetchone(), stamp)
    if (kept := _SCALE) and kept[0] == key:
        return kept[1]
    by: defaultdict[int, list] = defaultdict(list)
    for a, b, w in con.execute("SELECT a, b, w FROM ties"):
        by[a].append((w, b))
        by[b].append((w, a))
    for items in by.values():
        items.sort(key=lambda x: (-x[0], x[1]))
    close = {pid: _near(t, p) for pid, (t, p) in _closeness(con).items()}
    value = {"weights": {p: [w for w, _ in items] for p, items in by.items()},
             "partner": {p: items[0][1] for p, items in by.items()},
             "best": sorted(items[0][0] for items in by.values()),
             "all": sorted(r[0] for r in con.execute("SELECT w FROM ties")),
             "near": sorted(close.get(p, 0.0) for p in by),
             "close": close}
    _SCALE = (key, value)
    return value


def _share_below(values: list[float], x: float) -> float:
    """0-1: the share of `values` (sorted) below x, the equal ones counted half."""
    if not values:
        return 0.0
    lo, hi = bisect.bisect_left(values, x), bisect.bisect_right(values, x)
    return (lo + (hi - lo) / 2) / len(values)


def _value_at(values: list[float], share: float) -> float:
    return values[min(len(values) - 1, max(0, int(share * len(values))))] if values else 0.0


def tie_share(con, w: float, scale: dict | None = None) -> float:
    """0-1: the share of all ties weaker than `w`: how a tie reads in words on the screens."""
    return round(_share_below((scale or _scale(con))["all"], w), 3)


def versus_owner(con, pid: int, scale: dict | None = None) -> dict | None:
    """Where the owner stands among a person's ties (see the note above `_SCALE`):
    {rank (1 = the owner is their strongest tie), more_tied (someone comes before him),
    owner_w (his tie on the scale of ties), above (how many of their ties come before him),
    near_share (the share of tied people less close to the owner), tie_share (the share of
    people whose strongest tie is weaker than this person's), partner (people.id holding
    their strongest tie)}. None when the person has no tie."""
    s = scale or _scale(con)
    weights = s["weights"].get(pid)
    if not weights:
        return None
    near_share = _share_below(s["near"], s["close"].get(pid, 0.0))
    owner_w = _value_at(s["best"], near_share)
    above = sum(1 for w in weights if w > owner_w)
    return {"rank": above + 1, "more_tied": above > 0, "owner_w": owner_w, "above": above,
            "near_share": round(near_share, 3), "tie_share": round(_share_below(s["best"], weights[0]), 3),
            "partner": s["partner"][pid]}


def neighbours(con, uid: str, limit: int = 15) -> dict | None:
    """A person's strongest ties, each with what they share, next to how close each is to the
    owner today; the person's own closeness; and where the owner stands among their ties
    (`owner`, see versus_owner; each tie's `above_owner` says it comes before him). None if no
    such person."""
    pid = _pid(con, uid)
    if pid is None:
        return None
    rows = con.execute(
        "SELECT CASE WHEN a = ? THEN b ELSE a END, w, places, threads, relation FROM ties"
        " WHERE a = ? OR b = ? ORDER BY w DESC LIMIT ?", (pid, pid, pid, limit)).fetchall() if built(con) else []
    close = _closeness(con)
    scale = _scale(con) if rows else None
    versus = versus_owner(con, pid, scale) if rows else None
    names = _people(con, [r[0] for r in rows] + [pid])
    today, peak = close.get(pid, (None, None))
    owner = None
    if versus:
        owner = {k: versus[k] for k in ("rank", "more_tied", "above", "near_share", "tie_share")}
        owner["owner_w"] = round(versus["owner_w"], 3)
    return {"uid": uid, "name": names.get(pid, ("", ""))[1], "today": today, "peak": peak,
            "n_ties": con.execute("SELECT COUNT(*) FROM ties WHERE a = ? OR b = ?", (pid, pid)).fetchone()[0]
            if built(con) else 0,
            "owner": owner,
            "ties": [{"uid": names[o][0], "name": names[o][1], "w": round(w, 3), "share": tie_share(con, w, scale),
                      "places": places, "threads": threads, "relation": rel, "today": close.get(o, (None, None))[0],
                      "above_owner": bool(versus and w > versus["owner_w"])}
                     for o, w, places, threads, rel in rows if o in names]}


def _adjacency(con, ids: set[int] | None = None) -> dict[int, dict[int, float]]:
    adj: defaultdict[int, dict[int, float]] = defaultdict(dict)
    for a, b, w in con.execute("SELECT a, b, w FROM ties"):
        if ids is None or (a in ids and b in ids):
            adj[a][b] = w
            adj[b][a] = w
    return adj


def path(con, uid_a: str, uid_b: str, max_steps: int = 6) -> dict | None:
    """How two people are tied: the direct tie if any, else the strongest chain of ties
    (Dijkstra on cost 1/w: a chain of strong ties is short). None if either is unknown."""
    a, b = _pid(con, uid_a), _pid(con, uid_b)
    if a is None or b is None or not built(con):
        return None
    if a == b:
        return {"found": False, "direct": None, "chain": [], "links": []}
    adj = _adjacency(con)
    best = {a: 0.0}
    prev: dict[int, int] = {}
    steps = {a: 0}
    heap = [(0.0, a)]
    while heap:
        cost, x = heapq.heappop(heap)
        if x == b:
            break
        if cost > best.get(x, math.inf) or steps[x] >= max_steps:
            continue
        for y, w in adj.get(x, {}).items():
            c = cost + 1.0 / w
            if c < best.get(y, math.inf):
                best[y], prev[y], steps[y] = c, x, steps[x] + 1
                heapq.heappush(heap, (c, y))
    if b not in best:
        return {"found": False, "direct": None, "chain": [], "links": []}
    chain = [b]
    while chain[-1] != a:
        chain.append(prev[chain[-1]])
    chain.reverse()
    names = _people(con, chain)
    close = _closeness(con)
    scale = _scale(con)
    return {"found": True, "direct": _link(con, a, b, scale),
            "chain": [{"uid": names[p][0], "name": names[p][1], "today": close.get(p, (None, None))[0]} for p in chain],
            "links": [_link(con, x, y, scale) for x, y in zip(chain, chain[1:])]}


def _link(con, x: int, y: int, scale: dict) -> dict | None:
    """The tie of two people as kept: {w, places, threads, relation}, or None."""
    row = con.execute("SELECT w, places, threads, relation FROM ties WHERE a = ? AND b = ?",
                      (min(x, y), max(x, y))).fetchone()
    if row is None:
        return None
    return {"w": round(row[0], 3), "share": tie_share(con, row[0], scale), "places": row[1], "threads": row[2],
            "relation": row[3]}


def graph(con, circle_key: str | None = None, uid: str | None = None, limit: int = 150) -> dict:
    """Nodes and ties to draw. With a circle: its members. With a person: them, their strongest
    ties and the ties among those. Else the `limit` people closest to the owner (today, or at
    their peak). Each node carries its closeness to the owner, so the screen can show who is
    more tied to someone else than to the owner."""
    if not built(con):
        return {"built": False, "nodes": [], "edges": []}
    close = _closeness(con)
    if circle_key:
        ids = {r[0] for r in con.execute(
            "SELECT p.id FROM circle_members m JOIN circles c ON c.id = m.circle_id JOIN people p ON p.uid = m.uid"
            " WHERE c.key = ? AND m.core = 1", (circle_key,))} if _has(con, "circles") else set()
    elif uid:
        pid = _pid(con, uid)
        ids = {pid} if pid is not None else set()
        if pid is not None:
            ids |= {r[0] for r in con.execute(
                "SELECT CASE WHEN a = ? THEN b ELSE a END FROM ties WHERE a = ? OR b = ? ORDER BY w DESC LIMIT ?",
                (pid, pid, pid, limit - 1))}
    else:
        tied = {r[0] for r in con.execute("SELECT a FROM ties UNION SELECT b FROM ties")}
        ids = set(sorted(tied, key=lambda p: -max(close.get(p, (0, 0))[0], 0.6 * close.get(p, (0, 0))[1]))[:limit])
    ids = set(sorted(ids, key=lambda p: -max(close.get(p, (0, 0))[0], 0.6 * close.get(p, (0, 0))[1]))[:max(limit, 1)])
    adj = _adjacency(con, ids)
    names = _people(con, ids)
    circle_of: dict[int, str] = {}
    if _has(con, "circles"):
        for pid, key in con.execute(
                "SELECT p.id, c.key FROM circle_members m JOIN circles c ON c.id = m.circle_id JOIN people p ON p.uid = m.uid"
                " WHERE m.core = 1 AND c.parent_key IS NULL AND p.id IN (SELECT value FROM json_each(?))"
                " ORDER BY m.weight", (json.dumps(sorted(ids)),)):
            circle_of[pid] = key   # the strongest last: it wins
    edges = sorted({(min(a, b), max(a, b), w) for a, near in adj.items() for b, w in near.items()},
                   key=lambda e: (-e[2], e[0], e[1]))
    scale = _scale(con)
    nodes = []
    for p in sorted(ids, key=lambda p: (-_near(*close.get(p, (0, 0))), p)):
        if p not in names:
            continue
        versus = versus_owner(con, p, scale)
        nodes.append({"uid": names[p][0], "name": names[p][1], "today": close.get(p, (None, None))[0],
                      "peak": close.get(p, (None, None))[1], "circle": circle_of.get(p),
                      "strength": round(sum(adj.get(p, {}).values()), 3),
                      "rank": versus["rank"] if versus else None, "more_tied": bool(versus and versus["more_tied"])})
    return {"built": True, "nodes": nodes,
            "edges": [{"a": names[a][0], "b": names[b][0], "w": round(w, 3)} for a, b, w in edges
                      if a in names and b in names]}
