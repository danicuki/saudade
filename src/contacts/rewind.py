"""Rewind: the owner's life in people, year by year, and today's date in earlier years.

Read-only. The counting reads the interaction stream (`interactions`, `interaction_years`) and
the ranking (`closeness`): SQL in, person ids and numbers out. Two things read more: each
"on this day" row carries one line of that day's conversation (`words`: the first chat text or
the mail subject), and who may be named comes from the same exclusion rule as campaigns
(`hidden`). The web module (`web/rewind_api.py`) turns the ids into what the page shows.
Nothing here calls a model, leaves the machine, or logs or prints a name or a message.

**Who counts.** Only people in the ranking (a `closeness` row): two-way, never the owner,
never an organisation, a list or a one-sided sender. Group chats are not in the stream.

**Who is named** (`hidden`). People the owner left out (do not contact; blocked or muted and
former partners, each by its own setting) count in every number but are named only when the
setting `rewind_show_kept_out` is on, and never under "missed" or "traditions", which read as
suggestions. Someone the owner called a company is never named.

**Time.** Years are UTC years, as `interactions.day`, the dossier and Messages. "On this day"
follows the owner's clock: one fixed offset (`tz`, minutes east of UTC) for every year.
Traditions are counted on UTC days: their week-wide window absorbs the offset.
"""

from __future__ import annotations

import calendar
import json
import math
import re
import time
from datetime import date, datetime, timedelta, timezone

from . import interactions, settings

SPAN_MIN_PEOPLE = 3            # the story starts at the first year with this many people
TOP_PEOPLE = 10                # the people of a year
LIST_CAP = 8                   # arrivals, reunions and missed people listed
REUNION_GAP = 730 * 86400      # two years of silence make a reunion
MISSED_YEARS = 3               # missed = present in the years before...
MISSED_MIN_DAYS = 6            # ...on at least this many days in all
NEW_MIN_DAYS = 3               # an arrival is listed when it mattered: this many days that year...
NEW_MIN_YEARS = 3              # ...or this many years with contact
STREAK_MIN_DAYS = 3
ERA_LANES = 12
ERA_TOP = 3                    # the first places of a year that make an era
TODAY_PER_YEAR = 3
TRADITION_HALF_WINDOW = 3      # days on each side of the date
TRADITION_MIN_SEASONS = 3
TRADITION_CHANCE = 0.002       # how likely their days around the date may be by chance alone
TRADITION_RECENT_YEARS = 5
TRADITION_CAP = 6
WORDS_MAX = 140

CANDIDATES = 40                # how far down a list we look for people who may be named
ERA_CANDIDATES = TODAY_CANDIDATES = 8
PREV_RANKS = 100               # places of the year before that a movement can be measured from
LEAP_YEAR, COMMON_YEAR = 2000, 2001   # any leap year and any common year, to walk month-days
YEAR_SECONDS = 365 * 86400     # as REUNION_GAP counts them: 730 days of silence are two years

# The people gate: every statement joins the ranking. For scans of the stream the order is
# pinned (CROSS JOIN): each ranked person's slice of the year, by (person_id, ts).
RANKED = "JOIN closeness c ON c.person_id = y.person_id"
IN_YEAR = ("FROM closeness c CROSS JOIN interactions i ON i.person_id = c.person_id"
           " WHERE i.ts >= :t0 AND i.ts < :t1")

YEARS_SQL = """
WITH RECURSIVE known(year) AS (
    SELECT MIN(year) FROM interaction_years
    UNION ALL
    SELECT (SELECT MIN(year) FROM interaction_years WHERE year > known.year) FROM known WHERE known.year IS NOT NULL)
SELECT year FROM known WHERE year IS NOT NULL
"""
SOME_PEOPLE_SQL = f"SELECT COUNT(*) FROM (SELECT 1 FROM interaction_years y {RANKED} WHERE y.year = ? LIMIT ?)"

