"""How present each person is in the owner's life, today and at the peak.

Computed from the data alone, with no model. The unit is a "day of contact":
a day on which either side wrote or called, on any channel (including spoken
words from transcribed voice messages). Each day weighs by how much was said,
with diminishing returns (square root of the words) and a cap per message
(100 words by default), so a long message weighs no more than a medium one
and a single huge email cannot skew the score. Two-way conversation counts in
full (both sides on the same day, or the other side replying within a few
days); unanswered one-way days weigh less, and today's balance is measured on
recent contact rather than lifetime totals. Days fade with age, halving every
12 months by default (and faster after a long silence): what counts is the
relationship today, while the busiest two-year period is kept apart as "peak".
"""

from __future__ import annotations

import functools
import hashlib
import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator
from datetime import date, datetime, timezone

from . import db, i18n, interactions, mailfacts, settings
from .i18n import N_, NX_, t

PEAK_WINDOW_DAYS = 730
DAYS_PER_MONTH = 365.25 / 12
WORDS_FOR_FULL_DAY = 100     # a day with this many words weighs 1.0
MAX_DAY_WEIGHT = 2.0
CHARS_PER_WORD = 6
MIN_SHARE = 0.2              # share of the text the quieter side must have written for full weight
BROADCAST_CAP_CHARS = 1800   # about 300 words a message, when judging who only broadcasts
ONE_SIDED = 0.05             # below this share it is a broadcast, not a relationship: left out
CALL_CHARS = 180             # a call (no text) weighs as much as a short note
MEDIA_CHARS = 30             # a photo, untranscribed audio or sticker as a few words
# Messages both ways, by email or in a one-to-one chat (people aliased as p).
TWO_WAY = "((p.n_out >= 1 AND p.n_in_personal >= 1) OR (p.chat_in >= 1 AND p.chat_out >= 1))"


def message_cap_chars() -> int:
    """Maximum characters counted from a single message (setting, in words)."""
    return settings.get("closeness_message_cap_words") * CHARS_PER_WORD


def half_life_days() -> float:
    """Days after which a day of contact weighs half (setting, in months)."""
    return settings.get("closeness_half_life_months") * DAYS_PER_MONTH


def silence(gap_days: float) -> float:
    """What a silence of `gap_days` since the last contact leaves of today's score: nothing is
    lost up to `closeness_silence_after_months`, then it halves every `closeness_silence_half_months`."""
    after = settings.get("closeness_silence_after_months") * DAYS_PER_MONTH
    half = settings.get("closeness_silence_half_months") * DAYS_PER_MONTH
    return 0.5 ** ((gap_days - after) / half) if gap_days > after else 1.0


def steady() -> float:
    """The share of its days a relationship in full swing for the last two years keeps."""
    hl = half_life_days()
    return sum(0.5 ** (age / hl) for age in range(PEAK_WINDOW_DAYS)) / PEAK_WINDOW_DAYS


# Circles, on the closeness scale (0-100, relative to the most present person), shared by
# the map, the people list, the dossier and the home page. The defaults (20, 8, 12) put
# about 1% of a typical ranking in "close", 4% in "present" and 10% in "past"; each user may
# move them (settings closeness_close, closeness_present, closeness_past_peak), read live
# on every use (no restart needed).
CIRCLE_KEYS = ("proximos", "presentes", "distantes", "passado")
CIRCLE_LABEL: dict[str, str] = {
    "proximos": NX_("círculo", "próximos"),
    "presentes": NX_("círculo", "presentes"),
    "passado": NX_("círculo", "passado"),
    "distantes": NX_("círculo", "distantes"),
}
CIRCLE_HINT: dict[str, str] = {
    "proximos": N_("muito presentes hoje"),
    "presentes": N_("em contato regular"),
    "passado": N_("já foram próximos, hoje não"),
    "distantes": N_("contato leve, nunca muito próximo"),
}


def circle_label(code: str | None) -> str:
    """The circle's display name in the current language."""
    return i18n.label("circle", code)


def circle_hint(code: str | None) -> str:
    """The one-line explanation of a circle in the current language."""
    key = CIRCLE_HINT.get(code or "")
    return t(key) if key else ""


def thresholds() -> tuple[int, int, int]:
    """Current (close, present, past_peak) bands from settings; defaults if out of order."""
    close = settings.get("closeness_close")
    present = settings.get("closeness_present")
    past_peak = settings.get("closeness_past_peak")
    if present >= close:   # a hand-edited file out of order: the defaults
        close = settings.BY_KEY["closeness_close"].default
        present = settings.BY_KEY["closeness_present"].default
    return close, present, past_peak


