"""The relay on the owner's other computer (relay/mac_relay.py) and what this machine does with
what it sends (contacts.relay_inbox, and the WhatsApp and Signal importers reading both copies).
Made-up people and numbers only."""

import base64
import hashlib
import hmac
import importlib.util
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from contacts import db, relay_inbox, sources

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def relay():
    if os.name == "nt":
        pytest.skip("the relay runs on the owner's Mac (it uses fcntl and launchd)")
    spec = importlib.util.spec_from_file_location("mac_relay", ROOT / "relay" / "mac_relay.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _base():
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    return con


ANA = "aaaaaaaa-0000-4000-8000-000000000001"
BETO = "bbbbbbbb-0000-4000-8000-000000000002"
OWNER = "eeeeeeee-0000-4000-8000-00000000000e"


def _signal_tables():
    """Rows as Signal Desktop keeps them (column names of recent versions, some only in 'json')."""
    master = "BQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQU="  # 32 bytes of 0x05, base64
    return {
        "items": [{"id": "uuid_id", "json": json.dumps({"id": "uuid_id", "value": OWNER + ".2"})}],
        "conversations": [
            {"id": "c-ana", "type": "private", "serviceId": ANA.upper(), "e164": "+5511987654321",
             "name": "Ana Souza", "profileName": "Ana", "profileFamilyName": None, "json": "{}"},
            {"id": "c-beto", "type": "private", "serviceId": None, "e164": None, "name": None,
             "json": json.dumps({"uuid": BETO, "profileName": "Beto"})},
            {"id": "c-me", "type": "private", "serviceId": OWNER, "e164": "+5511900000000", "json": "{}"},
            {"id": "c-pni", "type": "private", "serviceId": "PNI:CCCCCCCC-0000-4000-8000-000000000003",
             "e164": None, "json": "{}"},
            {"id": "c-turma", "type": "group", "name": "Turma",
             "json": json.dumps({"masterKey": master, "membersV2": [{"aci": ANA}, {"aci": BETO}, {"aci": OWNER}]})},
        ],
        "messages": [
            {"id": "m1", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_000_000_000,
             "body": "oi", "sourceServiceId": ANA, "json": "{}"},
            {"id": "m2", "conversationId": "c-ana", "type": "outgoing", "sent_at": 1_700_000_060_000,
             "body": "oi, Ana", "json": json.dumps({"reactions": [{"emoji": "x"}]})},
            {"id": "m3", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_000_120_000, "body": None,
             "sourceServiceId": ANA, "json": json.dumps({"attachments": [{"contentType": "image/jpeg"}]})},
            {"id": "m4", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_000_180_000, "body": "x",
             "sourceServiceId": ANA, "json": json.dumps({"deletedForEveryone": True})},
            {"id": "m5", "conversationId": "c-turma", "type": "incoming", "sent_at": 1_700_000_240_000,
             "body": "bom dia, turma", "json": json.dumps({"sourceServiceId": BETO})},
            {"id": "m6", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_000_300_000, "body": "story",
             "isStory": 1, "sourceServiceId": ANA, "json": "{}"},
            {"id": "m7", "conversationId": "c-me", "type": "outgoing", "sent_at": 1_700_000_360_000,
             "body": "nota para mim", "json": "{}"},
            {"id": "m8", "conversationId": "c-ana", "type": "call-history", "sent_at": 1_700_000_420_000,
             "callId": "k1", "json": "{}"},
            {"id": "m9", "conversationId": "c-ana", "type": "call-history", "sent_at": 1_700_000_480_000,
             "callId": "k2", "json": "{}"},
            {"id": "m10", "conversationId": "c-ana", "type": "call-history", "callId": "missing", "json": "{}"},
        ],
        "calls": [
            {"callId": "k1", "mode": "Direct", "direction": "Outgoing", "status": "Accepted", "timestamp": 1_700_000_420_500},
            {"callId": "k2", "mode": "Direct", "direction": "Incoming", "status": "Missed", "timestamp": 1_700_000_480_500},
        ],
    }


def test_signal_desktop_becomes_the_small_format_without_secrets(relay, tmp_path):
    target = tmp_path / "signal" / "signal-desktop.sqlite"
    counts = relay.signal_normalize(_signal_tables(), target)
    assert counts == {"contacts": 3, "groups": 1, "messages": 7, "with_files": 1, "voice": 0}
    out = sqlite3.connect(target)
    assert dict(out.execute("SELECT key, value FROM meta"))["format"] == sources.SIGNAL_DESKTOP_FORMAT
    assert out.execute("SELECT conv_id, aci, e164, name, profile_name FROM contacts ORDER BY conv_id").fetchall() == [
        ("c-ana", ANA, "+5511987654321", "Ana Souza", "Ana"), ("c-beto", BETO, None, None, "Beto"),
        ("c-pni", "pni:cccccccc-0000-4000-8000-000000000003", None, None, None)]
    ref, members = out.execute("SELECT ref, members FROM groups").fetchone()
    assert ref == sources.signal_group_ref(b"\x05" * 32)  # the backup's name for the same group
    assert json.loads(members) == [ANA, BETO, OWNER]
    rows = out.execute("SELECT id, from_me, author_aci, kind, text, n_att, n_reactions FROM messages ORDER BY sent_at").fetchall()
    assert rows == [("m1", 0, ANA, "text", "oi", 0, 0), ("m2", 1, None, "text", "oi, Ana", 0, 1),
                    ("m3", 0, ANA, "media", None, 1, 0), ("m4", 0, ANA, "deleted", None, 0, 0),
                    ("m5", 0, BETO, "text", "bom dia, turma", 0, 0), ("m8", 1, None, "call", None, 0, 0),
                    ("m9", 0, None, "other", None, 0, 0)]
    # Nothing but these four tables: no keys, sessions, profile keys or attachment paths.
    assert {r[0] for r in out.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} == {
        "meta", "contacts", "groups", "messages"}
    assert not list(tmp_path.rglob("*.tmp"))


def _signal_tables_with_attachment_table():
    """A recent Signal Desktop: the message rows say nothing about attachments, a table does."""
    tables = _signal_tables()
    tables["messages"] = [m for m in tables["messages"] if m["id"] in ("m1", "m2")] + [
        {"id": "p1", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_001_000_000, "body": None,
         "sourceServiceId": ANA, "json": "{}"},                                   # a photo
        {"id": "v1", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_001_060_000, "body": None,
         "sourceServiceId": ANA, "json": "{}"},                                   # a voice message, 12.4 s
        {"id": "v2", "conversationId": "c-ana", "type": "outgoing", "sent_at": 1_700_001_120_000, "body": "",
         "json": "{}"},                                                           # one with no length kept
        {"id": "a1", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_001_180_000, "body": None,
         "sourceServiceId": ANA, "json": "{}"},                                   # a song sent as a file
        {"id": "t1", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_001_240_000,
         "body": "olha essa foto", "sourceServiceId": ANA, "json": "{}"},         # text with two photos
        {"id": "o1", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_700_001_300_000, "body": None,
         "sourceServiceId": ANA, "json": "{}"},                                   # nothing known about it
    ]
    tables["attachments"] = [
        {"messageId": "p1", "contentType": "image/jpeg", "flags": 0, "duration": None},
        {"messageId": "v1", "contentType": "audio/aac", "flags": 1, "duration": 12.4},
        {"messageId": "v2", "contentType": "audio/aac", "flags": 1},
        {"messageId": "a1", "contentType": "audio/mpeg", "flags": None, "duration": 201.0},
        {"messageId": "t1", "contentType": "image/jpeg", "flags": None},
        {"messageId": "t1", "contentType": "image/png", "flags": None},
        {"messageId": "gone", "contentType": "image/png", "flags": None},
    ]
    return tables


def test_signal_desktop_reads_attachments_from_their_own_table(relay, tmp_path):
    """Recent Signal Desktop versions moved attachments out of the message row: without the
    table every photo and voice message arrived as an "other item"."""
    target = tmp_path / "signal" / "signal-desktop.sqlite"
    counts = relay.signal_normalize(_signal_tables_with_attachment_table(), target)
    assert (counts["messages"], counts["with_files"], counts["voice"]) == (8, 5, 2)
    out = sqlite3.connect(target)
    rows = out.execute("SELECT id, kind, n_att, seconds FROM messages ORDER BY sent_at").fetchall()
    assert rows == [("m1", "text", 0, None), ("m2", "text", 0, None), ("p1", "media", 1, None),
                    ("v1", "voice", 1, 12), ("v2", "voice", 1, None), ("a1", "media", 1, None),
                    ("t1", "text", 2, None), ("o1", "other", 0, None)]
    # Still only counts, kinds and lengths: no attachment table, path, name or key goes along.
    assert {r[0] for r in out.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} == {
        "meta", "contacts", "groups", "messages"}
    assert [r[1] for r in out.execute("PRAGMA table_info(messages)")] == [
        "id", "conv_id", "sent_at", "from_me", "author_aci", "kind", "text", "n_att", "n_reactions", "seconds"]


def test_signal_desktop_names_better_the_messages_an_older_relay_sent(relay, tmp_path, monkeypatch):
    """The backup no longer opens, and an older relay sent photos and voice messages as "other
    item". The next copy corrects those rows in place: nothing doubles, nothing is lost."""
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    target = tmp_path / "relay" / "signal" / "signal-desktop.sqlite"
    blind = _signal_tables_with_attachment_table()
    blind["attachments"] = []                       # what the older relay saw
    relay.signal_normalize(blind, target)
    con = _base()
    assert sources.import_signal(con) is True
    kinds = "SELECT m.kind, m.n_att, cm.seconds FROM chat_messages m LEFT JOIN chat_media cm ON cm.message_id = m.id ORDER BY m.ts"
    assert [r[0] for r in con.execute(kinds)] == ["text", "text", "other", "other", "other", "other", "text", "other"]
    ids = [r[0] for r in con.execute("SELECT id FROM chat_messages ORDER BY ts")]

    relay.signal_normalize(_signal_tables_with_attachment_table(), target)
    assert sources._signal_desktop_on_top(con, target) is True
    assert con.execute(kinds).fetchall() == [
        ("text", 0, None), ("text", 0, None), ("media", 1, None), ("voice", 1, 12), ("voice", 1, None),
        ("media", 1, None), ("text", 0, None), ("other", 0, None)]
    assert [r[0] for r in con.execute("SELECT id FROM chat_messages ORDER BY ts")] == ids   # the same rows
    # A third copy, the same as the second, changes nothing more.
    assert sources._signal_desktop_on_top(con, target) is True
    assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 8
    assert con.execute("SELECT COUNT(*) FROM chat_media").fetchone()[0] == 2
    # A length learnt later reaches the voice message that had none.
    longer = _signal_tables_with_attachment_table()
    longer["attachments"][2]["duration"] = 7.6
    relay.signal_normalize(longer, target)
    sources._signal_desktop_on_top(con, target)
    assert [r[2] for r in con.execute(kinds)][3:5] == [12, 8]


def test_signal_desktop_alone_imports(relay, tmp_path, monkeypatch):
    relay.signal_normalize(_signal_tables(), tmp_path / "relay" / "signal" / "signal-desktop.sqlite")
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = _base()
    assert sources.import_signal(con) is True
    sources.import_signal(con)  # re-importing replaces, never duplicates
    ident = dict(con.execute("SELECT id, kind || ':' || value FROM identities"))
    assert sorted(ident.values()) == ["phone:+5511987654321", "signal:" + ANA, "signal:" + BETO,
                                      "signal:pni:cccccccc-0000-4000-8000-000000000003"]
    assert con.execute("SELECT is_group, title, ext_id FROM chat_threads ORDER BY is_group, id").fetchall()[-1] == (
        1, "Turma", sources.signal_group_ref(b"\x05" * 32))
    msgs = con.execute("SELECT sender_id, from_me, kind, text FROM chat_messages ORDER BY ts").fetchall()
    assert [(ident.get(s), f, k, t) for s, f, k, t in msgs] == [
        ("signal:" + ANA, 0, "text", "oi"), (None, 1, "text", "oi, Ana"), ("signal:" + ANA, 0, "media", None),
        ("signal:" + ANA, 0, "deleted", None), ("signal:" + BETO, 0, "text", "bom dia, turma"),
        (None, 1, "call", None), ("signal:" + ANA, 0, "other", None)]
    members = con.execute("SELECT COUNT(*) FROM chat_members m JOIN chat_threads t ON t.id = m.thread_id"
                          " WHERE t.is_group = 1").fetchone()[0]
    assert members == 2  # Ana and Beto; the owner is no member of their own groups


def test_signal_backup_and_desktop_together_count_each_message_once(relay, tmp_path, monkeypatch):
    from contacts import signal_backup as sb
    from contacts.proto import signal_backup_pb2 as pb

    def delimited(message) -> bytes:
        data = message.SerializeToString()
        size, out = len(data), b""
        while True:
            out += bytes([(size & 0x7F) | (0x80 if size > 0x7F else 0)])
            size >>= 7
            if not size:
                return out + data

    import uuid
    recovery = "a1b2c3d4" * 8
    key = sb.backup_key(recovery)
    backup_id = sb.backup_id_for(key, bytes(range(16)))
    hmac_key, aes_key = sb.message_keys(key, backup_id)
    ana = pb.Frame(recipient=pb.Recipient(id=2, contact=pb.Contact(
        aci=uuid.UUID(ANA).bytes, e164=5511987654321, systemGivenName="Ana", systemFamilyName="Souza")))
    group = pb.Recipient(id=3)
    group.group.masterKey = b"\x05" * 32
    group.group.snapshot.title.title = "Turma antiga"
    group.group.snapshot.members.add(userId=uuid.UUID(ANA).bytes)
    hello = pb.ChatItem(chatId=10, authorId=2, dateSent=1_700_000_000_000)
    hello.incoming.SetInParent()
    hello.standardMessage.text.body = "oi"
    older = pb.ChatItem(chatId=10, authorId=2, dateSent=1_600_000_000_000)
    older.incoming.SetInParent()
    older.standardMessage.text.body = "só no backup"
    stream = delimited(pb.BackupInfo(version=1)) + b"".join(delimited(f) for f in (
        pb.Frame(recipient=pb.Recipient(id=1, self=pb.Self())), ana, pb.Frame(recipient=group),
        pb.Frame(chat=pb.Chat(id=10, recipientId=2)), pb.Frame(chat=pb.Chat(id=11, recipientId=3)),
        pb.Frame(chatItem=older), pb.Frame(chatItem=hello)))
    folder = tmp_path / "signal" / "signal-backup-2026-01-01-00-00-00"
    folder.mkdir(parents=True)
    (folder / "main").write_bytes(sb.encrypt_main(stream, hmac_key, aes_key, b"\x07" * 16))
    (folder / "metadata").write_bytes(sb.encrypt_metadata(key, backup_id, b"\x09" * 12))
    (tmp_path / "signal" / "key.txt").write_text(recovery)
    relay.signal_normalize(_signal_tables(), tmp_path / "relay" / "signal" / "signal-desktop.sqlite")
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = _base()
    assert sources.import_signal(con) is True
    texts = [t for (t,) in con.execute("SELECT text FROM chat_messages WHERE kind = 'text' ORDER BY ts")]
    assert texts == ["só no backup", "oi", "oi, Ana", "bom dia, turma"]  # "oi" is in both: once
    threads = con.execute("SELECT is_group, title FROM chat_threads ORDER BY id").fetchall()
    assert threads == [(0, None), (1, "Turma"), (0, None), (0, None)]  # Ana's chat and the group: one each
    assert con.execute("SELECT COUNT(*) FROM cards WHERE name = 'Ana Souza'").fetchone()[0] == 1
    # The backup's key put away: what the backup gave stays, and only what is new in Desktop comes in.
    (tmp_path / "signal" / "key.txt").unlink()
    assert sources.import_signal(con) is True
    assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 8
    tables = _signal_tables()
    tables["messages"] += [  # two in the same second from Ana: two messages, not one
        {"id": "n1", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_800_000_000_100, "body": "a",
         "sourceServiceId": ANA, "json": "{}"},
        {"id": "n2", "conversationId": "c-ana", "type": "incoming", "sent_at": 1_800_000_000_900, "body": "b",
         "sourceServiceId": ANA, "json": "{}"}]
    tables["conversations"].append({"id": "c-dani", "type": "private", "serviceId": "dddddddd-0000-4000-8000-00000000000d",
                                    "e164": "+5531977776666", "name": "Dani", "json": "{}"})
    tables["messages"].append({"id": "n3", "conversationId": "c-dani", "type": "outgoing", "sent_at": 1_800_000_100_000,
                               "body": "oi, Dani", "json": "{}"})
    relay.signal_normalize(tables, tmp_path / "relay" / "signal" / "signal-desktop.sqlite")
    for _ in range(2):  # each arrival adds only what is new
        assert sources.import_signal(con) is True
        assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 11
    assert sorted(t for (t,) in con.execute("SELECT text FROM chat_messages ORDER BY ts DESC LIMIT 3")) == ["a", "b", "oi, Dani"]
    assert con.execute("SELECT COUNT(*) FROM cards WHERE name = 'Dani'").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM cards WHERE name = 'Ana Souza'").fetchone()[0] == 1
    # A newer backup still copying: the same, and what Signal Desktop brings is not kept waiting.
    (tmp_path / "signal" / "key.txt").write_text(recovery)
    (tmp_path / "signal" / "signal-backup-2026-02-01-00-00-00.zip").write_bytes(b"PK\x03\x04 still copying")
    assert sources.import_signal(con) is True
    assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 11
    # Without any Desktop file either, nothing changes.
    (tmp_path / "relay" / "signal" / "signal-desktop.sqlite").unlink()
    assert sources.import_signal(con) is None
    assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 11


def test_signal_desktop_finds_the_groups_an_older_import_named_by_number(relay, tmp_path):
    """An older import named Signal groups by the chat's number. With the backup's key put away,
    Signal Desktop's groups (named by reference) land in those same threads, never in copies, and a
    group with other messages keeps its own thread."""
    con = _base()
    con.executescript(db.CARD_SCHEMA)
    ana, beto = db.identity_id(con, "signal", ANA), db.identity_id(con, "signal", BETO)
    turma = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('signal', '11', 'Turma antiga', 1)").lastrowid
    outro = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('signal', '12', 'Outro grupo', 1)").lastrowid
    con.executemany("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
                    " VALUES (?, ?, ?, ?, 'text', ?, 0, 0)", [
                        (turma, 1_600_000_000, ana, 0, "só no backup"), (turma, 1_700_000_240, beto, 0, "bom dia, turma"),
                        (turma, 1_700_000_250, ana, 0, "tudo bem?"), (turma, 1_700_000_260, None, 1, "tudo ótimo"),
                        (outro, 1_700_000_240, ana, 0, "outra conversa"), (outro, 1_700_000_250, ana, 0, "outro assunto"),
                        (outro, 1_700_000_260, None, 1, "outra resposta")])
    tables = _signal_tables()
    tables["messages"] += [
        {"id": "g2", "conversationId": "c-turma", "type": "incoming", "sent_at": 1_700_000_250_400, "body": "tudo bem?",
         "sourceServiceId": ANA, "json": "{}"},
        {"id": "g3", "conversationId": "c-turma", "type": "outgoing", "sent_at": 1_700_000_260_900, "body": "tudo ótimo",
         "json": "{}"},
        {"id": "g4", "conversationId": "c-turma", "type": "incoming", "sent_at": 1_800_000_000_000, "body": "novidade",
         "sourceServiceId": ANA, "json": "{}"}]
    path = tmp_path / "signal-desktop.sqlite"
    relay.signal_normalize(tables, path)
    ref = sources.signal_group_ref(b"\x05" * 32)
    for _ in range(2):  # a later delivery finds the group by its reference and adds nothing
        assert sources._signal_desktop_on_top(con, path) is True
        groups = con.execute("SELECT id, ext_id, title FROM chat_threads WHERE is_group = 1 ORDER BY id").fetchall()
        assert groups == [(turma, ref, "Turma"), (outro, "12", "Outro grupo")]
        texts = [t for (t,) in con.execute("SELECT text FROM chat_messages WHERE thread_id = ? ORDER BY ts", (turma,))]
        assert texts == ["só no backup", "bom dia, turma", "tudo bem?", "tudo ótimo", "novidade"]
        assert con.execute("SELECT COUNT(*) FROM chat_messages WHERE thread_id = ?", (outro,)).fetchone()[0] == 3


def _chatstorage(folder: Path, sessions, messages, book=(), push=(), members=()):
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.sqlite"):  # a new copy replaces the one there
        old.unlink()
    wa = sqlite3.connect(folder / "ChatStorage.sqlite")
    wa.executescript("""
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
        CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT);
        CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
            ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER, ZSTANZAID TEXT);
    """)
    wa.executemany("INSERT INTO ZWACHATSESSION VALUES (?, ?, ?)", sessions)
    # (pk, chat, date, from me, text, id[, group member pk])
    wa.executemany("INSERT INTO ZWAMESSAGE VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
                   [(*m[:5], m[6] if len(m) > 6 else None, m[5]) for m in messages])
    wa.executemany("INSERT INTO ZWAGROUPMEMBER VALUES (?, ?, ?)", members)
    wa.executemany("INSERT INTO ZWAPROFILEPUSHNAME VALUES (?, ?)", push)
    wa.commit()
    wa.close()
    if book:
        b = sqlite3.connect(folder / "ContactsV2.sqlite")
        b.execute("CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID TEXT, ZLID TEXT, ZFULLNAME TEXT, ZBUSINESSNAME TEXT)")
        b.executemany("INSERT INTO ZWAADDRESSBOOKCONTACT VALUES (?, NULL, ?, NULL)", book)
        b.commit()
        b.close()


def test_whatsapp_phone_and_mac_copies_make_one_history(tmp_path, monkeypatch):
    ana = "551187654321@s.whatsapp.net"
    # The phone's old copy, and the Mac's: other row numbers, the same WhatsApp message ids.
    _chatstorage(tmp_path / "whatsapp", [(1, ana, "Ana"), (2, "123-456@g.us", "Turma")],
                 [(1, 1, 700000000, 0, "oi", "A1"), (2, 1, 700000060, 1, "oi, Ana", "A2"),
                  (3, 2, 700000120, 0, "bom dia", "G1")],
                 book=[(ana, "Ana S.")])
    _chatstorage(tmp_path / "relay" / "whatsapp", [(7, "123-456@g.us", "Turma 2026"), (9, ana, "Ana")],
                 [(20, 9, 700000060, 1, "oi, Ana", "A2"), (21, 9, 800000000, 0, "tudo bem?", "A3"),
                  (22, 7, 700000120, 0, "bom dia", "G1")],
                 book=[(ana, "Ana Souza")])
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = _base()
    assert sources.import_whatsapp(con) is True
    sources.import_whatsapp(con)  # idempotent
    assert con.execute("SELECT text FROM chat_messages ORDER BY ts").fetchall() == [
        ("oi",), ("oi, Ana",), ("bom dia",), ("tudo bem?",)]
    assert con.execute("SELECT is_group, title FROM chat_threads ORDER BY id").fetchall() == [
        (0, None), (1, "Turma 2026")]  # one thread each, the group under its current name
    assert con.execute("SELECT name FROM cards").fetchall() == [("Ana Souza",)]  # the newer copy's name
    # Two alike in one copy (the same text twice in a second, no id) are two; across copies, one each.
    _chatstorage(tmp_path / "whatsapp", [(1, ana, "Ana")],
                 [(1, 1, 700000000, 0, "oi", "A1"), (2, 1, 700000500, 0, "kkk", None), (3, 1, 700000500, 0, "kkk", None)])
    _chatstorage(tmp_path / "relay" / "whatsapp", [(9, ana, "Ana")],
                 [(20, 9, 700000500, 0, "kkk", None), (21, 9, 700000500, 0, "kkk", None), (22, 9, 700000500, 0, "kkk", None)])
    sources.import_whatsapp(con)
    assert [t for (t,) in con.execute("SELECT text FROM chat_messages ORDER BY ts, id")] == ["oi", "kkk", "kkk", "kkk"]
    # The Mac's copy alone is enough.
    (tmp_path / "whatsapp" / "ChatStorage.sqlite").unlink()
    assert sources.import_whatsapp(con) is True
    assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 3
    assert con.execute("SELECT COUNT(*) FROM chat_messages WHERE text = 'kkk'").fetchone()[0] == 3


def test_whatsapp_one_message_under_two_ids_counts_once(tmp_path, monkeypatch):
    """One message can carry one id in the phone's copy and another in the Mac's, a second or two
    apart: the same chat, side, sender and text make it one. Another sender, a message without text,
    or the same words ten seconds later stay separate."""
    ana, bia, caio = ("551187654321@s.whatsapp.net", "551187650000@s.whatsapp.net",
                      "551187651111@s.whatsapp.net")
    group = "123-456@g.us"
    _chatstorage(tmp_path / "whatsapp", [(1, group, "Turma")],
                 [(1, 1, 700000000, 0, "parabéns, Rui!", "P1", 1), (2, 1, 700000000, 0, "parabéns, Rui!", "P2", 2),
                  (3, 1, 700000100, 0, None, "P3", 1)],
                 members=[(1, 1, ana), (2, 1, bia)])
    _chatstorage(tmp_path / "relay" / "whatsapp", [(5, group, "Turma")],
                 [(10, 5, 700000001, 0, "parabéns, Rui!", "M1", 11),   # Ana's, under another id: the same
                  (11, 5, 700000002, 0, "parabéns, Rui!", "M2", 12),   # Bia's: the same
                  (12, 5, 700000001, 0, "parabéns, Rui!", "M3", 13),   # Caio's: a third message
                  (13, 5, 700000101, 0, None, "M4", 11),               # no text: never matched by its words
                  (14, 5, 700000010, 0, "parabéns, Rui!", "M5", 11)],  # Ana again, ten seconds later
                 members=[(11, 5, ana), (12, 5, bia), (13, 5, caio)])
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = _base()
    assert sources.import_whatsapp(con) is True
    texts = [t for (t,) in con.execute("SELECT text FROM chat_messages ORDER BY ts, id")]
    assert texts == ["parabéns, Rui!", "parabéns, Rui!", "parabéns, Rui!", "parabéns, Rui!", None, None]
    assert con.execute("SELECT COUNT(DISTINCT sender_id) FROM chat_messages WHERE text IS NOT NULL").fetchone()[0] == 3


def test_whatsapp_desktop_copy_is_consistent_and_counted(relay, tmp_path):
    src = tmp_path / "app"
    _chatstorage(src, [(1, "551187654321@s.whatsapp.net", "Ana")], [(1, 1, 700000000, 0, "oi", "A1")],
                 book=[("551187654321@s.whatsapp.net", "Ana")])
    live = sqlite3.connect(src / "ChatStorage.sqlite")  # the app holds it open, mid-write
    live.execute("PRAGMA journal_mode = WAL")
    live.execute("INSERT INTO ZWAMESSAGE VALUES (2, 1, 700000060, 1, 0, 'oi', NULL, 'A2')")
    live.commit()
    (src / "Media" / "Profile").mkdir(parents=True)
    (src / "Media" / "Profile" / "551187654321-1700000000.thumb").write_bytes(b"\xff\xd8\xff" + b"x" * 50)
    (src / "Media" / "Profile" / "huge.jpg").write_bytes(b"\xff\xd8\xff" + b"x" * relay.PHOTO_MAX)
    info = relay.whatsapp(tmp_path / "out", folder=src)
    live.close()
    assert info == {"ok": True, "chats": 1, "messages": 2, "photos": 1}
    assert [p.name for p in (tmp_path / "out" / "whatsapp" / "Profile").iterdir()] == ["551187654321-1700000000.thumb"]
    print(relay.say("wa_ok", {"lang": "pt"}, **{k: v for k, v in info.items() if k != "ok"}))
    assert (tmp_path / "out" / "whatsapp" / "ContactsV2.sqlite").is_file()
    with pytest.raises(relay.Problem):
        relay.whatsapp(tmp_path / "out", folder=tmp_path / "nowhere")


def _compile_copy_app(tmp_path, *flags):
    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    home, program = tmp_path / "home", tmp_path / "copy"
    home.mkdir()
    if compiler is None or subprocess.run(
            [compiler, "-Wall", "-Wextra", "-Werror", *flags, f'-DSAUDADE_TEST_HOME="{home}"', "-o", str(program),
             str(ROOT / "relay" / "whatsapp_copy.c"), "-lsqlite3"], capture_output=True).returncode:
        pytest.skip("no C compiler with SQLite")

    def run():
        done = subprocess.run([str(program), "/etc", str(tmp_path / "elsewhere")], capture_output=True, text=True,
                              env={"HOME": str(tmp_path / "elsewhere")}, timeout=60)
        assert done.stdout == done.stderr == ""
        return done.returncode

    return home, run


@pytest.fixture
def copy_app(tmp_path):
    """The macOS copy app, compiled here against a made-up home folder -> (home, run)."""
    return _compile_copy_app(tmp_path)


@pytest.fixture
def copy_app_voice(tmp_path, relay):
    """The same app as the relay builds it once the owner turned voice messages on."""
    return _compile_copy_app(tmp_path, relay.APP_VOICE_FLAG)


def _desktop(home):
    src = home / "Library" / "Group Containers" / "group.net.whatsapp.WhatsApp.shared"
    _chatstorage(src, [(1, "551187654321@s.whatsapp.net", "Ana")], [(1, 1, 700000000, 0, "oi", "A1")],
                 book=[("551187654321@s.whatsapp.net", "Ana")])
    (src / "Media" / "Profile").mkdir(parents=True)
    (src / "Media" / "Profile" / "551187654321-1700000000.thumb").write_bytes(b"\xff\xd8\xff" + b"x" * 50)
    return src, home / "Library" / "Caches" / "contacts-relay" / "out" / "whatsapp"


def test_copy_app_copies_only_whatsapp_while_it_is_being_written(copy_app, relay, tmp_path):
    home, run = copy_app
    src, out = _desktop(home)
    (src / "Media" / "Profile" / "huge.jpg").write_bytes(b"x" * (relay.PHOTO_MAX + 1))
    (src / "Media" / "Profile" / "link.jpg").symlink_to("/etc/hostname")
    live = sqlite3.connect(src / "ChatStorage.sqlite")
    live.execute("PRAGMA journal_mode = WAL")
    live.execute("INSERT INTO ZWAMESSAGE VALUES (2, 1, 700000060, 1, 0, 'oi', NULL, 'A2')")
    live.commit()
    assert run() == 0
    assert (out / "status.txt").read_text() == "ok\n"
    assert relay._whatsapp_counts(out) == (1, 2)
    assert (out / "ContactsV2.sqlite").is_file()
    photo = out / "Profile" / "551187654321-1700000000.thumb"
    assert [p.name for p in (out / "Profile").iterdir()] == [photo.name]
    assert not (tmp_path / "elsewhere").exists()              # neither $HOME nor arguments lead it anywhere
    assert out.stat().st_mode & 0o077 == 0 and (out / "ChatStorage.sqlite").stat().st_mode & 0o077 == 0
    before = photo.stat().st_ino
    assert run() == 0 and photo.stat().st_ino == before       # an unchanged picture is not copied again
    live.close()


def _system_sqlite_says(path):
    """What the system's own SQLite answers when asked to read this database, for the message of
    an assertion that failed on a system this was not written on."""
    import ctypes
    import ctypes.util

    try:
        lib = ctypes.CDLL(ctypes.util.find_library("sqlite3") or "libsqlite3.dylib")
        lib.sqlite3_libversion.restype = lib.sqlite3_errmsg.restype = ctypes.c_char_p
        handle, statement = ctypes.c_void_p(), ctypes.c_void_p()
        said = [lib.sqlite3_libversion().decode()]
        for flags in (0x1, 0x1 | 0x01000000):                   # read only; read only, no links followed
            code = lib.sqlite3_open_v2(str(path).encode(), ctypes.byref(handle), flags, None)
            if code == 0:
                code = lib.sqlite3_prepare_v2(handle, b"SELECT COUNT(*) FROM sqlite_master", -1, ctypes.byref(statement), None)
                code = code or lib.sqlite3_step(statement)
                lib.sqlite3_finalize(statement)
            said.append(f"{code}: {lib.sqlite3_errmsg(handle).decode()}")
            lib.sqlite3_close(handle)
        return said + sorted(p.name for p in Path(path).parent.iterdir())
    except Exception as error:                                  # a message only: never the reason a test fails
        return repr(error)


def test_copy_app_copies_the_database_whatsapp_left_closed(copy_app, relay):
    """WhatsApp keeps its database in write-ahead mode. Closed, with no write-ahead file beside
    it, the database cannot be opened for reading alone where its helper file cannot be made:
    the app then reads the one file as it stands."""
    home, run = copy_app
    src, out = _desktop(home)
    live = sqlite3.connect(src / "ChatStorage.sqlite")
    live.execute("PRAGMA journal_mode = WAL")
    live.execute("INSERT INTO ZWAMESSAGE VALUES (2, 1, 700000060, 1, 0, 'oi', NULL, 'A2')")
    live.commit()
    live.close()
    assert not (src / "ChatStorage.sqlite-wal").exists()
    assert run() == 0, ((out / "status.txt").read_text(), _system_sqlite_says(src / "ChatStorage.sqlite"))
    assert relay._whatsapp_counts(out) == (1, 2)

    # The same with WhatsApp's folder closed to writing: nothing can be made beside the database.
    shutil.rmtree(out)
    for extra in src.glob("ChatStorage.sqlite-*"):
        extra.unlink()
    src.chmod(0o500)
    try:
        if os.access(src, os.W_OK):
            pytest.skip("running as root")
        assert run() == 0, ((out / "status.txt").read_text(), _system_sqlite_says(src / "ChatStorage.sqlite"))
        assert relay._whatsapp_counts(out) == (1, 2) and (out / "status.txt").read_text() == "ok\n"
        assert sorted(p.name for p in src.iterdir()) == ["ChatStorage.sqlite", "ContactsV2.sqlite", "Media"]
    finally:
        src.chmod(0o700)

    # Something waiting in a write-ahead file that cannot be read: no copy made of half the story.
    shutil.rmtree(out)
    (src / "ChatStorage.sqlite-wal").write_bytes(b"not a write-ahead file, but not empty")
    src.chmod(0o500)
    try:
        assert run() == 1 and not (out / "ChatStorage.sqlite").exists()
    finally:
        src.chmod(0o700)


def test_copy_app_cannot_be_led_to_write_elsewhere(copy_app, tmp_path):
    home, run = copy_app
    _src, out = _desktop(home)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "ChatStorage.sqlite.tmp").write_text("precious")
    out.parent.mkdir(parents=True)
    out.symlink_to(victim)                                    # the folder itself is a link
    assert run() == 1
    assert [p.name for p in victim.iterdir()] == ["ChatStorage.sqlite.tmp"]
    out.unlink()
    out.mkdir()
    precious = victim / "ChatStorage.sqlite.tmp"
    for name in ("ChatStorage.sqlite.tmp", "ChatStorage.sqlite", "status.part", "status.txt"):
        (out / name).symlink_to(precious)                     # and so are the files it writes
    assert run() == 0
    assert precious.read_text() == "precious" and not (out / "ChatStorage.sqlite").is_symlink()