STRIP_SQL = f"""
WITH seen AS (
    SELECT y.person_id, y.year, y.n_in, y.n_out, y.n_calls, y.first_ts,
           LAG(y.last_ts) OVER (PARTITION BY y.person_id ORDER BY y.year) AS prev_last
    FROM interaction_years y {RANKED})
SELECT year, COUNT(*), SUM(prev_last IS NULL), COALESCE(SUM(first_ts - prev_last >= :gap), 0),
       SUM(n_in), SUM(n_out), SUM(n_calls)
FROM seen GROUP BY year ORDER BY year
"""
TOTALS_SQL = f"SELECT COUNT(*), SUM(y.n_in), SUM(y.n_out), SUM(y.n_calls) FROM interaction_years y {RANKED} WHERE y.year = ?"
DAYS_SQL = f"SELECT substr(i.day, 6), COUNT(DISTINCT i.person_id), COUNT(*) {IN_YEAR} GROUP BY i.day ORDER BY i.day"
CHANNELS_SQL = f"""
SELECT CASE WHEN i.kind = 'call' THEN 'calls' ELSE i.channel END, COUNT(*) {IN_YEAR} GROUP BY 1 ORDER BY 2 DESC, 1
"""
# Days in a row: within one person, a day minus its position is the same for a run of days.
# Each person's longest run, the longest first: one person never fills the list alone.
STREAK_SQL = f"""
WITH d AS (SELECT DISTINCT i.person_id, i.day {IN_YEAR}),
     g AS (SELECT person_id, day,
                  julianday(day) - ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY day) AS island FROM d),
     runs AS (SELECT person_id, MIN(day) AS from_day, MAX(day) AS to_day, COUNT(*) AS len FROM g
              GROUP BY person_id, island),
     best AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY len DESC, from_day) AS k FROM runs)
SELECT person_id, from_day, to_day, len FROM best WHERE k = 1 ORDER BY len DESC, from_day, person_id LIMIT :top
"""
# The most present people of a year, by days with contact. A year whose sent mail is missing
# still has its people: one direction is enough. On equal days, those who talked both ways that
# year come first, then the most messages. `n` leaves calls out; `n_calls` carries them.
PEOPLE_SQL = f"""
SELECT y.person_id, y.days, y.n_in + y.n_out AS n, y.n_calls FROM interaction_years y {RANKED}
WHERE y.year = :year ORDER BY y.days DESC, (y.n_in > 0 AND y.n_out > 0) DESC, n DESC, y.person_id LIMIT :top
"""
NEW_SQL = f"""
SELECT y.person_id, y.days, y.first_ts,
       (SELECT COUNT(*) FROM interaction_years a WHERE a.person_id = y.person_id),
       (SELECT SUM(a.days) FROM interaction_years a WHERE a.person_id = y.person_id),
       (SELECT MAX(a.year) FROM interaction_years a WHERE a.person_id = y.person_id)
FROM interaction_years y {RANKED}
WHERE y.year = :year
  AND NOT EXISTS (SELECT 1 FROM interaction_years o WHERE o.person_id = y.person_id AND o.year < y.year)
"""
BACK_SQL = f"""
SELECT person_id, days, first_ts, silence FROM (
    SELECT y.person_id, y.days, y.first_ts,
           y.first_ts - (SELECT MAX(o.last_ts) FROM interaction_years o
                         WHERE o.person_id = y.person_id AND o.year < y.year) AS silence
    FROM interaction_years y {RANKED} WHERE y.year = :year)
WHERE silence >= :gap ORDER BY days DESC, first_ts, person_id
"""
MISSED_SQL = """
SELECT v.person_id, SUM(v.days) AS days_before, MAX(v.last_ts)
FROM interaction_years v JOIN closeness c ON c.person_id = v.person_id
WHERE v.year BETWEEN :year - :back AND :year - 1
GROUP BY v.person_id
HAVING SUM(v.days) >= :min_days AND SUM(v.n_in) > 0 AND SUM(v.n_out) > 0
   AND NOT EXISTS (SELECT 1 FROM interaction_years x WHERE x.person_id = v.person_id AND x.year = :year)
ORDER BY days_before DESC, v.person_id
"""
FIRST_ROW_SQL = "SELECT thread_ref, ts FROM interactions WHERE person_id = ? AND ts >= ? ORDER BY ts LIMIT 1"

