"""Rewind (rewind.py, web/rewind_api.py): the life strip, the era lanes, one year (numbers,
people, arrivals, reunions, missed people, the day grid and its records), this date in earlier
years with the owner's time zone, traditions around a date, who is named and who only counts,
the thread ids Messages opens, parameter checks, the demo's story and the scale limits.

Most tests build a small base by hand: people, the ranking (`closeness`) and the stream rows
of each person, with the clock pinned (`now=`). Every name, address and number is invented.
"""

from __future__ import annotations

import calendar
import json
import random
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

import pytest

from contacts import campaigns, classify, closeness, db, identity, interactions, paths, people, rewind, settings
from contacts.web import actions, messages_api, rewind_api, server

DAY = 86_400


def _ts(when: str) -> int:
    """'2015-03-01' (noon) or '2015-03-01 13:30', UTC."""
    moment = datetime.strptime(when if " " in when else when + " 12:00", "%Y-%m-%d %H:%M")
    return calendar.timegm(moment.timetuple())


NOW = _ts("2026-11-20 12:00")


class Base:
    """A hand-made base: people, who is in the ranking, and each person's rows of the stream."""

    def __init__(self, con):
        self.con = con
        self.rows: list[tuple] = []
        self.name: dict[int, str] = {}

    def person(self, name: str, *, ranked: bool = True, kind: str = "pessoa", is_me: bool = False) -> int:
        pid = len(self.name) + 1
        self.name[pid] = name
        self.con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, ?, ?)",
                         (pid, f"p{pid:09d}", name, int(is_me), kind))
        self.con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'email', ?)",
                         (pid, f"pessoa{pid}@rewind.example"))
        self.con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, pid))
        if ranked:
            self.con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (?, 10, 20)", (pid,))
        return pid

    def talk(self, pid: int, when: str, n_in: int = 1, n_out: int = 1, *, channel: str = "whatsapp",
             ref: str | None = None, calls: int = 0) -> int:
        """Messages a minute apart from `when`: theirs first, then the owner's, then calls."""
        first = _ts(when)
        ref = ref or (f"email:t{pid}" if channel == "email" else f"chat:{pid}")
        kinds = [("in", "text")] * n_in + [("out", "text")] * n_out + [("out", "call")] * calls
        for k, (direction, kind) in enumerate(kinds):
            ts = first + k * 60
            day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
            self.rows.append((pid, ts, day, channel, direction, 0 if kind == "call" else 20, ref, kind))
        return first

    def days(self, pid: int, start: str, n: int, *, step: int = 1, **talk) -> None:
        """One exchange on each of `n` days, `step` days apart."""
        first = date.fromisoformat(start)
        for k in range(n):
            self.talk(pid, (first + timedelta(days=k * step)).isoformat(), **talk)

    def seal(self):
        """Write the stream as a build leaves it: the rows, what is derived from them, the fingerprint."""
        for table in interactions.TABLES:
            self.con.execute(f"DROP TABLE IF EXISTS {table}")
        for statement in interactions.SCHEMA:
            self.con.execute(statement)
        self.con.executemany("INSERT INTO interactions VALUES (?, ?, ?, ?, ?, ?, ?, ?)", self.rows)
        self.con.execute("CREATE INDEX idx_interactions_person ON interactions(person_id, ts)")
        interactions.derive(self.con)
        db.set_meta(self.con, "interactions_fingerprint", interactions.fingerprint(self.con))
        self.con.commit()
        assert interactions.is_fresh(self.con)
        return self.con

    def names(self, rows) -> list[str]:
        return [self.name[row["pid"]] for row in rows]


@pytest.fixture
def make_base(tmp_path, monkeypatch):
    """Each call gives a new empty base in a file of its own."""
    opened = []

    def make(name: str = "rewind") -> Base:
        path = tmp_path / f"{name}.db"
        monkeypatch.setattr(db, "DB", path)
        monkeypatch.setattr(paths, "DB", path)
        con = db.connect()
        db.ddl(con, db.PEOPLE_SCHEMA + closeness.SCHEMA)
        opened.append(con)
        return Base(con)

    yield make
    for con in opened:
        con.close()


def _do_not_contact(con, pid: int) -> None:
    campaigns.ensure_schema(con)
    con.execute("INSERT INTO do_not_contact(identity_id, reason, uid, created_at) VALUES (?, 'teste', ?, 0)",
                (pid, f"p{pid:09d}"))
    con.commit()


def _blocked(con, pid: int) -> None:
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction) VALUES ('twitter', 'block', NULL, ?, 'out')",
                (pid,))
    con.commit()


def _said(con, pid: int, roles: dict) -> None:
    """The owner's word about a person, as the dossier stores it."""
    con.executescript(classify.PROFILE_SCHEMA)
    con.execute("INSERT OR REPLACE INTO profile_overrides(anchor, roles) VALUES (?, ?)", (pid, json.dumps(roles)))
    con.commit()