def test_copy_app_says_why_it_could_not_copy(copy_app):
    home, run = copy_app
    out = home / "Library" / "Caches" / "contacts-relay" / "out" / "whatsapp"
    assert run() == 1 and (out / "status.txt").read_text() == "missing\n"
    src, _ = _desktop(home)
    src.chmod(0)
    try:
        if os.access(src, os.R_OK):
            pytest.skip("running as root")
        assert run() == 1 and (out / "status.txt").read_text() == "denied\n"
    finally:
        src.chmod(0o700)


def test_with_the_copy_app_python_never_opens_whatsapp_and_keeps_no_conversation(copy_app, relay, tmp_path, monkeypatch):
    home, run_app = copy_app
    src, out = _desktop(home)
    app = tmp_path / "Copy.app"
    app.mkdir()
    for name, value in (("APP", app), ("OUT", out.parent), ("WHATSAPP", tmp_path / "forbidden"), ("APP_WAIT", 0),
                        ("CONF_DIR", tmp_path / "conf"), ("LOG", tmp_path / "relay.log")):
        monkeypatch.setattr(relay, name, value)
    opened, sent = [], []

    real_run = subprocess.run

    def fake_run(command, **kw):
        if command[0] != relay.OPEN:
            return real_run(command, **kw)
        opened.append(command)
        run_app()

    monkeypatch.setattr(relay.subprocess, "run", fake_run)
    monkeypatch.setattr(relay, "send", lambda config, folder, manifest: sent.append(
        (manifest["sources"], sorted(p.name for p in (folder / "whatsapp").iterdir()))))
    real = relay.whatsapp                                     # its default folder was bound at import
    monkeypatch.setattr(relay, "whatsapp", lambda dst, config=None: real(dst, folder=relay.WHATSAPP, config=config))
    config = {"host": "server", "sources": ["whatsapp"], "lang": "en"}
    monkeypatch.setattr(relay, "load_gmail_state", lambda: {"accounts": {}})
    assert relay.run(config) == 0
    assert opened == [[relay.OPEN, "-g", "-j", str(app)]]
    assert sent == [({"whatsapp": {"ok": True, "chats": 1, "messages": 1, "photos": 1}},
                     ["ChatStorage.sqlite", "ContactsV2.sqlite", "Profile"])]
    assert [p.name for p in out.iterdir()] == ["Profile"]     # the conversations are gone after sending
    assert relay.check(config) == 0
    assert [p.name for p in out.iterdir()] == ["Profile"]