# A date in every year: the index gives the UTC month-days around it, the owner's clock decides.
# Messages only, as `interaction_years` counts them: a thread with nothing but calls that day
# is left out.
TODAY_SQL = """
SELECT CAST(strftime('%Y', i.ts + :shift, 'unixepoch') AS INTEGER) AS year, i.person_id, i.thread_ref, i.channel,
       SUM(i.kind != 'call'), SUM(i.direction = 'in' AND i.kind != 'call'),
       SUM(i.direction = 'out' AND i.kind != 'call'), MIN(i.ts)
FROM interactions i INDEXED BY idx_interactions_md
CROSS JOIN closeness c ON c.person_id = i.person_id
WHERE substr(i.day, 6) IN ({near}) AND strftime('%m-%d', i.ts + :shift, 'unixepoch') IN ({wanted}) AND i.ts < :before
GROUP BY 1, 2, 3 HAVING SUM(i.kind != 'call') > 0
"""
# A season is the window around the date in one year; a window that crosses the end of a year
# takes the year of its January. The statement keeps who wrote around the date in enough earlier
# seasons, with the days they did (`hits`) and all their days with contact (`total_days`);
# `_by_chance` then drops those whose days around the date chance alone would explain: someone
# in touch every week has no tradition here.
TRADITIONS_SQL = """
SELECT i.person_id,
       COUNT(DISTINCT CAST(substr(i.day, 1, 4) AS INTEGER) + (:wraps AND substr(i.day, 6, 2) = '12')) AS seasons,
       COUNT(DISTINCT i.day) AS hits, MIN(i.day), MAX(i.ts),
       (SELECT SUM(y.days) FROM interaction_years y WHERE y.person_id = i.person_id) AS total_days
FROM interactions i INDEXED BY idx_interactions_md
CROSS JOIN closeness c ON c.person_id = i.person_id
WHERE substr(i.day, 6) IN ({window}) AND i.direction = 'in' AND i.ts < :before
GROUP BY i.person_id
HAVING seasons >= :min_seasons
"""


# ---------------------------------------------------------------- small helpers


def _has(con, *tables: str) -> bool:
    found = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
    return all(table in found for table in tables)


def _clock(now: int | None) -> int:
    return int(time.time()) if now is None else int(now)


def _epoch(day: date) -> int:
    return calendar.timegm(day.timetuple())