def circles_sql() -> dict[str, str]:
    """SQL conditions over the closeness table aliased as c, from current settings."""
    close, present, past_peak = thresholds()
    return {
        "proximos": f"c.today >= {close}",
        "presentes": f"c.today >= {present} AND c.today < {close}",
        "distantes": f"c.today < {present} AND c.peak < {past_peak}",
        "passado": f"c.today < {present} AND c.peak >= {past_peak}",
    }


def circle(today: float | None, peak: float | None) -> str | None:
    if today is None:
        return None
    close, present, past_peak = thresholds()
    if today >= close:
        return "proximos"
    if today >= present:
        return "presentes"
    return "passado" if (peak or 0) >= past_peak else "distantes"


def __getattr__(name: str):
    """Live module attributes CLOSE, PRESENT, PAST_PEAK, CIRCLES and MESSAGE_CAP_CHARS, read from settings on every access."""
    if name == "CLOSE":
        return thresholds()[0]
    if name == "PRESENT":
        return thresholds()[1]
    if name == "PAST_PEAK":
        return thresholds()[2]
    if name == "CIRCLES":
        return circles_sql()
    if name == "MESSAGE_CAP_CHARS":
        return message_cap_chars()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def day_weight(chars: float) -> float:
    return min(MAX_DAY_WEIGHT, math.sqrt(chars / CHARS_PER_WORD / WORDS_FOR_FULL_DAY))


SCHEMA = """
DROP TABLE IF EXISTS closeness;
CREATE TABLE closeness (
    person_id INTEGER PRIMARY KEY,
    today REAL,            -- 0-100: days of contact, faded by age
    peak REAL,             -- 0-100: the best two years ever, on the same scale
    peak_from TEXT,        -- first month of that best window (YYYY-MM)
    peak_to TEXT,
    first_day TEXT,
    last_day TEXT,
    days INTEGER           -- days of contact in total
);
"""

def chars_sql(length: str, kind: str = "'text'", cap: int | None = None) -> str:
    """SQL for what one message adds to its day: its text, capped; messages without text still
    mean contact, so a call is worth a short note and media a few words. The ranking (`days_sql`)
    and the yearly series (`person_days`, from the interaction stream) count alike."""
    return (f"MIN({length}, {message_cap_chars() if cap is None else cap})"
            f" + CASE {kind} WHEN 'call' THEN {CALL_CHARS} WHEN 'text' THEN 0 ELSE {MEDIA_CHARS} END")


def days_sql(con) -> str:
    """(person_id, day, chars, from_me) for every message, on the pairs the interaction stream
    uses: an email once per person however many of their addresses it reached, and a
    one-to-one chat for the one person it is with (see interactions)."""
    return f"SELECT person_id, day, chars, from_me FROM ({_messages_sql(con)})"


def _messages_sql(con, after: int | None = None) -> str:
    """The rows of `days_sql` and, as `whole`, each text up to BROADCAST_CAP_CHARS. `after`: only
    messages dated later than this."""
    dated = "m.ts IS NOT NULL" if after is None else f"m.ts > {int(after)}"
    email = f"""
SELECT h.person_id, date(m.ts, 'unixepoch') AS day,
       {chars_sql("m.chars")} AS chars, f.from_me, {chars_sql("m.chars", cap=BROADCAST_CAP_CHARS)} AS whole
FROM ({interactions.EMAIL_HITS}) h
JOIN {mailfacts.lines(con)} m ON m.id = h.message_id
JOIN message_flags f ON f.message_id = h.message_id
WHERE {dated}
UNION ALL"""
    has_mail = all(_has(con, table) for table in ("messages", "message_addresses", "addresses", "message_flags"))
    chat_length, vt_join = interactions.voice_chars_sql(con, "m")
    return (email if has_mail else "") + f"""
SELECT pr.person_id, date(m.ts, 'unixepoch') AS day,
       {chars_sql(chat_length, "m.kind")} AS chars,
       m.from_me AS from_me, {chars_sql(chat_length, "m.kind", cap=BROADCAST_CAP_CHARS)} AS whole
FROM ({interactions.chat_pairs(con)}) pr
JOIN chat_messages m ON m.thread_id = pr.thread_id{vt_join}
WHERE {dated}
"""


def _stream_until(con) -> int | None:
    """The latest date the interaction stream holds, when it is of these people and messages;
    None when it is not (a changed mail removes `interactions_until`)."""
    until = db.get_meta(con, "interactions_until") if mailfacts.facts_ready(con) else None
    return int(until) if until and interactions.is_fresh(con) else None