# --- the audio of voice messages (off until the owner turns it on) -----------------------------

ANA_JID = "551187654321@s.whatsapp.net"
OGG = b"OggS" + bytes(range(200))
NOTES = f"Media/{ANA_JID}/a/b"


def _voice_notes(folder: Path, notes) -> None:
    """Messages with a media row in a ChatStorage made by `_chatstorage`:
    (media row, message row, WhatsApp's kind, path, the file's bytes or None for no file)."""
    wa = sqlite3.connect(folder / "ChatStorage.sqlite")
    if "ZMEDIAITEM" not in {r[1] for r in wa.execute("PRAGMA table_info(ZWAMESSAGE)")}:
        wa.executescript("""
            ALTER TABLE ZWAMESSAGE ADD COLUMN ZMEDIAITEM INTEGER;
            CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMOVIEDURATION REAL,
                ZMEDIALOCALPATH TEXT, ZFILESIZE INTEGER);
        """)
    for media, message, kind, path, content in notes:
        wa.execute("INSERT INTO ZWAMESSAGE VALUES (?, 1, ?, 0, ?, NULL, NULL, ?, ?)",
                   (message, 700001000 + message, kind, f"V{message}", media))
        wa.execute("INSERT INTO ZWAMEDIAITEM VALUES (?, ?, 7.0, ?, ?)", (media, message, path, len(content or b"") or None))
        if content is not None:
            file = folder / "Message" / path.lstrip("/").removeprefix("Message/")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)
    wa.commit()
    wa.close()


def _voice_cases(src: Path, outside: Path, relay) -> list[str]:
    """Voice messages a copy must bring, and everything it must leave -> the paths it brings."""
    outside.mkdir()
    (outside / "secret.opus").write_bytes(OGG)
    up = src / "Message" / "Media" / ".." / ".." / ".." / "upwards"
    up.mkdir(parents=True)
    (up / "secret.opus").write_bytes(OGG)
    _voice_notes(src, [
        (1, 10, 3, f"{NOTES}/nota1.opus", OGG),                           # a voice message
        (2, 11, 3, f"/Message/{NOTES}/nota2.opus", OGG + b"2"),           # the same place, written the long way
        (3, 12, 1, f"{NOTES}/foto.jpg", b"\xff\xd8\xff" + b"x" * 40),     # a photo: never
        (4, 13, 3, f"{NOTES}/filme.mov", b"x" * 40),                      # sent as audio, not an audio file
        (5, 14, 3, "Media/../../../upwards/secret.opus", None),           # upwards: never
        (6, 15, 3, f"Media/{ANA_JID}/link/secret.opus", None),            # through a linked folder
        (7, 16, 3, f"{NOTES}/atalho.opus", None),                         # the file itself a link
        (8, 17, 3, f"{NOTES}/sumiu.opus", None),                          # WhatsApp cleaned it up
        (9, 18, 3, f"{NOTES}/enorme.opus", None),                         # larger than any voice message
        (10, 19, 3, f"{NOTES}/.oculto.opus", OGG),                        # a hidden name
        (11, 20, 3, f"{NOTES}/vazio.opus", b""),                          # nothing in it
    ])
    (src / "Message" / "Media" / ANA_JID / "link").symlink_to(outside)
    (src / "Message" / NOTES / "atalho.opus").symlink_to(outside / "secret.opus")
    with (src / "Message" / NOTES / "enorme.opus").open("wb") as f:
        f.truncate(relay.VOICE_MAX + 1)
    return [f"{NOTES}/nota1.opus", f"{NOTES}/nota2.opus"]


def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file() or p.is_symlink())


def test_copy_app_built_for_voice_brings_only_the_audio_of_voice_messages(copy_app_voice, relay, tmp_path):
    home, run = copy_app_voice
    src, out = _desktop(home)
    outside = tmp_path / "outside"
    wanted = _voice_cases(src, outside, relay)
    _voice_notes(src, [(20, 30, 3, f"{NOTES}/cano.opus", None)])
    os.mkfifo(src / "Message" / NOTES / "cano.opus")              # a pipe under an audio's name: never waited on
    live = sqlite3.connect(src / "ChatStorage.sqlite")             # as WhatsApp keeps it: in WAL mode, open
    live.execute("PRAGMA journal_mode = WAL")
    live.execute("UPDATE ZWAMESSAGE SET ZTEXT = 'oi' WHERE Z_PK = 1")
    live.commit()
    assert run() == 0 and (out / "status.txt").read_text() == "ok\n"
    live.close()
    assert _files(out / "Message") == wanted
    # Reading the copy for the audio's paths leaves nothing beside it for the delivery to take along.
    assert sorted(p.name for p in out.iterdir()) == ["ChatStorage.sqlite", "ContactsV2.sqlite", "Message", "Profile",
                                                     "status.txt"]
    note = out / "Message" / NOTES / "nota1.opus"
    assert note.read_bytes() == OGG and (out / "Message" / NOTES / "nota2.opus").read_bytes() == OGG + b"2"
    assert all(p.stat().st_mode & 0o077 == 0 for p in (out / "Message").rglob("*"))    # nobody else reads them
    assert _files(outside) == ["secret.opus"] and not (out.parent / "upwards").exists()
    first = note.stat()
    again = run()
    assert again == 0, ((out / "status.txt").read_text(), _system_sqlite_says(src / "ChatStorage.sqlite"))
    assert note.stat().st_ino == first.st_ino                      # an unchanged file is not copied again

    # What a delivery took is written down (media row, size, date) and stays out from then on...
    (out / relay.WA_SENT).write_text(f"1 {first.st_size} {int(first.st_mtime)}\nnot a line of numbers\n\n7 8\n")
    shutil.rmtree(out / "Message")
    assert run() == 0 and _files(out / "Message") == [f"{NOTES}/nota2.opus"]
    # ... unless the file is another one since (WhatsApp started over and reused the row).
    (src / "Message" / NOTES / "nota1.opus").write_bytes(OGG + b"another")
    assert run() == 0 and _files(out / "Message") == wanted

    # The folder it writes into, replaced by a link: nothing is written through it.
    shutil.rmtree(out / "Message")
    (out / "Message").symlink_to(outside)
    assert run() == 0 and _files(outside) == ["secret.opus"]
    (out / "Message").unlink()
    (out / relay.WA_SENT).unlink()
    (out / relay.WA_SENT).symlink_to(outside / "secret.opus")      # and the list, a link: not read
    assert run() == 0 and _files(out / "Message") == wanted


def test_copy_app_is_never_led_elsewhere_by_a_link_in_whatsapps_folder(copy_app, relay, tmp_path):
    """Where another program could write into WhatsApp's folder (older systems), a link put there
    must not make the app, which may read everything, copy some other file or folder."""
    home, run = copy_app
    src, out = _desktop(home)
    elsewhere = tmp_path / "elsewhere-private"
    _chatstorage(elsewhere, [(1, ANA_JID, "Outra")], [(1, 1, 700000000, 0, "segredo", "S1")])
    (elsewhere / "foto.jpg").write_bytes(b"\xff\xd8\xff" + b"p" * 40)
    assert run() == 0 and _files(out / "Profile") == ["551187654321-1700000000.thumb"]

    # The pictures' folder, or the one above it, replaced by a link: no picture comes from there.
    shutil.rmtree(out)
    shutil.rmtree(src / "Media" / "Profile")
    (src / "Media" / "Profile").symlink_to(elsewhere)
    assert run() == 0 and not (out / "Profile").exists()
    (src / "Media" / "Profile").unlink()
    shutil.rmtree(src / "Media")
    (src / "Media").symlink_to(tmp_path)
    (tmp_path / "Profile").mkdir()
    (tmp_path / "Profile" / "foto.jpg").write_bytes(b"\xff\xd8\xff" + b"p" * 40)
    assert run() == 0 and not (out / "Profile").exists()

    # The database replaced by a link to another one: nothing is copied, and it says it failed.
    shutil.rmtree(out)
    (src / "ChatStorage.sqlite").unlink()
    (src / "ChatStorage.sqlite").symlink_to(elsewhere / "ChatStorage.sqlite")
    assert run() == 1 and (out / "status.txt").read_text() == "failed\n"
    assert not (out / "ChatStorage.sqlite").exists() and not (out / "ChatStorage.sqlite.tmp").exists()

    # WhatsApp's whole folder replaced by a link.
    (src / "ChatStorage.sqlite").unlink()
    moved = tmp_path / "moved"
    src.rename(moved)
    _chatstorage(moved, [(1, ANA_JID, "Ana")], [(1, 1, 700000000, 0, "oi", "A1")])
    src.symlink_to(moved)
    assert run() == 1 and (out / "status.txt").read_text() == "failed\n"
    assert not (out / "ChatStorage.sqlite").exists()
    src.unlink()
    assert run() == 1 and (out / "status.txt").read_text() == "missing\n"


