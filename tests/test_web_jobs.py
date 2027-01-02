"""The background jobs behind the update and first-build screens: stopping, a source that fails,
and the bookkeeping of the jobs themselves. Invented files only."""

from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from contacts import db, intake, memoria, settings, sources
from contacts.web import intake_api, server, updates_api
from test_intake import make_linkedin_zip, make_vcard, workspace  # noqa: F401  (fixture)


def _wait(job_id: str, seconds: float = 30) -> dict:
    job = server.JOBS.get(job_id)
    until = time.monotonic() + seconds
    while job["finished"] is None and time.monotonic() < until:
        time.sleep(0.01)
    assert job["finished"] is not None, job
    return job


def _status(con, key: str) -> str:
    return next(s["status"] for s in intake.state(con)["sources"] if s["key"] == key)


def _imported_then_replaced(workspace, con) -> None:  # noqa: F811
    """An address book already imported (long ago), and now a newer file in its place."""
    folder = workspace / "sources" / "contacts"
    folder.mkdir(parents=True, exist_ok=True)
    make_vcard(folder / "agenda.vcf")
    sources.import_all()
    intake.mark_imported_fingerprints(con)
    db.set_meta(con, "imported_at:agenda", int(time.time()) - 86400)
    con.commit()
    make_vcard(folder / "agenda.vcf", name="Clara Inventada de Exemplo", email="clara.nova@amigo.example")
    assert _status(con, "contacts") == "received"


def test_a_stopped_first_build_says_so_and_does_not_call_a_new_file_imported(workspace, monkeypatch):  # noqa: F811
    settings.save({"me": ["dono@mail.example"]})
    con = db.connect()
    try:
        _imported_then_replaced(workspace, con)
        monkeypatch.setattr(updates_api, "run_backup", lambda: None)
        ran: list[str] = []

        def stop_at_once(job_con, key, **kw):
            ran.append(key)
            server.JOBS.stop()

        monkeypatch.setattr(updates_api, "FAST_CHAIN", ("pessoas", "importar", "circulos"))
        monkeypatch.setattr(updates_api, "run_step", stop_at_once)
        monkeypatch.setattr(memoria, "index", lambda **_kw: ran.append("index"))
        job = _wait(intake_api.post_intake_build(con, {}, {})["job"])
        assert job["status"] == "done", job["error"]
        assert job["result"].get("stopped") is True, job["result"]
        assert len(ran) == 1, ran   # nothing more after the stop, the search index included
        assert _status(con, "contacts") == "received"   # still waiting to be imported
    finally:
        con.close()


def test_a_source_that_fails_to_import_stays_waiting_and_the_others_are_marked(workspace, monkeypatch):  # noqa: F811
    con = db.connect()
    try:
        _imported_then_replaced(workspace, con)
        (workspace / "sources" / "linkedin").mkdir(parents=True)
        make_linkedin_zip(workspace / "sources" / "linkedin" / "export.zip")

        def broken(_con):
            raise ValueError("unreadable")

        monkeypatch.setattr(sources, "import_agenda", broken)
        with pytest.raises(SystemExit):
            updates_api.run_step(con, "importar")
        assert _status(con, "contacts") == "received"
        assert _status(con, "linkedin") == "imported"
        assert db.get_meta(con, "intake_fp:linkedin") is not None
    finally:
        con.close()


def test_a_job_that_cannot_open_the_base_ends_as_an_error(monkeypatch):
    jobs = server.Jobs()

    def no_base(*_a, **_kw):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(server.db, "connect", no_base)
    job = jobs.start("trabalho de teste", lambda con, progress: None)
    until = time.monotonic() + 10
    while job["status"] == "running" and time.monotonic() < until:
        time.sleep(0.01)
    assert job["status"] == "error"
    assert jobs.running() is None


def test_a_job_that_ends_while_it_is_counted_is_not_done_with_half_its_work():
    """The page stops asking when it reads "done", so the count it got then stays on the screen."""
    written, go, counted = [1], threading.Event(), threading.Event()

    def work(con, progress):
        assert go.wait(10)
        written.append(2)
        return {"done": 2}

    def poll(con):
        so_far = len(written)
        if not counted.is_set():     # the job ends right after the page counted
            counted.set()
            go.set()
            _wait(job["id"])
        return so_far, 2

    job = server.JOBS.start("teste", work, poll=poll)
    first = server._public_job(None, job)
    assert (first["status"], first["done"], first["result"]) == ("running", 1, None)
    then = server._public_job(None, job)
    assert (then["status"], then["done"], then["total"], then["result"]) == ("done", 2, 2, {"done": 2})


def test_asking_for_the_running_job_while_others_start_never_breaks():
    """`running()` is called by every screen without the lock, while jobs are added."""
    jobs = server.Jobs()
    stop = threading.Event()
    failures: list[BaseException] = []

    class Slow(dict):
        def __getitem__(self, key):
            if key == "status":
                time.sleep(0.0005)
            return super().__getitem__(key)

    for i in range(20):
        jobs.items[f"old{i}"] = Slow(status="done", finished=1.0)

    def ask():
        while not stop.is_set():
            try:
                jobs.running()
            except RuntimeError as exc:
                failures.append(exc)
                return

    reader = threading.Thread(target=ask)
    reader.start()
    for i in range(50):
        jobs.items[f"new{i}"] = Slow(status="done", finished=1.0)
        time.sleep(0.001)
    stop.set()
    reader.join()
    assert not failures