def _day_sums(con):
    """(person_id, day, from_me, chars, whole), summed over the messages of each day, as
    `days_sql` gives them, and the sum of `whole`. Read from the interaction stream when it can
    be: it holds the same rows but for the broken dates in the future, added here. Only people
    with messages both ways: nobody else is ranked."""
    source = _messages_sql(con)
    if (until := _stream_until(con)) is not None:
        source = (f"SELECT person_id, day, {chars_sql('chars', 'kind')} AS chars, direction = 'out' AS from_me,"
                  f" {chars_sql('chars', 'kind', BROADCAST_CAP_CHARS)} AS whole FROM interactions")
        if any(con.execute(f"SELECT 1 FROM {table} WHERE ts > ? LIMIT 1", (until,)).fetchone()
               for table in ("messages", "chat_messages")):
            source += " UNION ALL " + _messages_sql(con, after=until)
    return con.execute(f"SELECT person_id, day, from_me, SUM(chars), SUM(whole) FROM ({source})"
                       f" WHERE day >= '1990-01-01' AND person_id IN (SELECT id FROM people p WHERE is_me = 0 AND {TWO_WAY})"
                       " GROUP BY 1, 2, 3")


def _stamp(con, today: date) -> str | None:
    """What the ranking stands on, in a few letters: messages, people, who is an organisation,
    preferences and the day. None when the stream is not of these messages."""
    if (until := _stream_until(con)) is None:
        return None
    from . import kinds

    rules = sorted(item for item in settings.values().items() if item[0].startswith("closeness_"))
    people = con.execute(f"SELECT id, is_me, name, {TWO_WAY} FROM people p ORDER BY id").fetchall()
    parts = (interactions.fingerprint(con), until, today.isoformat(), rules, people, sorted(kinds.decide_all(con).items()))
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def is_current(con, today: date | None = None) -> bool:
    """Would `build` store the ranking that is already there?"""
    stamp = _stamp(con, today or datetime.now(timezone.utc).date())
    return stamp is not None and _has(con, "closeness") and db.get_meta(con, "closeness_stamp") == stamp


def person_days(con, person_id: int) -> tuple[dict[int, list[int]], list[int]]:
    """({day ordinal: [their chars, owner's chars]}, [their chars, owner's chars]) for one person,
    from the interaction stream (the same pairs and the same count as `days_sql`, read by person
    in a few ms)."""
    by_day: defaultdict[int, list[int]] = defaultdict(lambda: [0, 0])
    written = [0, 0]
    for day, chars, from_me in con.execute(
        f"SELECT day, {chars_sql('chars', 'kind')}, direction = 'out' FROM interactions WHERE person_id = ?",
        (person_id,),
    ):
        if day and day >= "1990-01-01":
            side = 1 if from_me else 0
            by_day[date.fromisoformat(day).toordinal()][side] += chars
            written[side] += chars
    return dict(by_day), written


def _weights(by_day: dict[int, list[int]], until: int) -> tuple[list[int], list[float]]:
    """The days of contact up to `until` (an ordinal), in order, and the directional weight of each."""
    ordinals = sorted(o for o in by_day if o <= until)
    if not ordinals:
        return [], []
    reply_days = settings.get("closeness_reply_days")
    one_way_out = settings.get("closeness_one_way_out_pct") / 100
    one_way_in = settings.get("closeness_one_way_in_pct") / 100
    in_days = [o for o in ordinals if by_day[o][0] > 0]
    out_days = [o for o in ordinals if by_day[o][1] > 0]
    in_idx = out_idx = 0
    weights = []
    for o in ordinals:
        in_c, out_c = by_day[o]
        while in_idx < len(in_days) and in_days[in_idx] < o - reply_days:
            in_idx += 1
        while out_idx < len(out_days) and out_days[out_idx] < o - reply_days:
            out_idx += 1
        if in_c > 0 and out_c > 0:
            factor = 1.0
        elif out_c > 0:
            factor = 1.0 if (in_idx < len(in_days) and in_days[in_idx] <= o + reply_days) else one_way_out
        elif in_c > 0:
            factor = 1.0 if (out_idx < len(out_days) and out_days[out_idx] <= o + reply_days) else one_way_in
        else:
            factor = 1.0
        weights.append(day_weight(in_c + out_c) * factor)
    return ordinals, weights