def test_copy_app_as_everyone_has_it_never_touches_audio(copy_app, relay, tmp_path):
    home, run = copy_app
    src, out = _desktop(home)
    _voice_cases(src, tmp_path / "outside", relay)
    assert run() == 0 and (out / "status.txt").read_text() == "ok\n"
    assert not (out / "Message").exists()


def test_python_copies_voice_audio_by_the_same_rules_and_the_import_keeps_it(relay, tmp_path, monkeypatch):
    """A WhatsApp folder Python may read itself (no copy app): the same files and no others, in the
    layout the server's inbox has, where the import finds each voice message's audio."""
    from contacts import voice

    src = tmp_path / "app"
    _chatstorage(src, [(1, ANA_JID, "Ana")], [(1, 1, 700000000, 0, "oi", "A1")], book=[(ANA_JID, "Ana")])
    wanted = _voice_cases(src, tmp_path / "outside", relay)
    inbox = tmp_path / "relay"
    info = relay.whatsapp(inbox, folder=src)                        # voice not turned on: no audio
    assert not (inbox / "whatsapp" / "Message").exists() and "voice_files" not in info
    assert info["voice_here"] == 7                # still said, for `check`: what the database says has audio here
    info = relay.whatsapp(inbox, folder=src, config={"voice": True})
    assert _files(inbox / "whatsapp" / "Message") == wanted and info["voice_files"] == 2
    assert _files(tmp_path / "outside") == ["secret.opus"]

    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = _base()
    assert sources.import_whatsapp(con) is True
    stored = con.execute("SELECT COUNT(*), COUNT(sha256) FROM chat_media WHERE kind = 'voice'").fetchone()
    assert stored == (10, 2)                                         # ten voice messages, the audio of two
    assert len(voice.pending(con, sources_dir=tmp_path)) == 2        # ... waiting to become text

    # Delivered: written down in numbers, the copies gone, and nothing goes a second time.
    relay.whatsapp_voice_delivered(inbox / "whatsapp")
    assert not (inbox / "whatsapp" / "Message").exists()
    lines = (inbox / "whatsapp" / relay.WA_SENT).read_text().splitlines()
    assert sorted(line.split()[0] for line in lines) == ["1", "2"] and all(line.replace(" ", "").isdigit() for line in lines)
    info = relay.whatsapp(inbox, folder=src, config={"voice": True})
    assert "voice_files" not in info and not (inbox / "whatsapp" / "Message").exists()
    _voice_notes(src, [(12, 21, 3, f"{NOTES}/nota3.opus", OGG + b"3")])
    info = relay.whatsapp(inbox, folder=src, config={"voice": True})
    assert info["voice_files"] == 1 and _files(inbox / "whatsapp" / "Message") == [f"{NOTES}/nota3.opus"]


def test_voice_audio_goes_once_and_does_not_stay_in_the_cache(copy_app_voice, relay, tmp_path, monkeypatch, capsys):
    home, run_app = copy_app_voice
    src, out = _desktop(home)
    _voice_notes(src, [(1, 10, 3, f"{NOTES}/nota1.opus", OGG), (2, 11, 3, f"{NOTES}/nota2.opus", OGG + b"2")])
    app = tmp_path / "Copy.app"
    (app / "Contents").mkdir(parents=True)
    with (app / "Contents" / "Info.plist").open("wb") as f:
        plistlib.dump({"SaudadeVoice": True}, f)
    for name, value in (("APP", app), ("OUT", out.parent), ("WHATSAPP", tmp_path / "forbidden"), ("APP_WAIT", 0),
                        ("CONF_DIR", tmp_path / "conf"), ("CONF", tmp_path / "conf" / "config.json"),
                        ("LOG", tmp_path / "relay.log")):
        monkeypatch.setattr(relay, name, value)
    real_run = subprocess.run
    monkeypatch.setattr(relay.subprocess, "run",
                        lambda command, **kw: run_app() if command[0] == relay.OPEN else real_run(command, **kw))
    sent, broken = [], []

    def send(config, folder, manifest):
        if broken:
            raise relay.Problem("no network")
        sent.append((manifest["sources"]["whatsapp"], _files(folder / "whatsapp" / "Message")))

    monkeypatch.setattr(relay, "send", send)
    real = relay.whatsapp
    monkeypatch.setattr(relay, "whatsapp", lambda dst, config=None: real(dst, folder=relay.WHATSAPP, config=config))
    monkeypatch.setattr(relay, "load_gmail_state", lambda: {"accounts": {}})
    config = {"host": "server", "sources": ["whatsapp"], "lang": "en", "voice": True}

    # A check says how many there are and how big, sends nothing and leaves no audio behind.
    assert relay.check(config) == 0
    said = capsys.readouterr().out
    assert "2 voice messages have their audio on this Mac" in said and "2 voice message audio files" in said
    assert not (out / "Message").exists() and not sent
    # A delivery that fails keeps the audio for the next try and writes nothing down.
    broken.append(True)
    assert relay.run(config) == 1
    assert len(_files(out / "Message")) == 2 and not (out / relay.WA_SENT).exists()
    broken.clear()
    assert relay.run(config) == 0
    assert sent[-1][0]["voice_files"] == 2 and sent[-1][1] == [f"{NOTES}/nota1.opus", f"{NOTES}/nota2.opus"]
    assert not (out / "Message").exists() and len((out / relay.WA_SENT).read_text().splitlines()) == 2
    assert sorted(p.name for p in out.iterdir()) == ["Profile", relay.WA_SENT]     # no conversation, no audio
    # The next run sends none of it again; a new voice message goes alone.
    assert relay.run(config) == 0 and "voice_files" not in sent[-1][0] and sent[-1][1] == []
    _voice_notes(src, [(3, 12, 3, f"{NOTES}/nota3.opus", OGG + b"3")])
    assert relay.run(config) == 0 and sent[-1][1] == [f"{NOTES}/nota3.opus"]
    # `voice again`: everything goes once more (the server started over).
    assert relay.main(["voice"]) == 1                                # not installed yet: says so
    relay.CONF.parent.mkdir(parents=True, exist_ok=True)
    relay.CONF.write_text(json.dumps(config))
    capsys.readouterr()
    assert relay.main(["voice"]) == 0 and "is on" in capsys.readouterr().out
    assert relay.main(["voice", "again"]) == 0 and not (out / relay.WA_SENT).exists()
    assert relay.run(config) == 0 and len(sent[-1][1]) == 3
    # Turned off, with the app built for voice still installed: it copies, and nothing goes.
    assert relay.main(["voice", "off"]) == 0
    off = json.loads(relay.CONF.read_text())
    assert off["voice"] is False and off["host"] == "server"
    assert relay.main(["voice", "again"]) == 0
    capsys.readouterr()
    assert relay.run(off) == 0 and sent[-1][1] == [] and "voice_files" not in sent[-1][0]
    assert not (out / "Message").exists() and not (out / relay.WA_SENT).exists()
    assert "audio" not in capsys.readouterr().out
    assert relay.check(off) == 0 and "sending the audio is off" in capsys.readouterr().out
    # Turned on with an app that was not built for it: the run says what to do.
    assert relay.main(["voice", "on"]) == 0 and json.loads(relay.CONF.read_text())["voice"] is True
    with (app / "Contents" / "Info.plist").open("wb") as f:
        plistlib.dump({}, f)
    capsys.readouterr()
    assert relay.run(config) == 0 and "whatsapp-app" in capsys.readouterr().out


def test_the_copy_app_is_built_for_voice_only_when_asked(relay, tmp_path, monkeypatch):
    source = ROOT / "relay" / "whatsapp_copy.c"
    commands = []
    monkeypatch.setattr(relay.subprocess, "run", lambda command, **kw: commands.append(command))
    relay.build_app(tmp_path / "Plain.app", source)
    relay.build_app(tmp_path / "Voice.app", source, voice=True)
    plain, voice = (plistlib.loads((tmp_path / name / "Contents" / "Info.plist").read_bytes())
                    for name in ("Plain.app", "Voice.app"))
    assert relay.APP_VOICE_FLAG not in commands[0] and relay.APP_VOICE_FLAG in commands[3]
    assert (plain["SaudadeVoice"], voice["SaudadeVoice"]) == (False, True)
    assert plain["SaudadeSource"] == relay.app_mark(source, False) != voice["SaudadeSource"] == relay.app_mark(source, True)
    assert plain["SaudadeSource"] == hashlib.sha256(source.read_bytes()).hexdigest()   # as before voice existed


OPENSSL = shutil.which("openssl")        # only to write made-up files the way Signal does; the relay never runs it


def _as_signal_keeps_it(plain: bytes, keys: bytes, padded: int) -> bytes:
    """An attachment as recent Signal Desktop versions write it to disk."""
    iv = bytes(range(100, 116))
    body = subprocess.run([OPENSSL, "enc", "-aes-256-cbc", "-K", keys[:32].hex(), "-iv", iv.hex()],
                          input=plain + bytes(padded - len(plain)), capture_output=True, check=True).stdout
    return iv + body + hmac.new(keys[32:], iv + body, hashlib.sha256).digest()


def test_aes_is_the_standard_one_with_and_without_the_system_library(relay):
    """Signal's attachments are opened in this process (a key on a command line could be read by
    any program): the Mac's own library where there is one, plain Python otherwise, the same result."""
    key, block = bytes(range(32)), bytes.fromhex("8ea2b7ca516745bfeafc49904b496089")      # FIPS 197, C.3
    plain = bytes.fromhex("00112233445566778899aabbccddeeff")
    assert relay._aes256_cbc_plain_python(key, bytes(16), block) == plain
    assert relay.aes256_cbc_decrypt(key, bytes(16), block) == plain
    system = relay._aes256_cbc_system(key, bytes(16), block)
    assert system == (plain if sys.platform == "darwin" else None)       # on a Mac the system does it, for real
    # Chained blocks: each one is mixed with the block before it (the IV for the first).
    iv = bytes(range(16, 32))
    two = relay.aes256_cbc_decrypt(key, iv, block + block)
    assert two[:16] == bytes(a ^ b for a, b in zip(plain, iv)) and two[16:] == bytes(a ^ b for a, b in zip(plain, block))
    assert relay._aes256_cbc_plain_python(key, iv, block + block) == two
    for bad in ((key[:31], iv, block), (key, iv[:15], block), (key, iv, block[:15]), (key, iv, b"")):
        assert relay.aes256_cbc_decrypt(*bad) is None
    if OPENSSL:                                                          # and against another implementation
        data = bytes(range(256)) * 9
        made = subprocess.run([OPENSSL, "enc", "-aes-256-cbc", "-nopad", "-K", key.hex(), "-iv", iv.hex()],
                              input=data, capture_output=True, check=True).stdout
        assert relay.aes256_cbc_decrypt(key, iv, made) == relay._aes256_cbc_plain_python(key, iv, made) == data


def test_signal_voice_audio_is_decrypted_checked_and_sent_once(relay, tmp_path, monkeypatch):
    if not OPENSSL:
        pytest.skip("no openssl to write a made-up attachment with")
    folder = tmp_path / "Signal"
    files = folder / "attachments.noindex"
    (files / "ab").mkdir(parents=True)
    (folder / "sql").mkdir()
    (folder / "sql" / "db.sqlite").write_bytes(b"")
    keys = bytes(range(64))
    key = base64.b64encode(keys).decode()
    m4a = b"\x00\x00\x00\x1cftypM4A " + bytes(range(150))
    sha = lambda data: hashlib.sha256(data).hexdigest()                   # noqa: E731
    kept = _as_signal_keeps_it(m4a, keys, 541)
    (files / "ab" / "abcdef").write_bytes(kept)
    (files / "ab" / "plain01").write_bytes(OGG)                           # an older version kept files as they are
    (tmp_path / "outside.bin").write_bytes(OGG)

    # One file at a time: anything that does not check gives nothing. No other program is started.
    good = {"path": "ab/abcdef", "localKey": key, "size": len(m4a), "plaintextHash": sha(m4a)}
    with monkeypatch.context() as alone:
        alone.setattr(relay.subprocess, "run", lambda *a, **kw: pytest.fail("a program was started"))
        alone.setattr(relay.subprocess, "Popen", lambda *a, **kw: pytest.fail("a program was started"))
        assert relay.signal_attachment(files, good) == m4a
    padding_off = kept[:-33] + bytes([kept[-33] ^ 1])               # the last block no longer ends as it must
    padding_off += hmac.new(keys[32:], padding_off, hashlib.sha256).digest()
    (files / "ab" / "padding").write_bytes(padding_off)
    assert relay.signal_attachment(files, {**good, "path": "ab/padding", "plaintextHash": None}) is None
    assert relay.signal_attachment(files, {**good, "plaintextHash": None}) == m4a
    (files / "ab" / "touched").write_bytes(kept[:40] + bytes([kept[40] ^ 1]) + kept[41:])
    for bad in ({**good, "path": "ab/touched"},                           # one bit off on disk
                {**good, "localKey": base64.b64encode(bytes(64)).decode()},   # another key
                {**good, "localKey": "short"},
                {**good, "plaintextHash": sha(b"other")},                 # not what Signal wrote down
                {**good, "size": 10_000}, {**good, "size": 0}, {**good, "size": True}, {**good, "size": None},
                {**good, "path": "../outside.bin", "localKey": None, "size": len(OGG)},     # outside Signal's folder
                {**good, "path": "ab/missing"}, {**good, "path": None}):
        assert relay.signal_attachment(files, bad) is None, bad
    assert relay.audio_kind(m4a[:16]) == "m4a" and relay.audio_kind(OGG[:16]) == "ogg"
    assert relay.audio_kind(b"\xff\xf1\x50\x80") == "aac" and relay.audio_kind(b"\xff\xfb\x90\x00") == "mp3"
    assert relay.audio_kind(b"\xff\xd8\xff\xe0") is None and relay.audio_kind(b"") is None     # a picture is no audio

    tables = _signal_tables_with_attachment_table()
    tables["voice_files"] = [
        {"messageId": "v1", "path": "ab/abcdef", "localKey": key, "size": len(m4a), "plaintextHash": sha(m4a)},
        {"messageId": "v2", "path": "ab/plain01", "localKey": None, "size": len(OGG), "plaintextHash": None},
    ]
    asked = []
    monkeypatch.setattr(relay, "signal_key", lambda folder, config=None: "ab" * 32)
    monkeypatch.setattr(relay, "signal_read", lambda folder, key, work, config=None: asked.append(config) or tables)
    monkeypatch.setattr(relay, "CONF_DIR", tmp_path / "conf")
    out = tmp_path / "relay"
    # A check counts what would go by the sizes Signal wrote down: it opens and writes no audio.
    with monkeypatch.context() as counting:
        counting.setattr(relay, "signal_attachment", lambda *a: pytest.fail("a check opened an audio file"))
        info = relay.signal(tmp_path / "check", folder=folder, config={"voice": True}, checking=True)
    assert (info["voice"], info["voice_files"], info["voice_new"]) == (2, 0, 2)
    assert not (tmp_path / "check" / "signal" / "attachments").exists() and not (tmp_path / "conf").exists()
    info = relay.signal(out, folder=folder, config={"voice": True})
    assert (info["voice"], info["voice_files"], info["voice_new"]) == (2, 2, 2)
    assert _files(out / "signal" / "attachments") == sorted([sha(m4a) + ".m4a", sha(OGG) + ".ogg"])
    small = out / "signal" / "signal-desktop.sqlite"
    assert sqlite3.connect(small).execute("SELECT id, voice_path FROM messages WHERE voice_path IS NOT NULL ORDER BY id"
                                          ).fetchall() == [("v1", sha(m4a) + ".m4a"), ("v2", sha(OGG) + ".ogg")]
    assert key.encode() not in small.read_bytes() and b"abcdef" not in small.read_bytes()   # no key, no place

    # On the server, the import finds each file by that name and keeps it for the voice message.
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = _base()
    assert sources.import_signal(con) is True
    assert con.execute("SELECT COUNT(*), COUNT(sha256) FROM chat_media WHERE kind = 'voice'").fetchone() == (2, 2)
    assert {r[0] for r in con.execute("SELECT sha256 FROM chat_media")} == {sha(m4a), sha(OGG)}

    # Delivered: remembered and removed here; the next run names them without reading them again.
    relay.signal_voice_delivered(out)
    assert not (out / "signal" / "attachments").exists()
    assert set(json.loads((tmp_path / "conf" / "voice-sent.json").read_text())) == {"ab/abcdef", "ab/plain01"}
    shutil.rmtree(files)
    info = relay.signal(out, folder=folder, config={"voice": True})
    assert (info["voice_files"], info["voice_new"]) == (2, 0) and not (out / "signal" / "attachments").exists()
    # With voice off nothing about files goes, as before.
    info = relay.signal(tmp_path / "plain", folder=folder, config={})
    assert "voice_files" not in info and asked[-1] == {}
    plain = sqlite3.connect(tmp_path / "plain" / "signal" / "signal-desktop.sqlite")
    assert "voice_path" not in [r[1] for r in plain.execute("PRAGMA table_info(messages)")]
    # A photo marked as a voice message is not sent as audio.
    (files / "ab").mkdir(parents=True)
    (files / "ab" / "photo").write_bytes(b"\xff\xd8\xff\xe0" + bytes(60))
    tables["voice_files"] = [{"messageId": "v1", "path": "ab/photo", "localKey": None, "size": 64, "plaintextHash": None}]
    (tmp_path / "conf" / "voice-sent.json").unlink()
    info = relay.signal(tmp_path / "other", folder=folder, config={"voice": True})
    assert (info["voice_files"], info["voice_new"]) == (0, 0)


