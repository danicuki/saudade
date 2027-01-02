"""Expensive reads, kept while nothing they depend on has changed.

Home, the map, the lists to review: each weighs the whole archive, and the owner goes back and
forth between them. The answer is kept in memory with everything it depends on: the database
(any commit, by this server, a job or another program), the preferences, the language, the day
and the mode (demonstration, screen or terminal). When one of them changes, the next request
works the answer out again. Only for what is read from the database and the preferences: never
for running jobs, files on the disk or another database.

SQLite tells of commits by `PRAGMA data_version`, whose number changes, on one connection, when
any other connection commits. So one connection that never writes stays open to watch.

Two equal requests at the same time work the answer out once: the second waits for the first.
"""

from __future__ import annotations

import os
import pickle
import sqlite3
import threading
import time
from collections import OrderedDict
from datetime import date

from .. import demo_mode, i18n, settings, surface

MAX_BYTES = 64 * 2**20
KEEP_SECONDS = 600       # "3 days ago" and the like move with the clock, not only with the day
WAIT_SECONDS = 120       # for an equal request that is already being worked out

_lock = threading.Lock()
_kept: OrderedDict[tuple, tuple[tuple, float, bytes]] = OrderedDict()   # key -> (stamp, when, pickled answer)
_flights: dict[tuple, _Flight] = {}
_size = 0
_watch_lock = threading.Lock()
_watcher: tuple[tuple, sqlite3.Connection] | None = None
_work = threading.local()


class _Flight:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.answer: bytes | None = None


def doubt() -> None:
    """Something failed in what this thread is working out: the page gets it, nobody keeps it."""
    _work.doubt = True


def _file(con) -> str | None:
    for _, name, file in con.execute("PRAGMA database_list"):
        if name == "main":
            return file or None
    return None


def _data_version(path: str) -> tuple:
    """(the file, a number that changes with every commit to it)."""
    global _watcher
    info = os.stat(path)
    file = (path, info.st_dev, info.st_ino)
    with _watch_lock:
        if _watcher is None or _watcher[0][:3] != file:
            _close_watcher()
            # the time makes the numbers of two watchers of one file different
            _watcher = ((*file, time.monotonic_ns()), sqlite3.connect(path, timeout=1, check_same_thread=False))
        return (*_watcher[0], _watcher[1].execute("PRAGMA data_version").fetchone()[0])


def _close_watcher() -> None:
    global _watcher
    if _watcher is not None:
        _watcher[1].close()
        _watcher = None


def _stamp(path: str) -> tuple:
    return (_data_version(path), settings.version(), i18n.current(), date.today(), demo_mode.active(),
            surface.on_screen())


def clear() -> None:
    """Forget everything and let go of the database file."""
    global _size
    with _lock:
        _kept.clear()
        _size = 0
    with _watch_lock:
        _close_watcher()


def _keep(key: tuple, stamp: tuple, answer: bytes) -> None:
    global _size
    with _lock:
        if (old := _kept.pop(key, None)) is not None:
            _size -= len(old[2])
        if len(answer) > MAX_BYTES // 4:
            return
        _kept[key] = (stamp, time.monotonic(), answer)
        _size += len(answer)
        while _size > MAX_BYTES:
            _, (_, _, gone) = _kept.popitem(last=False)
            _size -= len(gone)


def value(con, name: str, args: tuple, compute):
    """`compute()`, or the same answer kept from before (a copy of its own: a caller may change it).
    `name` and `args` say which answer it is; `con` is the connection `compute` reads."""
    try:
        path = None if con.in_transaction else _file(con)   # what it wrote itself is not committed yet
        stamp = _stamp(path) if path else None
    except (OSError, sqlite3.Error):
        stamp = None
    if stamp is None:
        return compute()
    key = (path, name, args, stamp[2], stamp[5])
    with _lock:
        hit = _kept.get(key)
        if hit is not None and hit[0] == stamp and time.monotonic() - hit[1] < KEEP_SECONDS:
            _kept.move_to_end(key)
            return pickle.loads(hit[2])
        flight = _flights.get((key, stamp))
        mine = flight is None
        if mine:
            flight = _flights[(key, stamp)] = _Flight()
    if not mine:
        flight.done.wait(WAIT_SECONDS)
        return pickle.loads(flight.answer) if flight.answer is not None else compute()
    before, _work.doubt = getattr(_work, "doubt", False), False
    try:
        answer = compute()
        if not _work.doubt and not con.in_transaction:
            flight.answer = pickle.dumps(answer, pickle.HIGHEST_PROTOCOL)
            _keep(key, stamp, flight.answer)
        return answer
    finally:
        _work.doubt = before or _work.doubt   # an answer made of a doubtful one is doubtful too
        with _lock:
            _flights.pop((key, stamp), None)
        flight.done.set()
