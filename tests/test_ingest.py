"""`contacts ingest`: the new mailbox replaces the old one whole, or not at all.
Synthetic mbox only, in a temporary folder; the worker pool runs in-process."""

import sqlite3

import pytest

from contacts import db, ingest


def mbox(n: int, start: int = 0) -> bytes:
    out = b""
    for i in range(start, start + n):
        out += (f"From {1638457295838578593 + i}@xxx Thu Dec 02 15:01:35 +0000 2021\n"
                f"X-Gmail-Labels: Inbox\nMessage-ID: <m{i}@mail.example>\n"
                f"Date: Mon, 05 Mar 2001 10:30:00 +0100\nFrom: Ana Souza <ana{i % 3}@example.com>\n"
                f"To: eu@example.org\nSubject: assunto {i}\n\ntexto {i}\n\n").encode()
    return out


class InlinePool:
    """multiprocessing.Pool stand-in that works in this process, and can be made to stop
    (as Ctrl-C would) after `stop_after` tasks."""
    stop_after: int | None = None

    def __init__(self, workers, initializer, initargs):
        initializer(*initargs)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        ingest._close()   # the worker processes end and let go of the mailbox
        return False

    def imap(self, func, tasks):
        for n, task in enumerate(tasks):
            if n == self.stop_after:
                raise KeyboardInterrupt
            yield func(task)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path / "data")
    monkeypatch.setattr(db, "SOURCES", tmp_path / "sources")
    monkeypatch.setattr(db, "DB", tmp_path / "data" / "contacts.db")
    monkeypatch.setattr(ingest, "MBOX", tmp_path / "all-mail.mbox")
    monkeypatch.setattr(ingest, "TASK_BYTES", 1)  # one message per task: a commit after each
    monkeypatch.setattr(ingest.mp, "Pool", InlinePool)
    monkeypatch.setattr(InlinePool, "stop_after", None)
    return tmp_path


def state() -> dict:
    """What another reader sees, from its own connection."""
    con = sqlite3.connect(db.DB)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        indexes = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        return {
            "messages": con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] if "messages" in tables else None,
            "subjects": sorted(s for (s,) in con.execute("SELECT subject FROM messages")) if "messages" in tables else [],
            "meta": dict(con.execute("SELECT key, value FROM meta WHERE key LIKE 'ingest%'")),
            "staged": sorted(t for t in tables if t.endswith(db.STAGED)),
            "indexed": "idx_msg_ts" in indexes and "idx_ma_address" in indexes,
        }
    finally:
        con.close()


def test_ingest_builds_the_raw_tables(setup):
    (setup / "all-mail.mbox").write_bytes(mbox(5))
    ingest.ingest(workers=1)
    s = state()
    assert s["messages"] == 5 and s["indexed"] and s["staged"] == []
    assert s["meta"]["ingested_messages"] == "5" and s["meta"]["ingest_state"] == "done"
    con = sqlite3.connect(db.DB)
    assert con.execute("SELECT COUNT(*) FROM addresses").fetchone()[0] == 4  # three senders and the owner
    assert con.execute("SELECT COUNT(*) FROM message_labels").fetchone()[0] == 5
    con.close()


def test_an_interrupted_ingest_leaves_the_previous_mailbox_whole(setup):
    (setup / "all-mail.mbox").write_bytes(mbox(5))
    ingest.ingest(workers=1)
    before = state()

    (setup / "all-mail.mbox").write_bytes(mbox(12, start=100))
    InlinePool.stop_after = 4  # four batches committed to the staging tables, then Ctrl-C
    with pytest.raises(KeyboardInterrupt):
        ingest.ingest(workers=1)
    after = state()
    assert after["messages"] == 5 and after["subjects"] == before["subjects"] and after["indexed"]
    assert after["meta"]["ingested_messages"] == before["meta"]["ingested_messages"]
    assert after["meta"]["ingested_at"] == before["meta"]["ingested_at"]
    assert after["meta"]["ingest_state"] == "running"  # the run did not finish

    InlinePool.stop_after = None  # the next run drops the leftovers and finishes
    ingest.ingest(workers=1)
    done = state()
    assert done["messages"] == 12 and done["subjects"][0] == "assunto 100" and done["indexed"]
    assert done["staged"] == [] and done["meta"]["ingest_state"] == "done"
    assert done["meta"]["ingested_messages"] == "12"


def test_ingest_does_not_turn_off_durability(setup, monkeypatch):
    """The database also holds the owner's decisions: the ingest writes with WAL and
    synchronous=NORMAL like everything else, never synchronous=OFF."""
    seen = []
    swap = db.swap_raw

    def spy(con, **meta):
        seen.append((con.execute("PRAGMA journal_mode").fetchone()[0], con.execute("PRAGMA synchronous").fetchone()[0]))
        swap(con, **meta)

    monkeypatch.setattr(db, "swap_raw", spy)
    (setup / "all-mail.mbox").write_bytes(mbox(2))
    ingest.ingest(workers=1)
    assert seen == [("wal", 1)]  # 1 = NORMAL (0 would be OFF)


def test_a_message_with_half_an_emoji_does_not_stop_the_ingest(setup):
    broken = mbox(3).replace(b"Subject: assunto 1\n", b"Subject: =?utf-8?q?assunto?= \\ud83d\n")
    ingest.MBOX.write_bytes(broken)
    ingest.ingest(workers=1)
    con = sqlite3.connect(db.DB)
    assert [s for (s,) in con.execute("SELECT subject FROM messages ORDER BY id")] == [
        "assunto 0", "assunto \ufffd", "assunto 2"]
    con.close()


def test_cutting_the_bodies_again_lets_others_write_meanwhile(tmp_path, monkeypatch):
    """Changing the archive's languages cuts every message again, minutes on a large archive:
    a click on the screen must not wait for the end of it."""
    import sqlite3

    from contacts import db, text

    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB", tmp_path / "contacts.db")
    con = db.connect()
    con.executescript(db.RAW_SCHEMA)
    con.executemany("INSERT INTO messages(id, body, body_new) VALUES (?, 'oi', '')", [(i,) for i in range(1, 2003)])
    con.commit()
    other = sqlite3.connect(tmp_path / "contacts.db", timeout=0)
    cut = []

    def strip(body, langs):
        cut.append(body)
        if len(cut) == 2002:
            other.execute("INSERT INTO meta(key, value) VALUES ('clicked', '1')")
            other.commit()
        return body

    monkeypatch.setattr(text, "strip_quotes", strip)
    try:
        assert ingest.recut_bodies(con, ("en",), force=True) == 2002
        assert db.get_meta(con, "clicked") == "1" and db.get_meta(con, "body_new_langs") == "en"
    finally:
        other.close()
        con.close()