def _signal_audio_arrives(relay, tmp_path) -> dict:
    """The relay's small file once more, now naming the audio of both voice messages, with the
    files beside it as a delivery leaves them -> {message: sha256}."""
    folder = tmp_path / "relay" / "signal"
    (folder / "attachments").mkdir(parents=True, exist_ok=True)
    audio = {"v1": b"\x00\x00\x00\x1cftypM4A " + bytes(range(90)), "v2": OGG + b"v2"}
    names = {}
    for message, data in audio.items():
        kind = relay.audio_kind(data[:16])
        names[message] = hashlib.sha256(data).hexdigest() + "." + kind
        (folder / "attachments" / names[message]).write_bytes(data)
    tables = _signal_tables_with_attachment_table()
    tables["voice_files"] = [{"messageId": message, "path": "ab/" + message} for message in audio]
    counts = relay.signal_normalize(tables, folder / "signal-desktop.sqlite",
                                    audio=lambda attachment: names[attachment["path"][3:]])
    assert counts["voice_files"] == 2
    return {message: name.split(".")[0] for message, name in names.items()}


def test_signal_audio_reaches_the_voice_messages_that_were_already_here(relay, tmp_path, monkeypatch):
    """The voice messages came long before their audio (the relay before voice was turned on, and
    the backup's key put away since): the audio lands on those same rows, once."""
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    target = tmp_path / "relay" / "signal" / "signal-desktop.sqlite"
    relay.signal_normalize(_signal_tables_with_attachment_table(), target)
    con = _base()
    assert sources.import_signal(con) is True
    state = ("SELECT m.id, m.kind, cm.seconds, cm.sha256, cm.ext FROM chat_messages m"
             " LEFT JOIN chat_media cm ON cm.message_id = m.id ORDER BY m.ts")
    before = con.execute(state).fetchall()
    assert [r[1:4] for r in before if r[1] == "voice"] == [("voice", 12, None), ("voice", None, None)]

    shas = _signal_audio_arrives(relay, tmp_path)
    for _ in range(2):                                   # the second time changes nothing more
        assert sources._signal_desktop_on_top(con, target) is True
        after = con.execute(state).fetchall()
        assert [r[:3] for r in after] == [r[:3] for r in before]          # the same rows, kinds and lengths
        assert [r[3:] for r in after if r[1] == "voice"] == [(shas["v1"], "m4a"), (shas["v2"], "ogg")]
        assert con.execute("SELECT COUNT(*) FROM chat_media").fetchone()[0] == 2
    from contacts import voice

    assert all(voice.path(sha, ext, sources_dir=tmp_path).is_file() for sha, ext in (r[3:] for r in after if r[1] == "voice"))
    assert len(voice.pending(con, sources_dir=tmp_path)) == 2            # both waiting to become text


def test_signal_audio_from_the_relay_joins_the_voice_message_of_the_backup(relay, tmp_path, monkeypatch):
    """One voice message in the backup (which carries its length and no audio) and in Signal
    Desktop (whose audio the relay sent): one message, with both."""
    import uuid

    from contacts import signal_backup as sb
    from contacts.proto import signal_backup_pb2 as pb

    def delimited(message) -> bytes:
        data = message.SerializeToString()
        size, out = len(data), b""
        while True:
            out += bytes([(size & 0x7F) | (0x80 if size > 0x7F else 0)])
            size >>= 7
            if not size:
                return out + data

    recovery = "a1b2c3d4" * 8
    key = sb.backup_key(recovery)
    backup_id = sb.backup_id_for(key, bytes(range(16)))
    hmac_key, aes_key = sb.message_keys(key, backup_id)
    ana = pb.Frame(recipient=pb.Recipient(id=2, contact=pb.Contact(aci=uuid.UUID(ANA).bytes, e164=5511987654321)))
    spoken = pb.ChatItem(chatId=10, authorId=2, dateSent=1_700_001_060_000)       # "v1" in the Desktop copy
    spoken.incoming.SetInParent()
    note = spoken.standardMessage.attachments.add(flag=pb.MessageAttachment.VOICE_MESSAGE)
    note.pointer.contentType = "audio/aac"
    note.pointer.audioDurationSeconds = 31
    mine = pb.ChatItem(chatId=10, authorId=1, dateSent=1_700_001_120_000)         # "v2": a file of no kind there
    mine.outgoing.SetInParent()
    mine.standardMessage.attachments.add().pointer.contentType = "application/octet-stream"
    stream = delimited(pb.BackupInfo(version=1)) + b"".join(delimited(f) for f in (
        pb.Frame(recipient=pb.Recipient(id=1, self=pb.Self())), ana, pb.Frame(chat=pb.Chat(id=10, recipientId=2)),
        pb.Frame(chatItem=spoken), pb.Frame(chatItem=mine)))
    folder = tmp_path / "signal" / "signal-backup-2026-01-01-00-00-00"
    folder.mkdir(parents=True)
    (folder / "main").write_bytes(sb.encrypt_main(stream, hmac_key, aes_key, b"\x07" * 16))
    (folder / "metadata").write_bytes(sb.encrypt_metadata(key, backup_id, b"\x09" * 12))
    (tmp_path / "signal" / "key.txt").write_text(recovery)
    shas = _signal_audio_arrives(relay, tmp_path)
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = _base()
    for _ in range(2):                                   # a full import, twice: the same result
        assert sources.import_signal(con) is True
        assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 8      # none doubled
        assert con.execute("SELECT m.kind, m.from_me, m.n_att, cm.seconds, cm.sha256 FROM chat_messages m"
                           " JOIN chat_media cm ON cm.message_id = m.id ORDER BY m.ts").fetchall() == [
            ("voice", 0, 1, 31, shas["v1"]),             # the backup's length, the relay's audio
            ("voice", 1, 1, None, shas["v2"])]           # the backup only knew a file: now a voice message


def test_update_puts_this_file_in_place_of_the_scheduled_copy_and_runs(relay, tmp_path, monkeypatch, capsys):
    """After a `git pull` the schedule still runs the copy made at install: `update` replaces it
    with this file, says so, and sends at once. Run again, it has nothing to replace."""
    conf = tmp_path / "conf"
    script = conf / "mac_relay.py"
    ran = []
    monkeypatch.setattr(relay, "CONF_DIR", conf)
    monkeypatch.setattr(relay, "SCRIPT", script)
    monkeypatch.setattr(relay, "run", lambda config: ran.append(config) or 0)
    monkeypatch.setattr(relay, "load_config", lambda: {"lang": "en", "host": "someone@machine.example"})
    conf.mkdir()
    script.write_text("# the copy an older install left\n", encoding="utf-8")

    assert relay.main(["update"]) == 0
    source = Path(relay.__file__).read_bytes()
    assert script.read_bytes() == source and not (conf / "mac_relay.py.new").exists()
    assert len(ran) == 1
    first = capsys.readouterr().out
    assert first.strip()

    assert relay.update({"lang": "en"}) is False                  # the same file: nothing to do
    assert relay.main(["update"]) == 0 and len(ran) == 2          # ... and it still sends
    again = capsys.readouterr().out
    assert again.strip() and again != first
    assert script.read_bytes() == source

    # Not installed: nothing is copied and nothing is sent.
    script.unlink()
    monkeypatch.setattr(relay, "load_config", lambda: {"lang": "en"})
    assert relay.main(["update"]) == 1
    assert not script.exists() and len(ran) == 2


def test_installing_the_app_replaces_the_one_with_the_old_name(relay, tmp_path, monkeypatch, capsys):
    app, old = tmp_path / "Saudade Sync.app", tmp_path / "Old.app"
    old.mkdir()
    built, opened = [], []

    def build(target, voice=False):
        built.append(voice)
        target.mkdir()

    for name, value in (("APP", app), ("OLD_APP", old), ("SCRIPT", tmp_path / "none.py"), ("PLIST", tmp_path / "none.plist"),
                        ("build_app", build), ("app_is_current", lambda voice=False: app.exists() and built[-1] == voice)):
        monkeypatch.setattr(relay, name, value)
    monkeypatch.setattr(relay.sys, "platform", "darwin")
    monkeypatch.setattr(relay.subprocess, "run", lambda command, **kw: opened.append(command))
    assert relay.whatsapp_app({"lang": "en"}) == 0
    assert app.exists() and not old.exists() and built == [False]
    assert relay.whatsapp_app({"lang": "en"}) == 0 and built == [False]   # the same app keeps its permission
    assert str(app) in capsys.readouterr().out
    # Voice messages turned on (or off again): another program, built again.
    assert relay.whatsapp_app({"lang": "en", "voice": True}) == 0 and built == [False, True]
    assert relay.whatsapp_app({"lang": "en", "voice": True}) == 0 and built == [False, True]
    assert relay.whatsapp_app({"lang": "en"}) == 0 and built == [False, True, False]
    relay.uninstall({"lang": "en"})
    assert not app.exists()


def test_safe_storage_key_decrypts_as_electron_writes_it(relay):
    import hashlib

    password, db_key = "senha-inventada", "ab" * 32
    key = hashlib.pbkdf2_hmac("sha1", password.encode(), b"saltysalt", 1003, 16)
    sealed = subprocess.run(["openssl", "enc", "-aes-128-cbc", "-K", key.hex(), "-iv", "20" * 16],
                            input=db_key.encode(), capture_output=True, check=True).stdout
    assert relay.decrypt_safe_storage((b"v10" + sealed).hex(), password) == db_key
    with pytest.raises(relay.Problem):
        relay.decrypt_safe_storage(b"v99abc".hex(), password)


def test_signal_read_takes_only_the_tables_it_needs(relay, tmp_path, monkeypatch):
    """With the plain sqlite3 shell standing in for sqlcipher.

    The key pragma is dropped before it reaches the shell: macOS ships a sqlite3 that honours it
    and would then fail to read the plain test database."""
    folder = tmp_path / "Signal"
    (folder / "sql").mkdir(parents=True)
    app = sqlite3.connect(folder / "sql" / "db.sqlite")
    app.executescript("""
        CREATE TABLE conversations (id TEXT, type TEXT, json TEXT);
        CREATE TABLE messages (id TEXT, conversationId TEXT, type TEXT, json TEXT);
        CREATE TABLE items (id TEXT, json TEXT);
        CREATE TABLE sessions (id TEXT, json TEXT);
        INSERT INTO conversations VALUES ('c1', 'private', '{}');
        INSERT INTO messages VALUES ('m1', 'c1', 'incoming', '{}'), ('m2', 'c1', 'keychange', '{}');
        INSERT INTO items VALUES ('uuid_id', '{}'), ('identityKeyMap', '{"secret": 1}');
        INSERT INTO sessions VALUES ('s', '{"secret": 1}');
    """)
    app.commit()
    app.close()
    stand_in = tmp_path / "sqlite3-no-key"
    stand_in.write_text('#!/bin/sh\ngrep -v "^PRAGMA key" | exec sqlite3 "$@"\n')
    stand_in.chmod(0o755)
    monkeypatch.setattr(relay, "sqlcipher_path", lambda: str(stand_in))
    work = tmp_path / "work"
    work.mkdir()
    tables = relay.signal_read(folder, "ab" * 32, work)
    assert [r["id"] for r in tables["messages"]] == ["m1"]
    assert [r["id"] for r in tables["items"]] == ["uuid_id"]
    assert tables["calls"] == []  # an older Desktop without call history: nothing, no failure
    assert tables["attachments"] == [] and "attachments_basic" not in tables   # nor an attachments table

    # A recent Desktop: attachments in a table of their own, first without the length column.
    app = sqlite3.connect(folder / "sql" / "db.sqlite")
    app.executescript("""
        CREATE TABLE message_attachments (messageId TEXT, editHistoryIndex INTEGER, attachmentType TEXT,
            contentType TEXT, flags INTEGER, path TEXT, localKey TEXT);
        INSERT INTO message_attachments VALUES
            ('m1', -1, 'attachment', 'audio/aac', 1, 'ab/abcdef', 'a-key'),
            ('m1', 0, 'attachment', 'audio/aac', 1, 'ab/older', 'a-key'),
            ('m1', -1, 'preview', 'image/png', 0, 'cd/cdefab', 'a-key');
    """)
    app.commit()
    tables = relay.signal_read(folder, "ab" * 32, work)
    assert tables["attachments"] == [{"messageId": "m1", "contentType": "audio/aac", "flags": 1}]
    app.executescript("ALTER TABLE message_attachments ADD COLUMN duration REAL;"
                      " UPDATE message_attachments SET duration = 3.5;")
    app.commit()
    app.close()
    tables = relay.signal_read(folder, "ab" * 32, work)
    assert tables["attachments"] == [{"messageId": "m1", "contentType": "audio/aac", "flags": 1, "duration": 3.5}]
    # Where a file is and its key are read only with voice messages turned on, and only for them.
    assert "voice_files" not in tables
    older = relay.signal_read(folder, "ab" * 32, work, {"voice": True})      # a version without those columns:
    assert older["voice_files"] == [] and older["attachments"] == tables["attachments"]   # no audio, the rest as ever
    app = sqlite3.connect(folder / "sql" / "db.sqlite")
    app.executescript("ALTER TABLE message_attachments ADD COLUMN size INTEGER;"
                      " ALTER TABLE message_attachments ADD COLUMN plaintextHash TEXT;"
                      " UPDATE message_attachments SET size = 9;"
                      " INSERT INTO message_attachments VALUES"
                      " ('m1', -1, 'attachment', 'image/png', 0, 'ef/efabcd', 'p-key', NULL, 1, NULL);")
    app.commit()
    app.close()
    assert "voice_files" not in relay.signal_read(folder, "ab" * 32, work, {"lang": "en"})
    tables = relay.signal_read(folder, "ab" * 32, work, {"voice": True})
    assert tables["voice_files"] == [{"messageId": "m1", "path": "ab/abcdef", "localKey": "a-key", "size": 9,
                                      "plaintextHash": None}]
    with pytest.raises(relay.Problem):
        relay.signal_read(folder, "not-hex", work)