def _weights_by_year(by_day: dict[int, list[int]], ends: list[int]) -> Iterator[tuple[list[int], list[float]]]:
    """`_weights` at each of `ends` (in order), without weighing every day again for each: what
    comes after the end only changes the days close enough to it to be answered later."""
    near = settings.get("closeness_reply_days")
    ordinals, weights = _weights(by_day, ends[-1])
    for end in ends:
        settled, upto = bisect_right(ordinals, end - near), bisect_right(ordinals, end)
        nearby = {o: by_day[o] for o in ordinals[bisect_left(ordinals, end - 2 * near):upto]}
        last = dict(zip(*_weights(nearby, end)))
        yield ordinals[:upto], weights[:settled] + [last[o] for o in ordinals[settled:upto]]


def _faded(ordinals: list[int], weights: list[float], at: int) -> float:
    """Every day of contact up to `at`, each faded by its age, and the whole by the silence
    since the last of them (today's score before scaling)."""
    hl = half_life_days()
    past = [(o, w) for o, w in zip(ordinals, weights) if o <= at]
    if not past:
        return 0.0
    return sum(w * 0.5 ** ((at - o) / hl) for o, w in past) * silence(at - past[-1][0])


def _best_window(ordinals: list[int], weights: list[float]) -> tuple[float, int]:
    """(weight, first day) of the heaviest two-year window."""
    best, best_start, start, window = 0.0, ordinals[0], 0, 0.0
    for end, o in enumerate(ordinals):
        window += weights[end]
        while o - ordinals[start] >= PEAK_WINDOW_DAYS:
            window -= weights[start]
            start += 1
        if window > best:
            best, best_start = window, ordinals[start]
    return best, best_start


def _share(written: list[int] | tuple[float, float]) -> float:
    """Share of the text the quieter side wrote (0 to 0.5)."""
    theirs, mine = written
    total = theirs + mine
    return min(theirs, mine) / total if total > 0 else 0.0


def _balance(share: float) -> float:
    """Full weight from MIN_SHARE up; less for a lopsided stream."""
    return min(1.0, share / MIN_SHARE)


def _recent_balance(by_day: dict[int, list[int]], ordinals: list[int], at: int) -> float:
    """Balance of the exchange at `at`, with each day's characters faded by age like `today`."""
    hl = half_life_days()
    faded_in = sum(by_day[o][0] * 0.5 ** ((at - o) / hl) for o in ordinals if o <= at)
    faded_out = sum(by_day[o][1] * 0.5 ** ((at - o) / hl) for o in ordinals if o <= at)
    return _balance(_share((faded_in, faded_out)))


def _raw(by_day: dict[int, list[int]], ordinals: list[int], weights: list[float], at: int) -> float:
    """Unscaled closeness as of `at`, from the days of contact up to `at` and their weights."""
    if not ordinals:
        return 0.0
    return _faded(ordinals, weights, at) * _recent_balance(by_day, ordinals, at)


def yearly(con, person_id: int) -> list[dict]:
    """[{year, score}]: the person's closeness as it stood at the end of each year, from the
    first contact to the day the ranking was built, by the same rule and on the same 0-100 scale
    as `today` (so the last point is today's score). Empty for whoever the ranking leaves out
    (organisations, one-way streams), and until the ranking is built again by this version,
    which stores the scale's reference."""
    if not (_has(con, "closeness") and _has(con, "interactions")):
        return []
    if not con.execute("SELECT 1 FROM closeness WHERE person_id = ?", (person_id,)).fetchone():
        return []
    try:
        reference = float(db.get_meta(con, "closeness_reference") or 0)
        end = date.fromisoformat(db.get_meta(con, "closeness_built_on") or "")
    except ValueError:
        return []
    if reference <= 0:
        return []
    by_day, _ = person_days(con, person_id)
    first_ordinals = sorted(o for o in by_day if o <= end.toordinal())
    if not first_ordinals:
        return []
    years = range(date.fromordinal(first_ordinals[0]).year, end.year + 1)
    ends = [date(year, 12, 31).toordinal() for year in years[:-1]] + [end.toordinal()]
    # Each point is computed by the exact same rule as `build` computes today's score.
    return [{"year": year, "score": _scale(_raw(by_day, *upto, at), reference)}
            for year, at, upto in zip(years, ends, _weights_by_year(by_day, ends))]


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _scale(value: float, reference: float) -> float:
    """0-100 against the most present person. A square root keeps the middle
    readable without letting a faded relationship look half as close as a daily one."""
    return round(min(100.0, 100 * math.sqrt(value / reference)), 1) if reference > 0 else 0.0