def _keys(value) -> set[str]:
    """Every key anywhere in a JSON answer."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


# ---------------------------------------------------------------- nothing to read


def test_an_empty_database_gives_empty_shapes_not_errors(make_base, tmp_path, monkeypatch):
    empty_life = {"span": None, "shows_kept_out": False, "years": [], "eras": {"max_days": 0, "lanes": []}}
    empty_year = {
        "year": 2015, "empty": True, "partial": False, "prev": None, "next": None,
        "totals": {"people": 0, "people_prev": 0, "days": 0, "days_total": 0, "n_in": 0, "n_out": 0, "calls": 0},
        "channels": [], "days": [], "records": {"busiest": None, "streak": None},
        "people": [], "new": [], "new_total": 0, "back": [], "back_total": 0, "missed": [], "missed_total": 0,
    }
    empty_today = {"day": "2020-02-29", "tz": -180, "total_years": 0, "total_people": 0, "years": [], "traditions": []}

    # Before `contacts people` ever ran: the core schema only, nobody and no ranking.
    bare = tmp_path / "vazia.db"
    monkeypatch.setattr(db, "DB", bare)
    monkeypatch.setattr(paths, "DB", bare)
    con = db.connect()
    assert rewind.ready(con) is False
    assert rewind_api.get_life(con, now=NOW) == empty_life
    assert rewind_api.get_year(con, year="2015", now=NOW) == empty_year
    assert rewind_api.get_today(con, day="2020-02-29", tz="-180", now=NOW) == empty_today
    assert not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'interactions'").fetchone()   # nothing built
    con.close()

    # People and a ranking, and not one conversation yet: the stream is built, and it is empty.
    base = make_base()
    base.person("Lia Montenegro")
    base.con.commit()
    assert rewind.ready(base.con) is True and rewind.span(base.con, NOW) is None
    assert rewind_api.get_life(base.con, now=NOW) == empty_life
    assert rewind_api.get_year(base.con, year="2015", now=NOW) == empty_year
    assert rewind_api.get_today(base.con, day="2020-02-29", tz="-180", now=NOW) == empty_today
    # Without a day, the server's clock moved by the offset: 01:00 UTC is still the day before at UTC-3.
    assert rewind_api.get_today(base.con, tz="-180", now=_ts("2026-11-20 01:00"))["day"] == "2026-11-19"
    assert rewind_api.get_today(base.con, now=_ts("2026-11-20 01:00")) == {**empty_today, "day": "2026-11-20", "tz": 0}


# ---------------------------------------------------------------- the whole life


def test_life_counts_ranked_people_only_never_companies_or_the_owner(make_base):
    base = make_base()
    lia, caio, nina = base.person("Lia Montenegro"), base.person("Caio Bergamo"), base.person("Nina Albrecht")
    shop = base.person("Atendimento Loja Inventada", ranked=False, kind="organizacao")
    owner = base.person("Alex Exemplo", ranked=False, is_me=True)
    sender = base.person("Boletim Sem Resposta", ranked=False)      # one-sided: the ranking left it out
    base.talk(lia, "2020-03-01", 3, 2, calls=1)
    base.talk(caio, "2020-03-01", 1, 1, channel="email")
    base.talk(nina, "2020-07-09", 2, 4)
    base.days(shop, "2020-01-01", 40, n_in=5, n_out=1, channel="email")
    base.talk(owner, "2020-03-01", 9, 9)
    base.days(sender, "2020-02-01", 20, n_in=3, n_out=0, channel="email")
    con = base.seal()

    life = rewind.life(con, now=NOW)
    assert life["years"] == [{"year": 2020, "people": 3, "new": 3, "back": 0, "n_in": 6, "n_out": 7, "calls": 1}]
    assert life["span"] == {"first": 2020, "last": 2020, "current": 2026} and life["shows_kept_out"] is False
    year = rewind_api.get_year(con, year="2020", now=NOW)
    assert year["totals"] == {"people": 3, "people_prev": 0, "days": 2, "days_total": 366, "n_in": 6, "n_out": 7, "calls": 1}
    assert year["days"] == [["03-01", 2, 8], ["07-09", 1, 6]]
    assert {p["name"] for p in year["people"]} == {"Lia Montenegro", "Caio Bergamo", "Nina Albrecht"}
    answers = json.dumps([rewind_api.get_life(con, now=NOW), year,
                          rewind_api.get_today(con, day="2026-03-01", now=NOW)], ensure_ascii=False)
    for outsider in ("Loja Inventada", "Alex Exemplo", "Boletim"):
        assert outsider not in answers


def test_life_starts_at_the_first_year_with_three_people_and_stops_at_the_current_year(make_base):
    base = make_base()
    lia, caio, nina = base.person("Lia Montenegro"), base.person("Caio Bergamo"), base.person("Nina Albrecht")
    base.talk(lia, "1998-05-05")
    base.talk(lia, "1999-05-05")
    base.talk(caio, "1999-06-06")
    for pid in (lia, caio, nina):
        base.talk(pid, "2001-02-02")
    base.talk(lia, "2003-09-09")
    base.talk(caio, "2027-01-01")        # a broken clock: after the current year, never part of the story
    con = base.seal()

    assert rewind.span(con, NOW) == (2001, 2003, 2026)
    life = rewind.life(con, now=NOW)
    assert life["span"] == {"first": 2001, "last": 2003, "current": 2026}
    assert [(y["year"], y["people"], y["new"]) for y in life["years"]] == [(2001, 3, 1), (2002, 0, 0), (2003, 1, 0)]
    assert life["years"][1] == {"year": 2002, "people": 0, "new": 0, "back": 0, "n_in": 0, "n_out": 0, "calls": 0}
    # The years around it: before, in a gap and after. The arrows lead back into the story.
    for which, prev, nxt in ((1999, None, 2001), (2002, 2001, 2003), (2010, 2003, None), (2027, 2003, None)):
        year = rewind.year(con, which, now=NOW)
        assert (year["empty"], year["prev"], year["next"]) == (True, prev, nxt), which
        assert year["totals"]["people"] == 0 and year["people"] == [] and year["days"] == []
    assert rewind.year(con, 2001, now=NOW)["prev"] is None and rewind.year(con, 2003, now=NOW)["next"] is None

    # Never three people in one year: the story starts with the first person.
    small = make_base("pequena")
    only = small.person("Otto Vasquez")
    small.talk(only, "2005-04-04")
    small.talk(only, "2007-04-04")
    assert rewind.span(small.seal(), NOW) == (2005, 2007, 2026)
    assert rewind.life(small.con, now=NOW)["eras"] == {"max_days": 0, "lanes": []}


def test_every_bar_of_the_strip_agrees_with_the_lists_of_its_year(make_base):
    base = make_base()
    rnd = random.Random(5)
    for k in range(45):
        pid = base.person(f"Pessoa Inventada {k}", ranked=k % 9 != 0)
        year = rnd.randint(1996, 2020)
        while year <= 2026:
            for _ in range(rnd.randint(1, 4)):
                when = date(year, rnd.randint(1, 12), rnd.randint(1, 28)).isoformat()
                base.talk(pid, when, rnd.randint(0, 3), rnd.randint(0, 2), calls=rnd.randint(0, 1),
                          channel=rnd.choice(["email", "whatsapp", "signal"]))
            year += rnd.choice([1, 1, 1, 2, 3, 4, 6])       # some come back after years of silence
    con = base.seal()

    life = rewind.life(con, now=NOW)
    assert len(life["years"]) == life["span"]["last"] - life["span"]["first"] + 1 > 20
    assert sum(y["back"] for y in life["years"]) > 10 and sum(y["new"] for y in life["years"]) > 30
    for bar in life["years"]:
        year = rewind.year(con, bar["year"], now=NOW)
        totals = year["totals"]
        assert (totals["people"], year["new_total"], year["back_total"]) == (bar["people"], bar["new"], bar["back"])
        assert (totals["n_in"], totals["n_out"], totals["calls"]) == (bar["n_in"], bar["n_out"], bar["calls"])
        assert len(year["new"]) <= year["new_total"] and len(year["back"]) <= year["back_total"]
    for before, after in zip(life["years"], life["years"][1:]):
        if after["people"]:
            assert rewind.year(con, after["year"], now=NOW)["totals"]["people_prev"] == before["people"]


def test_eras_give_at_most_twelve_lanes_in_the_order_of_their_time(make_base):
    base = make_base()
    # Fifteen people, each the most present for two years in a row; two more, second and third
    # in all thirty years.
    leaders = [base.person(f"Fase Inventada {k}") for k in range(15)]
    second, third = base.person("Sempre Por Perto"), base.person("Nunca Longe")
    for k, pid in enumerate(leaders):
        for year in (1996 + 2 * k, 1997 + 2 * k):
            base.days(pid, f"{year}-01-01", 40 + k)
    for year in range(1996, 2026):
        base.days(second, f"{year}-01-01", 20)
        base.days(third, f"{year}-01-01", 10)
    con = base.seal()

    eras = rewind.life(con, now=NOW)["eras"]
    lanes = eras["lanes"]
    assert len(lanes) == rewind.ERA_LANES == 12
    # Who stays: the most years among the first places, then the most days. The five earliest leaders give way.
    assert {lane["pid"] for lane in lanes} == {second, third, *leaders[5:]}
    assert [lane["mid_year"] for lane in lanes] == sorted(lane["mid_year"] for lane in lanes)
    by_pid = {lane["pid"]: lane for lane in lanes}
    assert [lane["pid"] for lane in lanes if lane["pid"] in leaders] == leaders[5:]       # the order of their time
    last = by_pid[leaders[14]]
    assert (last["from"], last["to"], last["first_years"], last["mid_year"]) == (2024, 2025, 2, 2024.5)
    assert last["years"] == [{"year": 2024, "days": 54, "rank": 1}, {"year": 2025, "days": 54, "rank": 1}]
    always = by_pid[second]
    assert (always["from"], always["to"], always["first_years"], always["mid_year"]) == (1996, 2025, 0, 2010.5)
    assert len(always["years"]) == 30 and {y["rank"] for y in always["years"]} == {2}
    assert {y["rank"] for y in by_pid[third]["years"]} == {3}
    assert eras["max_days"] == 54
    api = rewind_api.get_life(con, now=NOW)["eras"]["lanes"]
    assert [lane["name"] for lane in api] == [base.name[lane["pid"]] for lane in lanes]
    assert "pid" not in api[0] and api[0]["uid"].startswith("p")

    # The third place of a year is a place too; a year outside the first places still shows, without one.
    few = make_base("poucas")
    one, two, three, four = (few.person(name) for name in ("Lia Montenegro", "Caio Bergamo", "Nina Albrecht", "Otto Vasquez"))
    for year in (2010, 2011, 2012):
        few.days(one, f"{year}-01-01", 30)
        few.days(two, f"{year}-01-01", 20)
    few.days(three, "2011-01-01", 5)
    for year in (2010, 2012):
        few.days(four, f"{year}-01-01", 2)
        few.days(three, f"{year}-05-05", 2, n_in=1, n_out=0)   # as many days, one-way: both ways wins the tie
    lanes = rewind.life(few.seal(), now=NOW)["eras"]["lanes"]
    assert [(lane["pid"], lane["from"], lane["to"], lane["first_years"]) for lane in lanes] == [
        (one, 2010, 2012, 3), (two, 2010, 2012, 0), (four, 2010, 2012, 0), (three, 2011, 2011, 0)]
    assert lanes[3]["years"] == [{"year": 2010, "days": 2, "rank": None}, {"year": 2011, "days": 5, "rank": 3},
                                 {"year": 2012, "days": 2, "rank": None}]

    # Fewer than three years, or one person alone: no lanes.
    short = make_base("curta")
    a, b, c = short.person("Lia Montenegro"), short.person("Caio Bergamo"), short.person("Nina Albrecht")
    for pid in (a, b, c):
        short.days(pid, "2020-01-01", 5)
        short.days(pid, "2021-01-01", 5)
    assert rewind.life(short.seal(), now=NOW)["eras"] == {"max_days": 0, "lanes": []}


def test_someone_left_out_gives_their_place_in_an_era_to_the_next(make_base):
    base = make_base()
    out, lia, caio, nina = (base.person(name) for name in ("Deixada De Fora", "Lia Montenegro", "Caio Bergamo",
                                                           "Nina Albrecht"))
    for year in (2010, 2011, 2012):
        for pid, n in ((out, 60), (lia, 30), (caio, 20), (nina, 10)):
            base.days(pid, f"{year}-01-01", n)
    con = base.seal()
    _do_not_contact(con, out)

    def places(lanes):
        return {base.name[lane["pid"]]: sorted({y["rank"] for y in lane["years"]}) for lane in lanes}

    life = rewind.life(con, now=NOW)
    assert places(life["eras"]["lanes"]) == {"Lia Montenegro": [1], "Caio Bergamo": [2], "Nina Albrecht": [3]}
    assert [y["people"] for y in life["years"]] == [4, 4, 4]          # still counted
    settings.save({"rewind_show_kept_out": True})
    life = rewind.life(con, now=NOW)
    assert life["shows_kept_out"] is True
    assert places(life["eras"]["lanes"]) == {"Deixada De Fora": [1], "Lia Montenegro": [2], "Caio Bergamo": [3]}


# ---------------------------------------------------------------- one year


def test_the_numbers_of_a_year_add_up_to_the_stream(make_base):
    base = make_base()
    lia, caio = base.person("Lia Montenegro"), base.person("Caio Bergamo")
    shop = base.person("Atendimento Loja Inventada", ranked=False, kind="organizacao")
    base.talk(lia, "2015-12-31 23:50", 2, 1)                 # the year before, by ten minutes
    base.talk(lia, "2016-01-01 00:00", 2, 1, calls=1)
    base.talk(lia, "2016-02-29", 4, 3, channel="email")
    base.talk(caio, "2016-02-29", 1, 0, channel="signal")
    base.talk(caio, "2016-12-31 23:00", 0, 5, calls=2)
    base.talk(caio, "2017-01-01 00:00", 3, 3)                # the year after
    base.days(shop, "2016-03-01", 30, n_in=4, n_out=1, channel="email")
    con = base.seal()

    year = rewind.year(con, 2016, now=NOW)
    totals = year["totals"]
    assert totals == {"people": 2, "people_prev": 1, "days": 3, "days_total": 366, "n_in": 7, "n_out": 9, "calls": 3}
    assert year["channels"] == [{"channel": "whatsapp", "n": 8}, {"channel": "email", "n": 7},
                                {"channel": "calls", "n": 3}, {"channel": "signal", "n": 1}]
    assert year["days"] == [["01-01", 1, 4], ["02-29", 2, 8], ["12-31", 1, 7]]
    in_stream = con.execute("SELECT COUNT(*) FROM interactions i JOIN closeness c ON c.person_id = i.person_id"
                            " WHERE i.day LIKE '2016-%'").fetchone()[0]
    assert in_stream == 19 == totals["n_in"] + totals["n_out"] + totals["calls"]
    assert in_stream == sum(c["n"] for c in year["channels"]) == sum(d[2] for d in year["days"])
    assert (year["empty"], year["partial"], year["prev"], year["next"]) == (False, False, 2015, 2017)
    assert rewind.year(con, 2017, now=NOW)["totals"]["days_total"] == 365


def test_people_of_the_year_are_ranked_by_days_with_every_movement_code(make_base, monkeypatch):
    monkeypatch.setattr(rewind, "PREV_RANKS", 4)      # places of the year before that are remembered
    base = make_base()
    up, down, same, fell, new, back, unplaced, one_way = (base.person(name) for name in (
        "Subiu Inventada", "Desceu Inventado", "Igual Inventada", "Caiu Inventado", "Nova Inventada",
        "Voltou Inventado", "Sem Lugar Antes", "Só Escreve"))
    # The year before: 1 Desceu (10 days), 2 Caiu (9), 3 Igual (8), 4 Subiu (7). "Sem Lugar" comes fifth: too far down.
    for pid, n in ((down, 10), (fell, 9), (same, 8), (up, 7)):
        base.days(pid, "2014-02-01", n)
    base.days(unplaced, "2014-02-01", 3, n_in=0, n_out=2)
    base.days(back, "2012-05-01", 4)
    # The year: 1 Só Escreve (30), 2 Subiu (20 and 3 more), 3 Igual (16), 4 Sem Lugar (13), 5 Desceu (12),
    # 6 Nova (11), 7 Voltou (6), 8 Caiu (5).
    base.days(one_way, "2015-03-01", 30, n_in=2, n_out=0)          # nothing sent that year: days count all the same
    for pid, n in ((up, 20), (same, 16), (unplaced, 13), (down, 12), (new, 11), (back, 6), (fell, 5)):
        base.days(pid, "2015-03-01", n)
    base.talk(up, "2015-06-01", 1, 1, channel="email")
    base.talk(up, "2015-06-02", 1, 1, channel="email")
    base.talk(up, "2015-06-03", 0, 1, channel="signal")
    # One day each. On equal days: a conversation both ways first, then the most messages.
    wrote_a_lot, talked_more, talked_less = (base.person(name) for name in (
        "Um Dia Só Recebi", "Um Dia Mais Mensagens", "Um Dia Menos Mensagens"))
    base.talk(wrote_a_lot, "2015-09-01", 9, 0)
    base.talk(talked_less, "2015-09-01", 1, 1)
    base.talk(talked_more, "2015-09-01", 1, 2)
    con = base.seal()

    listed = rewind.year(con, 2015, now=NOW)["people"]
    assert len(listed) == rewind.TOP_PEOPLE == 10
    assert [(base.name[p["pid"]], p["rank"], p["prev_rank"], p["move"], p["delta"], p["days"]) for p in listed] == [
        ("Só Escreve", 1, None, "first", None, 30),
        ("Subiu Inventada", 2, 4, "up", 2, 23),
        ("Igual Inventada", 3, 3, "same", 0, 16),
        ("Sem Lugar Antes", 4, None, "up", None, 13),            # fifth the year before: a climb from a place not kept
        ("Desceu Inventado", 5, 1, "down", 4, 12),
        ("Nova Inventada", 6, None, "first", None, 11),
        ("Voltou Inventado", 7, None, "back", None, 6),
        ("Caiu Inventado", 8, 2, "down", 6, 5),
        ("Um Dia Mais Mensagens", 9, None, "first", None, 1),
        ("Um Dia Menos Mensagens", 10, None, "first", None, 1),
    ]
    assert wrote_a_lot not in {p["pid"] for p in listed}           # nine messages one way: after both of them
    assert [p["days"] for p in listed] == sorted((p["days"] for p in listed), reverse=True)
    assert (listed[0]["n"], listed[0]["calls"]) == (60, 0)
    assert listed[1]["n"] == 20 * 2 + 5 and listed[1]["channels"] == ["whatsapp", "email", "signal"]
    api = rewind_api.get_year(con, year="2015", now=NOW)["people"]
    assert [p["name"] for p in api] == base.names(listed) and api[1]["channels"] == ["whatsapp", "email", "signal"]
    # With every place of the year before kept, "Sem Lugar Antes" has a number to climb from.
    monkeypatch.setattr(rewind, "PREV_RANKS", 100)
    climbed = rewind.year(con, 2015, now=NOW)["people"][3]
    assert (base.name[climbed["pid"]], climbed["prev_rank"], climbed["move"], climbed["delta"]) == (
        "Sem Lugar Antes", 5, "up", 1)


def test_a_year_with_mail_one_way_only_ranks_its_people_by_their_days_all_the_same(make_base):
    base = make_base()
    most, second, third, once = (base.person(name) for name in (
        "Só Chegou Muito", "Só Chegou Bastante", "Só Chegou", "Um Dia Por Ano"))
    for year in (2006, 2008):
        for pid, n in ((most, 12), (second, 9), (third, 6)):
            base.days(pid, f"{year}-03-01", n)
        base.talk(once, f"{year}-06-01")
    # 2007: the owner's answers of that year are not in the archive. One exchange both ways survived.
    for pid, n in ((most, 20), (second, 9), (third, 4)):
        base.days(pid, "2007-03-01", n, n_in=1, n_out=0)
    base.talk(once, "2007-06-01")
    con = base.seal()

    listed = rewind.year(con, 2007, now=NOW)["people"]
    assert [(base.name[p["pid"]], p["rank"], p["prev_rank"], p["move"], p["days"], p["n"]) for p in listed] == [
        ("Só Chegou Muito", 1, 1, "same", 20, 20), ("Só Chegou Bastante", 2, 2, "same", 9, 9),
        ("Só Chegou", 3, 3, "same", 4, 4), ("Um Dia Por Ano", 4, 4, "same", 1, 2)]
    # The eras take the same places: one day of conversation is not the first place of that year.
    lanes = {base.name[lane["pid"]]: lane for lane in rewind.life(con, now=NOW)["eras"]["lanes"]}
    assert set(lanes) == {"Só Chegou Muito", "Só Chegou Bastante", "Só Chegou"}
    assert lanes["Só Chegou Muito"]["first_years"] == 3
    assert [y["rank"] for y in lanes["Só Chegou"]["years"]] == [3, 3, 3]


def test_someone_only_phoned_in_a_year_is_listed_with_their_calls(make_base):
    base = make_base()
    phoned, wrote, both = base.person("Só Liga"), base.person("Só Escreve"), base.person("Escreve E Liga")
    base.days(phoned, "2015-03-01", 5, n_in=0, n_out=0, calls=2)
    base.days(wrote, "2015-03-01", 3)
    base.days(both, "2015-03-01", 2, calls=1)
    con = base.seal()

    listed = rewind.year(con, 2015, now=NOW)["people"]
    assert [(base.name[p["pid"]], p["days"], p["n"], p["calls"]) for p in listed] == [
        ("Só Liga", 5, 0, 10), ("Só Escreve", 3, 6, 0), ("Escreve E Liga", 2, 4, 2)]
    assert listed[0]["channels"] == ["whatsapp"]
    api = rewind_api.get_year(con, year="2015", now=NOW)
    assert [(p["name"], p["n"], p["calls"]) for p in api["people"]] == [
        ("Só Liga", 0, 10), ("Só Escreve", 6, 0), ("Escreve E Liga", 4, 2)]
    assert api["totals"]["calls"] == 12 and api["totals"]["n_in"] + api["totals"]["n_out"] == 10


def test_new_people_are_first_contacts_that_mattered(make_base):
    base = make_base()
    mattered, stayed, passed, old = (base.person(name) for name in (
        "Chegou E Ficou", "Um Dia Por Ano", "Passou Uma Vez", "Antiga Inventada"))
    stranger = base.person("Fora Do Ranking", ranked=False)
    first = base.talk(mattered, "2015-02-11 09:30", 1, 1, ref="chat:77")
    base.days(mattered, "2015-02-12", 3)
    base.talk(stayed, "2015-08-08", 1, 1, channel="email", ref="email:abc123")
    base.talk(stayed, "2016-08-08")
    base.days(stayed, "2017-08-01", 5)
    base.talk(passed, "2015-04-04")
    base.talk(old, "2010-01-01")
    base.days(old, "2015-01-10", 9)
    base.days(stranger, "2015-05-01", 9)
    con = base.seal()

    year = rewind.year(con, 2015, now=NOW)
    assert year["new_total"] == 3                                   # the one-day contact counts, the stranger does not
    assert year["new"] == [
        # the most days in all first: seven over three years, then four in the year of arrival
        {"pid": stayed, "first_day": "2015-08-08", "days": 1, "years_active": 3, "last_year": 2017,
         "ref": "email:abc123", "at": _ts("2015-08-08")},
        {"pid": mattered, "first_day": "2015-02-11", "days": 4, "years_active": 1, "last_year": 2015,
         "ref": "chat:77", "at": first},
    ]
    api = rewind_api.get_year(con, year="2015", now=NOW)
    assert [(p["name"], p["thread"], p["at"]) for p in api["new"]] == [
        ("Um Dia Por Ano", "email:abc123", _ts("2015-08-08")), ("Chegou E Ficou", "chat:77", first)]
    assert rewind.year(con, 2016, now=NOW)["new_total"] == 0

    # More arrivals than the list holds: all of them counted, eight listed.
    for k in range(9):
        base.days(base.person(f"Chegada Inventada {k}"), "2015-10-01", 3 + k)
    year = rewind.year(base.seal(), 2015, now=NOW)
    assert year["new_total"] == 12 and len(year["new"]) == rewind.LIST_CAP == 8
    assert [p["days"] for p in year["new"]] == [11, 10, 9, 8, 1, 7, 6, 5]      # "Um Dia Por Ano": seven days in all


def test_a_reunion_needs_two_years_of_silence(make_base):
    base = make_base()
    back, almost, steady = base.person("Voltou Inventado"), base.person("Quase Inventada"), base.person("Lia Montenegro")
    gone = _ts("2013-03-01 12:00")
    base.talk(back, "2013-03-01 12:00", 1, 0)
    base.talk(almost, "2013-03-01 12:00", 1, 0)
    assert _ts("2015-03-01 12:00") - gone == 730 * DAY == rewind.REUNION_GAP
    returned = base.talk(back, "2015-03-01 12:00", 1, 1, ref="chat:55")          # 730 days later, to the second
    base.days(back, "2015-03-02", 2)
    base.talk(almost, "2015-03-01 11:59", 1, 1)                                  # 729 days and 23:59
    for year in (2013, 2014, 2015):
        base.talk(steady, f"{year}-06-06")
    con = base.seal()

    year = rewind.year(con, 2015, now=NOW)
    assert year["back_total"] == 1
    assert year["back"] == [{"pid": back, "back_day": "2015-03-01", "silent_years": 2, "days": 3,
                             "ref": "chat:55", "at": returned}]
    assert year["new_total"] == 0 and year["totals"]["people"] == 3
    strip = {y["year"]: y["back"] for y in rewind.life(con, now=NOW)["years"]}
    assert strip == {2013: 0, 2014: 0, 2015: 1}
    api = rewind_api.get_year(con, year="2015", now=NOW)["back"]
    assert [(p["name"], p["thread"], p["at"], p["silent_years"]) for p in api] == [
        ("Voltou Inventado", "chat:55", returned, 2)]
    # Among the people of the year both are "back" (no contact the year before), reunion or not.
    moves = {base.name[p["pid"]]: p["move"] for p in year["people"]}
    assert moves == {"Voltou Inventado": "back", "Quase Inventada": "back", "Lia Montenegro": "down"}


def test_missed_people_mattered_before_and_say_when_they_came_back(make_base):
    base = make_base()
    returned, silent, few, one_way, present, long_ago, steady = (base.person(name) for name in (
        "Voltou Depois", "Sem Contato Desde", "Poucos Dias", "Só Recebia", "Continua Presente", "Faz Muito Tempo",
        "Lia Montenegro"))
    for year in range(2014, 2019):
        base.talk(steady, f"{year}-02-02")                   # every year has someone
    base.days(returned, "2012-03-01", 3)
    base.days(returned, "2013-03-01", 2)
    base.days(returned, "2014-03-01", 2)
    base.talk(returned, "2018-07-07")
    base.days(silent, "2014-11-11", 10)
    base.days(few, "2014-05-01", 5)
    base.days(one_way, "2014-05-01", 8, n_in=2, n_out=0)
    base.days(present, "2013-05-01", 9)
    base.talk(present, "2015-01-15")
    base.days(long_ago, "2011-05-01", 20)
    con = base.seal()

    year = rewind.year(con, 2015, now=NOW)
    assert year["missed_total"] == 2
    assert year["missed"] == [
        {"pid": silent, "last_day": "2014-11-20", "days_before": 10, "back_year": None},
        {"pid": returned, "last_day": "2014-03-02", "days_before": 7, "back_year": 2018},
    ]
    api = rewind_api.get_year(con, year="2015", now=NOW)["missed"]
    assert [(p["name"], p["back_year"]) for p in api] == [("Sem Contato Desde", None), ("Voltou Depois", 2018)]
    assert "thread" not in api[0]
    # The year after, "Continua Presente" is missed too (present until 2015); in 2018 nobody is.
    assert base.names(rewind.year(con, 2016, now=NOW)["missed"]) == ["Sem Contato Desde", "Continua Presente"]
    assert rewind.year(con, 2018, now=NOW)["missed"] == []


def test_the_longest_streak_joins_days_in_a_row_and_the_busiest_day_counts_people(make_base):
    base = make_base()
    lia, caio, nina = base.person("Lia Montenegro"), base.person("Caio Bergamo"), base.person("Nina Albrecht")
    base.days(lia, "2015-03-01", 5)                          # five days in a row...
    base.talk(lia, "2015-03-07")                             # ...and one after a day of silence
    base.days(caio, "2015-11-02", 3)
    base.days(caio, "2015-04-01", 6, step=2)                 # every other day: no streak
    base.days(nina, "2015-07-30", 2)
    for pid in (lia, caio, nina):
        base.talk(pid, "2015-06-13", 1, 1)                   # three people, six messages
        base.talk(pid, "2015-09-09", 1, 1)                   # the same again, later
        base.talk(pid, "2015-10-10", 1, 0)                   # three people, fewer messages
    base.talk(lia, "2015-08-01", 20, 20)                     # the most messages, two people only
    base.talk(caio, "2015-08-01", 1, 1)
    base.talk(lia, "2016-01-10")
    base.talk(lia, "2016-01-12")
    con = base.seal()

    records = rewind.year(con, 2015, now=NOW)["records"]
    assert records["busiest"] == {"day": "2015-06-13", "people": 3, "n": 6}
    assert records["streak"] == {"pid": lia, "from": "2015-03-01", "to": "2015-03-05", "days": 5}
    api = rewind_api.get_year(con, year="2015", now=NOW)["records"]["streak"]
    assert (api["name"], api["from"], api["to"], api["days"]) == ("Lia Montenegro", "2015-03-01", "2015-03-05", 5)
    assert "pid" not in api and api["uid"] == f"p{lia:09d}"
    quiet = rewind.year(con, 2016, now=NOW)["records"]
    assert quiet["streak"] is None and quiet["busiest"] == {"day": "2016-01-10", "people": 1, "n": 2}


def test_the_current_year_is_partial_and_a_year_outside_the_archive_is_empty(make_base):
    base = make_base()
    lia, caio, nina = base.person("Lia Montenegro"), base.person("Caio Bergamo"), base.person("Nina Albrecht")
    for pid in (lia, caio, nina):
        base.talk(pid, "2025-04-04")
        base.talk(pid, "2026-02-02")
    con = base.seal()

    current = rewind.year(con, 2026, now=NOW)
    assert (current["partial"], current["empty"], current["prev"], current["next"]) == (True, False, 2025, None)
    assert current["totals"]["days_total"] == date(2026, 11, 20).timetuple().tm_yday == 324
    earlier = rewind.year(con, 2025, now=NOW)
    assert (earlier["partial"], earlier["next"], earlier["totals"]["days_total"]) == (False, 2026, 365)
    # The same year read a year later is a whole year.
    later = rewind.year(con, 2026, now=_ts("2027-03-01"))
    assert (later["partial"], later["totals"]["days_total"], later["next"]) == (False, 365, None)
    for which in (1990, 2024, 2027, 2100):
        year = rewind_api.get_year(con, year=str(which), now=NOW)
        assert year["empty"] is True and year["partial"] is False and year["year"] == which
        assert year["totals"] == {"people": 0, "people_prev": 0, "days": 0, "days_total": 0, "n_in": 0, "n_out": 0, "calls": 0}
        assert (year["prev"], year["next"]) == ((None, 2025) if which < 2025 else (2026, None))
    for bad in ("1989", "2101", "", None, "dois mil", "2015.5", 2015.0, True):
        with pytest.raises(actions.BadRequest) as err:
            rewind_api.get_year(con, year=bad, now=NOW)
        assert err.value.code == "invalid_year"


# ---------------------------------------------------------------- who is named


def _left_out_base(make_base):
    """Three people the owner left out, each the most present of the story, and three others."""
    base = make_base()
    dnc, blocked, ex = base.person("Não Contatar"), base.person("Bloqueada No Aplicativo"), base.person("Ex Inventado")
    others = [base.person(name) for name in ("Lia Montenegro", "Caio Bergamo", "Nina Albrecht")]
    for year in (2013, 2014, 2015):
        for pid, n in ((dnc, 30), (blocked, 25), (ex, 20), (others[0], 12), (others[1], 8), (others[2], 4)):
            base.days(pid, f"{year}-03-01", n)
        for pid in (dnc, blocked, ex, *others):
            base.talk(pid, f"{year}-10-10")
        for month in (5, 6, 7):
            base.days(dnc, f"{year}-{month:02d}-01", 15)    # four long runs of days in a row, all of one person
    con = base.seal()
    _do_not_contact(con, dnc)
    _blocked(con, blocked)
    _said(con, ex, {"romance": "passado"})
    return base, con, (dnc, blocked, ex, *others)


def test_people_left_out_count_but_are_not_named_unless_the_setting_says_so(make_base):
    base, con, (dnc, blocked, ex, lia, caio, nina) = _left_out_base(make_base)

    def named() -> dict:
        year = rewind.year(con, 2014, now=NOW)
        day = rewind.today(con, day=date(2026, 10, 10), now=NOW)
        assert year["totals"]["people"] == 6 and year["totals"]["people_prev"] == 6        # everyone counts, always
        assert day["total_people"] == 6 and day["total_years"] == 3
        assert all(len(group["people"]) + group["more"] == 6 for group in day["years"])
        assert [p["rank"] for p in year["people"]] == list(range(1, len(year["people"]) + 1))
        return {"people": base.names(year["people"]), "streak": base.name[year["records"]["streak"]["pid"]],
                "day": [base.names(group["people"]) for group in day["years"]],
                "lanes": {base.name[lane["pid"]] for lane in rewind.life(con, now=NOW)["eras"]["lanes"]}}

    everyone = ["Não Contatar", "Bloqueada No Aplicativo", "Ex Inventado", "Lia Montenegro", "Caio Bergamo", "Nina Albrecht"]
    # Default: do not contact, blocked and former partners count, and nobody reads their names.
    seen = named()
    # The longest streak is the longest of someone who may be named, however many longer ones the others have.
    assert seen["people"] == everyone[3:] and seen["streak"] == "Lia Montenegro"
    assert rewind.year(con, 2014, now=NOW)["records"]["streak"] == {
        "pid": lia, "from": "2014-03-01", "to": "2014-03-12", "days": 12}
    assert seen["day"] == [everyone[3:]] * 3 and seen["lanes"] == set(everyone[3:])
    year = rewind.year(con, 2013, now=NOW)
    assert year["new_total"] == 6 and base.names(year["new"]) == everyone[3:]
    api = json.dumps([rewind_api.get_year(con, year="2014", now=NOW), rewind_api.get_life(con, now=NOW),
                      rewind_api.get_today(con, day="2026-10-10", now=NOW)], ensure_ascii=False)
    assert "Lia Montenegro" in api and not any(name in api for name in everyone[:3])

    # A block stops counting as "do not contact": that person is named again, in their place.
    settings.save({"blocked_as_do_not_contact": False})
    assert named()["people"] == ["Bloqueada No Aplicativo", *everyone[3:]]
    # Former partners are no longer kept out of suggestions: named again too.
    settings.save({"exclude_past_romance": False})
    seen = named()
    assert seen["people"] == everyone[1:] and seen["streak"] == "Bloqueada No Aplicativo"
    assert seen["day"] == [everyone[1:4]] * 3
    settings.save({"blocked_as_do_not_contact": True, "exclude_past_romance": True})
    assert named()["people"] == everyone[3:]

    # The owner asks to see them in the story: everyone is named, in the order of the days.
    settings.save({"rewind_show_kept_out": True})
    seen = named()
    assert seen["people"] == everyone and seen["streak"] == "Não Contatar"
    assert rewind.year(con, 2014, now=NOW)["records"]["streak"]["days"] == 30
    assert seen["day"] == [everyone[:3]] * 3 and seen["lanes"] == set(everyone[:3])
    assert base.names(rewind.year(con, 2013, now=NOW)["new"]) == everyone
    assert rewind_api.get_life(con, now=NOW)["shows_kept_out"] is True
    shown = rewind_api.get_year(con, year="2014", now=NOW)["people"][0]
    assert (shown["name"], shown["dnc"], shown["dnc_owner"], shown["rank"]) == ("Não Contatar", True, True, 1)
    # hidden() is the one rule behind all of it.
    assert rewind.hidden(con, [dnc, blocked, ex, lia], suggestion=False) == set()
    assert rewind.hidden(con, [dnc, blocked, ex, lia], suggestion=True) == {dnc, blocked, ex}
    settings.save({"rewind_show_kept_out": False})
    assert rewind.hidden(con, [dnc, blocked, ex, lia], suggestion=False) == {dnc, blocked, ex}
    assert rewind.hidden(con, [], suggestion=True) == set()


def test_missed_and_traditions_never_name_someone_left_out_whatever_the_setting(make_base):
    base = make_base()
    dnc, ex, company, lia = (base.person(name) for name in ("Não Contatar", "Ex Inventado", "Virou Empresa", "Lia Montenegro"))
    caio = base.person("Caio Bergamo")
    for year in range(2019, 2024):
        base.talk(caio, f"{year}-02-02")                     # someone in every year, on another date
    for pid in (dnc, ex, company, lia):
        for year in (2019, 2020, 2021, 2022):
            base.talk(pid, f"{year}-06-15", 2, 1)            # they write every year around the same date...
            base.talk(pid, f"{year}-06-16", 1, 1)
        base.days(pid, "2022-09-01", 6)                      # ...mattered in 2022, and went silent
    con = base.seal()
    _do_not_contact(con, dnc)
    _said(con, ex, {"romance": "passado"})
    _said(con, company, {"nao_pessoa": "atual"})             # the owner's word; the ranking has not been redone yet

    for show in (False, True):
        settings.save({"rewind_show_kept_out": show})
        year = rewind.year(con, 2023, now=NOW)
        assert year["missed_total"] == 4 and base.names(year["missed"]) == ["Lia Montenegro"]
        day = rewind.today(con, day=date(2026, 6, 15), now=NOW)
        assert base.names(day["traditions"]) == ["Lia Montenegro"]
        api = json.dumps([rewind_api.get_year(con, year="2023", now=NOW)["missed"],
                          rewind_api.get_today(con, day="2026-06-15", now=NOW)["traditions"]], ensure_ascii=False)
        assert "Lia Montenegro" in api and "Não Contatar" not in api and "Ex Inventado" not in api
        # In the history of a year the setting decides for people; someone called a company is never named.
        history = ["Não Contatar", "Ex Inventado", "Lia Montenegro"] if show else ["Lia Montenegro"]
        assert base.names(rewind.year(con, 2022, now=NOW)["people"]) == [*history, "Caio Bergamo"]
        on_day = [base.names(group["people"]) for group in day["years"]]
        assert on_day == [history] * 4 and all(group["more"] == 4 - len(history) for group in day["years"])
        assert rewind.year(con, 2022, now=NOW)["totals"]["people"] == 5       # counted until the next rebuild


# ---------------------------------------------------------------- this date in earlier years


def test_on_this_day_lists_earlier_years_only_oldest_first(make_base):
    base = make_base()
    lia, caio, nina, otto, ruth = (base.person(name) for name in (
        "Lia Montenegro", "Caio Bergamo", "Nina Albrecht", "Otto Vasquez", "Ruth Okafor"))
    early = base.person("Antes Da História")
    base.talk(early, "2001-06-15")                           # a year with one person: before the story starts
    base.talk(caio, "2009-01-01")
    first = base.talk(lia, "2010-06-15 08:00", 2, 1, ref="chat:10")
    base.talk(lia, "2010-06-15 20:00", 1, 0, channel="email", ref="email:tarde")
    base.talk(caio, "2010-06-15 09:00", 3, 3, channel="signal")
    base.talk(nina, "2010-06-15 10:00", 1, 0)
    base.talk(otto, "2010-06-15 11:00", 0, 1)
    base.talk(ruth, "2010-06-15 12:00", 1, 1)
    base.talk(lia, "2012-06-14 12:00", 5, 5)                 # the day before and the day after: not this date
    base.talk(lia, "2012-06-16 12:00", 5, 5)
    again = base.talk(lia, "2018-06-15 15:00", 0, 2, calls=1)
    phoned = base.person("Só Ligou Nesse Dia")
    base.talk(phoned, "2018-06-15 16:00", 0, 0, calls=2)     # calls are not messages: a day of calls only is not listed
    base.talk(phoned, "2014-06-15 16:00", 0, 0, calls=1)     # ...and a year with nothing else is not counted
    base.talk(lia, "2026-06-15 07:00", 4, 4)                 # today itself is not a memory
    base.talk(caio, "2027-06-15 07:00", 4, 4)
    con = base.seal()

    day = rewind.today(con, day=date(2026, 6, 15), now=NOW)
    assert (day["day"], day["tz"], day["total_years"], day["total_people"]) == ("2026-06-15", 0, 2, 5)
    assert [(g["year"], g["years_ago"], g["more"]) for g in day["years"]] == [(2010, 16, 2), (2018, 8, 0)]
    assert base.names(day["years"][0]["people"]) == ["Caio Bergamo", "Lia Montenegro", "Ruth Okafor"]
    row = day["years"][0]["people"][1]
    assert row == {"pid": lia, "channel": "whatsapp", "messages": 4, "n_in": 3, "n_out": 1, "first": True,
                   "ref": "chat:10", "at": first, "words": None}          # the busiest thread of the day
    assert day["years"][0]["people"][0]["first"] is False                 # Caio had written the year before
    assert day["years"][1]["people"] == [{"pid": lia, "channel": "whatsapp", "messages": 2, "n_in": 0, "n_out": 2,
                                          "first": False, "ref": f"chat:{lia}", "at": again, "words": None}]
    assert rewind.year(con, 2018, now=NOW)["totals"]["calls"] == 3                 # the year keeps them, apart
    assert day["traditions"] == []
    # Read a year later, this year's conversation is a memory too.
    later = rewind.today(con, day=date(2027, 6, 15), now=_ts("2027-06-15"))
    assert [(g["year"], g["years_ago"]) for g in later["years"]] == [(2010, 17), (2018, 9), (2026, 1)]
    api = rewind_api.get_today(con, day="2026-06-15", tz="0", now=NOW)
    assert [[p["name"] for p in g["people"]] for g in api["years"]] == [
        ["Caio Bergamo", "Lia Montenegro", "Ruth Okafor"], ["Lia Montenegro"]]
    assert api["years"][0]["people"][1]["thread"] == "chat:10" and not _keys(api) & {"pid", "ref", "person_id"}


def test_on_this_day_follows_the_owners_time_zone(make_base):
    base = make_base()
    lia, caio, nina = base.person("Lia Montenegro"), base.person("Caio Bergamo"), base.person("Nina Albrecht")
    for pid in (lia, caio, nina):
        base.talk(pid, "2018-01-10")
    base.talk(lia, "2020-12-25 01:30")           # still the 24th in the evening, three hours west of UTC
    base.talk(caio, "2019-12-24 22:30")          # already the 25th, two hours east of UTC
    base.talk(nina, "2019-02-28 22:30")          # 1 March, three hours east, in a year without 29 February
    base.talk(nina, "2021-03-01 01:00")          # 28 February, three hours west
    con = base.seal()

    def who(day: str, tz: int) -> list[tuple[int, str]]:
        answer = rewind.today(con, day=date.fromisoformat(day), tz=tz, now=NOW)
        assert answer["tz"] == tz and answer["day"] == day
        return [(g["year"], base.name[p["pid"]]) for g in answer["years"] for p in g["people"]]

    assert who("2026-12-24", -180) == [(2019, "Caio Bergamo"), (2020, "Lia Montenegro")]
    assert who("2026-12-25", -180) == []
    assert who("2026-12-25", 0) == [(2020, "Lia Montenegro")]
    assert who("2026-12-24", 0) == [(2019, "Caio Bergamo")]
    assert who("2026-12-25", 120) == [(2019, "Caio Bergamo"), (2020, "Lia Montenegro")]
    assert who("2026-12-24", 120) == []
    assert who("2026-03-01", 180) == [(2019, "Nina Albrecht"), (2021, "Nina Albrecht")]
    assert who("2026-03-01", 0) == [(2021, "Nina Albrecht")]
    assert who("2026-02-28", -180) == [(2019, "Nina Albrecht"), (2021, "Nina Albrecht")]
    assert who("2026-02-28", 0) == [(2019, "Nina Albrecht")]
    # The page's parameters, as text: the same answer.
    api = rewind_api.get_today(con, day="2026-12-24", tz="-180", now=NOW)
    assert [(g["year"], g["people"][0]["name"]) for g in api["years"]] == [(2019, "Caio Bergamo"), (2020, "Lia Montenegro")]
    assert api["tz"] == -180


def test_28_february_takes_29_february_in_a_common_year(make_base):
    base = make_base()
    lia, caio, nina = base.person("Lia Montenegro"), base.person("Caio Bergamo"), base.person("Nina Albrecht")
    for pid in (lia, caio, nina):
        base.talk(pid, "2018-01-10")
    base.talk(lia, "2020-02-29")
    base.talk(caio, "2019-02-28")
    base.talk(nina, "2019-03-01")
    con = base.seal()

    def who(day: str, now: int = NOW) -> list[tuple[int, str]]:
        answer = rewind.today(con, day=date.fromisoformat(day), now=now)
        return [(g["year"], base.name[p["pid"]]) for g in answer["years"] for p in g["people"]]

    assert who("2026-02-28") == [(2019, "Caio Bergamo"), (2020, "Lia Montenegro")]     # a common year: both days
    assert who("2026-03-01") == [(2019, "Nina Albrecht")]
    leap = _ts("2028-03-05")
    assert who("2028-02-28", leap) == [(2019, "Caio Bergamo")]                          # a leap year: each its own
    assert who("2028-02-29", leap) == [(2020, "Lia Montenegro")]
    with pytest.raises(actions.BadRequest) as err:
        rewind_api.get_today(con, day="2027-02-29", now=NOW)
    assert err.value.code == "invalid_day"


def _mail(con, me: int, email: str, name: str, when: str, subject: str, *, mine: bool = False,
          thread: str | None = None) -> int:
    """One personal mail between the owner and `email`, with or without a Gmail thread."""
    mid = con.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM messages").fetchone()[0]
    other = con.execute("SELECT id FROM addresses WHERE email = ?", (email,)).fetchone()
    other = other[0] if other else con.execute(
        "INSERT INTO addresses(email, domain) VALUES (?, ?)", (email, email.split("@")[1])).lastrowid
    con.execute(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject, body, body_new, body_kind,"
        " n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, 'Texto inventado.', 'Texto inventado.', 'plain', 0, 300)",
        (mid, f"gm{mid}", thread, f"<{mid}@rewind.example>", _ts(when), _ts(when), subject))
    sender, rcpt = (me, other) if mine else (other, me)
    con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', ?)", (mid, sender, "Alex Exemplo" if mine else name))
    con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', ?)", (mid, rcpt, name if mine else "Alex Exemplo"))
    con.execute("INSERT INTO message_labels VALUES (?, ?)", (mid, "Sent" if mine else "Inbox"))
    return mid


def _chat(con, phone: str, name: str, lines: list[tuple[str, bool, str | None]]) -> int:
    """A one-to-one chat: (when, mine, text) per message; a text of None is a photo."""
    iid = db.identity_id(con, "phone", phone)
    db.add_card(con, "whatsapp", "whatsapp", [("phone", phone, "", phone)], name=name)
    tid = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', ?, NULL, 0)",
                      (f"whatsapp-{phone}",)).lastrowid
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid))
    con.executemany(
        "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
        [(tid, _ts(when), None if mine else iid, int(mine), "text" if text is not None else "media", text,
          int(text is None)) for when, mine, text in lines])
    return tid


def test_on_this_day_carries_the_first_words_and_a_thread_messages_can_open(tmp_path, monkeypatch):
    """The whole way, from raw mail and chats through the real build to an address Messages opens."""
    from test_news import _init_mail_base

    path = tmp_path / "palavras.db"
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(paths, "DB", path)
    con = db.connect()
    me = _init_mail_base(con)
    long_line = "Lembrei de você hoje, " + "que saudade daquele tempo " * 8
    chat = _chat(con, "+5511900000001", "Lia Montenegro", [
        ("2019-06-15 10:00", True, "Oi, cheguei bem"),
        ("2019-06-15 10:04", False, " \n\u00a0\t"),                      # line breaks and blanks: nothing to read
        ("2019-06-15 10:05", False, None),                               # then a photo: no words in it
        ("2019-06-15 10:06", False, "Que bom!   Me liga\n depois"),
        ("2019-06-15 10:07", False, "Beijos"),
    ])
    alone = _chat(con, "+5511900000002", "Caio Bergamo", [
        ("2018-03-03 09:00", False, "Tudo certo por aqui"),
        ("2019-06-15 18:00", True, long_line),                           # only the owner wrote that day
        ("2019-06-15 18:01", True, "E aí?"),
    ])
    _mail(con, me, "nina@rewind.example", "Nina Albrecht", "2019-01-10 09:00", "Notícias", thread="th-antigo")
    _mail(con, me, "nina@rewind.example", "Nina Albrecht", "2019-01-11 09:00", "Re: Notícias", mine=True, thread="th-antigo")
    with_thread = _mail(con, me, "nina@rewind.example", "Nina Albrecht", "2019-06-15 08:00", "Fotos  da viagem",
                        thread="th-fotos")
    _mail(con, me, "nina@rewind.example", "Nina Albrecht", "2019-06-15 08:30", "Re: Fotos da viagem", mine=True,
          thread="th-fotos")
    lone = _mail(con, me, "otto@rewind.example", "Otto Vasquez", "2019-06-15 07:00", "Re: Almoço de sábado", mine=True)
    _mail(con, me, "otto@rewind.example", "Otto Vasquez", "2019-06-16 07:00", "Re: Almoço de sábado")
    con.commit()
    now = _ts("2026-06-15 12:00")
    monkeypatch.setattr(time, "time", lambda: float(now))
    identity._derive(con)
    con.close()
    people.build_people()

    con = db.connect()
    answer = rewind_api.get_today(con, day="2026-06-15", tz="0", now=now)
    assert [g["year"] for g in answer["years"]] == [2019]
    rows = {p["name"]: p for p in answer["years"][0]["people"]}
    assert answer["years"][0]["more"] == 1 and len(rows) == 3 and answer["total_people"] == 4
    assert rows["Lia Montenegro"]["words"] == {"text": "Que bom! Me liga depois", "mine": False}
    assert (rows["Lia Montenegro"]["thread"], rows["Lia Montenegro"]["channel"]) == (f"chat:{chat}", "whatsapp")
    assert (rows["Lia Montenegro"]["messages"], rows["Lia Montenegro"]["first"]) == (5, True)
    assert rows["Nina Albrecht"]["words"] == {"text": "Fotos da viagem", "mine": False}
    assert rows["Nina Albrecht"]["thread"] == "email:th-fotos" and rows["Nina Albrecht"]["first"] is False
    said = rows["Caio Bergamo"]["words"]
    assert said["mine"] is True and len(said["text"]) <= rewind.WORDS_MAX == 140 and said["text"].endswith("…")
    assert said["text"].startswith("Lembrei de você hoje, que saudade") and rows["Caio Bergamo"]["thread"] == f"chat:{alone}"
    # Each row opens in Messages at that moment: the thread exists and the window holds that message.
    for row in rows.values():
        opened = messages_api.get_thread(con, row["thread"], around=f"{row['at']}:0")
        assert opened["id"] == row["thread"] and row["at"] in [m["ts"] for m in opened["messages"]], row["thread"]

    # Mail without a Gmail thread: the stream calls it 'email:m<id>', Messages groups it by subject.
    assert con.execute("SELECT thread_ref FROM interactions WHERE ts = ?", (_ts("2019-06-15 07:00"),)).fetchone() == (
        f"email:m{lone}",)
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    thread = rewind_api._thread(con, have, f"email:m{lone}")
    assert thread == messages_api.email_thread_id(None, "Re: Almoço de sábado", lone) and thread.startswith("email:s:")
    opened = messages_api.get_thread(con, thread, around=f"{_ts('2019-06-15 07:00')}:0")
    assert [m["ts"] for m in opened["messages"]] == [_ts("2019-06-15 07:00"), _ts("2019-06-16 07:00")]
    assert rewind.words(con, f"email:m{lone}", _ts("2019-06-15 00:00"), _ts("2019-06-16 00:00")) == {
        "text": "Re: Almoço de sábado", "mine": True}
    assert rewind_api._thread(con, have, f"email:m{with_thread}") == f"email:m{with_thread}"   # a Gmail thread of that name
    assert rewind_api._thread(con, have, "chat:12") == "chat:12"
    assert rewind_api._thread(con, have, "email:") is None and rewind_api._thread(con, have, None) is None
    # Nothing to show: a day without text, a thread that is not there.
    assert rewind.words(con, f"chat:{chat}", _ts("2019-06-16 00:00"), _ts("2019-06-17 00:00")) is None
    assert rewind.words(con, "chat:999", 0, now) is None and rewind.words(con, "email:nada", 0, now) is None
    assert rewind.words(con, None, 0, now) is None
    # Only blank texts from them: the owner's words, as when only the owner wrote.
    assert rewind.words(con, f"chat:{chat}", _ts("2019-06-15 00:00"), _ts("2019-06-15 10:06")) == {
        "text": "Oi, cheguei bem", "mine": True}
    con.close()


# ---------------------------------------------------------------- traditions


def _tradition_base(make_base):
    base = make_base()
    yearly, twice, daily, mine, old, near = (base.person(name) for name in (
        "Todo Ano Escreve", "Só Duas Vezes", "Fala Todo Dia", "Só Eu Escrevo", "Faz Tempo Demais", "Uns Dias Antes"))
    for year in (2021, 2022, 2023):
        base.talk(yearly, f"{year}-06-15", 1, 1, ref=f"chat:{year}")
    last = base.talk(yearly, "2024-06-15 09:00", 1, 0, channel="email", ref="email:ultima")
    base.talk(yearly, "2024-06-15 09:30", 0, 1, ref="chat:resposta")              # the owner's answer, elsewhere
    for year in (2023, 2024):
        base.talk(twice, f"{year}-06-15", 1, 1)
    for year in (2022, 2023, 2024):
        base.days(daily, f"{year}-01-01", 200)                                    # the date among two hundred days
        base.talk(mine, f"{year}-06-15", 0, 2)                                    # they never wrote around it
    for year in (2015, 2016, 2017):
        base.talk(old, f"{year}-06-15", 1, 1)
    for when in ("2022-06-12", "2023-06-18", "2025-06-15"):
        base.talk(near, when, 1, 1)
    return base, (yearly, twice, daily, mine, old, near), last


def test_a_tradition_needs_three_seasons_and_a_daily_contact_is_not_one(make_base):
    base, (yearly, twice, daily, mine, old, near), last = _tradition_base(make_base)
    con = base.seal()

    day = rewind.today(con, day=date(2026, 6, 15), now=NOW)
    assert day["traditions"] == [
        {"pid": yearly, "seasons": 4, "first_year": 2021, "last_year": 2024, "this_year": False,
         "ref": "email:ultima", "at": last},                 # the last time they wrote, in the thread it was in
        {"pid": near, "seasons": 3, "first_year": 2022, "last_year": 2025, "this_year": False,
         "ref": f"chat:{near}", "at": _ts("2025-06-15")},
    ]
    api = rewind_api.get_today(con, day="2026-06-15", now=NOW)["traditions"]
    assert [(p["name"], p["seasons"], p["thread"], p["at"]) for p in api] == [
        ("Todo Ano Escreve", 4, "email:ultima", last), ("Uns Dias Antes", 3, f"chat:{near}", _ts("2025-06-15"))]
    # Four days from the date is outside the window: one season less, and no tradition.
    assert base.names(rewind.today(con, day=date(2026, 6, 19), now=NOW)["traditions"]) == []
    assert base.names(rewind.today(con, day=date(2026, 6, 16), now=NOW)["traditions"]) == ["Todo Ano Escreve"]
    # Five years after the last season it is still remembered; later it is not.
    assert base.names(rewind.today(con, day=date(2029, 6, 15), now=_ts("2029-06-15"))["traditions"]) == [
        "Todo Ano Escreve", "Uns Dias Antes"]
    assert base.names(rewind.today(con, day=date(2030, 6, 15), now=_ts("2030-06-15"))["traditions"]) == ["Uns Dias Antes"]
    assert rewind.TRADITION_MIN_SEASONS == 3 and rewind.TRADITION_RECENT_YEARS == 5


def test_traditions_cross_the_new_year(make_base):
    base = make_base()
    faithful, same_season = base.person("Sempre Na Virada"), base.person("Dois Dias Seguidos")
    for when in ("2022-12-30", "2023-12-31", "2025-01-01"):
        base.talk(faithful, when, 1, 1)                      # three turns of the year, some before midnight, some after
    for when in ("2023-12-31", "2024-01-01", "2024-12-31", "2025-01-02"):
        base.talk(same_season, when, 1, 1)                   # three calendar years, two turns of the year
    base.talk(faithful, "2025-12-30", 1, 0)                  # this turn of the year, already
    con = base.seal()

    for today in (date(2026, 1, 1), date(2025, 12, 31)):
        day = rewind.today(con, day=today, now=_ts("2026-01-02"))
        assert day["traditions"] == [{"pid": faithful, "seasons": 3, "first_year": 2022, "last_year": 2025,
                                      "this_year": True, "ref": f"chat:{faithful}", "at": _ts("2025-01-01")}], today
    # In the middle of the year a season is a calendar year: three for both, on other dates.
    assert rewind.today(con, day=date(2026, 6, 15), now=NOW)["traditions"] == []


def test_a_tradition_already_kept_this_year_says_so(make_base):
    base, (yearly, _, _, _, _, near), _ = _tradition_base(make_base)
    base.talk(yearly, "2026-06-13 08:00", 0, 1)              # the owner wrote first this year, two days before
    base.talk(near, "2026-06-10 08:00", 1, 1)                # five days before: not around the date
    con = base.seal()

    day = rewind.today(con, day=date(2026, 6, 15), now=NOW)
    assert [(base.name[p["pid"]], p["this_year"], p["seasons"]) for p in day["traditions"]] == [
        ("Todo Ano Escreve", True, 4), ("Uns Dias Antes", False, 3)]
    api = rewind_api.get_today(con, day="2026-06-15", tz="0", now=NOW)["traditions"]
    assert [p["this_year"] for p in api] == [True, False] and not _keys(api) & {"pid", "ref"}


def test_a_tradition_is_more_days_around_the_date_than_chance_would_give(make_base):
    """How many days around the date are enough depends on how often the person is in touch at
    all: the same three or four days are a tradition for one and chance for the next."""
    base = make_base()
    cases = {"Três Dias Em Doze": (3, 12), "Três Dias Em Treze": (3, 13),
             "Quatro Dias Em Vinte E Sete": (4, 27), "Quatro Dias Em Vinte E Oito": (4, 28)}
    for name, (around, in_all) in cases.items():
        pid = base.person(name)
        for year in range(2025 - around, 2025):
            base.talk(pid, f"{year}-06-15", 1, 1)                # one day around the date, each season
        base.days(pid, "2020-09-01", in_all - around)            # the other days, far from the date
    con = base.seal()

    day = rewind.today(con, day=date(2026, 6, 15), now=NOW)
    assert base.names(day["traditions"]) == ["Quatro Dias Em Vinte E Sete", "Três Dias Em Doze"]
    assert rewind._chance(3, 12, 7) <= rewind.TRADITION_CHANCE == 0.002 < rewind._chance(3, 13, 7)
    assert rewind._chance(4, 27, 7) <= rewind.TRADITION_CHANCE < rewind._chance(4, 28, 7)
    # Nothing around the date is certain to happen by chance; with no contact at all, anything is a surprise.
    assert rewind._chance(0, 40, 7) == 1.0 and rewind._chance(3, 0, 7) == 0.0
    assert rewind._chance(21, 600, 7) > rewind._chance(22, 600, 7) > rewind._chance(22, 500, 7)


def test_contact_spread_at_random_over_the_years_makes_no_tradition(make_base):
    base = make_base()
    rnd = random.Random(7)
    first = date(2016, 1, 1)
    for k in range(60):                                          # twenty to eighty days each, anywhere in ten years
        pid = base.person(f"Ao Acaso Inventada {k}")
        for offset in rnd.sample(range(3650), rnd.randint(20, 80)):
            base.talk(pid, (first + timedelta(days=offset)).isoformat(), 1, 1)
    con = base.seal()

    for today in (date(2026, 2, 10), date(2026, 6, 15), date(2026, 12, 30)):
        # Chance alone puts some of them around the date in three years or more...
        window = rewind._month_days([today], around=rewind.TRADITION_HALF_WINDOW)
        by_chance = con.execute(
            "SELECT COUNT(*) FROM (SELECT person_id FROM interactions WHERE substr(day, 6) IN (SELECT value FROM json_each(?))"
            " GROUP BY person_id HAVING COUNT(DISTINCT substr(day, 1, 4)) >= 3)", (json.dumps(window),)).fetchone()[0]
        assert by_chance >= 2, today
        # ...and none of them is called a tradition.
        assert rewind.today(con, day=today, now=NOW)["traditions"] == [], today


def test_traditions_count_this_season_on_the_same_days_as_the_earlier_ones(make_base):
    base = make_base()
    lia = base.person("Lia Montenegro")
    for year in (2023, 2024, 2025):
        base.talk(lia, f"{year}-06-15", 1, 1)
    base.talk(lia, "2026-06-12 01:00", 1, 0)     # this year, three days before: 11 June in the evening west of UTC
    con = base.seal()

    for tz in (-180, 0, 540):                    # whatever the owner's clock: this year's message is this season
        day = rewind.today(con, day=date(2026, 6, 15), tz=tz, now=NOW)
        assert day["traditions"] == [{"pid": lia, "seasons": 3, "first_year": 2023, "last_year": 2025,
                                      "this_year": True, "ref": f"chat:{lia}", "at": _ts("2025-06-15")}], tz


# ---------------------------------------------------------------- over HTTP


@pytest.mark.parametrize("module", ["news_api", "rewind_api", "server"])
def test_any_of_the_web_modules_can_be_the_first_one_loaded(module):
    """What's new, Rewind and the server load each other: whichever a program asks for first,
    the three must load (a fresh interpreter each time, so nothing is loaded already)."""
    done = subprocess.run([sys.executable, "-c", f"import contacts.web.{module}"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-600:]


def test_rewind_api_needs_the_key_and_rejects_bad_parameters(make_base):
    base = make_base()
    lia, caio, nina = base.person("Lia Montenegro"), base.person("Caio Bergamo"), base.person("Nina Albrecht")
    for pid in (lia, caio, nina):
        base.talk(pid, "2015-06-15")
        base.talk(pid, "2016-06-15")
    base.seal()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(path: str, key: str | None = srv.key):
        request = urllib.request.Request(url + path, headers={"Accept": "application/json",
                                                              **({"X-Contatos-Key": key} if key else {})})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read() or b"{}")

    try:
        for path in ("/api/rewind/life", "/api/rewind/year?year=2015", "/api/rewind/today?day=2020-06-15&tz=-180"):
            assert call(path, key=None)[0] == 401, path
            assert call(path, key="chave-errada")[0] == 401, path
            assert call(path)[0] == 200, path
        status, life = call("/api/rewind/life")
        assert life["span"]["first"] == 2015 and [y["people"] for y in life["years"]][:2] == [3, 3]
        status, year = call("/api/rewind/year?year=2016")
        assert year["totals"]["people"] == 3 and len(year["people"]) == 3 and year["people"][0]["name"]
        status, today = call("/api/rewind/today?day=2020-06-15&tz=-180")
        assert (today["day"], today["tz"], [g["year"] for g in today["years"]]) == ("2020-06-15", -180, [2015, 2016])
        assert call("/api/rewind/today")[1]["tz"] == 0
        bad = {
            "invalid_param": ("/api/rewind/life?year=2015", "/api/rewind/year?year=2015&day=2015-01-01",
                              "/api/rewind/today?day=2020-06-15&now=1", "/api/rewind/today?year=2015"),
            # "%C2%B2" is a superscript two and "%EF%BC%92..." a year in full-width digits: digits to
            # `str.isdigit`, not numbers to `int`.
            "invalid_year": ("/api/rewind/year", "/api/rewind/year?year=", "/api/rewind/year?year=1989",
                             "/api/rewind/year?year=2101", "/api/rewind/year?year=dois", "/api/rewind/year?year=2015.5",
                             "/api/rewind/year?year=%C2%B2", "/api/rewind/year?year=%EF%BC%92%EF%BC%90%EF%BC%91%EF%BC%95",
                             "/api/rewind/year?year=" + "9" * 5000),
            # A day outside the years the stream can hold is no day to look back from (0001-01-02 is
            # three days from the first date there is).
            "invalid_day": ("/api/rewind/today?day=2021-02-29", "/api/rewind/today?day=20210101",
                            "/api/rewind/today?day=2021-1-1", "/api/rewind/today?day=hoje",
                            "/api/rewind/today?day=2021-13-01", "/api/rewind/today?day=0001-01-02",
                            "/api/rewind/today?day=1989-12-31", "/api/rewind/today?day=2101-01-01"),
            "invalid_tz": ("/api/rewind/today?tz=841", "/api/rewind/today?tz=-841", "/api/rewind/today?tz=leste",
                           "/api/rewind/today?day=2020-06-15&tz=1.5", "/api/rewind/today?tz=%C2%B2"),
            "invalid_limit": ("/api/news?limit=%C2%B2",),       # What's new reads its numbers the same way
        }
        for code, paths_ in bad.items():
            for path in paths_:
                status, answer = call(path)
                assert (status, answer.get("code")) == (400, code), path
        assert call("/api/rewind/today?tz=840")[0] == 200 and call("/api/rewind/today?tz=-840")[0] == 200
        assert call("/api/rewind/year?year=1990")[1]["empty"] is True
        assert call("/api/rewind/today?day=1990-01-01")[0] == 200 and call("/api/rewind/today?day=2100-12-31")[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------- the demo and the scale


def test_rewind_tells_the_demo_a_year_with_people_reunions_and_traditions(tmp_path, monkeypatch):
    import demo

    monkeypatch.setattr(db, "DB", db.DB)          # demo.generate points the code at its base: put it back after
    monkeypatch.setattr(paths, "DB", paths.DB)
    demo.generate(tmp_path / "demo.db", n_people=160, quiet=True)
    con = db.connect()
    try:
        life = rewind_api.get_life(con)
        assert len(life["years"]) >= 25 and len(life["eras"]["lanes"]) >= 6
        assert all(y["people"] >= y["new"] + y["back"] for y in life["years"])
        year = rewind_api.get_year(con, year="2015")
        assert len(year["people"]) == 10 and len(year["new"]) >= 3 and len(year["back"]) >= 1 and len(year["missed"]) >= 3
        assert year["records"]["busiest"] and year["records"]["streak"] and len(year["days"]) > 200
        bar = next(y for y in life["years"] if y["year"] == 2015)
        assert (bar["people"], bar["new"], bar["back"]) == (year["totals"]["people"], year["new_total"], year["back_total"])
        for which in demo.REWIND_REUNIONS:
            assert rewind_api.get_year(con, year=str(which))["back_total"] >= 1, which
        today = rewind_api.get_today(con, day=demo.rewind_day(), tz="0")
        assert len(today["traditions"]) >= 3
        assert {p["this_year"] for p in today["traditions"]} == {True, False}
        with_words = [g["year"] for g in today["years"] if any(p["words"] for p in g["people"])]
        assert len(with_words) >= 5 and [g["year"] for g in today["years"]] == sorted(g["year"] for g in today["years"])
        for row in [p for g in today["years"] for p in g["people"]] + today["traditions"] + year["new"] + year["back"]:
            assert row["thread"] and row["at"]
            opened = messages_api.get_thread(con, row["thread"], around=f"{row['at']}:0")
            assert row["at"] in [m["ts"] for m in opened["messages"]]
        # The feature shows on other dates too: three people write around their own birthday.
        cast = demo.rewind_cast(demo.make_people(random.Random(7), 160))     # the same draw demo.generate made
        assert [len(cast[key]) for key in ("today", "birthday", "reunions")] == [3, 3, 4]
        for person in cast["birthday"]:
            other = rewind_api.get_today(con, day=demo.rewind_day()[:5] + person["birthday"][5:], tz="0")
            assert person["name"] in [p["name"] for p in other["traditions"]]
        assert {p["name"] for p in today["traditions"]} >= {p["name"] for p in cast["today"]}
        for which, person in cast["reunions"]:
            assert person["name"] in [p["name"] for p in rewind_api.get_year(con, year=str(which))["back"]], which
        # Nothing of the inside leaves: no row id of this build, no raw stream reference.
        for answer in (life, year, today):
            assert not _keys(answer) & {"pid", "person_id", "ref", "id"}
        uids = {row["uid"] for row in year["people"]}
        assert len(uids) == 10 and all(uid.startswith("p") for uid in uids)
    finally:
        con.close()


SCALE_NOW = _ts("2026-11-18 12:00")
SCALE_START = _ts("1996-01-01 00:00")


def _large_base(con) -> None:
    """30,000 people (1,500 of them companies, out of the ranking) and 450,000 rows over 30 years,
    written with set-based SQL:
    - 14 rows for each person, over one to four years from a first year of their own; for one
      person in twenty, two of them fall eight years away (a long silence, then a reunion);
    - 100 more for each of 280 people in touch all along, five days in a row at a time;
    - 10 more for each of 200 people who write around the same date ten years running."""
    db.ddl(con, db.PEOPLE_SCHEMA + closeness.SCHEMA)
    for statement in interactions.SCHEMA:
        con.execute(statement)
    con.execute("BEGIN")
    con.execute("""
        WITH RECURSIVE seq(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 30000)
        INSERT INTO people(id, uid, name, kind)
        SELECT n, printf('p%09d', n), 'Pessoa Inventada ' || n,
               CASE WHEN n % 20 = 0 THEN 'organizacao' ELSE 'pessoa' END FROM seq""")
    con.execute("INSERT INTO identities(id, kind, value) SELECT id, 'email', 'pessoa' || id || '@escala.example' FROM people")
    con.execute("INSERT INTO person_identities(person_id, identity_id) SELECT id, id FROM people")
    con.execute("""
        INSERT INTO closeness(person_id, today, peak, peak_from, peak_to, first_day, last_day, days)
        SELECT id, ROUND(100.0 / (1 + id % 500), 1), ROUND(100.0 / (1 + id % 200), 1), '2010-01', '2011-12',
               '2000-01-01', '2020-01-01', 14 FROM people WHERE kind = 'pessoa'""")
    insert = """
        INSERT INTO interactions(person_id, ts, day, channel, direction, chars, thread_ref, kind)
        SELECT pid, ts, date(ts, 'unixepoch'), CASE WHEN (pid + m) % 3 = 0 THEN 'email' ELSE 'whatsapp' END,
               CASE WHEN m % 2 = 0 THEN 'in' ELSE 'out' END, 80,
               CASE WHEN (pid + m) % 3 = 0 THEN 'email:t' || pid ELSE 'chat:' || pid END,
               CASE WHEN m = 11 AND pid % 7 = 0 THEN 'call' ELSE 'text' END
        FROM spread"""
    con.execute(f"""
        WITH RECURSIVE k(m) AS (SELECT 0 UNION ALL SELECT m + 1 FROM k WHERE m < 13),
        spread AS (
            SELECT p.id AS pid, k.m AS m,
                   :start + (p.id % 27) * 31557600
                   + ((p.id * 7919 + k.m * 104729) % ((1 + p.id % 4) * 365)) * 86400
                   + ((p.id * 31 + k.m * 977) % 86400)
                   + CASE WHEN p.id % 20 = 7 AND k.m >= 12
                          THEN (CASE WHEN p.id % 27 < 14 THEN 8 ELSE -8 END) * 31557600 ELSE 0 END AS ts
            FROM people p CROSS JOIN k)
        {insert}""", {"start": SCALE_START})
    con.execute(f"""
        WITH RECURSIVE k(m) AS (SELECT 0 UNION ALL SELECT m + 1 FROM k WHERE m < 99),
        spread AS (
            SELECT p.id AS pid, k.m AS m,
                   :start + ((p.id * 104729) % 300 + (k.m / 5) * 547 + k.m % 5) * 86400
                   + ((p.id * 13 + k.m * 389) % 86400) AS ts
            FROM people p CROSS JOIN k WHERE p.id <= 280)
        {insert}""", {"start": SCALE_START})
    con.execute("""
        WITH RECURSIVE k(m) AS (SELECT 0 UNION ALL SELECT m + 1 FROM k WHERE m < 9)
        INSERT INTO interactions(person_id, ts, day, channel, direction, chars, thread_ref, kind)
        SELECT pid, ts, date(ts, 'unixepoch'), 'whatsapp', 'in', 80, 'chat:' || pid, 'text'
        FROM (SELECT p.id AS pid,
                     CAST(strftime('%s', (2012 + k.m) || '-06-15 12:00:00') AS INTEGER) + (p.id % 3 - 1) * 86400 AS ts
              FROM people p CROSS JOIN k WHERE p.id BETWEEN 1001 AND 1200)""")
    con.execute("CREATE INDEX idx_interactions_person ON interactions(person_id, ts)")
    interactions.derive(con)
    db.set_meta(con, "interactions_fingerprint", interactions.fingerprint(con))
    con.commit()


def _best_of_three(answer) -> tuple[float, dict]:
    times = []
    for _ in range(3):
        started = time.perf_counter()
        out = answer()
        times.append(time.perf_counter() - started)
    return min(times) * 1000, out


def test_rewind_stays_fast_on_a_large_archive(tmp_path, monkeypatch):
    path = tmp_path / "escala.db"
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(paths, "DB", path)
    con = db.connect()
    _large_base(con)
    assert con.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 30_000
    assert con.execute("SELECT COUNT(*) FROM interactions").fetchone()[0] == 450_000
    assert con.execute("SELECT COUNT(*) FROM closeness").fetchone()[0] == 28_500
    assert con.execute("SELECT MAX(ts) FROM interactions").fetchone()[0] < SCALE_NOW

    def measure() -> None:
        rewind_api.get_life(con, now=SCALE_NOW)                  # warm the page cache once
        ms, life = _best_of_three(lambda: rewind_api.get_life(con, now=SCALE_NOW))
        assert ms < 250, f"life took {ms:.0f} ms (limit 250 ms)"
        assert life["span"] == {"first": 1996, "last": 2025, "current": 2026} and len(life["years"]) == 30
        assert len(life["eras"]["lanes"]) == 12 and max(y["people"] for y in life["years"]) > 2500
        assert sum(y["back"] for y in life["years"]) > 1000
        for which in ("2010", "2020"):
            ms, year = _best_of_three(lambda: rewind_api.get_year(con, year=which, now=SCALE_NOW))
            assert ms < 400, f"year {which} took {ms:.0f} ms (limit 400 ms)"
            assert year["totals"]["people"] > 2500 and len(year["people"]) == 10 and len(year["days"]) >= 365
            assert year["new_total"] > 500 and year["back_total"] > 20 and year["missed_total"] > 1000
            assert [len(year[key]) for key in ("new", "back", "missed")] == [8, 8, 8]
            assert year["records"]["streak"]["days"] == 5 and year["records"]["busiest"]["people"] > 20
        for day in ("2026-06-15", "2026-02-28", "2026-01-01"):
            ms, today = _best_of_three(lambda: rewind_api.get_today(con, day=day, tz="-180", now=SCALE_NOW))
            assert ms < 150, f"today {day} took {ms:.0f} ms (limit 150 ms)"
            assert today["total_years"] == 30 and len(today["years"]) == 30 and today["total_people"] > 500
            assert all(len(group["people"]) == 3 for group in today["years"])
            assert len(today["traditions"]) == 6 or day != "2026-06-15"

    measure()                  # as a people rebuild leaves the stream: made after the statistics were taken
    db.analyze(con)            # and with fresh statistics for every table
    con.commit()
    measure()
    con.close()