def test_the_relay_key_is_authorized_once_and_only_to_write(relay, tmp_path):
    line = relay.authorized_line("ssh-ed25519 AAAAC3Nza contacts-relay\n", "/srv/x/sources/relay", "/usr/bin/rrsync")
    assert line == 'command="/usr/bin/rrsync -wo /srv/x/sources/relay",restrict ssh-ed25519 AAAAC3Nza contacts-relay'
    # What install runs on the other machine, run here with a made-up home.
    import inspect
    import shlex
    source = inspect.getsource(relay.install)
    remote = source.split("remote = (", 1)[1].split(")\n", 1)[0]
    remote = eval("(" + remote + ")")  # the literal string, as install builds it
    env = {**os.environ, "HOME": str(tmp_path)}
    for _ in range(2):
        subprocess.run(["sh", "-c", f"sh -c {shlex.quote(remote)} relay {shlex.quote(str(tmp_path / 'inbox'))}"],
                       input=line + "\n", text=True, check=True, env=env)
    assert (tmp_path / ".ssh" / "authorized_keys").read_text() == line + "\n"
    assert (tmp_path / "inbox").is_dir()


def test_send_goes_through_rrsync_write_only(relay, tmp_path, monkeypatch):
    """rsync through a stand-in ssh that runs the forced command, as the server would."""
    if not Path("/usr/bin/rrsync").exists():
        pytest.skip("rrsync not installed")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    fake_ssh = tmp_path / "fake-ssh"
    fake_ssh.write_text(f'#!/bin/sh\nshift\nSSH_ORIGINAL_COMMAND="$*" exec /usr/bin/rrsync -wo {inbox}\n')
    fake_ssh.chmod(0o755)
    monkeypatch.setattr(relay, "_ssh", lambda config: str(fake_ssh))
    out = tmp_path / "out"
    (out / "signal").mkdir(parents=True)
    (out / "signal" / "signal-desktop.sqlite").write_bytes(b"x" * 100)
    (out / "whatsapp" / "Message" / "Media" / "a").mkdir(parents=True)
    (out / "whatsapp" / "Message" / "Media" / "a" / "nota.opus").write_bytes(b"OggS" + b"y" * 60)
    (out / "whatsapp" / relay.WA_SENT).write_text("1 2 3\n")
    relay.send({"host": "server"}, out, {"version": 1, "sources": {"signal": {"ok": True}}})
    assert (inbox / "signal" / "signal-desktop.sqlite").read_bytes() == b"x" * 100
    assert (inbox / "whatsapp" / "Message" / "Media" / "a" / "nota.opus").read_bytes() == b"OggS" + b"y" * 60
    assert not (inbox / "whatsapp" / relay.WA_SENT).exists()     # the list of what went stays on the Mac
    assert json.loads((inbox / "pronto.json").read_text())["sources"]["signal"]["ok"] is True
    # Write only: the same key cannot read anything back.
    back = subprocess.run(["rsync", "-e", str(fake_ssh), "server:pronto.json", str(tmp_path / "back.json")],
                          capture_output=True, text=True)
    assert back.returncode != 0 and not (tmp_path / "back.json").exists()


def test_receive_imports_what_arrived_once(tmp_path, monkeypatch):
    from contacts import paths

    monkeypatch.setattr(paths, "SOURCES", tmp_path / "sources")
    monkeypatch.setattr(paths, "DATA", tmp_path / "data")
    monkeypatch.setattr(db, "DB", tmp_path / "data" / "contacts.db")
    (tmp_path / "data").mkdir()
    ran = []
    assert relay_inbox.receive(run_chain=lambda: ran.append(1)) == 0  # nothing yet
    inbox = tmp_path / "sources" / "relay"
    (inbox / "signal").mkdir(parents=True)
    (inbox / "signal" / "signal-desktop.sqlite").write_bytes(b"")
    (inbox / "pronto.json").write_text(json.dumps({
        "sent_at": 1_700_000_000, "sources": {"signal": {"ok": True, "messages": 3}, "whatsapp": {"ok": True}},
        "errors": {"x": "sem permissão"}}))
    assert relay_inbox.receive(run_chain=lambda: ran.append(1)) == 1  # WhatsApp said ok but its file is not here
    assert ran == [1]
    log = (tmp_path / "data" / "relay.log").read_text()
    assert "chegou: signal; com erro no Mac: x" in log and "importado: signal" in log
    held = relay_inbox._lock()  # another receive is running: this one waits for the next arrival
    try:
        assert relay_inbox.receive(run_chain=lambda: ran.append(2)) == 0
    finally:
        held.close()
    assert ran == [1]


def test_install_writes_the_units(tmp_path, monkeypatch, capsys):
    from contacts import paths

    monkeypatch.setattr(paths, "SOURCES", tmp_path / "sources")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    relay_inbox.install(enable=False)
    units = tmp_path / ".config" / "systemd" / "user"
    assert f"PathChanged={tmp_path / 'sources' / 'relay' / 'pronto.json'}" in (units / "contacts-relay.path").read_text()
    assert "contacts sincronizador receber" in (units / "contacts-relay.service").read_text()
    out = capsys.readouterr().out
    assert "mac_relay.py install --host" in out and str(tmp_path / "sources" / "relay") in out


def test_the_relay_runs_on_the_python_macos_ships():
    """Python 3.9: no match statements, no X | Y outside annotations, no newer modules."""
    import ast

    tree = ast.parse((ROOT / "relay" / "mac_relay.py").read_text(), feature_version=(3, 9))
    assert tree is not None


def test_mac_relay_pt_and_en_catalogs_match(relay):
    import re

    fields = lambda s: set(re.findall(r"\{(\w+)", s))  # noqa: E731
    pt, en = relay.MESSAGES["pt"], relay.MESSAGES["en"]
    assert set(pt) == set(en)
    for key in pt:
        assert fields(pt[key]) == fields(en[key]), key


def _make_security_stub(tmp_path: Path) -> tuple[Path, Path]:
    """Fake macOS `security` binary backed by a JSON file in tmp_path."""
    store = tmp_path / "keychain.json"
    store.write_text("{}")
    script = tmp_path / "fake-security"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"store = pathlib.Path({str(store)!r})\n"
        "data = json.loads(store.read_text())\n"
        "args = sys.argv[1:]\n"
        "cmd = args[0]\n"
        "def opt(flag):\n"
        "    return args[args.index(flag) + 1] if flag in args else ''\n"
        "key = opt('-s') + ':' + opt('-a')\n"
        "if cmd == 'add-generic-password':\n"
        "    if key in data and '-U' not in args:\n"
        "        sys.exit(45)\n"
        "    data[key] = opt('-w')\n"
        "    store.write_text(json.dumps(data))\n"
        "elif cmd == 'find-generic-password':\n"
        "    if key not in data:\n"
        "        sys.exit(44)\n"
        "    print(data[key])\n"
        "elif cmd == 'delete-generic-password':\n"
        "    if key not in data:\n"
        "        sys.exit(44)\n"
        "    del data[key]\n"
        "    store.write_text(json.dumps(data))\n"
        "else:\n"
        "    sys.exit(2)\n"
    )
    script.chmod(0o755)
    return script, store


class _FakeGoogleServer:
    """In-process HTTP server faking Google OAuth token endpoint and Gmail v1 REST API."""

    def __init__(self):
        import base64
        import hashlib
        import threading
        import urllib.parse
        from http.server import BaseHTTPRequestHandler, HTTPServer

        self.codes: dict[str, dict] = {}       # auth code -> {challenge, email, refresh}
        self.refreshes: dict[str, str] = {}    # refresh_token -> access_token
        self.accounts: dict[str, dict] = {}    # access_token -> account data
        self.requests: list[tuple[str, str]] = []
        self.transient_errors: dict[str, list[int]] = {}  # path prefix -> list of HTTP codes to pop
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _json(self, code: int, payload: dict, extra_headers: dict | None = None):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _check_transient(self) -> bool:
                for prefix, codes in outer.transient_errors.items():
                    if self.path.startswith(prefix) and codes:
                        code = codes.pop(0)
                        self._json(code, {"error": "transient"}, {"Retry-After": "1"} if code == 429 else None)
                        return True
                return False

            def do_POST(self):
                outer.requests.append(("POST", self.path))
                if self._check_transient():
                    return
                length = int(self.headers.get("Content-Length") or 0)
                form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(length).decode()).items()}
                if self.path == "/token":
                    if form.get("grant_type") == "authorization_code":
                        info = outer.codes.get(form.get("code", ""))
                        if not info:
                            self._json(400, {"error": "invalid_grant"})
                            return
                        verifier = form.get("code_verifier", "")
                        got_challenge = base64.urlsafe_b64encode(
                            hashlib.sha256(verifier.encode("ascii")).digest()
                        ).rstrip(b"=").decode("ascii")
                        if got_challenge != info["challenge"]:
                            self._json(400, {"error": "pkce_mismatch"})
                            return
                        access = "acc-" + info["email"]
                        outer.refreshes[info["refresh"]] = access
                        self._json(200, {"access_token": access, "refresh_token": info["refresh"], "expires_in": 3600})
                        return
                    if form.get("grant_type") == "refresh_token":
                        access = outer.refreshes.get(form.get("refresh_token", ""))
                        if not access:
                            self._json(401, {"error": "invalid_token"})
                            return
                        self._json(200, {"access_token": access, "expires_in": 3600})
                        return
                self._json(404, {"error": "not_found"})

            def do_GET(self):
                outer.requests.append(("GET", self.path))
                if self._check_transient():
                    return
                auth = self.headers.get("Authorization") or ""
                token = auth.removeprefix("Bearer ").strip()
                acct = outer.accounts.get(token)
                if not acct:
                    self._json(401, {"error": "unauthorized"})
                    return
                split = urllib.parse.urlsplit(self.path)
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(split.query).items()}
                if split.path == "/gmail/v1/users/me/profile":
                    self._json(200, {"emailAddress": acct["email"], "historyId": acct["historyId"]})
                elif split.path == "/gmail/v1/users/me/labels":
                    self._json(200, {"labels": acct.get("labels", [])})
                elif split.path == "/gmail/v1/users/me/messages":
                    acct.setdefault("queries", []).append(qs.get("q"))
                    pages = acct.get("message_pages", [[]])
                    idx = int(qs.get("pageToken", "0"))
                    body = {"messages": [{"id": m} for m in pages[idx]]}
                    if idx + 1 < len(pages):
                        body["nextPageToken"] = str(idx + 1)
                    self._json(200, body)
                elif split.path == "/gmail/v1/users/me/history":
                    if acct.get("history_404"):
                        self._json(404, {"error": "history_expired"})
                        return
                    assert qs.get("historyTypes") == "messageAdded"
                    pages = acct.get("history_pages", [[]])
                    idx = int(qs.get("pageToken", "0"))
                    body = {
                        "history": [{"messagesAdded": [{"message": {"id": m}} for m in pages[idx]]}],
                        "historyId": acct["historyId"],
                    }
                    if idx + 1 < len(pages):
                        body["nextPageToken"] = str(idx + 1)
                    self._json(200, body)
                elif split.path.startswith("/gmail/v1/users/me/messages/"):
                    mid = urllib.parse.unquote(split.path.rsplit("/", 1)[1])
                    assert qs.get("format") == "raw"
                    msg = acct.get("messages", {}).get(mid)
                    if msg is None:
                        self._json(404, {"error": "deleted"})
                    else:
                        self._json(200, msg)
                else:
                    self._json(404, {"error": "unknown_route"})

        self._srv = HTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self._srv.server_address[1]}"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()


def _patch_relay_home(relay, monkeypatch, tmp_path: Path, google_base: str):
    conf_dir = tmp_path / "conf"
    sec_bin, sec_store = _make_security_stub(tmp_path)
    monkeypatch.setattr(relay, "CONF_DIR", conf_dir)
    monkeypatch.setattr(relay, "CONF", conf_dir / "config.json")
    monkeypatch.setattr(relay, "GOOGLE_CLIENT", conf_dir / "google-client.json")
    monkeypatch.setattr(relay, "GMAIL_STATE", conf_dir / "gmail.json")
    monkeypatch.setattr(relay, "OUT", tmp_path / "out")
    monkeypatch.setattr(relay, "LOG", tmp_path / "relay.log")
    monkeypatch.setattr(relay, "SECURITY", str(sec_bin))
    monkeypatch.setattr(relay, "GMAIL_API", f"{google_base}/gmail/v1/users/me")
    monkeypatch.setattr(relay, "GMAIL_PAUSE", 0)
    monkeypatch.setattr(relay, "GMAIL_BACKOFF", 0)
    return conf_dir, sec_store