def build(con=None, today: date | None = None) -> None:
    own = con is None
    con = con or db.connect()
    today = today or datetime.now(timezone.utc).date()
    days: defaultdict[int, defaultdict[int, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    written: defaultdict[int, list[int]] = defaultdict(lambda: [0, 0])  # person -> [their chars, owner's chars]
    # Who is a broadcast is judged on the whole text (each message up to BROADCAST_CAP_CHARS):
    # the lower cap of the score would make a sender of long notices look like a conversation.
    whole: defaultdict[int, list[int]] = defaultdict(lambda: [0, 0])
    ordinal = functools.lru_cache(maxsize=None)(lambda day: date.fromisoformat(day).toordinal())
    for person_id, day, from_me, chars, whole_chars in _day_sums(con):
        side = 1 if from_me else 0
        days[person_id][ordinal(day)][side] += chars
        written[person_id][side] += chars
        whole[person_id][side] += whole_chars
    # The ranking is of people: organisations (the owner's word first, then the model and the
    # name rules; see kinds.py) leave it. The decision is stored here, for every screen.
    from . import kinds

    kinds.apply(con)
    not_people = {r[0] for r in con.execute(kinds.ORG_IDS)}

    # People whose name is just their mail domain's name.
    brand_named = set()
    for person_id, name, domain in con.execute(
        "SELECT p.id, p.name, substr(i.value, instr(i.value, '@') + 1) FROM people p"
        " JOIN person_identities pi ON pi.person_id = p.id"
        " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email' WHERE p.name != ''"
    ):
        label = "".join(ch for ch in name.lower() if ch.isalnum())
        if len(label) >= 4 and any(part == label or part.startswith(label) for part in domain.split(".")[:-1]):
            brand_named.add(person_id)
    left_out = 0

    now = today.toordinal()
    full_swing = steady()
    raw = {}
    for person_id, by_day in days.items():
        if person_id in not_people:
            continue
        ordinals, weights = _weights(by_day, now)
        if not ordinals:
            continue
        faded = _faded(ordinals, weights, now)
        best, best_start = _best_window(ordinals, weights)
        # Companies are not people. A stream where one side wrote almost everything
        # (a bank, a shop, a newsletter the owner once answered) is left out; so is a
        # lopsided one whose name is the name of its own mail domain ("AcmeBank" at acmebank.example).
        share = _share(written[person_id])
        broadcast = _share(whole[person_id])
        if broadcast < ONE_SIDED or (broadcast < MIN_SHARE and person_id in brand_named):
            left_out += 1
            continue
        today_balance = _recent_balance(by_day, ordinals, now)
        peak_balance = _balance(share)
        raw[person_id] = (faded * today_balance, best * full_swing * peak_balance, best_start, ordinals)
    reference = max((v[0] for v in raw.values()), default=0.0)
    reference = max(reference, max((v[1] for v in raw.values()), default=0.0))

    db.ddl(con, SCHEMA)
    # The scale and the day it was taken on, for the yearly series of each dossier (`yearly`).
    db.set_meta(con, "closeness_reference", repr(reference))
    db.set_meta(con, "closeness_built_on", today.isoformat())
    db.set_meta(con, "closeness_stamp", _stamp(con, today) or "")
    con.executemany(
        "INSERT INTO closeness VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                person_id, _scale(faded, reference), _scale(peak, reference),
                date.fromordinal(start).strftime("%Y-%m"),
                date.fromordinal(min(start + PEAK_WINDOW_DAYS, ordinals[-1])).strftime("%Y-%m"),
                date.fromordinal(ordinals[0]).isoformat(), date.fromordinal(ordinals[-1]).isoformat(),
                len(ordinals),
            )
            for person_id, (faded, peak, start, ordinals) in raw.items()
        ],
    )
    con.commit()
    n = len(raw)
    count = {name: con.execute(f"SELECT COUNT(*) FROM closeness c WHERE {cond}").fetchone()[0]  # same circles as the screens
             for name, cond in circles_sql().items()}
    print(t(
        "Proximidade: {n} pessoas; {close} próximas hoje, {present} presentes; "
        "{past} que já foram próximas e hoje estão distantes; "
        "{left_out} fluxos de mão única (empresas, avisos) ficaram de fora.",
        n=i18n.fmt_num(n),
        close=i18n.fmt_num(count["proximos"]),
        present=i18n.fmt_num(count["presentes"]),
        past=i18n.fmt_num(count["passado"]),
        left_out=i18n.fmt_num(left_out),
    ))
    if own:
        con.close()
