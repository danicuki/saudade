"""The archive read into memory in the background (contacts.web.warm)."""

import os
import sqlite3
import subprocess
import sys

import pytest

from contacts import db, intake, memoria, places
from contacts.web import warm


@pytest.fixture
def base(tmp_path, monkeypatch):
    file = tmp_path / "contacts.db"
    monkeypatch.setattr(db, "DB", file)
    con = sqlite3.connect(file)
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (zeroblob(100000))")
    con.commit()
    warm.stop()
    yield file, con
    con.close()
    warm.stop()


def _read(monkeypatch) -> list[int]:
    """The sizes read, in order, by one `touch`."""
    sizes: list[int] = []
    real = os.read

    def reading(fd, n):
        got = real(fd, n)
        sizes.append(len(got))
        return got

    monkeypatch.setattr(warm.os, "read", reading)
    warm.touch()
    warm._reader.join(10)
    monkeypatch.setattr(warm.os, "read", real)
    return sizes


def test_reads_the_whole_base_once_and_again_only_after_a_while(base, monkeypatch):
    file, _ = base
    assert warm.files()[0] == file and memoria.path() in warm.files()
    assert sum(_read(monkeypatch)) >= file.stat().st_size
    assert _read(monkeypatch) == []
    monkeypatch.setattr(warm, "_last", warm._last - warm.AGAIN_SECONDS)
    assert sum(_read(monkeypatch)) >= file.stat().st_size


def test_the_list_of_cities_is_ready_before_a_page_asks(base, monkeypatch):
    monkeypatch.setattr(places, "_INDEX", None)
    _read(monkeypatch)
    assert places._INDEX is not None


def test_a_base_too_big_for_the_memory_is_left_on_the_disk(base, monkeypatch):
    monkeypatch.setattr(intake, "system_ram_bytes", lambda: 1000)
    assert _read(monkeypatch) == []


TAKE = "import sqlite3, sys; sqlite3.connect(sys.argv[1], timeout=0).execute('BEGIN EXCLUSIVE')"


def test_sqlite_keeps_its_locks_after_the_reading(base, monkeypatch):
    """Closing a file drops every lock the program has on it: the reading must not do that."""
    file, con = base
    con.execute("BEGIN IMMEDIATE")
    assert _read(monkeypatch)
    warm.stop()
    other = subprocess.run([sys.executable, "-c", TAKE, str(file)], capture_output=True, text=True)
    assert "locked" in other.stderr
    con.rollback()
    assert subprocess.run([sys.executable, "-c", TAKE, str(file)], capture_output=True).returncode == 0


@pytest.mark.skipif(warm.WINDOWS, reason="an open base cannot be replaced there")
def test_a_base_put_in_the_place_of_another_is_read_and_the_old_one_let_go(base, monkeypatch):
    file, con = base
    _read(monkeypatch)
    old = warm._open[str(file)]
    new = file.with_name("new.db")
    new.write_bytes(b"x" * 50000)
    os.replace(new, file)
    warm.stop()
    assert sum(_read(monkeypatch)) == 50000
    assert warm._open[str(file)][0] != old[0]