def test_gmail_oauth_loopback_pkce_keychain_and_logout(relay, tmp_path, monkeypatch, capsys):
    import urllib.error
    import urllib.parse
    import urllib.request

    fake = _FakeGoogleServer()
    try:
        conf_dir, sec_store = _patch_relay_home(relay, monkeypatch, tmp_path, fake.base)
        client_src = tmp_path / "client_secret.json"
        client_src.write_text(json.dumps({
            "installed": {
                "client_id": "client-123.apps.googleusercontent.example",
                "client_secret": "secret-xyz",
                "auth_uri": f"{fake.base}/auth",
                "token_uri": f"{fake.base}/token",
            }
        }))

        def login_one(email_addr: str, refresh_tok: str, since: str | None, pass_client: bool = True):
            fake.accounts["acc-" + email_addr] = {"email": email_addr, "historyId": "500"}

            def fake_browser(auth_url: str):
                parsed = urllib.parse.urlsplit(auth_url)
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                assert qs["scope"] == "https://www.googleapis.com/auth/gmail.readonly"
                assert qs["code_challenge_method"] == "S256"
                assert qs["access_type"] == "offline" and qs["prompt"] == "consent"
                assert qs["redirect_uri"].startswith("http://127.0.0.1:")
                code = "code-" + email_addr
                fake.codes[code] = {"challenge": qs["code_challenge"], "email": email_addr, "refresh": refresh_tok}
                # Browser opens asynchronously and requests /favicon.ico before the OAuth redirect.
                def browser_flow():
                    try:
                        urllib.request.urlopen(qs["redirect_uri"] + "/favicon.ico", timeout=5)
                    except urllib.error.HTTPError as exc:
                        assert exc.code == 404
                    resp = urllib.request.urlopen(
                        f"{qs['redirect_uri']}/?state={urllib.parse.quote(qs['state'])}&code={urllib.parse.quote(code)}",
                        timeout=5,
                    )
                    assert resp.status == 200

                __import__("threading").Thread(target=browser_flow, daemon=True).start()

            return relay.gmail_login(client_src if pass_client else None, since=since,
                                     config={"lang": "en"}, open_browser=fake_browser)

        assert login_one("Owner@Mail.Example", "rtok-secret-one", "2026-10-01", pass_client=True) == "owner@mail.example"
        assert login_one("work@corp.example", "rtok-secret-two", None, pass_client=False) == "work@corp.example"

        # Client JSON and state file are both written mode 0600; tokens live only in Keychain.
        assert (conf_dir / "google-client.json").stat().st_mode & 0o777 == 0o600
        assert (conf_dir / "gmail.json").stat().st_mode & 0o777 == 0o600
        state_text = (conf_dir / "gmail.json").read_text()
        assert "rtok-secret" not in state_text
        kc = json.loads(sec_store.read_text())
        assert kc == {
            "org.saudade.relay.gmail:owner@mail.example": "rtok-secret-one",
            "org.saudade.relay.gmail:work@corp.example": "rtok-secret-two",
        }

        relay.gmail_logout("Work@Corp.Example", config={"lang": "en"})
        kc_after = json.loads(sec_store.read_text())
        assert kc_after == {"org.saudade.relay.gmail:owner@mail.example": "rtok-secret-one"}
        assert list(json.loads((conf_dir / "gmail.json").read_text())["accounts"]) == ["owner@mail.example"]
        assert relay.main(["gmail-logout", "nobody@mail.example", "--lang", "en"]) == 1
        assert relay.main(["gmail-login", "--since", "not-a-date", "--lang", "en"]) == 1
        web_client = tmp_path / "web_client.json"
        web_client.write_text(json.dumps({"web": {"client_id": "x"}}))
        assert relay.main(["gmail-login", "--client", str(web_client), "--lang", "en"]) == 1

        # Never print tokens or addresses to stdout or the relay log.
        printed = capsys.readouterr().out + (tmp_path / "relay.log").read_text()
        for forbidden in ("rtok-secret", "acc-owner", "code-Owner", "owner@mail.example", "work@corp.example",
                          "nobody@mail.example"):
            assert forbidden not in printed
    finally:
        fake.close()


def _raw_mime(subject: str, sender: str, to: str, msgid: str, body: str = "Hello there!",
              attachments: list[tuple[str, str, bytes]] = ()) -> str:
    import base64
    from email.mime.application import MIMEApplication
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText

    if not attachments:
        raw = (
            f"Date: Mon, 02 Dec 2026 15:01:35 +0000\r\n"
            f"From: {sender}\r\n"
            f"To: {to}\r\n"
            f"Message-ID: <{msgid}>\r\n"
            f"Subject: {subject}\r\n\r\n"
            f"{body}\r\n"
        ).encode("utf-8")
    else:
        msg = MIMEMultipart("mixed")
        msg["Date"] = "Mon, 02 Dec 2026 15:01:35 +0000"
        msg["From"] = sender
        msg["To"] = to
        msg["Message-ID"] = f"<{msgid}>"
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain", "utf-8"))
        for fname, subtype, payload in attachments:
            part = MIMEApplication(payload, _subtype=subtype)
            part.add_header("Content-Disposition", "attachment", filename=fname)
            msg.attach(part)
        raw = msg.as_bytes()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def test_gmail_mbox_format_labels_and_1mb_attachment_trimming(relay):
    from contacts import mbox

    small_pdf = b"%PDF-small-" + b"a" * 400
    huge_pdf = b"%PDF-huge-" + b"B" * (relay.ATTACHMENT_MAX + 150_000)
    raw_b64 = _raw_mime(
        "Quarterly report",
        "Ana Souza <ana@mail.example>",
        "owner@mail.example",
        "q4-2026@mail.example",
        body="See attached files.\nFrom 99999@xxx fake separator in body",
        attachments=[("note.pdf", "pdf", small_pdf), ("giant.pdf", "pdf", huge_pdf)],
    )
    user_labels = {"INBOX": "INBOX", "SENT": "SENT", "Label_9": "Família", "Label_10": "Projects/2026"}
    item = {
        "id": "18c2b3a4f5e6d701",
        "threadId": "18c2b3a4f0000000",
        "internalDate": "1733151695000",
        "labelIds": ["INBOX", "SENT", "IMPORTANT", "CATEGORY_PERSONAL", "Label_9", "Label_10"],
        "raw": raw_b64,
    }
    padded = raw_b64 + "=" * (-len(raw_b64) % 4)
    entry, internal_ts = relay.format_mbox_entry(item, __import__("base64").urlsafe_b64decode(padded), user_labels)
    assert internal_ts == 1733151695
    assert len(entry) < 50_000  # the 1.15 MB attachment payload was stripped

    offsets, _ = mbox.scan_boundaries(entry)
    assert offsets == [0]  # the fake 'From 99999@xxx ' inside the body did not split the message
    parsed = mbox.parse_message(entry)
    assert parsed["gm_msgid"] == str(int("18c2b3a4f5e6d701", 16))
    assert parsed["gm_thrid"] == str(int("18c2b3a4f0000000", 16))
    assert parsed["message_id"] == "q4-2026@mail.example"
    assert parsed["labels"] == ["Inbox", "Sent", "Important", "Category Personal", "Família", "Projects/2026"]
    assert "See attached files." in parsed["body"]
    # Both attachments remain counted with their filenames and types; the >1 MB one has an empty body.
    assert [(n, ct) for n, ct, _ in parsed["attachments"]] == [
        ("note.pdf", "application/pdf"),
        ("giant.pdf", "application/pdf"),
    ]
    assert parsed["attachments"][0][2] > 0 and parsed["attachments"][1][2] == 0


def test_gmail_sync_paging_cap_retries_history_404_fallback_and_checkpoint_after_send(relay, tmp_path, monkeypatch):
    from contacts import mbox

    fake = _FakeGoogleServer()
    try:
        conf_dir, _ = _patch_relay_home(relay, monkeypatch, tmp_path, fake.base)
        monkeypatch.setattr(relay, "GMAIL_CAP", 2)
        client_json = json.dumps({"installed": {"client_id": "cid", "token_uri": f"{fake.base}/token"}})
        relay.write_private(conf_dir / "google-client.json", client_json)
        relay.keychain_set_gmail("owner@mail.example", "rtok-1")
        relay.write_private(conf_dir / "gmail.json", json.dumps({
            "accounts": {"owner@mail.example": {"since": "2026-11-01", "history_id": None, "last_date": None}}
        }))
        relay.write_private(conf_dir / "config.json", json.dumps({
            "host": "user@server.example", "dest": "/srv/relay", "sources": ["gmail"], "lang": "en"
        }))
        fake.refreshes["rtok-1"] = "acc-1"
        fake.accounts["acc-1"] = {
            "email": "owner@mail.example",
            "historyId": "100",
            "labels": [{"id": "INBOX", "name": "INBOX"}, {"id": "Label_1", "name": "Work"}],
            # Gmail lists newest first across pages: 103, 102 on page 0; 101 on page 1.
            "message_pages": [["103", "102"], ["101"]],
            "messages": {
                "101": {"id": "101", "threadId": "100", "internalDate": "1762041600000",  # 2025-11-02
                        "historyId": "90", "labelIds": ["INBOX"],
                        "raw": _raw_mime("First", "ana@mail.example", "owner@mail.example", "m1@mail.example")},
                "102": {"id": "102", "threadId": "100", "internalDate": "1762128000000",  # 2025-11-03
                        "historyId": "95", "labelIds": ["SENT"],
                        "raw": _raw_mime("Second", "owner@mail.example", "ana@mail.example", "m2@mail.example")},
                "103": {"id": "103", "threadId": "103", "internalDate": "1762214400000",  # 2025-11-04
                        "historyId": "100", "labelIds": ["INBOX", "Label_1"],
                        "raw": _raw_mime("Third", "beto@mail.example", "owner@mail.example", "m3@mail.example")},
            },
        }

        # 1) `check` reads a capped batch in a temp dir without touching the saved checkpoint.
        assert relay.check({"sources": ["gmail"], "lang": "en"}) == 0
        assert relay.load_gmail_state()["accounts"]["owner@mail.example"]["history_id"] is None
        assert relay.load_gmail_state()["accounts"]["owner@mail.example"].get("pending_ids") is None

        # 2) A failed `send` neither advances the checkpoint nor leaves unsent mboxes in OUT.
        def fail_send(cfg, out, manifest):
            raise relay.Problem("ssh down")

        monkeypatch.setattr(relay, "send", fail_send)
        assert relay.run(relay.load_config()) == 1
        assert relay.load_gmail_state()["accounts"]["owner@mail.example"]["history_id"] is None
        assert not list((tmp_path / "out").rglob("*.mbox"))

        # 3) Run 1 (cap=2) with transient 429 and 503 retries: delivers oldest 2 messages (101, 102).
        sent_manifests = []
        monkeypatch.setattr(relay, "send", lambda cfg, out, mf: sent_manifests.append(json.loads(json.dumps(mf))))
        fake.transient_errors["/gmail/v1/users/me/messages/101"] = [429, 503]
        assert relay.run(relay.load_config()) == 0
        assert fake.accounts["acc-1"]["queries"][-1] == "after:2026/11/01"
        assert sent_manifests[-1]["sources"]["gmail"] == {"ok": True, "accounts": 1, "messages": 2}
        st1 = relay.load_gmail_state()["accounts"]["owner@mail.example"]
        assert st1["pending_ids"] == ["103"] and st1["history_id"] is None

        # 4) Run 2 drains the remaining message (103) and stores history_id="100".
        assert relay.run(relay.load_config()) == 0
        assert sent_manifests[-1]["sources"]["gmail"] == {"ok": True, "accounts": 1, "messages": 1}
        st2 = relay.load_gmail_state()["accounts"]["owner@mail.example"]
        assert st2["history_id"] == "100" and "pending_ids" not in st2 and st2["last_date"] == "2025-11-04"

        # 5) Run 3 uses users.history.list (paged; skips deleted message 104 returning 404).
        fake.accounts["acc-1"]["historyId"] = "120"
        fake.accounts["acc-1"]["history_pages"] = [["104"], ["105"]]
        fake.accounts["acc-1"]["messages"]["105"] = {
            "id": "105", "threadId": "105", "internalDate": "1762300800000",  # 2025-11-05
            "historyId": "120", "labelIds": ["INBOX"],
            "raw": _raw_mime("Fifth", "carla@mail.example", "owner@mail.example", "m5@mail.example"),
        }
        assert relay.run(relay.load_config()) == 0
        assert sent_manifests[-1]["sources"]["gmail"] == {"ok": True, "accounts": 1, "messages": 1}
        st3 = relay.load_gmail_state()["accounts"]["owner@mail.example"]
        assert st3["history_id"] == "120" and st3["last_date"] == "2025-11-05"

        # 6) Run 4: Google says historyId is too old (HTTP 404) -> falls back to after:(last_date - 1 day).
        fake.accounts["acc-1"]["history_404"] = True
        fake.accounts["acc-1"]["historyId"] = "200"
        fake.accounts["acc-1"]["message_pages"] = [["106"]]
        fake.accounts["acc-1"]["messages"]["106"] = {
            "id": "106", "threadId": "106", "internalDate": "1762387200000",  # 2025-11-06
            "historyId": "200", "labelIds": ["INBOX"],
            "raw": _raw_mime("Sixth", "dani@mail.example", "owner@mail.example", "m6@mail.example"),
        }
        assert relay.run(relay.load_config()) == 0
        assert fake.accounts["acc-1"]["queries"][-1] == "after:2025/11/04"  # 2025-11-05 minus 1 day
        st4 = relay.load_gmail_state()["accounts"]["owner@mail.example"]
        assert st4["history_id"] == "200" and st4["last_date"] == "2025-11-06"

        # Verify every written mbox file under OUT/gmail/<slug>/ parses cleanly.
        mbox_files = sorted((tmp_path / "out" / "gmail" / "owner_mail_example").glob("*.mbox"))
        assert len(mbox_files) == 4
        subjects = []
        for path in mbox_files:
            raw = path.read_bytes()
            offs, _ = mbox.scan_boundaries(raw)
            for i, off in enumerate(offs):
                end = offs[i + 1] if i + 1 < len(offs) else len(raw)
                subjects.append(mbox.parse_message(raw[off:end])["subject"])
        assert subjects == ["First", "Second", "Third", "Fifth", "Sixth"]
    finally:
        fake.close()


def _mbox_entry(gm: int, labels: str, sender: str, to: str, msgid: str | None, subject: str,
                body: str = "Texto de exemplo.") -> bytes:
    mid_header = f"Message-ID: <{msgid}>\n" if msgid else ""
    return (
        f"From {gm}@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        f"X-GM-THRID: {gm}\n"
        f"X-Gmail-Labels: {labels}\n"
        f"Date: Mon, 05 Mar 2026 10:30:00 +0000\n"
        f"{mid_header}"
        f"From: {sender}\n"
        f"To: {to}\n"
        f"Subject: {subject}\n\n"
        f"{body}\n\n"
    ).encode("utf-8")


def _configure_server_env(tmp_path: Path, monkeypatch):
    from contacts import identity, ingest, paths, sources, sources_facebook, sources_twitter
    from test_mail_i18n import _InlinePool

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    takeout_dir.mkdir(parents=True)
    sources_dir.mkdir(parents=True)
    cfg_path = data_dir / "config.json"
    cfg_path.write_text(json.dumps({"me": ["owner@mail.example"], "default_region": "BR"}))

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", takeout_dir / "all-mail.mbox")
    monkeypatch.setattr(paths, "DB", data_dir / "contacts.db")
    monkeypatch.setattr(paths, "CONFIG", cfg_path)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_path))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", data_dir / "contacts.db")
    for mod in (ingest, sources, sources_facebook, sources_twitter):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)
    monkeypatch.setattr(ingest, "MBOX", takeout_dir / "all-mail.mbox")
    monkeypatch.setattr(ingest.mp, "Pool", _InlinePool)
    monkeypatch.setattr(identity, "CONFIG", cfg_path)
    db.invalidate_init_cache()
    return data_dir, sources_dir, takeout_dir


