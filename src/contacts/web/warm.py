"""The archive, read into the computer's memory before the pages ask for it.

A page looks at small pieces spread over the whole file. Out of memory that takes no time. From
the disk, after a restart or a night of other programs, each piece waits its turn and the page
takes many seconds; the file read from one end to the other takes one or two. So the server reads
it that way, in the background, when it starts and again at the first request after a while. The
system keeps what was read for as long as nobody else needs the memory. The list of the world's
cities, which a person's page needs, is made ready the same way.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

WINDOWS = os.name == "nt"
AGAIN_SECONDS = 30 * 60
SHARE = 3                # a file over a third of the memory would push out more than it brings
PIECE = 4 * 2**20

_lock = threading.Lock()
_last: float | None = None
_reader: threading.Thread | None = None
_stop = threading.Event()
# Closing a file takes away every SQLite lock this program holds on it (not on Windows), and a base
# without its locks can be damaged. So the files read here stay open until the program ends.
_open: dict[str, tuple[tuple[int, int], int]] = {}   # path -> ((device, file number), descriptor)


def files() -> list[Path]:
    from .. import db, memoria

    base = Path(db.DB)
    return [base, base.with_name(base.name + "-wal"), Path(memoria.path())]


def touch() -> None:
    """Someone is using the program: read the files in the background, unless it was done lately."""
    global _last, _reader
    with _lock:
        now = time.monotonic()
        if (_last is not None and now - _last < AGAIN_SECONDS) or (_reader is not None and _reader.is_alive()):
            return
        _last = now
        _stop.clear()
        _reader = threading.Thread(target=_read_all, name="warm", daemon=True)
        _reader.start()


def stop() -> None:
    """Let go of the files (Windows cannot replace an open one); the next `touch` reads again."""
    global _last
    _stop.set()
    if (reader := _reader) is not None:
        reader.join(5)
    with _lock:
        _last = None


def _read_all() -> None:
    from .. import intake

    memory = intake.system_ram_bytes()
    for path in files():
        try:
            _read(path, memory)
        except OSError:
            continue   # it went away, or someone holds that part of it: the pages read what they need
    if not _stop.is_set():
        from .. import places

        places.get_ready()


def _read(path: Path, memory: int | None) -> None:
    size = path.stat().st_size
    if not memory or size > memory / SHARE:
        return
    fd = _descriptor(path)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        while not _stop.is_set() and os.read(fd, PIECE):
            pass
    finally:
        if WINDOWS:
            os.close(fd)


def _descriptor(path: Path) -> int:
    if WINDOWS:
        return os.open(path, os.O_RDONLY | os.O_BINARY)
    info = path.stat()
    file = (info.st_dev, info.st_ino)
    kept = _open.get(str(path))
    if kept is not None and kept[0] == file:
        return kept[1]
    if kept is not None:   # another base took its place: nobody else can reach the old one
        os.close(kept[1])
    fd = os.open(path, os.O_RDONLY)
    _open[str(path)] = (file, fd)
    return fd
