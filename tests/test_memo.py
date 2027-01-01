"""Kept answers (web/memo.py): worked out once, and worked out again as soon as the database, the
preferences, the language, the day or the base itself changes, whoever changed it."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date

import pytest

from contacts import db, i18n, paths, settings
from contacts.web import actions, memo, server
from test_web import call, get, start_server

COUNTED = "/api/invented/counted"
WRITTEN = "/api/invented/written"


@pytest.fixture
def work(tmp_path, monkeypatch):
    """An empty base, a server, and a kept route that says what it read; `work` lists its runs."""
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    monkeypatch.setattr(server, "ROUTES", list(server.ROUTES))
    db.invalidate_init_cache()
    memo.clear()
    db.connect().close()
    runs: list[str] = []

    @server.route("GET", COUNTED, kept=True)
    def counted(con, query, body):
        runs.append(query.get("q", ""))
        if query.get("q") == "wrong":
            raise actions.BadRequest("pergunta inventada")
        return {"word": db.get_meta(con, "invented"), "left": settings.get("apps_left"), "text": i18n.t("pessoas"),
                "day": memo.date.today().isoformat(), "q": query.get("q")}

    @server.route("POST", WRITTEN)
    def written(con, query, body):
        db.set_meta(con, "invented", body["word"])
        con.commit()
        return {"ok": True}

    srv, base = start_server()
    yield base, runs
    srv.shutdown()
    srv.server_close()
    memo.clear()
    db.invalidate_init_cache()


def test_the_same_question_is_answered_once(work):
    base, runs = work
    first = get(base, COUNTED)
    assert get(base, COUNTED) == first and get(base, COUNTED) == first
    assert len(runs) == 1
    assert get(base, COUNTED + "?q=outra")["q"] == "outra" and runs == ["", "outra"]
    assert call(base, COUNTED)[1]["Cache-Control"] == "no-store"   # kept here, never by the browser


def test_a_write_of_the_same_server_shows_at_once(work):
    base, runs = work
    assert get(base, COUNTED)["word"] is None
    for word in ("um", "dois"):
        assert call(base, WRITTEN, {"word": word})[0] == 200
        assert get(base, COUNTED)["word"] == word
    assert len(runs) == 3


def test_a_write_of_a_job_shows_at_once(work):
    base, _ = work
    assert get(base, COUNTED)["word"] is None
    job_con = db.connect()
    db.set_meta(job_con, "invented", "do trabalho")
    assert get(base, COUNTED)["word"] is None        # not committed: nobody else sees it
    job_con.commit()
    assert get(base, COUNTED)["word"] == "do trabalho"
    job_con.close()


def test_a_write_of_another_program_shows_at_once(work):
    base, runs = work
    get(base, COUNTED)
    write = ("import sqlite3, sys; c = sqlite3.connect(sys.argv[1]);"
             "c.execute(\"INSERT OR REPLACE INTO meta(key, value) VALUES ('invented', 'de fora')\"); c.commit()")
    subprocess.run([sys.executable, "-I", "-c", write, str(db.DB)], check=True)
    assert get(base, COUNTED)["word"] == "de fora"
    get(base, COUNTED)
    assert len(runs) == 2


def test_a_change_of_preferences_shows_at_once(work):
    base, runs = work
    assert get(base, COUNTED)["left"] == []
    assert call(base, "/api/preferences", {"values": {"apps_left": ["telegram"]}})[0] == 200
    assert get(base, COUNTED)["left"] == ["telegram"]
    paths.CONFIG.write_text(json.dumps({"apps_left": ["signal"]}))   # by hand, or by another program
    assert get(base, COUNTED)["left"] == ["signal"]
    paths.CONFIG.unlink()
    assert get(base, COUNTED)["left"] == []
    assert len(runs) == 4


def test_each_language_has_its_own_answer(work):
    base, runs = work
    texts = {lang: call(base, COUNTED, lang=lang)[2]["text"] for lang in ("pt", "en")}
    assert texts["pt"] != texts["en"]
    assert {lang: call(base, COUNTED, lang=lang)[2]["text"] for lang in ("pt", "en")} == texts
    assert len(runs) == 2


def test_the_next_day_has_its_own_answer(work, monkeypatch):
    base, runs = work
    before = get(base, COUNTED)["day"]

    class Tomorrow(date):
        @classmethod
        def today(cls):
            return date.fromordinal(date.today().toordinal() + 1)

    monkeypatch.setattr(memo, "date", Tomorrow)
    assert get(base, COUNTED)["day"] > before and len(runs) == 2


def test_an_answer_gets_old(work, monkeypatch):
    base, runs = work
    get(base, COUNTED)
    monkeypatch.setattr(memo, "KEEP_SECONDS", 0)
    get(base, COUNTED)
    assert len(runs) == 2


def test_another_base_and_a_base_put_in_its_place(work, tmp_path, monkeypatch):
    base, _ = work
    call(base, WRITTEN, {"word": "primeira"})
    assert get(base, COUNTED)["word"] == "primeira"
    first = db.DB
    monkeypatch.setattr(db, "DB", tmp_path / "other.db")
    assert get(base, COUNTED)["word"] is None
    call(base, WRITTEN, {"word": "segunda"})
    monkeypatch.setattr(db, "DB", first)
    assert get(base, COUNTED)["word"] == "primeira"
    con = db.connect()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    memo._close_watcher()                            # as on Windows, where an open file cannot be replaced
    (tmp_path / "other.db").replace(first)           # a backup put back
    for extra in ("-wal", "-shm"):
        (tmp_path / f"contacts.db{extra}").unlink(missing_ok=True)
    db.invalidate_init_cache()
    assert get(base, COUNTED)["word"] == "segunda"


def test_a_mistake_or_a_failure_is_not_kept(work):
    base, runs = work
    assert [call(base, COUNTED + "?q=wrong")[0] for _ in range(2)] == [400, 400] and len(runs) == 2

    con, asked = db.connect(), []

    def failing():
        asked.append(1)
        server._optional(lambda: 1 / 0)              # the page goes on without this part
        return {"n": len(asked)}

    assert [memo.value(con, "invented", (), failing)["n"] for _ in range(2)] == [1, 2]

    def around():                                    # nor is an answer that holds a failed one
        return memo.value(con, "invented", (), failing)

    assert [memo.value(con, "around", (), around)["n"] for _ in range(2)] == [3, 4]
    assert [memo.value(con, "fine", (), lambda: asked.append(1)) for _ in range(2)] == [None, None]
    assert len(asked) == 5
    con.close()


def test_what_is_not_committed_is_not_kept(work):
    con = db.connect()
    read = lambda: db.get_meta(con, "invented")   # noqa: E731
    db.set_meta(con, "invented", "rascunho")
    assert memo.value(con, "word", (), read) == "rascunho"
    con.rollback()
    assert memo.value(con, "word", (), read) is None
    con.close()


def test_who_receives_an_answer_may_change_it(work):
    con = db.connect()
    for _ in range(2):
        got = memo.value(con, "list", (), lambda: {"items": [1]})
        assert got == {"items": [1]}
        got["items"].append(2)
    con.close()


def test_equal_requests_at_the_same_time_are_worked_out_once(work):
    _, runs = work
    started, go, got = threading.Event(), threading.Event(), []

    def slow():
        runs.append("slow")
        started.set()
        assert go.wait(10)
        return {"n": len(runs)}

    def ask():
        con = db.connect()
        try:
            got.append(memo.value(con, "slow", (), slow))
        finally:
            con.close()

    threads = [threading.Thread(target=ask) for _ in range(4)]
    threads[0].start()
    assert started.wait(10)
    for thread in threads[1:]:
        thread.start()
    time.sleep(0.2)
    assert got == [] and runs == ["slow"]
    go.set()
    for thread in threads:
        thread.join(10)
    assert got == [{"n": 1}] * 4 and runs == ["slow"]


def test_when_the_first_of_them_fails_the_others_still_get_their_answer(work):
    started, go, got = threading.Event(), threading.Event(), []

    def ask(compute):
        con = db.connect()
        try:
            got.append(memo.value(con, "fails", (), compute))
        except ZeroDivisionError:
            got.append("failed")
        finally:
            con.close()

    def failing():
        started.set()
        assert go.wait(10)
        raise ZeroDivisionError

    first, second = threading.Thread(target=ask, args=(failing,)), threading.Thread(target=ask, args=(lambda: "fine",))
    first.start()
    assert started.wait(10)
    second.start()
    time.sleep(0.1)
    go.set()
    first.join(10)
    second.join(10)
    assert sorted(got) == ["failed", "fine"]


def test_only_so_much_is_kept(work, monkeypatch):
    monkeypatch.setattr(memo, "MAX_BYTES", 10_000)
    con = db.connect()
    for n in range(20):
        memo.value(con, "big", (n,), lambda: "x" * 2000)
        assert memo._size <= 10_000 and memo._size == sum(len(a) for _, _, a in memo._kept.values())
    assert 3 <= len(memo._kept) <= 5
    memo.value(con, "huge", (), lambda: "x" * 9000)   # one answer never pushes all the others out
    assert not any(key[1] == "huge" for key in memo._kept)
    con.close()


def test_a_page_made_while_the_base_was_busy_is_not_kept(work):
    """A page that had to go without the estimates (another program was writing) is worked out
    again on the next visit, with them."""
    from contacts.web import data

    class Estimates:
        tries = 0

        def ensure(self, con):
            self.tries += 1
            if self.tries == 1:
                raise sqlite3.OperationalError("database is locked")

    con, module = db.connect(), Estimates()
    page = lambda: memo.value(con, "busy", (), lambda: sorted(data._ensured(con, module, {"before"})))  # noqa: E731
    assert page() == ["before"]
    assert "meta" in page() and "meta" in page() and module.tries == 2
    con.close()
