"""Rewind (#/rewind): the owner's life in people, year by year, and today's date in earlier years.

Three read-only answers over `contacts.rewind`, which does the counting and returns person
ids: `GET /api/rewind/life` (one row per year and the era lanes), `GET /api/rewind/year`
(one year) and `GET /api/rewind/today` (this date in earlier years, and who usually writes
around it). This module checks the parameters, answers the empty shapes before there is
anything to read, and turns each person id into what the page shows (`data.person_meta`) and
each stream thread into an id Messages opens. `people.id` is never sent. Nothing here logs a
name or a message.

The server never guesses the owner's date: the page sends its local day and its offset from
UTC (`tz`, minutes east). Years are UTC years.
"""

from __future__ import annotations

import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone

from .. import rewind
from ..i18n import t
from . import actions, data, messages_api, news_api
from .server import route

YEAR_MIN, YEAR_MAX = 1990, 2100   # the stream holds nothing earlier (interactions.MIN_TS)
TZ_MAX = 840                      # minutes: no clock is further than 14 hours from UTC
_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LONE_MAIL_RE = re.compile(r"m(\d+)")


# ---------------------------------------------------------------- validation


def _strict_int(raw, *, code: str, low: int, high: int) -> int:
    # Looked up when called: What's new and the server load each other, so its names may not
    # be there yet while this module is being read.
    return news_api._strict_int(raw, name=t("parâmetro inválido"), code=code, low=low, high=high)


def _year(raw) -> int:
    return _strict_int(raw, code="invalid_year", low=YEAR_MIN, high=YEAR_MAX)


def _tz(raw) -> int:
    if raw is None or raw == "":
        return 0
    return _strict_int(raw, code="invalid_tz", low=-TZ_MAX, high=TZ_MAX)


def _day(raw, tz: int, now_ts: int) -> date:
    """The owner's local date: the one given, or the server's clock moved by `tz` minutes."""
    if raw is None or raw == "":
        return (datetime.fromtimestamp(now_ts, timezone.utc) + timedelta(minutes=tz)).date()
    if not isinstance(raw, str) or not _DAY_RE.fullmatch(raw):
        raise actions.BadRequest(t("data inválida"), code="invalid_day")
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        raise actions.BadRequest(t("data inválida"), code="invalid_day") from None
    if not YEAR_MIN <= day.year <= YEAR_MAX:    # the same years as `year`: no date sits at the calendar's edge
        raise actions.BadRequest(t("data inválida"), code="invalid_day")
    return day


# ---------------------------------------------------------------- ids for the page


def _thread(con: sqlite3.Connection, have: set[str], ref: str | None) -> str | None:
    """A thread of the stream ('chat:<id>', 'email:<gmail thread>', 'email:m<message id>') as
    the id Messages opens, or None when there is none."""
    if not ref:
        return None
    if ref.startswith("chat:"):
        return ref
    rest = ref[6:] if ref.startswith("email:") else ""
    if not rest:
        return None
    lone = _LONE_MAIL_RE.fullmatch(rest)
    if lone and "messages" in have:     # a message without a Gmail thread: Messages groups it by subject
        row = con.execute("SELECT gm_thrid, subject FROM messages WHERE id = ?", (int(lone[1]),)).fetchone()
        if row is not None and not (row[0] or "").strip():
            return messages_api.email_thread_id(None, row[1], int(lone[1]))
    return messages_api.email_thread_id(rest, None, 0)


def _rows(con: sqlite3.Connection, have: set[str], meta: dict[int, dict], rows: list[dict]) -> list[dict]:
    """Each row with its person's display fields in place of `pid` and `thread` in place of
    `ref`. A row whose person is gone is dropped."""
    out = []
    for row in rows:
        person = meta.get(row["pid"])
        if person is None:
            continue
        rest = {k: v for k, v in row.items() if k not in ("pid", "ref")}
        if "ref" in row:
            rest["thread"] = _thread(con, have, row["ref"])
        out.append({**person, **rest})
    return out


def _meta(con: sqlite3.Connection, have: set[str], *lists) -> dict[int, dict]:
    return data.person_meta(con, have, sorted({row["pid"] for rows in lists for row in rows}))


# ---------------------------------------------------------------- answers


def get_life(con: sqlite3.Connection, *, now: int | None = None) -> dict:
    if not rewind.ready(con):
        return rewind.empty_life()
    have = data.tables(con)
    out = rewind.life(con, now=now)
    lanes = out["eras"]["lanes"]
    out["eras"]["lanes"] = _rows(con, have, _meta(con, have, lanes), lanes)
    return out


def get_year(con: sqlite3.Connection, *, year, now: int | None = None) -> dict:
    which = _year(year)
    if not rewind.ready(con):
        return rewind.empty_year(which)
    have = data.tables(con)
    out = rewind.year(con, which, now=now)
    streak = out["records"]["streak"]
    lists = ("people", "new", "back", "missed")
    meta = _meta(con, have, *(out[key] for key in lists), [streak] if streak else [])
    for key in lists:
        out[key] = _rows(con, have, meta, out[key])
    if streak:
        out["records"]["streak"] = next(iter(_rows(con, have, meta, [streak])), None)
    return out


def get_today(con: sqlite3.Connection, *, day=None, tz=None, now: int | None = None) -> dict:
    now_ts = int(time.time()) if now is None else int(now)
    offset = _tz(tz)
    which = _day(day, offset, now_ts)
    if not rewind.ready(con):
        return rewind.empty_today(which, offset)
    have = data.tables(con)
    out = rewind.today(con, day=which, tz=offset, now=now_ts)
    meta = _meta(con, have, out["traditions"], *(group["people"] for group in out["years"]))
    for group in out["years"]:
        group["people"] = _rows(con, have, meta, group["people"])
    out["years"] = [group for group in out["years"] if group["people"]]
    out["traditions"] = _rows(con, have, meta, out["traditions"])
    return out


# ---------------------------------------------------------------- HTTP routes


def _only(query: dict, allowed: frozenset) -> None:
    if set(query) - allowed:
        raise actions.BadRequest(t("parâmetro inválido"), code="invalid_param")


@route("GET", "/api/rewind/life", kept=True)
def http_get_life(con, query, body):
    _only(query, frozenset())
    return get_life(con)


@route("GET", "/api/rewind/year", kept=True)
def http_get_year(con, query, body):
    _only(query, frozenset({"year"}))
    return get_year(con, year=query.get("year"))


@route("GET", "/api/rewind/today", kept=True)
def http_get_today(con, query, body):
    _only(query, frozenset({"day", "tz"}))
    return get_today(con, day=query.get("day"), tz=query.get("tz"))