def _day(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def _ids(pids) -> str:
    return json.dumps(sorted(set(pids)))


def _listed(prefix: str, values) -> tuple[str, dict]:
    """An IN list of named parameters and their values: (':p0, :p1', {'p0': ..., 'p1': ...})."""
    return (", ".join(f":{prefix}{k}" for k in range(len(values))),
            {f"{prefix}{k}": value for k, value in enumerate(values)})


def _month_days(days, around: int = 0) -> list[str]:
    """The month-days (MM-DD) of `days`, with those up to `around` days away."""
    return sorted({(day + timedelta(days=k)).strftime("%m-%d") for day in days for k in range(-around, around + 1)})


def empty_life() -> dict:
    return {"span": None, "shows_kept_out": False, "years": [], "eras": {"max_days": 0, "lanes": []}}


def empty_year(year: int) -> dict:
    return {
        "year": year, "empty": True, "partial": False, "prev": None, "next": None,
        "totals": {"people": 0, "people_prev": 0, "days": 0, "days_total": 0, "n_in": 0, "n_out": 0, "calls": 0},
        "channels": [], "days": [], "records": {"busiest": None, "streak": None},
        "people": [], "new": [], "new_total": 0, "back": [], "back_total": 0, "missed": [], "missed_total": 0,
    }


def empty_today(day: date, tz: int = 0) -> dict:
    return {"day": day.isoformat(), "tz": tz, "total_years": 0, "total_people": 0, "years": [], "traditions": []}


# ---------------------------------------------------------------- who, and since when


def ready(con) -> bool:
    """True when there are people and a ranking to read; the stream is then made current."""
    if not _has(con, "people", "closeness", "person_identities"):
        return False
    interactions.ensure(con)
    return True


def span(con, now: int) -> tuple[int, int, int] | None:
    """(first, last, current) years of the story: it starts at the first year with at least
    `SPAN_MIN_PEOPLE` people (else the first with anyone) and stops at the last year with
    someone, never after the current UTC year. None when nobody is there."""
    current = datetime.fromtimestamp(now, timezone.utc).year
    years = [r[0] for r in con.execute(YEARS_SQL) if r[0] <= current]

    def people(year: int, most: int) -> int:
        return con.execute(SOME_PEOPLE_SQL, (year, most)).fetchone()[0]

    last = next((y for y in reversed(years) if people(y, 1)), None)
    if last is None:
        return None
    first = anyone = None
    for y in years:
        n = people(y, SPAN_MIN_PEOPLE)
        if n and anyone is None:
            anyone = y
        if n >= SPAN_MIN_PEOPLE:
            first = y
            break
    return (first if first is not None else anyone, last, current)


def _codes(con, pids) -> dict[int, str]:
    """Why each of these people is left out of contact, for those who are (campaigns' one rule)."""
    pids = set(pids)
    if not pids:
        return {}
    from . import campaigns

    return {pid: code for pid, (code, _) in campaigns.excluded_people_codes(con, only=pids).items()}


def _unnamed(codes: dict[int, str], *, suggestion: bool) -> set[int]:
    if suggestion or not settings.get("rewind_show_kept_out"):
        return set(codes)
    return {pid for pid, code in codes.items() if code == "not_person"}


def hidden(con, pids, *, suggestion: bool) -> set[int]:
    """Of these people, who must not be named. `suggestion` (missed people, traditions): anyone
    the owner left out, always. Otherwise (the history of a year): someone called a company,
    always; the others left out, unless the setting `rewind_show_kept_out` is on."""
    return _unnamed(_codes(con, pids), suggestion=suggestion)


# ---------------------------------------------------------------- the whole life


def life(con, *, now: int | None = None) -> dict:
    """One row per year of the span (people, new, back, messages, calls) and the era lanes."""
    out = empty_life()
    out["shows_kept_out"] = bool(settings.get("rewind_show_kept_out"))
    found = span(con, _clock(now))
    if found is None:
        return out
    first, last, current = found
    by_year = {row[0]: row[1:] for row in con.execute(STRIP_SQL, {"gap": REUNION_GAP})}
    out["span"] = {"first": first, "last": last, "current": current}
    for year_ in range(first, last + 1):
        people, new, back, n_in, n_out, calls = by_year.get(year_, (0, 0, 0, 0, 0, 0))
        out["years"].append({"year": year_, "people": people, "new": new, "back": back,
                             "n_in": n_in, "n_out": n_out, "calls": calls})
    out["eras"] = _eras(con, first, last)
    return out


def _eras(con, first: int, last: int) -> dict:
    """The people who held one of the first places of a year most often (places as in the
    people of a year: by days with contact), each with all their years, in the order of their
    time."""
    none = {"max_days": 0, "lanes": []}
    if last - first + 1 < 3:
        return none
    best = {year_: [r[0] for r in con.execute(PEOPLE_SQL, {"year": year_, "top": ERA_CANDIDATES})]
            for year_ in range(first, last + 1)}
    unnamed = hidden(con, {pid for pids in best.values() for pid in pids}, suggestion=False)
    place: dict[tuple[int, int], int] = {}
    for year_, pids in best.items():
        for k, pid in enumerate([pid for pid in pids if pid not in unnamed][:ERA_TOP], 1):
            place[(pid, year_)] = k
    people = {pid for pid, _ in place}
    if len(people) < 2:
        return none
    days: dict[int, dict[int, int]] = {pid: {} for pid in people}
    for pid, year_, n in con.execute(
            "SELECT person_id, year, days FROM interaction_years WHERE person_id IN (SELECT value FROM json_each(?))"
            " AND year BETWEEN ? AND ?", (_ids(people), first, last)):
        days[pid][year_] = n

    def weight(pid: int) -> tuple:
        top = [y for y in days[pid] if (pid, y) in place]
        return (-len(top), -sum(days[pid][y] for y in top), pid)

    lanes = []
    for pid in sorted(people, key=weight)[:ERA_LANES]:
        top = sorted(y for y in days[pid] if (pid, y) in place)
        total = sum(days[pid].values())
        lanes.append({
            "pid": pid, "from": top[0], "to": top[-1],
            "first_years": sum(1 for y in top if place[(pid, y)] == 1),
            "mid_year": round(sum(y * n for y, n in days[pid].items()) / total, 1),
            "years": [{"year": y, "days": n, "rank": place.get((pid, y))} for y, n in sorted(days[pid].items())],
        })
    lanes.sort(key=lambda lane: (lane["mid_year"], lane["from"], lane["pid"]))
    return {"max_days": max(y["days"] for lane in lanes for y in lane["years"]), "lanes": lanes}


# ---------------------------------------------------------------- one year


def year(con, year: int, *, now: int | None = None) -> dict:
    """The numbers of one UTC year, its day grid and records, its people, who arrived, who came
    back after a long silence and who was missed. Rows carry `pid` (and `ref`, a stream thread)."""
    now_ts = _clock(now)
    out = empty_year(year)
    found = span(con, now_ts)
    if found is None:
        return out
    first, last, current = found
    out["prev"] = min(year - 1, last) if year > first else None
    out["next"] = max(year + 1, first) if year < last else None
    if not first <= year <= last:
        return out
    t0, t1 = _epoch(date(year, 1, 1)), _epoch(date(year + 1, 1, 1))
    bounds = {"t0": t0, "t1": t1}
    people, n_in, n_out, calls = con.execute(TOTALS_SQL, (year,)).fetchone()
    if not people:
        return out
    days = [list(row) for row in con.execute(DAYS_SQL, bounds)]
    partial = year == current
    out.update(empty=False, partial=partial, days=days,
               channels=[{"channel": channel, "n": n} for channel, n in con.execute(CHANNELS_SQL, bounds)])
    out["totals"] = {
        "people": people, "people_prev": con.execute(TOTALS_SQL, (year - 1,)).fetchone()[0] if year > first else 0,
        "days": len(days),
        "days_total": datetime.fromtimestamp(now_ts, timezone.utc).timetuple().tm_yday if partial
        else 366 if calendar.isleap(year) else 365,
        "n_in": n_in, "n_out": n_out, "calls": calls,
    }
    if days:
        md, most, n = max(days, key=lambda d: (d[1], d[2]))    # the earliest of equal days: `max` keeps the first
        out["records"]["busiest"] = {"day": f"{year}-{md}", "people": most, "n": n}

    # Everyone who may be named, asked about once.
    ranked = con.execute(PEOPLE_SQL, {"year": year, "top": CANDIDATES}).fetchall()
    before = [r[0] for r in con.execute(PEOPLE_SQL, {"year": year - 1, "top": PREV_RANKS})]
    streaks = con.execute(STREAK_SQL, {**bounds, "top": CANDIDATES}).fetchall()
    arrived = con.execute(NEW_SQL, {"year": year}).fetchall()
    returned = con.execute(BACK_SQL, {"year": year, "gap": REUNION_GAP}).fetchall()
    missing = con.execute(MISSED_SQL, {"year": year, "back": MISSED_YEARS, "min_days": MISSED_MIN_DAYS}).fetchall()
    matter = sorted((r for r in arrived if r[1] >= NEW_MIN_DAYS or r[3] >= NEW_MIN_YEARS),
                    key=lambda r: (-r[4], r[2], r[0]))[:CANDIDATES]
    returned_top, missing_top = returned[:CANDIDATES], missing[:CANDIDATES]
    codes = _codes(con, {r[0] for r in ranked} | set(before) | {r[0] for r in streaks} | {r[0] for r in matter}
                   | {r[0] for r in returned_top} | {r[0] for r in missing_top})
    unnamed, never = _unnamed(codes, suggestion=False), _unnamed(codes, suggestion=True)

    for pid, from_day, to_day, length in streaks:
        if pid not in unnamed and length >= STREAK_MIN_DAYS:
            out["records"]["streak"] = {"pid": pid, "from": from_day, "to": to_day, "days": length}
            break
    out["people"] = _people_of_the_year(con, year, bounds, [r for r in ranked if r[0] not in unnamed][:TOP_PEOPLE],
                                        [pid for pid in before if pid not in unnamed])
    out["new_total"], out["back_total"], out["missed_total"] = len(arrived), len(returned), len(missing)
    for pid, n_days, first_ts, years_active, _, last_year in [r for r in matter if r[0] not in unnamed][:LIST_CAP]:
        ref, at = con.execute(FIRST_ROW_SQL, (pid, first_ts)).fetchone()
        out["new"].append({"pid": pid, "first_day": _day(first_ts), "days": n_days, "years_active": years_active,
                           "last_year": last_year, "ref": ref, "at": at})
    for pid, n_days, first_ts, silence in [r for r in returned_top if r[0] not in unnamed][:LIST_CAP]:
        ref, at = con.execute(FIRST_ROW_SQL, (pid, first_ts)).fetchone()
        out["back"].append({"pid": pid, "back_day": _day(first_ts), "silent_years": int(silence // YEAR_SECONDS),
                            "days": n_days, "ref": ref, "at": at})
    for pid, days_before, last_ts in [r for r in missing_top if r[0] not in never][:LIST_CAP]:
        back_year = con.execute("SELECT MIN(year) FROM interaction_years WHERE person_id = ? AND year > ? AND year <= ?",
                                (pid, year, last)).fetchone()[0]
        out["missed"].append({"pid": pid, "last_day": _day(last_ts), "days_before": days_before, "back_year": back_year})
    return out


def _people_of_the_year(con, year: int, bounds: dict, shown: list, before: list[int]) -> list[dict]:
    """The people most present in the year (the most days with contact first), each with the
    place they had the year before. `n` counts messages and `calls` calls: someone only phoned
    that year has `n` 0."""
    if not shown:
        return []
    ids = _ids(r[0] for r in shown)
    prev_rank = {pid: k for k, pid in enumerate(before, 1)}
    earlier = {pid: (first_year, last_year) for pid, first_year, last_year in con.execute(
        "SELECT person_id, MIN(year), MAX(year) FROM interaction_years"
        " WHERE person_id IN (SELECT value FROM json_each(?)) AND year < ? GROUP BY person_id", (ids, year))}
    channels: dict[int, list[str]] = {}
    for pid, channel, _ in con.execute(
            "SELECT i.person_id, i.channel, COUNT(*) FROM interactions i"
            " WHERE i.person_id IN (SELECT value FROM json_each(?)) AND i.ts >= ? AND i.ts < ?"
            " GROUP BY 1, 2 ORDER BY 1, 3 DESC, 2", (ids, bounds["t0"], bounds["t1"])):
        channels.setdefault(pid, []).append(channel)
    out = []
    for rank, (pid, n_days, n, n_calls) in enumerate(shown, 1):
        was = prev_rank.get(pid)
        if pid not in earlier:
            move, delta = "first", None
        elif earlier[pid][1] < year - 1:
            move, delta = "back", None
        elif was is None:            # there the year before, too far down to have a place
            move, delta = "up", None
        else:
            move, delta = ("up" if was > rank else "down" if was < rank else "same"), abs(was - rank)
        out.append({"pid": pid, "rank": rank, "prev_rank": was if move in ("up", "down", "same") else None,
                    "move": move, "delta": delta, "days": n_days, "n": n, "calls": n_calls,
                    "channels": channels.get(pid, [])})
    return out


# ---------------------------------------------------------------- this date in earlier years


def today(con, *, day: date | None = None, tz: int = 0, now: int | None = None) -> dict:
    """Who the owner talked with on this date in earlier years, and who usually writes around
    it. `day` is the owner's local date (default: the clock moved by `tz` minutes east of UTC)."""
    now_ts = _clock(now)
    shift = tz * 60
    if day is None:
        day = datetime.fromtimestamp(now_ts + shift, timezone.utc).date()
    out = empty_today(day, tz)
    found = span(con, now_ts)
    if found is None:
        return out
    first = found[0]

    def start(local: date) -> int:
        return _epoch(local) - shift

    # 29 February has no date of its own in a common year: 28 February takes it.
    wanted = [day.strftime("%m-%d")]
    if wanted == ["02-28"] and not calendar.isleap(day.year):
        wanted.append("02-29")
    near = set()
    for md in wanted:   # a local day touches the UTC day before or after it, in leap and common years alike
        month, dom = int(md[:2]), int(md[3:])
        near.update(_month_days([date(y, month, dom) for y in (LEAP_YEAR, COMMON_YEAR)
                                 if dom <= calendar.monthrange(y, month)[1]], around=1))
    near_sql, near_values = _listed("near", sorted(near))
    wanted_sql, wanted_values = _listed("wanted", wanted)
    by_year: dict[int, dict[int, dict]] = {}
    for year_, pid, ref, channel, n, n_in, n_out, at in con.execute(
            TODAY_SQL.format(near=near_sql, wanted=wanted_sql),
            {**near_values, **wanted_values, "shift": shift, "before": start(day)}):
        if not first <= year_ < day.year:
            continue
        seen = by_year.setdefault(year_, {}).setdefault(
            pid, {"pid": pid, "messages": 0, "n_in": 0, "n_out": 0, "most": 0, "began": at})
        seen["messages"] += n
        seen["n_in"] += n_in
        seen["n_out"] += n_out
        seen["began"] = min(seen["began"], at)
        if n > seen["most"] or (n == seen["most"] and at < seen["at"]):   # the busiest thread of the day
            seen.update(most=n, ref=ref, channel=channel, at=at)
    busiest = {year_: sorted(people.values(), key=lambda p: (-p["messages"], p["at"], p["pid"]))[:TODAY_CANDIDATES]
               for year_, people in by_year.items()}

    traditions = _traditions(con, day)
    codes = _codes(con, {p["pid"] for people in busiest.values() for p in people} | {r["pid"] for r in traditions})
    unnamed, never = _unnamed(codes, suggestion=False), _unnamed(codes, suggestion=True)

    listed = {year_: [p for p in people if p["pid"] not in unnamed][:TODAY_PER_YEAR]
              for year_, people in busiest.items()}
    began = dict(con.execute(
        "SELECT person_id, MIN(first_ts) FROM interaction_years WHERE person_id IN (SELECT value FROM json_each(?))"
        " GROUP BY person_id", (_ids(p["pid"] for people in listed.values() for p in people),)))
    out["total_years"] = len(by_year)
    out["total_people"] = len({pid for people in by_year.values() for pid in people})
    for year_ in sorted(listed):
        if not listed[year_]:
            continue        # nobody to name that year: it stays in the totals only
        people = []
        for p in listed[year_]:
            midnight = start(datetime.fromtimestamp(p["at"] + shift, timezone.utc).date())
            people.append({"pid": p["pid"], "channel": p["channel"], "messages": p["messages"], "n_in": p["n_in"],
                           "n_out": p["n_out"], "first": p["began"] == began.get(p["pid"]), "ref": p["ref"],
                           "at": p["at"], "words": words(con, p["ref"], midnight, midnight + 86400)})
        out["years"].append({"year": year_, "years_ago": day.year - year_,
                             "more": len(by_year[year_]) - len(people), "people": people})

    for row in [r for r in traditions if r["pid"] not in never][:TRADITION_CAP]:
        # This season's window, on the same UTC days the earlier seasons were counted on.
        row["this_year"] = con.execute(
            "SELECT 1 FROM interactions WHERE person_id = ? AND ts >= ? AND ts < ? LIMIT 1",
            (row["pid"], _epoch(day - timedelta(days=TRADITION_HALF_WINDOW)),
             _epoch(day + timedelta(days=TRADITION_HALF_WINDOW + 1)))).fetchone() is not None
        found_ref = con.execute("SELECT thread_ref FROM interactions WHERE person_id = ? AND ts = ? AND direction = 'in'"
                                " LIMIT 1", (row["pid"], row["at"])).fetchone()
        row["ref"] = found_ref[0] if found_ref else None
        out["traditions"].append(row)
    return out


def _chance(hits: int, total_days: int, width: int) -> float:
    """How likely at least `hits` days of contact fall inside `width` days of the year for
    someone with `total_days` days of contact in all, were those days spread evenly over the
    year (a Poisson tail)."""
    if hits <= 0:
        return 1.0
    mean = total_days * width / 365.25
    below = term = math.exp(-mean)
    for k in range(1, hits):
        term *= mean / k
        below += term
    return max(0.0, 1.0 - below)


def _traditions(con, day: date) -> list[dict]:
    """People who wrote around this date in several earlier years and not long ago, and whose
    days around it are too many to be chance (`TRADITION_CHANCE`), the most faithful first (up
    to `CANDIDATES`). The window, and where this season starts, are in UTC days: the window
    absorbs the owner's offset."""
    centre = date(LEAP_YEAR, day.month, day.day)
    window = _month_days([centre], around=TRADITION_HALF_WINDOW)
    wraps = int(window[0].startswith("01") and window[-1].startswith("12"))

    def season(iso_day: str) -> int:
        return int(iso_day[:4]) + (1 if wraps and iso_day[5:7] == "12" else 0)

    current = season(day.isoformat())
    window_sql, window_values = _listed("day", window)
    out = []
    for pid, seasons, hits, first_day, last_ts, total_days in con.execute(
            TRADITIONS_SQL.format(window=window_sql),
            {**window_values, "wraps": wraps, "before": _epoch(day - timedelta(days=TRADITION_HALF_WINDOW)),
             "min_seasons": TRADITION_MIN_SEASONS}):
        last_day = _day(last_ts)
        if current - season(last_day) > TRADITION_RECENT_YEARS:
            continue
        if _chance(hits, total_days or 0, len(window)) > TRADITION_CHANCE:
            continue
        out.append({"pid": pid, "seasons": seasons, "first_year": int(first_day[:4]),
                    "last_year": int(last_day[:4]), "this_year": False, "ref": None, "at": last_ts})
    out.sort(key=lambda r: (-r["seasons"], -r["last_year"], r["pid"]))
    return out[:CANDIDATES]


def words(con, ref: str | None, t0: int, t1: int) -> dict | None:
    """One line to remember a conversation by, from `t0` to `t1` -> {"text", "mine"}: in a
    chat, the first text the other person wrote (the owner's when only the owner wrote); in
    mail, the subject of the thread's first message. None when there is nothing to show."""
    text, mine = None, False
    if not ref:
        return None
    if ref.startswith("chat:") and ref[5:].isdigit():
        if not _has(con, "chat_messages"):
            return None
        # The first text with something to read: a text of line breaks or other blank characters
        # is not one, and SQL's TRIM only knows spaces.
        for found, from_me in con.execute(
                "SELECT text, from_me FROM chat_messages WHERE thread_id = ? AND ts >= ? AND ts < ? AND kind = 'text'"
                " AND TRIM(COALESCE(text, '')) != '' ORDER BY from_me, ts, id", (int(ref[5:]), t0, t1)):
            if found.split():
                text, mine = found, bool(from_me)
                break
    elif ref.startswith("email:") and ref[6:] and _has(con, "messages", "message_flags"):
        rest = ref[6:]
        sql = ("SELECT m.subject, f.from_me FROM messages m JOIN message_flags f ON f.message_id = m.id"
               " WHERE {which} AND m.ts >= ? AND m.ts < ? AND f.is_spam = 0 AND f.is_draft = 0 ORDER BY m.ts, m.id LIMIT 1")
        row = None
        if re.fullmatch(r"m\d+", rest):     # a message without a thread of its own
            row = con.execute(sql.format(which="m.id = ? AND COALESCE(m.gm_thrid, '') = ''"),
                              (int(rest[1:]), t0, t1)).fetchone()
        if row is None:
            row = con.execute(sql.format(which="m.gm_thrid = ?"), (rest, t0, t1)).fetchone()
        if row:
            text, mine = row[0], bool(row[1])
    line = " ".join((text or "").split())
    if not line:
        return None
    if len(line) > WORDS_MAX:
        line = line[:WORDS_MAX - 1].rstrip() + "…"
    return {"text": line, "mine": mine}
