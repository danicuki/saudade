"""The relay on the owner's other computer (relay/mac_relay.py) and what this machine does with
what it sends (contacts.relay_inbox, and the WhatsApp and Signal importers reading both copies).
Made-up people and numbers only."""

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from contacts import db, relay_inbox, sources

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def relay():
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
    assert counts == {"contacts": 3, "groups": 1, "messages": 7}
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
    """With the plain sqlite3 shell standing in for sqlcipher (it ignores the key pragma)."""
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
    monkeypatch.setattr(relay, "sqlcipher_path", lambda: "sqlite3")
    work = tmp_path / "work"
    work.mkdir()
    tables = relay.signal_read(folder, "ab" * 32, work)
    assert [r["id"] for r in tables["messages"]] == ["m1"]
    assert [r["id"] for r in tables["items"]] == ["uuid_id"]
    assert tables["calls"] == []  # an older Desktop without call history: nothing, no failure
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
    relay.send({"host": "server"}, out, {"version": 1, "sources": {"signal": {"ok": True}}})
    assert (inbox / "signal" / "signal-desktop.sqlite").read_bytes() == b"x" * 100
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