def test_incremental_gmail_ingest_deduplicates_merges_labels_and_survives_full_reingest(tmp_path, monkeypatch):
    from contacts import identity, ingest, people

    _, sources_dir, takeout_dir = _configure_server_env(tmp_path, monkeypatch)

    # Initial Takeout archive: M1 (with Message-ID) and M2 (without Message-ID, only gm_msgid).
    (takeout_dir / "all-mail.mbox").write_bytes(
        _mbox_entry(1001, "Inbox", "Ana Souza <ana@mail.example>", "owner@mail.example", "m1@mail.example", "oi")
        + _mbox_entry(1002, "Inbox", "Beto Lima <beto@mail.example>", "owner@mail.example", None, "rascunho antigo")
    )
    ingest.ingest(workers=1)
    identity.identify()
    people.build_people()

    con = db.connect()
    orig_ids = dict(con.execute("SELECT subject, id FROM messages").fetchall())
    assert orig_ids == {"oi": 1, "rascunho antigo": 2}
    prev_ingested_at = db.get_meta(con, "ingested_at")
    con.close()

    # Delivery 1: M1 again (different gm_msgid, same Message-ID, new label Important),
    # M2 again (same gm_msgid, no Message-ID, new label Starred), plus new M3 and M4 with Carla.
    relay_acct = sources_dir / "relay" / "gmail" / "owner_mail_example"
    relay_acct.mkdir(parents=True)
    (relay_acct / "20261208T100000Z.mbox").write_bytes(
        _mbox_entry(9001, "Inbox,Important", "Ana Souza <ana@mail.example>", "owner@mail.example", "m1@mail.example", "oi")
        + _mbox_entry(1002, "Starred", "Beto Lima <beto@mail.example>", "owner@mail.example", None, "rascunho antigo")
        + _mbox_entry(2003, "Inbox", "Carla Dias <carla@mail.example>", "owner@mail.example", "m3@mail.example",
                      "proposta", body="Oi!\nCarla Dias\nTel +55 11 98765-4321")
        + _mbox_entry(2004, "Sent", "Owner <owner@mail.example>", "Carla Dias <carla@mail.example>",
                      "m4@mail.example", "Re: proposta")
    )

    con = db.connect()
    res1 = ingest.ingest_incremental(con)
    assert res1["files"] == 1 and res1["messages"] == 2 and res1["merged"] == 2
    identity.identify_incremental(con, touched_messages=res1["touched_messages"], prev_ingested_at=prev_ingested_at)

    # Existing message IDs were not renumbered; new ones were appended.
    assert dict(con.execute("SELECT subject, id FROM messages").fetchall()) == {
        "oi": 1, "rascunho antigo": 2, "proposta": 3, "Re: proposta": 4,
    }
    assert {r[0] for r in con.execute("SELECT label FROM message_labels WHERE message_id = 1")} == {"Inbox", "Important"}
    assert {r[0] for r in con.execute("SELECT label FROM message_labels WHERE message_id = 2")} == {"Inbox", "Starred"}
    assert con.execute("SELECT mbox_file FROM messages WHERE id = 3").fetchone() == (
        "relay/gmail/owner_mail_example/20261208T100000Z.mbox",
    )
    assert con.execute("SELECT 1 FROM identities WHERE kind = 'email' AND value = 'carla@mail.example'").fetchone()
    assert not people.mail_is_stale(con)

    # Incremental flags and address_stats match a full `_derive` row for row.
    inc_flags = con.execute("SELECT * FROM message_flags ORDER BY message_id").fetchall()
    inc_stats = con.execute("SELECT * FROM address_stats ORDER BY address_id").fetchall()
    identity._derive(con)
    assert inc_flags == con.execute("SELECT * FROM message_flags ORDER BY message_id").fetchall()
    assert inc_stats == con.execute("SELECT * FROM address_stats ORDER BY address_id").fetchall()

    # Running incremental ingest again ignores already-ingested files.
    stamp_after_d1 = db.get_meta(con, "ingested_at")
    res_noop = ingest.ingest_incremental(con)
    assert res_noop["files"] == 0 and res_noop["messages"] == 0
    assert db.get_meta(con, "ingested_at") == stamp_after_d1

    # Delivery 2 adds only the new file.
    (relay_acct / "20261208T140000Z.mbox").write_bytes(
        _mbox_entry(2005, "Inbox", "Carla Dias <carla@mail.example>", "owner@mail.example", "m5@mail.example", "valeu")
    )
    res2 = ingest.ingest_incremental(con)
    assert res2["files"] == 1 and res2["messages"] == 1
    identity.identify_incremental(con, touched_messages=res2["touched_messages"], prev_ingested_at=stamp_after_d1)
    con.close()

    # A later full Takeout re-ingest picks up sources/relay/gmail/ too, losing nothing and
    # marking those relay files as already ingested so the next incremental run is a no-op.
    ingest.ingest(workers=1)
    identity.identify()
    con = db.connect()
    try:
        assert sorted(s for (s,) in con.execute("SELECT subject FROM messages")) == [
            "Re: proposta", "oi", "proposta", "rascunho antigo", "valeu",
        ]
        assert {r[0] for r in con.execute(
            "SELECT l.label FROM message_labels l JOIN messages m ON m.id = l.message_id WHERE m.subject = 'oi'"
        )} == {"Inbox", "Important"}
        assert ingest.ingest_incremental(con)["files"] == 0
    finally:
        con.close()


def test_relay_receive_and_status_with_gmail_part(relay, tmp_path, monkeypatch, capsys):
    from contacts import cli, deliverability, identity, ingest, people

    _, sources_dir, takeout_dir = _configure_server_env(tmp_path, monkeypatch)
    monkeypatch.setattr(deliverability, "MBOX", takeout_dir / "all-mail.mbox")

    (takeout_dir / "all-mail.mbox").write_bytes(
        _mbox_entry(1001, "Inbox", "Ana Souza <ana@mail.example>", "owner@mail.example", "m1@mail.example", "antiga")
        + _mbox_entry(1002, "Sent", "Owner <owner@mail.example>", "Ana Souza <ana@mail.example>", "m2@mail.example", "re")
        + _mbox_entry(1003, "Sent", "Owner <owner@mail.example>", "Velho Amigo <velho@gone.example>", "m3@mail.example", "oi")
    )
    ingest.ingest(workers=1)
    identity.identify()
    people.build_people()

    # Build a relay mbox using mac_relay.format_mbox_entry: a new correspondent Dani + a hard bounce.
    e1, _ = relay.format_mbox_entry(
        {"id": "1900000000000001", "threadId": "1900000000000001", "internalDate": "1733500000000",
         "labelIds": ["INBOX"]},
        (
            b"Date: Fri, 06 Dec 2024 15:46:40 +0000\r\n"
            b"From: Dani Rocha <dani@mail.example>\r\n"
            b"To: owner@mail.example\r\n"
            b"Message-ID: <d1@mail.example>\r\n"
            b"Subject: Novo contato\r\n\r\n"
            b"Oi, tudo bem?\r\n"
        ),
        {},
    )
    e2, _ = relay.format_mbox_entry(
        {"id": "1900000000000002", "threadId": "1900000000000001", "internalDate": "1733503600000",
         "labelIds": ["SENT"]},
        (
            b"Date: Fri, 06 Dec 2024 16:46:40 +0000\r\n"
            b"From: Owner <owner@mail.example>\r\n"
            b"To: Dani Rocha <dani@mail.example>\r\n"
            b"Message-ID: <d2@mail.example>\r\n"
            b"Subject: Re: Novo contato\r\n\r\n"
            b"Tudo otimo, Dani!\r\n"
        ),
        {},
    )
    e3, _ = relay.format_mbox_entry(
        {"id": "1900000000000003", "threadId": "1900000000000003", "internalDate": "1733507200000",
         "labelIds": ["INBOX"]},
        (
            b"Date: Fri, 06 Dec 2024 17:46:40 +0000\r\n"
            b"From: Mail Delivery Subsystem <mailer-daemon@googlemail.example>\r\n"
            b"To: owner@mail.example\r\n"
            b"X-Failed-Recipients: velho@gone.example\r\n"
            b"Message-ID: <b1@mail.example>\r\n"
            b"Subject: Delivery Status Notification (Failure)\r\n\r\n"
            b"550 5.1.1 The email account that you tried to reach does not exist: velho@gone.example\r\n"
        ),
        {},
    )

    inbox = sources_dir / "relay"
    (inbox / "gmail" / "owner_mail_example").mkdir(parents=True)
    (inbox / "gmail" / "owner_mail_example" / "20261208T160000Z.mbox").write_bytes(e1 + e2 + e3)
    (inbox / "pronto.json").write_text(json.dumps({
        "version": 1,
        "sent_at": 1_733_673_600,
        "sources": {"gmail": {"ok": True, "accounts": 1, "messages": 3}},
        "errors": {},
    }))

    # Run the real `relay_inbox.receive()` (incremental Gmail ingest + identify + fast chain).
    assert relay_inbox.receive() == 1

    con = db.connect()
    try:
        assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 6
        dani = con.execute(
            "SELECT p.name, p.n_in_personal, p.n_out FROM people p "
            "JOIN person_identities pi ON pi.person_id = p.id "
            "JOIN identities i ON i.id = pi.identity_id "
            "WHERE i.kind = 'email' AND i.value = 'dani@mail.example'"
        ).fetchone()
        assert dani == ("Dani Rocha", 1, 1)
        # Deliverability read the raw bounce header (`X-Failed-Recipients`) straight from the relay mbox.
        bounce = con.execute("SELECT kind FROM email_bounces WHERE email = 'velho@gone.example'").fetchone()
        assert bounce == ("hard",)
    finally:
        con.close()

    capsys.readouterr()
    cli.main(["--lang", "en", "relay", "status"])
    status_out = capsys.readouterr().out
    assert "Last delivery:" in status_out
    assert "gmail: ok, accounts 1, messages 3" in status_out
    assert "Imported here:" in status_out
    for forbidden in ("dani@mail.example", "owner@mail.example", "Novo contato"):
        assert forbidden not in status_out


def test_relay_receive_works_when_no_takeout_was_ever_ingested(tmp_path, monkeypatch):
    _, sources_dir, _ = _configure_server_env(tmp_path, monkeypatch)
    inbox = sources_dir / "relay"
    (inbox / "gmail" / "owner_mail_example").mkdir(parents=True)
    (inbox / "gmail" / "owner_mail_example" / "20261208T180000Z.mbox").write_bytes(
        _mbox_entry(3001, "Inbox", "Eva Nunes <eva@mail.example>", "owner@mail.example", "e1@mail.example", "ola")
        + _mbox_entry(3002, "Sent", "Owner <owner@mail.example>", "Eva Nunes <eva@mail.example>", "e2@mail.example", "re")
    )
    (inbox / "pronto.json").write_text(json.dumps({
        "version": 1, "sent_at": 1_733_680_000,
        "sources": {"gmail": {"ok": True, "accounts": 1, "messages": 2}},
    }))
    assert relay_inbox.receive() == 1
    con = db.connect()
    try:
        eva = con.execute(
            "SELECT p.name, p.n_in_personal, p.n_out FROM people p "
            "JOIN person_identities pi ON pi.person_id = p.id "
            "JOIN identities i ON i.id = pi.identity_id "
            "WHERE i.kind = 'email' AND i.value = 'eva@mail.example'"
        ).fetchone()
        assert eva == ("Eva Nunes", 1, 1)
    finally:
        con.close()


def test_gmail_errors_name_googles_reason_and_rate_limit_403_is_retried(relay, monkeypatch):
    import http.server
    import threading

    replies = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            code, payload = replies.pop(0)
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/gmail/v1/users/me"
    monkeypatch.setattr(relay, "GMAIL_BACKOFF", 0)
    try:
        def google_error(reason, message):
            return {"error": {"code": 403, "message": message, "status": "PERMISSION_DENIED",
                              "errors": [{"reason": reason, "message": message}]}}

        # A rate-limit 403 is retried like a 429.
        replies[:] = [(403, google_error("userRateLimitExceeded", "slow down")), (200, {"ok": 1})]
        assert relay._http_json(base + "/messages/123?format=raw") == {"ok": 1}

        # Any other 403 stops, naming the call and Google's code, never its message text.
        replies[:] = [(403, google_error("insufficientPermissions", "secret owner@mail.example"))]
        with pytest.raises(relay.Problem) as err:
            relay._http_json(base + "/messages/123?format=raw")
        assert "HTTP 403 messages insufficientPermissions" in str(err.value)
        assert "owner@mail.example" not in str(err.value) and "123" not in str(err.value)

        # A body that is not a Google error still reports the status code.
        replies[:] = [(403, {"error": "has spaces, so it is not a code"})]
        with pytest.raises(relay.Problem) as err:
            relay._http_json(base + "/labels")
        assert str(err.value).endswith("(HTTP 403 labels).")
    finally:
        srv.shutdown()
        srv.server_close()


def test_gmail_asks_again_when_the_connection_is_cut_while_answering(relay, monkeypatch):
    """One cut in up to 2,000 messages threw the whole batch away."""
    import http.server
    import threading

    cuts = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            cut = cuts.pop(0) if cuts else ""
            if cut == "before":      # not even a status line
                return
            self.send_response(200)
            self.send_header("Content-Length", "9")
            self.end_headers()
            self.wfile.write(b'{"ok"' if cut else b'{"ok": 1}')

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/gmail/v1/users/me/messages/123?format=raw"
    monkeypatch.setattr(relay, "GMAIL_BACKOFF", 0)
    try:
        cuts[:] = ["before", "halfway"]
        assert relay._http_json(url) == {"ok": 1}
        cuts[:] = ["halfway"] * (relay.GMAIL_RETRIES + 1)
        with pytest.raises(relay.Problem) as err:
            relay._http_json(url)
        assert "IncompleteRead" in str(err.value)
    finally:
        srv.shutdown()
        srv.server_close()


def test_gmail_rate_limit_mid_batch_keeps_what_was_fetched_and_resumes(relay, tmp_path, monkeypatch, capsys):
    fake = _FakeGoogleServer()
    try:
        conf_dir, _ = _patch_relay_home(relay, monkeypatch, tmp_path, fake.base)
        relay.write_private(conf_dir / "google-client.json",
                            json.dumps({"installed": {"client_id": "cid", "token_uri": f"{fake.base}/token"}}))
        relay.keychain_set_gmail("owner@mail.example", "rtok-1")
        relay.write_private(conf_dir / "gmail.json", json.dumps({
            "accounts": {"owner@mail.example": {"since": "2026-11-01", "history_id": None, "last_date": None}}
        }))
        relay.write_private(conf_dir / "config.json", json.dumps({
            "host": "user@server.example", "dest": "/srv/relay", "sources": ["gmail"], "lang": "en"
        }))
        fake.refreshes["rtok-1"] = "acc-1"
        fake.accounts["acc-1"] = {
            "email": "owner@mail.example", "historyId": "100", "labels": [],
            "message_pages": [["103", "102", "101"]],
            "messages": {
                mid: {"id": mid, "threadId": mid, "internalDate": str(1762041600000 + i * 86400000),
                      "historyId": str(90 + i), "labelIds": ["INBOX"],
                      "raw": _raw_mime(f"Note {i}", "ana@mail.example", "owner@mail.example",
                                       f"m{mid}@mail.example")}
                for i, mid in enumerate(["101", "102", "103"])
            },
        }
        sent = []
        monkeypatch.setattr(relay, "send", lambda cfg, out, mf: sent.append(json.loads(json.dumps(mf))))

        # Google keeps refusing message 102 past every retry: 101 is delivered, 102 and 103 wait.
        fake.transient_errors["/gmail/v1/users/me/messages/102"] = [429] * (relay.GMAIL_RETRIES + 1)
        assert relay.run(relay.load_config()) == 0
        assert sent[-1]["sources"]["gmail"] == {"ok": True, "accounts": 1, "messages": 1, "limited": 1}
        assert "Google asked to slow down" in capsys.readouterr().out
        state = relay.load_gmail_state()["accounts"]["owner@mail.example"]
        assert state["pending_ids"] == ["102", "103"] and state["history_id"] is None

        # The next run picks up where it stopped and finishes.
        assert relay.run(relay.load_config()) == 0
        assert sent[-1]["sources"]["gmail"] == {"ok": True, "accounts": 1, "messages": 2}
        state = relay.load_gmail_state()["accounts"]["owner@mail.example"]
        assert "pending_ids" not in state and state["history_id"] == "100"
    finally:
        fake.close()
