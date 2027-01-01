"""identity.py: the helpers every name and message goes through. All data is invented."""

import re
import sqlite3
import sys
import unicodedata

import pytest

from contacts import db, evidence, gender, identity, memoria, people_query, places, text


def slow_plain(text: str) -> str:
    """The rule as first written, one character at a time."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def slow_norm_name(name: str) -> str:
    return " ".join(re.findall(r"[a-z]+", slow_plain(name)))


def test_the_quick_way_to_drop_accents_gives_the_same_text_for_every_character():
    letters = [chr(code) for code in range(sys.maxunicode + 1)]
    for start in range(0, len(letters), 97):
        some = "aB".join(letters[start:start + 97])
        assert text.plain(some) == slow_plain(some)
        assert identity.norm_name(some) == slow_norm_name(some)


def test_the_quick_way_gives_the_same_names():
    for name in ("", "Ana", "ANA  DE-SOUZA", "  José d'Ávila Jr. ", "İpek Şahin", "Zoe\u0308 Ren\u00e9e", "ﬁlipa ①",
                 "Ωmega K", "K", "ana\x00b\x1fc", "Łucja Ørsted", "\ud800 x", "名前 Ana", "e\u0301\u0323o"):
        assert identity.plain(name) == slow_plain(name)
        assert identity.norm_name(name) == slow_norm_name(name)
    assert all(m is text.plain for m in (identity.plain, evidence.plain, people_query._plain, memoria.flat))
    assert text.plain("AÇÃO Às Três") == "acao as tres" and text.plain(None) == ""
    assert gender._plain("Weiß É") == "weiss e"
    assert places._norm_token("São  Tomé-Açú 2") == "sao tome acu 2"


def small_mailbox(path):
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    for schema in (db.CURATED_SCHEMA, db.RAW_SCHEMA, db.RAW_INDEXES):
        con.executescript(schema)
    con.execute("CREATE TABLE label_kinds (label TEXT PRIMARY KEY, kind TEXT, n INTEGER)")
    con.execute("INSERT INTO me(email, source, confirmed) VALUES ('eu@casa.example', 'seed', 1)")
    con.executemany("INSERT INTO addresses(id, email, domain) VALUES (?, ?, 'casa.example')",
                    [(1, "eu@casa.example"), (2, "ana@casa.example")])
    con.executemany("INSERT INTO messages(id, ts) VALUES (?, ?)", [(1, 1_500_000_000), (2, 1_500_000_100)])
    con.executemany("INSERT INTO message_addresses(message_id, address_id, role) VALUES (?, ?, ?)",
                    [(1, 2, "from"), (1, 1, "to"), (2, 1, "from"), (2, 2, "to")])
    con.commit()
    return con


def test_a_screen_open_while_the_mailbox_is_identified_sees_the_old_tables_whole(tmp_path, monkeypatch):
    path = tmp_path / "base.db"
    con = small_mailbox(path)
    identity._derive(con)
    con.execute("UPDATE me SET confirmed = 0")        # "this address is not mine": every flag changes
    con.commit()
    seen = []
    domains = identity._list_domains

    def look():
        """Called in the middle of the work: what another connection reads right now."""
        other = sqlite3.connect(path)
        seen.append((other.execute("SELECT SUM(from_me) FROM message_flags").fetchone()[0],
                     other.execute("SELECT COUNT(*) FROM address_stats").fetchone()[0]))
        other.close()
        return domains()

    monkeypatch.setattr(identity, "_list_domains", look)
    identity._derive(con)
    assert set(seen) == {(1, 1)}                       # the old ones, flags and counts together
    assert con.execute("SELECT SUM(from_me) FROM message_flags").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM address_stats").fetchone()[0] == 2


def test_an_interrupted_identification_keeps_the_tables_it_found(tmp_path, monkeypatch):
    con = small_mailbox(tmp_path / "base.db")
    identity._derive(con)
    con.execute("UPDATE me SET confirmed = 0")
    con.commit()

    def stop():
        raise KeyboardInterrupt

    monkeypatch.setattr(identity, "_list_domains", stop)
    with pytest.raises(KeyboardInterrupt):
        identity._derive(con)
    assert con.execute("SELECT SUM(from_me) FROM message_flags").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM address_stats").fetchone()[0] == 1


def test_the_owners_addresses_are_read_from_a_file_saved_by_notepad(tmp_path, monkeypatch):
    file = tmp_path / "config.json"
    monkeypatch.setattr(identity, "CONFIG", file)
    with pytest.raises(SystemExit):
        identity.load_seeds()
    file.write_bytes(b'\xef\xbb\xbf{"me": [" Ana@Exemplo.example ", "", 7]}')   # the mark Notepad puts first
    assert identity.load_seeds() == ["ana@exemplo.example"]
    file.write_text('{"me": ["ana@exemplo.example"')   # a typing mistake: asks for the address, no traceback
    with pytest.raises(SystemExit):
        identity.load_seeds()