def test_a_page_that_leaves_before_its_answer_is_not_logged_as_a_failure(tmp_path, monkeypatch, capfd):
    """Changing screens drops the requests still open: nobody to answer, and nothing failed."""
    import http.client

    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    db.invalidate_init_cache()
    tries: list[bytes] = []
    logged: list[str] = []

    class Gone:
        closed = False

        def write(self, payload):
            tries.append(bytes(payload[:12]))
            raise BrokenPipeError

        def flush(self):
            pass

        def close(self):
            pass

    setup = server.Handler.setup

    def setup_gone(self):
        setup(self)
        self.wfile = Gone()

    monkeypatch.setattr(server.Handler, "setup", setup_gone)
    monkeypatch.setattr(server.data, "log", logged.append)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        con = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        con.request("GET", "/api/jobs/current", headers={server.KEY_HEADER: srv.key})
        with pytest.raises((http.client.HTTPException, ConnectionError)):
            con.getresponse()
        con.close()
    finally:
        srv.shutdown()
        srv.server_close()
        db.invalidate_init_cache()
    assert tries == [b"HTTP/1.0 200"]   # one answer tried, no second one on top of it
    assert logged == []
    assert "Traceback" not in capfd.readouterr().err


def test_the_log_of_a_large_write_gives_its_space_back(tmp_path, monkeypatch):
    """A rebuild writes far more than is kept: the next write, from any connection, shrinks the
    log, even while other programs keep the base open (only the last one to close removes it)."""
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    monkeypatch.setattr(db, "WAL_KEPT_BYTES", 2**20, raising=False)
    db.invalidate_init_cache()
    log = tmp_path / "contacts.db-wal"
    idle, job, page = db.connect(), db.connect(), db.connect(web=True)
    try:
        job.execute("CREATE TABLE big (body TEXT)")
        job.executemany("INSERT INTO big VALUES (?)", (("x" * 4000,) for _ in range(5000)))
        job.commit()
        assert log.stat().st_size > 15 * 2**20
        db.set_meta(page, "invented", "1")
        page.commit()
        assert log.stat().st_size <= 2**20
        assert idle.execute("SELECT COUNT(*) FROM big").fetchone()[0] == 5000
    finally:
        for con in (idle, job, page):
            con.close()
        db.invalidate_init_cache()


@pytest.fixture
def small_log(tmp_path, monkeypatch):
    """A base of its own whose log counts as large from 1 MB on, and a large write for it."""
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    monkeypatch.setattr(db, "WAL_KEPT_BYTES", 2**20)
    monkeypatch.setattr(db, "WAL_HELD_BYTES", 2 * 2**20)
    monkeypatch.setattr(db, "WAL_TRY_MS", 50)
    db.invalidate_init_cache()

    def large_write(con):
        con.execute("CREATE TABLE IF NOT EXISTS big (body TEXT)")
        con.executemany("INSERT INTO big VALUES (?)", (("x" * 4000,) for _ in range(2500)))
        con.commit()

    yield tmp_path / "contacts.db-wal", large_write
    db.invalidate_init_cache()


def test_an_update_empties_the_log_unless_another_program_is_reading(small_log, capsys):
    from contacts import pipeline

    log, large_write = small_log
    job, other = db.connect(), db.connect()
    try:
        large_write(job)
        reading = other.execute("SELECT body FROM big")
        reading.fetchone()                       # a read left open, as by a job that hangs
        large_write(job)
        began = time.monotonic()
        pipeline.shrink_log(job)
        assert time.monotonic() - began < 5      # it gives up: an update never waits for a reader
        assert log.stat().st_size > 2 * 2**20
        said = capsys.readouterr().out
        assert "outro programa" in said and "MB" in said
        assert job.execute("PRAGMA busy_timeout").fetchone()[0] == 300_000

        reading.close()
        pipeline.shrink_log(job)
        assert log.stat().st_size == 0 and capsys.readouterr().out == ""
        assert other.execute("SELECT COUNT(*) FROM big").fetchone()[0] == 5000
    finally:
        job.close()
        other.close()


def test_a_job_of_the_page_empties_the_log_when_it_ends(small_log):
    """What it had not committed is not kept, as before."""
    log, large_write = small_log
    page = db.connect(web=True)                  # open all along: the last one to close removes the file

    def work(con, progress):
        large_write(con)
        con.execute("INSERT INTO big VALUES ('not committed')")

    try:
        _wait(server.JOBS.start("trabalho inventado", work)["id"])
        for _ in range(200):
            if log.stat().st_size == 0:
                break
            time.sleep(0.01)
        assert log.stat().st_size == 0
        assert page.execute("SELECT COUNT(*) FROM big").fetchone()[0] == 2500
    finally:
        page.close()
