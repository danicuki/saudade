"""Unit tests for `contacts.intake`, `extract`/`ingest` progress callbacks, and `spawn` multiprocessing.

All fixtures are tiny synthetic files with clearly invented names and `.example` domains.
"""

from __future__ import annotations

import io
import json
import multiprocessing as mp
import os
import sqlite3
import struct
import urllib.error
import zipfile
from collections import namedtuple
from pathlib import Path

import pytest

from contacts import (
    db,
    extract,
    identity,
    ingest,
    intake,
    ollama,
    paths,
    pipeline,
    settings,
    signal_backup as sb,
    sources,
    sources_facebook as fb,
    sources_icq as icq,
    sources_twitter as tw,
)
from contacts.proto import signal_backup_pb2 as pb


# ---------------------------------------------------------------- synthetic builders


def make_gmail_mbox(n: int = 2, owner: str = "dono@mail.example") -> bytes:
    out = b""
    for idx in range(n):
        sender = f"Pessoa {idx} <pessoa{idx}@amigo.example>" if idx % 2 == 0 else f"Dono Inventado <{owner}>"
        rcpt = owner if idx % 2 == 0 else f"pessoa{idx}@amigo.example"
        label = "Inbox" if idx % 2 == 0 else "Sent"
        out += (
            f"From {1700000000000000100 + idx}@xxx Thu Dec 02 15:01:35 +0000 2021\n"
            f"X-GM-THRID: {1700000000000000900 + idx}\n"
            f"X-Gmail-Labels: {label}\n"
            f"Date: Mon, 05 Mar 2018 10:3{idx}:00 +0000\n"
            f"Message-ID: <msg-{idx}@mail.example>\n"
            f"From: {sender}\n"
            f"To: {rcpt}\n"
            f"Subject: conversa inventada {idx}\n\n"
            f"Olá! Mensagem sintética número {idx}.\n\n"
        ).encode()
    return out


def make_gmail_zip(path: Path, *, macos_junk: bool = False, n_messages: int = 2) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        if macos_junk:
            z.writestr("__MACOSX/Takeout/Mail/._All mail Including Spam and Trash.mbox", b"\x00\x05\x16\x07mac")
            z.writestr("Takeout/Mail/._extra.mbox", b"appledouble")
        z.writestr("Takeout/Mail/All mail Including Spam and Trash.mbox", make_gmail_mbox(n_messages))
    return path


def make_vcard(path: Path, name: str = "Clara Inventada", email: str = "clara@amigo.example") -> Path:
    path.write_text(
        "BEGIN:VCARD\r\n"
        "VERSION:3.0\r\n"
        f"FN:{name}\r\n"
        "TEL;TYPE=CELL:+55 11 90000-1111\r\n"
        f"EMAIL:{email}\r\n"
        "END:VCARD\r\n",
        encoding="utf-8",
    )
    return path


def make_linkedin_zip(path: Path, slug: str = "clara-inventada") -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "Connections.csv",
            "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
            f"Clara,Inventada,https://www.linkedin.com/in/{slug},clara@amigo.example,Oficina Exemplo,Engenheira,01 Mar 2020\n",
        )
    return path


def make_facebook_zip(path: Path) -> Path:
    profile = (
        '<!DOCTYPE html><html><body><table>'
        '<tr><th>Nome</th><td>Dono Inventado</td></tr>'
        '</table></body></html>'
    )
    friends = (
        '<!DOCTYPE html><html><body>'
        '<section class="_a6-g"><h2 class="_a6-h _a6-i">Clara Inventada</h2>'
        '<footer><div class="_a72d">mar 05, 2019 3:04:05 da tarde/noite</div></footer></section>'
        '</body></html>'
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("personal_information/profile_information/profile_information.html", profile)
        z.writestr("connections/friends/your_friends.html", friends)
    return path


def make_twitter_zip(path: Path) -> Path:
    dms = [{"dmConversation": {"conversationId": "100-201", "messages": [
        {"messageCreate": {"id": "1", "createdAt": "2020-01-01T10:00:00.000Z",
                           "senderId": "201", "recipientId": "100", "text": "Oi!"}},
        {"messageCreate": {"id": "2", "createdAt": "2020-01-01T10:05:00.000Z",
                           "senderId": "100", "recipientId": "201", "text": "Tudo bem!"}},
    ]}}]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("data/account.js", 'window.YTD.account.part0 = [{"account": {"accountId": "100"}}]')
        z.writestr("data/direct-messages.js", "window.YTD.direct_messages.part0 = " + json.dumps(dms))
    return path


def make_telegram_json(path: Path) -> Path:
    payload = {
        "personal_information": {"user_id": 1},
        "contacts": {"list": []},
        "chats": {"list": [{
            "id": 22,
            "name": "Clara Inventada",
            "type": "personal_chat",
            "messages": [
                {"id": 1, "type": "message", "date_unixtime": "1700000100", "from_id": 22, "text": "Oi!"},
                {"id": 2, "type": "message", "date_unixtime": "1700000200", "from_id": 1, "text": "Olá!"},
            ],
        }]},
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _delimited(message) -> bytes:
    data = message.SerializeToString()
    size, out = len(data), b""
    while True:
        out += bytes([(size & 0x7F) | (0x80 if size > 0x7F else 0)])
        size >>= 7
        if not size:
            return out + data


def make_signal_zip(path: Path, recovery: str = "a1b2c3d4" * 8, *, at_root: bool = False) -> tuple[Path, str]:
    key = sb.backup_key(recovery)
    backup_id = sb.backup_id_for(key, bytes(range(16)))
    hmac_key, aes_key = sb.message_keys(key, backup_id)
    stream = _delimited(pb.BackupInfo(version=1))
    stream += _delimited(pb.Frame(recipient=pb.Recipient(id=1, self=pb.Self())))
    stream += _delimited(pb.Frame(recipient=pb.Recipient(
        id=2,
        contact=pb.Contact(aci=b"\x01" * 16, e164=5511900001111, systemGivenName="Clara", systemFamilyName="Inventada"),
    )))
    stream += _delimited(pb.Frame(chat=pb.Chat(id=10, recipientId=2)))
    item = pb.ChatItem(chatId=10, authorId=2, dateSent=1_700_000_000_000)
    item.incoming.SetInParent()
    item.standardMessage.text.body = "oi no signal"
    stream += _delimited(pb.Frame(chatItem=item))
    main_bytes = sb.encrypt_main(stream, hmac_key, aes_key, b"\x07" * 16)
    meta_bytes = sb.encrypt_metadata(key, backup_id, b"\x09" * 12)
    prefix = "" if at_root else "signal-backup-2026-01-01-00-00-00/"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(prefix + "main", main_bytes)
        z.writestr(prefix + "metadata", meta_bytes)
    return path, recovery


def make_whatsapp_chats(path: Path) -> Path:
    con = sqlite3.connect(path)
    try:
        con.executescript(
            """
            CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
            CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
            CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT);
            CREATE TABLE ZWAMESSAGE (
                Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
                ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER, ZSTANZAID TEXT
            );
            INSERT INTO ZWAPROFILEPUSHNAME VALUES ('5511900001111@s.whatsapp.net', 'Clara');
            INSERT INTO ZWACHATSESSION VALUES (1, '5511900001111@s.whatsapp.net', 'Clara Inventada');
            INSERT INTO ZWAMESSAGE VALUES (1, 1, 700000000, 0, 0, 'Oi pelo WhatsApp', NULL, 'st1');
            """
        )
        con.commit()
    finally:
        con.close()
    return path


def make_whatsapp_contacts(path: Path) -> Path:
    con = sqlite3.connect(path)
    try:
        con.executescript(
            """
            CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID TEXT, ZLID TEXT, ZFULLNAME TEXT, ZBUSINESSNAME TEXT);
            INSERT INTO ZWAADDRESSBOOKCONTACT VALUES ('5511900001111@s.whatsapp.net', NULL, 'Clara Inventada', NULL);
            """
        )
        con.commit()
    finally:
        con.close()
    return path


def _icq_str(raw: bytes) -> bytes:
    return struct.pack("<H", len(raw) + 1) + raw + b"\0"


def make_icq_zip(path: Path) -> Path:
    # Minimal valid ICQ 2002a .idx + .dat pair with one message entry.
    ansi = b"oi no icq"
    msg_body = (
        struct.pack("<ii", 0, 7)
        + bytes([0xE0])
        + icq._TAIL
        + struct.pack("<HIHI", 545, 1, 1, 200002)
        + _icq_str(ansi)
        + struct.pack("<iiHI", 0, 1, 545, 1_020_000_100)
        + bytes(27)
    )
    entry = struct.pack("<I", len(msg_body)) + msg_body
    stream = entry + bytes(-len(entry) % 64)
    page_head = struct.pack("<5ii", 201, 0, 0, 0, 0, -1) + bytes(205 - 24)
    dat = struct.pack("<ii", 4, 8) + page_head + stream.ljust(64000, b"\0")
    idx = (
        struct.pack("<5i", 4, 20, 8, 20, 19)
        + page_head
        + struct.pack("<5i", -2, 2000, -1, -1, 8 + 205)
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("2002a/100001.idx", idx)
        z.writestr("2002a/100001.dat", dat)
    return path


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    mbox_file = takeout_dir / "all-mail.mbox"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", mbox_file)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))

    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)

    for mod in (sources, fb, icq, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)

    settings.reset_cache()
    db.invalidate_init_cache()
    yield tmp_path
    settings.reset_cache()
    db.invalidate_init_cache()


# ---------------------------------------------------------------- recognition


def test_recognize_every_source_and_never_trust_extension_alone(tmp_path):
    # Gmail with Mac __MACOSX metadata entries, even under a non-zip temporary extension (.part)
    gm = make_gmail_zip(tmp_path / "upload1.part", macos_junk=True, n_messages=3)
    res = intake.recognize(gm, name="takeout-2026.zip")
    assert res["ok"] and res["kind"] == "gmail" and res["detail"]["mbox_size"] > 0

    # Contacts vCard even with .txt/.part extension; a non-vcard named .vcf is rejected
    vcf = make_vcard(tmp_path / "upload2.part")
    res = intake.recognize(vcf, name="contacts.vcf")
    assert res["ok"] and res["kind"] == "contacts" and res["detail"]["cards"] == 1
    fake_vcf = tmp_path / "not_really.vcf"
    fake_vcf.write_text("0000 sem cartao aqui 0000", encoding="utf-8")
    assert intake.recognize(fake_vcf)["kind"] is None

    # LinkedIn
    li = make_linkedin_zip(tmp_path / "li.part")
    assert intake.recognize(li, name="Complete_LinkedInDataExport.zip")["kind"] == "linkedin"

    # Facebook HTML vs Facebook JSON
    fb_zip = make_facebook_zip(tmp_path / "fb.zip")
    assert intake.recognize(fb_zip)["kind"] == "facebook"
    fb_json = tmp_path / "fb_json.zip"
    with zipfile.ZipFile(fb_json, "w") as z:
        z.writestr("personal_information/profile_information/profile_information.json", '{"profile_v2": {}}')
    res_fb_json = intake.recognize(fb_json)
    assert not res_fb_json["ok"] and res_fb_json["reason"] == "facebook_json"

    # Twitter/X
    tw_zip = make_twitter_zip(tmp_path / "tw.zip")
    assert intake.recognize(tw_zip)["kind"] == "twitter"

    # Telegram standalone result.json and zipped result.json
    tg_json = make_telegram_json(tmp_path / "result.json")
    assert intake.recognize(tg_json)["kind"] == "telegram"
    tg_zip = tmp_path / "tg.zip"
    with zipfile.ZipFile(tg_zip, "w") as z:
        z.writestr("Telegram Export/result.json", tg_json.read_text(encoding="utf-8"))
    assert intake.recognize(tg_zip)["kind"] == "telegram"

    # Signal backup zip
    sig_zip, _ = make_signal_zip(tmp_path / "sig.zip")
    assert intake.recognize(sig_zip)["kind"] == "signal"

    # WhatsApp ChatStorage.sqlite and ContactsV2.sqlite (even when uploaded as .part)
    wa_chats = make_whatsapp_chats(tmp_path / "wa1.part")
    r_chats = intake.recognize(wa_chats, name="ChatStorage (1).sqlite")
    assert r_chats["kind"] == "whatsapp" and r_chats["detail"]["role"] == "chats"
    wa_contacts = make_whatsapp_contacts(tmp_path / "wa2.part")
    r_contacts = intake.recognize(wa_contacts, name="ContactsV2.sqlite")
    assert r_contacts["kind"] == "whatsapp" and r_contacts["detail"]["role"] == "contacts"

    # Classic ICQ zip
    icq_zip = make_icq_zip(tmp_path / "icq.zip")
    r_icq = intake.recognize(icq_zip)
    assert r_icq["kind"] == "icq" and r_icq["detail"]["databases"] == 1


def test_recognize_rejections_and_reason_codes(tmp_path):
    # Empty file
    empty = tmp_path / "empty.zip"
    empty.write_bytes(b"")
    assert intake.recognize(empty)["reason"] == "empty"

    # Non-zip file carrying .zip extension
    not_zip = tmp_path / "fake.zip"
    not_zip.write_text("<html>login page instead of zip</html>", encoding="utf-8")
    res = intake.recognize(not_zip)
    assert not res["ok"] and res["kind"] is None and res["reason"] == "not_a_zip"

    # Truncated zip download
    cut_zip = tmp_path / "partial.part"
    cut_zip.write_bytes(b"PK\x03\x04incomplete-download")
    assert intake.recognize(cut_zip, name="takeout.zip")["reason"] == "not_a_zip"

    # Takeout without mail (e.g. only Drive or Contacts exported)
    no_mail = tmp_path / "takeout-20260101T000000Z-001.zip"
    with zipfile.ZipFile(no_mail, "w") as z:
        z.writestr("Takeout/Drive/nota.txt", "sem email")
        z.writestr("Takeout/archive_browser.html", "<html><body>Drive</body></html>")
    assert intake.recognize(no_mail)["reason"] == "no_mail_in_takeout"

    # Split multi-part Takeout where .mbox landed in another part
    part2 = tmp_path / "takeout-20260101T000000Z-002.zip"
    with zipfile.ZipFile(part2, "w") as z:
        z.writestr("Takeout/Mail/User Settings/Labs.json", "{}")
    assert intake.recognize(part2)["reason"] == "takeout_part"

    # A Gmail mailbox already out of its zip (Safari unzips downloads) is taken as it is
    raw_mbox = tmp_path / "All mail.mbox"
    raw_mbox.write_bytes(make_gmail_mbox(1))
    unzipped = intake.recognize(raw_mbox)
    assert unzipped["ok"] and unzipped["kind"] == "gmail" and unzipped["detail"]["format"] == "mbox"

    # Unknown plain file
    other = tmp_path / "notes.txt"
    other.write_text("apenas um texto comum", encoding="utf-8")
    assert intake.recognize(other)["reason"] == "unknown"


def test_a_whatsapp_chat_is_recognized_wherever_its_first_bytes_are_cut(tmp_path):
    """Only the start of the file is looked at, and it may end inside an accented letter."""
    chat = tmp_path / "Conversa do WhatsApp com Clara.txt"
    for pad in range(0, 60, 3):
        chat.write_text("x" * pad + "".join(
            f"12/03/2020 10:{i % 60:02d} - Clara Inventada: não é ação 😀\n" for i in range(400)), encoding="utf-8")
        assert intake.recognize(chat)["kind"] == "whatsapp", pad


def test_a_long_telegram_export_is_recognized_by_its_start(tmp_path, monkeypatch):
    """Over WHOLE_JSON only the start of result.json is read: not valid JSON by itself, and with
    a long address book the chats come later."""
    monkeypatch.setattr(intake, "WHOLE_JSON", 1000)
    payload = {"about": "", "personal_information": {"user_id": 1}, "contacts": {"list": ["x" * 300_000]},
               "chats": {"list": []}}
    whole = tmp_path / "result.json"
    whole.write_text(json.dumps(payload), encoding="utf-8")
    zipped = tmp_path / "telegram.zip"
    with zipfile.ZipFile(zipped, "w") as z:
        z.write(whole, "export/result.json")
    for path in (whole, zipped):
        assert intake.recognize(path)["kind"] == "telegram"
    whole.write_text(json.dumps({"other": "x" * 2000}), encoding="utf-8")
    assert intake.recognize(whole)["kind"] is None


def test_a_zip_with_a_password_or_an_unknown_compression_is_refused_not_an_error(tmp_path):
    path = tmp_path / "chats.zip"
    for flag_at, code in ((6, 1), (8, 95)):   # bit 0 of the flags: a password; 95: xz
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("result.json", "{}")
        raw = bytearray(path.read_bytes())
        for mark, shift in ((b"PK\x03\x04", 0), (b"PK\x01\x02", 2)):
            raw[raw.index(mark) + flag_at + shift] = code
        path.write_bytes(raw)
        res = intake.recognize(path)
        assert (res["ok"], res["reason"]) == (False, "unknown")


def test_vcards_are_counted_once_where_two_reads_meet(tmp_path):
    path = tmp_path / "agenda.vcf"
    card = b"BEGIN:VCARD\r\nEND:VCARD\r\n"
    mega = 1024 * 1024
    for end in (mega - 3, mega, mega + 5):   # the second BEGIN:VCARD ends around the end of the first read
        path.write_bytes(card + b"X" * (end - len(card) - 11) + card)
        assert intake._count_vcards(path) == 2
    path.write_text("BEGIN:VCARD\r\nFN:Zoé\r\nEND:VCARD\r\n", encoding="utf-16")
    assert intake.recognize(path)["kind"] == "contacts"


# ---------------------------------------------------------------- placement & hostile filenames


@pytest.mark.parametrize("kind, old, make", [
    ("contacts", "contacts/antiga.vcf", make_vcard),
    ("linkedin", "linkedin/antigo.zip", make_linkedin_zip),
    ("whatsapp", "whatsapp/ChatStorage.sqlite", lambda p: make_whatsapp_chats(p)),
    ("gmail", "../data/takeout/all-mail.mbox", lambda p: make_gmail_zip(p)),
])
def test_a_move_that_fails_keeps_the_old_file(workspace, tmp_path, monkeypatch, kind, old, make):
    """The disk fills up while the new export comes in: what was there must still be there."""
    before = paths.SOURCES / old
    before.parent.mkdir(parents=True, exist_ok=True)
    before.write_bytes(b"old")
    src = tmp_path / "chegou"
    make(src)

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(intake.shutil, "move", full)
    with pytest.raises(OSError):
        intake.place(src, kind, account="primary")
    assert before.read_bytes() == b"old" and src.is_file()


def test_place_rules_replacement_versus_alongside_and_hostile_names(workspace, tmp_path):
    staging = tmp_path / "incoming"
    staging.mkdir()

    # Contacts: replaces previous .vcf and ignores hostile traversal names
    v1 = make_vcard(staging / "v1.part", name="Pessoa Um")
    intake.place(v1, "contacts", name="../../etc/passwd.vcf")
    placed_vcfs = list((workspace / "sources" / "contacts").glob("*.vcf"))
    assert [p.name for p in placed_vcfs] == ["contacts.vcf"]
    assert "Pessoa Um" in placed_vcfs[0].read_text(encoding="utf-8")

    v2 = make_vcard(staging / "v2.part", name="Pessoa Dois")
    intake.place(v2, "contacts", name="..\\..\\x.vcf")
    placed_vcfs = list((workspace / "sources" / "contacts").glob("*.vcf"))
    assert len(placed_vcfs) == 1 and "Pessoa Dois" in placed_vcfs[0].read_text(encoding="utf-8")

    # LinkedIn: new zip replaces old zip, hostile path sanitized strictly inside sources/linkedin/
    l1 = make_linkedin_zip(staging / "l1.part", slug="antigo")
    intake.place(l1, "linkedin", name="../../antigo.zip")
    assert [p.name for p in (workspace / "sources" / "linkedin").glob("*.zip")] == ["antigo.zip"]
    assert not (workspace / "antigo.zip").exists()

    l2 = make_linkedin_zip(staging / "l2.part", slug="novo")
    intake.place(l2, "linkedin", name="../../../novo.zip")
    assert [p.name for p in (workspace / "sources" / "linkedin").glob("*.zip")] == ["novo.zip"]

    # WhatsApp: fixed canonical names ChatStorage.sqlite and ContactsV2.sqlite, replacing same role only
    w_chat = make_whatsapp_chats(staging / "wc.part")
    w_cont = make_whatsapp_contacts(staging / "wco.part")
    intake.place(w_chat, "whatsapp", name="../../qualquer-nome.sqlite")
    intake.place(w_cont, "whatsapp", name="../../outro.sqlite")
    assert sorted(p.name for p in (workspace / "sources" / "whatsapp").iterdir()) == [
        "ChatStorage.sqlite", "ContactsV2.sqlite"
    ]

    # Facebook, Twitter, Telegram, ICQ: older exports stay alongside newer ones
    fb1 = make_facebook_zip(staging / "fb1.part")
    fb2 = make_facebook_zip(staging / "fb2.part")
    intake.place(fb1, "facebook", name="../../x.zip")
    intake.place(fb2, "facebook", name="../../x.zip")
    fb_files = sorted(p.name for p in (workspace / "sources" / "facebook").glob("*.zip"))
    assert fb_files == ["x-2.zip", "x.zip"]

    tw1 = make_twitter_zip(staging / "tw1.part")
    tw2 = make_twitter_zip(staging / "tw2.part")
    intake.place(tw1, "twitter", name="tw.zip")
    intake.place(tw2, "twitter", name="tw.zip")
    assert len(list((workspace / "sources" / "twitter").glob("*.zip"))) == 2

    tg1 = make_telegram_json(staging / "tg1.json")
    tg2 = make_telegram_json(staging / "tg2.json")
    intake.place(tg1, "telegram", name="result.json")
    intake.place(tg2, "telegram", name="result.json")
    assert len(list((workspace / "sources" / "telegram").rglob("result.json"))) == 2

    icq1 = make_icq_zip(staging / "i1.zip")
    intake.place(icq1, "icq", name="../../icq.zip")
    assert [p.name for p in (workspace / "sources" / "icq").glob("*.zip")] == ["icq.zip"]

    # Signal: backup placed + key written 0600 to sources/signal/key.txt, never returned
    sig1, rec_key = make_signal_zip(staging / "sig.zip", at_root=True)
    res_sig = intake.place(sig1, "signal", name="signal.zip", key=rec_key)
    assert res_sig["has_key"] is True and rec_key not in json.dumps(res_sig)
    key_file = workspace / "sources" / "signal" / "key.txt"
    assert key_file.is_file() and (os.name == "nt" or (key_file.stat().st_mode & 0o077) == 0)
    assert len(list(sb.open_backup(workspace / "sources" / "signal", rec_key))) >= 4


def test_place_gmail_accounts_reextraction_and_zip_pruning(workspace, tmp_path):
    staging = tmp_path / "g"
    staging.mkdir()

    # 1st Gmail account goes to data/takeout/
    g1 = make_gmail_zip(staging / "g1.zip", n_messages=2)
    r1 = intake.place(g1, "gmail", name="takeout-conta1.zip")
    assert r1["account"] == "primary"
    assert list((workspace / "data" / "takeout").glob("*.zip"))

    progress_seen: list[tuple[int, int]] = []
    extract.extract(on_progress=lambda done, tot: progress_seen.append((done, tot)))
    assert (workspace / "data" / "takeout" / "all-mail.mbox").is_file()
    assert progress_seen and progress_seen[0][0] == 0 and progress_seen[-1][0] == progress_seen[-1][1] > 0

    # Without `account` choice, a second Gmail zip asks whether to replace or add new
    g_ambig = make_gmail_zip(staging / "ambig.zip", n_messages=2)
    with pytest.raises(intake.IntakeError) as exc:
        intake.place(g_ambig, "gmail", name="takeout.zip")
    assert exc.value.code == "gmail_account_choice"

    # Adding a second account puts it in sources/gmail-2/
    r2 = intake.place(g_ambig, "gmail", name="takeout-conta2.zip", account="new")
    assert r2["account"] == "gmail-2"
    assert list((workspace / "sources" / "gmail-2").glob("*.zip"))

    # Replacing primary removes stale all-mail.mbox so `extract()` extracts the updated zip
    old_size = (workspace / "data" / "takeout" / "all-mail.mbox").stat().st_size
    g1_newer = make_gmail_zip(staging / "g1_new.zip", n_messages=4)
    intake.place(g1_newer, "gmail", name="takeout-nova.zip", account="primary")
    assert not (workspace / "data" / "takeout" / "all-mail.mbox").exists()

    extract.extract()
    assert (workspace / "data" / "takeout" / "all-mail.mbox").stat().st_size > old_size
    assert (workspace / "data" / "takeout" / "gmail-2.mbox").is_file()

    # Pruning removes the internal zip copies once their .mbox files match
    pruned = intake.prune_extracted_zips()
    assert pruned == 2
    assert not list((workspace / "data" / "takeout").glob("*.zip"))
    assert not list((workspace / "sources" / "gmail-2").glob("*.zip"))


def test_place_a_gmail_mailbox_already_unzipped(workspace, tmp_path):
    """Safari unzips what it downloads: the user has the .mbox, not the zip. It goes straight
    to where the mail index reads it, with nothing to extract, for the first account and for
    another one."""
    staging = tmp_path / "g"
    staging.mkdir()
    takeout = workspace / "data" / "takeout"

    first = staging / "All mail Including Spam and Trash.mbox"
    first.write_bytes(make_gmail_mbox(3))
    placed = intake.place(first, "gmail", name=first.name)
    assert placed["account"] == "primary" and not first.exists()
    assert (takeout / "all-mail.mbox").read_bytes() == make_gmail_mbox(3)
    assert not intake.gmail_needs_extract()
    assert [a["id"] for a in intake.gmail_accounts()] == ["primary"]

    # a zip sent later for the same account replaces the mailbox, and is extracted again
    newer = make_gmail_zip(staging / "newer.zip", n_messages=5)
    intake.place(newer, "gmail", name="takeout-newer.zip", account="primary")
    assert not (takeout / "all-mail.mbox").exists() and intake.gmail_needs_extract()

    # and an unzipped mailbox over a zip removes the zip: one source of truth per account
    again = staging / "again.mbox"
    again.write_bytes(make_gmail_mbox(2))
    intake.place(again, "gmail", name="again.mbox", account="primary")
    assert not list(takeout.glob("*.zip")) and (takeout / "all-mail.mbox").is_file()
    assert not intake.gmail_needs_extract()

    second = staging / "other.mbox"
    second.write_bytes(make_gmail_mbox(1))
    placed = intake.place(second, "gmail", name="other.mbox", account="new")
    assert placed["account"] == "gmail-2" and (takeout / "gmail-2.mbox").is_file()
    assert [a["id"] for a in intake.gmail_accounts()] == ["primary", "gmail-2"]
    assert not intake.gmail_needs_extract()


# ---------------------------------------------------------------- state & interrupted ingest


def test_state_lifecycle_empty_received_imported_and_interrupted_ingest(workspace, tmp_path, monkeypatch):
    from test_ingest import InlinePool

    con = db.connect()
    try:
        # 1. Empty fresh base -> first_run True, all sources "none"
        st0 = intake.state(con)
        assert st0["first_run"] is True
        assert all(s["status"] == "none" for s in st0["sources"])

        # 2. After receiving Gmail + Contacts (and Signal without key -> "problem")
        staging = tmp_path / "st"
        staging.mkdir()
        intake.place(make_gmail_zip(staging / "g.zip", n_messages=2), "gmail", name="takeout.zip")
        intake.place(make_vcard(staging / "c.vcf"), "contacts", name="contacts.vcf")
        sig_zip, sig_key = make_signal_zip(staging / "s.zip")
        intake.place(sig_zip, "signal", name="signal.zip")

        st1 = intake.state(con)
        assert st1["first_run"] is False
        assert st1["needs_owner_email"] is True
        by_key = {s["key"]: s for s in st1["sources"]}
        assert by_key["gmail"]["status"] == "received"
        assert by_key["contacts"]["status"] == "received"
        assert by_key["signal"]["status"] == "problem" and by_key["signal"]["problem"] == "missing_signal_key"

        intake.save_signal_key(sig_key)
        assert {s["key"]: s for s in intake.state(con)["sources"]}["signal"]["status"] == "received"

        # 3. Import & build -> statuses become "imported"
        settings.save({"me": ["dono@mail.example"]})
        extract.extract()
        intake.prune_extracted_zips()
        monkeypatch.setattr(ingest.mp, "Pool", InlinePool)
        ingest_prog: list[tuple[int, int, int]] = []
        ingest.ingest(workers=1, on_progress=lambda d_b, t_b, n_m: ingest_prog.append((d_b, t_b, n_m)))
        assert ingest_prog and ingest_prog[-1][2] == 2
        identity.identify()
        sources.import_all()
        from contacts.people import build_people

        build_people()
        intake.mark_imported_fingerprints(con)

        st2 = intake.state(con)
        assert st2["needs_owner_email"] is False
        assert st2["summary"]["people"] >= 1
        by_key2 = {s["key"]: s for s in st2["sources"]}
        assert by_key2["gmail"]["status"] == "imported" and by_key2["gmail"]["imported"]["messages"] == 2
        assert by_key2["contacts"]["status"] == "imported"
        assert by_key2["signal"]["status"] == "imported"

        # 4. Interrupted re-ingest leaves previous mailbox whole and surfaces ingest_interrupted
        (workspace / "data" / "takeout" / "all-mail.mbox").write_bytes(make_gmail_mbox(6))
        monkeypatch.setattr(ingest, "TASK_BYTES", 1)
        monkeypatch.setattr(InlinePool, "stop_after", 2)
        with pytest.raises(KeyboardInterrupt):
            ingest.ingest(workers=1)

        st_int = intake.state(con, job_running=False)
        assert st_int["ingest_interrupted"] is True
        assert {s["key"]: s for s in st_int["sources"]}["gmail"]["status"] == "problem"
        assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2  # previous mailbox whole

        # Resuming finishes cleanly
        monkeypatch.setattr(InlinePool, "stop_after", None)
        ingest.ingest(workers=1)
        identity.identify()
        intake.mark_imported_fingerprints(con)
        st_resumed = intake.state(con)
        assert st_resumed["ingest_interrupted"] is False
        assert {s["key"]: s for s in st_resumed["sources"]}["gmail"]["status"] == "imported"
        assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 6
    finally:
        con.close()


# ---------------------------------------------------------------- spawn multiprocessing & helpers


def test_ingest_works_with_spawn_start_method(workspace):
    """Windows and macOS use `spawn` rather than `fork`: worker processes must not rely on inherited globals."""
    mbox_path = workspace / "data" / "takeout" / "all-mail.mbox"
    mbox_path.parent.mkdir(parents=True, exist_ok=True)
    mbox_path.write_bytes(make_gmail_mbox(5))

    ctx = mp.get_context("spawn")
    progress_events: list[tuple[int, int, int]] = []
    ingest.ingest(workers=2, mp_context=ctx, on_progress=lambda d_b, t_b, n_m: progress_events.append((d_b, t_b, n_m)))

    con = db.connect()
    try:
        assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 5
        assert db.get_meta(con, "ingest_state") == "done"
        assert progress_events[-1][2] == 5
    finally:
        con.close()


def test_disk_space_check_and_simulated_ai_status(workspace, monkeypatch):
    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(intake.shutil, "disk_usage", lambda _p: Usage(100 * 2**30, 98 * 2**30, 2 * 2**30))

    # A 1 GB Gmail zip needs ~2.5 GB -> refused early with numbers
    with pytest.raises(intake.IntakeError) as exc:
        intake.check_disk_space(1 * 2**30, kind_hint="gmail", name="takeout.zip")
    assert exc.value.code == "disk_full"
    assert exc.value.extra["free_bytes"] == 2 * 2**30
    assert exc.value.extra["needed_bytes"] > 2 * 2**30

    # Simulated Ollama offline: no SystemExit escapes, reports exact error class name
    def fake_offline(*_a, **_kw):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(ollama, "_open", fake_offline)
    ai_off = intake.ai_status()
    assert ai_off["ollama_running"] is False and ai_off["ready"] is False and ai_off["missing_models"]
    assert ai_off["error"] == "URLError"
    assert ai_off["installed"] == []
    assert ai_off["platform"] in ("darwin", "win32", "linux")
    assert isinstance(ai_off["apple_silicon"], bool)
    assert ai_off["ram_bytes"] is None or ai_off["ram_bytes"] > 0

    # Dedicated no-proxy opener replaces the default ProxyHandler so system HTTP_PROXY is never consulted
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    default_opener = intake.urllib.request.build_opener()
    assert any(isinstance(h, intake.urllib.request.ProxyHandler) for h in default_opener.handlers)
    assert not any(isinstance(h, intake.urllib.request.ProxyHandler) for h in intake._NO_PROXY_OPENER.handlers)

    # Platform & Apple Silicon detection
    monkeypatch.setattr(intake.sys, "platform", "darwin")
    monkeypatch.setattr(intake.platform_mod, "machine", lambda: "arm64")
    assert intake.ai_status()["platform"] == "darwin" and intake.ai_status()["apple_silicon"] is True
    monkeypatch.setattr(intake.platform_mod, "machine", lambda: "x86_64")
    assert intake.ai_status()["platform"] == "darwin" and intake.ai_status()["apple_silicon"] is False
    monkeypatch.setattr(intake.sys, "platform", "win32")
    assert intake.ai_status()["platform"] == "win32" and intake.ai_status()["apple_silicon"] is False

    # Simulated Ollama online with one required model and one other already-installed model
    first_model = next(iter(pipeline.gpu_models()))

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(
        ollama,
        "_open",
        lambda *_a, **_kw: FakeResp(
            json.dumps({
                "models": [
                    {"name": first_model, "size": 5_000_000_000},
                    {"name": "outro-modelo:7b", "size": 4_200_000_000},
                ]
            }).encode()
        ),
    )
    ai_on = intake.ai_status()
    assert ai_on["ollama_running"] is True and ai_on["error"] is None
    assert any(m["name"] == first_model and m["installed"] is True for m in ai_on["models"])
    assert ai_on["installed"] == [
        {"name": first_model, "size": 5_000_000_000, "used": True},
        {"name": "outro-modelo:7b", "size": 4_200_000_000, "used": False},
    ]


# ---------------------------------------------------------------- WhatsApp chat exports (Part 1a)


def make_whatsapp_export_zip(path: Path, chat_text: str, *, inner_name: str = "_chat.txt", with_media: bool = False) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("__MACOSX/._chat.txt", b"mac-junk")
        z.writestr(inner_name, chat_text)
        if with_media:
            z.writestr("00000001-PHOTO-2024-03-10-10-00-00.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16)
    return path


def test_whatsapp_export_recognize_place_reexport_who_is_me_and_discard(workspace, tmp_path):
    staging = tmp_path / "wa_exp"
    staging.mkdir()

    # 1. Standalone Android .txt export
    txt_file = staging / "up1.part"
    txt_file.write_text(
        "10/03/2024, 10:00 - Dono Exemplo: Oi Ana!\n"
        "10/03/2024, 10:01 - Ana Exemplo: Tudo bem?\n",
        encoding="utf-8",
    )
    r_txt = intake.recognize(txt_file, name="Conversa do WhatsApp com Ana Exemplo.txt")
    assert r_txt["ok"] and r_txt["kind"] == "whatsapp"
    assert r_txt["detail"] == {
        "role": "export",
        "format": "android",
        "messages": 2,
        "senders": 2,
        "title": "Ana Exemplo",
    }

    # 2. iOS .zip export (with __MACOSX junk and media)
    ios_zip = make_whatsapp_export_zip(
        staging / "up2.part",
        "[10/03/2024, 11:00:00] Dono Exemplo: Olá Beto\n[10/03/2024, 11:02:00] Beto Modelo: Fala!\n",
        with_media=True,
    )
    r_zip = intake.recognize(ios_zip, name="WhatsApp Chat - Beto Modelo.zip")
    assert r_zip["ok"] and r_zip["kind"] == "whatsapp"
    assert r_zip["detail"] == {
        "role": "export",
        "format": "ios",
        "messages": 2,
        "senders": 2,
        "title": "Beto Modelo",
    }

    # 3. WhatsApp zip containing ONLY media and no chat .txt -> whatsapp_no_chat_text
    media_only = staging / "media_only.zip"
    with zipfile.ZipFile(media_only, "w") as z:
        z.writestr("00000001-PHOTO-2024-03-10-10-00-00.jpg", b"\xff\xd8\xff")
        z.writestr("IMG-20240310-WA0002.jpg", b"\xff\xd8\xff")
    r_media = intake.recognize(media_only, name="WhatsApp Chat - Ana Exemplo.zip")
    assert not r_media["ok"] and r_media["reason"] == "whatsapp_no_chat_text"

    # 4. Hostile filename + untitled single export triggers whatsapp_who_is_me
    untitled = make_whatsapp_export_zip(
        staging / "hostile.part",
        "[10/03/2024, 12:00:00] Dono Exemplo: Alguém aí?\n[10/03/2024, 12:01:00] Clara Inventada: Estou aqui!\n",
    )
    placed_hostile = intake.place(untitled, "whatsapp", name="../../x.zip")
    assert placed_hostile["role"] == "export" and placed_hostile["path"] == "exports/x.zip"
    assert not (workspace / "x.zip").exists()

    con = db.connect()
    try:
        st_ambig = {s["key"]: s for s in intake.state(con)["sources"]}["whatsapp"]
        assert st_ambig["status"] == "problem" and st_ambig["problem"] == "whatsapp_who_is_me"
        assert set(st_ambig["whatsapp_candidates"]) == {"Dono Exemplo", "Clara Inventada"}

        # Answering whatsapp_who_is_me records whatsapp_my_names and clears the problem
        intake.save_whatsapp_me("Dono Exemplo")
        assert settings.get("whatsapp_my_names") == ["Dono Exemplo"]
        st_ready = {s["key"]: s for s in intake.state(con)["sources"]}["whatsapp"]
        assert st_ready["status"] == "received" and st_ready["whatsapp_files"]["exports"] == 1

        # 5. Multiple conversations coexist; re-exporting the same title replaces the previous file
        intake.place(txt_file, "whatsapp", name="Conversa do WhatsApp com Ana Exemplo.txt")
        intake.place(ios_zip, "whatsapp", name="WhatsApp Chat - Beto Modelo.zip")
        exports_dir = workspace / "sources" / "whatsapp" / "exports"
        assert len(intake.whatsapp_export.export_files(exports_dir)) == 3

        newer_ana = make_whatsapp_export_zip(
            staging / "ana_v2.part",
            "[11/03/2024, 09:00:00] Dono Exemplo: Nova exportação\n"
            "[11/03/2024, 09:01:00] Ana Exemplo: Substituiu a anterior!\n"
            "[11/03/2024, 09:02:00] Ana Exemplo: Terceira mensagem\n",
        )
        intake.place(newer_ana, "whatsapp", name="WhatsApp Chat - Ana Exemplo.zip")
        files_after = intake.whatsapp_export.export_files(exports_dir)
        assert len(files_after) == 3  # x.zip, Beto Modelo, and the newer Ana Exemplo (old .txt replaced)
        parsed_after, corrupt = intake.whatsapp_export.read_exports_dir(exports_dir)
        assert not corrupt
        ana_chats = [c for _, c in parsed_after if c["title"] == "Ana Exemplo"]
        assert len(ana_chats) == 1 and len(ana_chats[0]["messages"]) == 3
    finally:
        con.close()


def test_whatsapp_importer_exports_dedup_90s_and_agenda_name_linking(workspace, tmp_path):
    from datetime import datetime, timezone

    from contacts import people, resolve

    staging = tmp_path / "imp"
    staging.mkdir()

    # 1. Exports only (no ChatStorage.sqlite): direct chat, group chat with ~ Nickname and phone sender,
    #    plus agenda vCard with ONE "Ana Exemplo" and TWO different "Homônimo Teste" cards.
    vcf = staging / "contacts.vcf"
    vcf.write_text(
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ana Exemplo\r\n"
        "TEL;TYPE=CELL:+55 11 90000-0001\r\nEMAIL:ana@amigo.example\r\nEND:VCARD\r\n"
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Homônimo Teste\r\n"
        "TEL;TYPE=CELL:+55 11 90000-0011\r\nEND:VCARD\r\n"
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Homônimo Teste\r\n"
        "TEL;TYPE=CELL:+55 11 90000-0012\r\nEND:VCARD\r\n",
        encoding="utf-8",
    )
    intake.place(vcf, "contacts", name="contacts.vcf")

    ana_zip = make_whatsapp_export_zip(
        staging / "ana.zip",
        "[10/05/2024, 14:00:00] Dono Exemplo: Oi Ana!\n"
        "[10/05/2024, 14:01:25] Ana Exemplo: Oi! Tudo ótimo.\n"
        "[10/05/2024, 14:05:00] Ana Exemplo: Mensagem antiga só no export\n",
    )
    intake.place(ana_zip, "whatsapp", name="WhatsApp Chat - Ana Exemplo.zip")

    hom_zip = make_whatsapp_export_zip(
        staging / "hom.zip",
        "[10/05/2024, 15:00:00] Dono Exemplo: Olá\n"
        "[10/05/2024, 15:01:00] Homônimo Teste: Qual dos dois serei?\n",
    )
    intake.place(hom_zip, "whatsapp", name="WhatsApp Chat - Homônimo Teste.zip")

    grp_zip = make_whatsapp_export_zip(
        staging / "grp.zip",
        "[11/05/2024, 09:00:00] Dono Exemplo: Bom dia grupo\n"
        "[11/05/2024, 09:01:00] Ana Exemplo: Bom dia!\n"
        "[11/05/2024, 09:02:00] ~\u202fMembro Fora Agenda: Olá pessoal\n"
        "[11/05/2024, 09:03:00] +55 11 90000-0099: Oi pelo número\n",
    )
    intake.place(grp_zip, "whatsapp", name="WhatsApp Chat - Grupo Projeto.zip")

    sources.import_all()
    people.build_people()

    con = db.connect()
    try:
        # Ana Exemplo (unique in agenda) merged with the exported WhatsApp chat after import + people!
        ana_phone_iid = db.identity_id(con, "phone", "+5511900000001")
        ana_wa_iid = db.identity_id(con, "whatsapp", "name:ana exemplo")
        ana_pids = {
            r[0] for r in con.execute(
                "SELECT person_id FROM person_identities WHERE identity_id IN (?, ?)",
                (ana_phone_iid, ana_wa_iid),
            )
        }
        assert len(ana_pids) == 1

        # Homônimo Teste (two different cards in agenda) did NOT merge automatically!
        h1_iid = db.identity_id(con, "phone", "+5511900000011")
        h2_iid = db.identity_id(con, "phone", "+5511900000012")
        hwa_iid = db.identity_id(con, "whatsapp", "name:homonimo teste")
        hom_pids = {
            r[0] for r in con.execute(
                "SELECT person_id FROM person_identities WHERE identity_id IN (?, ?, ?)",
                (h1_iid, h2_iid, hwa_iid),
            )
        }
        assert len(hom_pids) == 3

        # ~ Membro Fora Agenda stored nickname without name, and +55 11 90000-0099 became a phone identity
        tilde_card = con.execute(
            "SELECT c.name, c.nickname FROM cards c JOIN card_identities ci ON ci.card_id = c.id"
            " JOIN identities i ON i.id = ci.identity_id"
            " WHERE i.kind = 'whatsapp' AND i.value = 'name:membro fora agenda'"
        ).fetchone()
        assert tilde_card == ("", "Membro Fora Agenda")
        assert con.execute("SELECT 1 FROM identities WHERE kind = 'phone' AND value = '+5511900000099'").fetchone()

        # User decision to separate Ana's phone and WhatsApp export wins over the rule
        ana_uid = con.execute("SELECT uid FROM people WHERE id = ?", (next(iter(ana_pids)),)).fetchone()[0]
        resolve.split(con, ana_uid, [ana_wa_iid])
    finally:
        con.close()

    people.build_people()
    con = db.connect()
    try:
        ana_pids_after_split = {
            r[0] for r in con.execute(
                "SELECT person_id FROM person_identities WHERE identity_id IN (?, ?)",
                (ana_phone_iid, ana_wa_iid),
            )
        }
        assert len(ana_pids_after_split) == 2

        # 2. Now add full ChatStorage.sqlite + ContactsV2.sqlite containing overlapping messages (within 90 s,
        #    simulating Android dropping seconds or slight clock drift): repeated message counts once!
        ts_out = int(datetime(2024, 5, 10, 14, 0, 0).timestamp())
        ts_in_db = int(datetime(2024, 5, 10, 14, 1, 0).timestamp())  # 25 s away from 14:01:25 in export (<= 90 s)
        ts_grp_1 = int(datetime(2024, 5, 11, 9, 0, 30).timestamp())  # 30 s away from 09:00:00 in export

        wa_dir = workspace / "sources" / "whatsapp"
        cs = sqlite3.connect(wa_dir / "ChatStorage.sqlite")
        try:
            cs.executescript(
                f"""
                CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
                CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
                CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT);
                CREATE TABLE ZWAMESSAGE (
                    Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
                    ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER, ZSTANZAID TEXT
                );
                INSERT INTO ZWACHATSESSION VALUES
                    (1, '5511900000001@s.whatsapp.net', 'Ana Exemplo'),
                    (2, '120363000001@g.us', 'Grupo Projeto');
                INSERT INTO ZWAGROUPMEMBER VALUES (1, 2, '5511900000001@s.whatsapp.net');
                INSERT INTO ZWAMESSAGE VALUES
                    (1, 1, {ts_out - sources.APPLE_EPOCH}, 1, 0, 'Oi Ana!', NULL, 's1'),
                    (2, 1, {ts_in_db - sources.APPLE_EPOCH}, 0, 0, 'Oi! Tudo ótimo.', NULL, 's2'),
                    (3, 2, {ts_grp_1 - sources.APPLE_EPOCH}, 1, 0, 'Bom dia grupo', NULL, 's3');
                """
            )
            cs.commit()
        finally:
            cs.close()

        cv2 = sqlite3.connect(wa_dir / "ContactsV2.sqlite")
        try:
            cv2.executescript(
                """
                CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID TEXT, ZLID TEXT, ZFULLNAME TEXT, ZBUSINESSNAME TEXT);
                INSERT INTO ZWAADDRESSBOOKCONTACT VALUES ('5511900000001@s.whatsapp.net', NULL, 'Ana Exemplo', NULL);
                """
            )
            cv2.commit()
        finally:
            cv2.close()

        sources.import_whatsapp(con)

        # Ana's direct chat in SQLite + export merged into ONE single direct thread with 3 messages (not 5!)
        ana_threads = con.execute(
            "SELECT t.id FROM chat_threads t JOIN chat_members m ON m.thread_id = t.id"
            " WHERE t.source = 'whatsapp' AND t.is_group = 0 AND m.identity_id = ?",
            (ana_phone_iid,),
        ).fetchall()
        assert len(ana_threads) == 1
        ana_msgs = con.execute(
            "SELECT from_me, text FROM chat_messages WHERE thread_id = ? ORDER BY ts",
            (ana_threads[0][0],),
        ).fetchall()
        assert ana_msgs == [
            (1, "Oi Ana!"),
            (0, "Oi! Tudo ótimo."),
            (0, "Mensagem antiga só no export"),
        ]

        # Group "Grupo Projeto" also merged into ONE group thread with 4 messages (the duplicate "Bom dia grupo" counted once)
        grp_threads = con.execute(
            "SELECT id FROM chat_threads WHERE source = 'whatsapp' AND is_group = 1 AND title = 'Grupo Projeto'"
        ).fetchall()
        assert len(grp_threads) == 1
        grp_msgs = con.execute(
            "SELECT text FROM chat_messages WHERE thread_id = ? ORDER BY ts",
            (grp_threads[0][0],),
        ).fetchall()
        assert [m[0] for m in grp_msgs] == [
            "Bom dia grupo",
            "Bom dia!",
            "Olá pessoal",
            "Oi pelo número",
        ]
    finally:
        con.close()


# ---------------------------------------------------------------- WhatsApp Desktop on Mac (Part 1b)


def test_whatsapp_desktop_mac_availability_backup_copy_photos_and_errors(workspace, tmp_path, monkeypatch):
    from contacts import photos
    from contacts.web import desktop_api

    # 1. `state()` never touches `whatsapp_desktop_dir()` and reports available=True only in Mac window app
    def must_not_touch():
        raise AssertionError("state() must never probe whatsapp_desktop_dir()")

    monkeypatch.setattr(intake, "whatsapp_desktop_dir", must_not_touch)
    con = db.connect()
    try:
        monkeypatch.setattr(desktop_api, "SHELL", None)
        monkeypatch.setattr(intake.sys, "platform", "darwin")
        assert intake.state(con)["whatsapp_local"] == {"available": False}

        monkeypatch.setattr(desktop_api, "SHELL", object())
        monkeypatch.setattr(intake.sys, "platform", "win32")
        assert intake.state(con)["whatsapp_local"] == {"available": False}

        monkeypatch.setattr(intake.sys, "platform", "linux")
        assert intake.state(con)["whatsapp_local"] == {"available": False}

        monkeypatch.setattr(intake.sys, "platform", "darwin")
        assert intake.state(con)["whatsapp_local"] == {"available": True}
    finally:
        con.close()

    # 2. Missing container or ChatStorage.sqlite -> whatsapp_not_installed
    missing_dir = tmp_path / "no_whatsapp_here"
    monkeypatch.setattr(intake, "whatsapp_desktop_dir", lambda: missing_dir)
    with pytest.raises(intake.IntakeError) as exc_missing:
        intake.copy_whatsapp_desktop()
    assert exc_missing.value.code == "whatsapp_not_installed"

    # 3. Valid synthetic container with ChatStorage.sqlite, ContactsV2.sqlite, and Media/Profile photo
    fake_mac_wa = tmp_path / "wa_mac_container"
    (fake_mac_wa / "Media" / "Profile").mkdir(parents=True)
    make_whatsapp_chats(fake_mac_wa / "ChatStorage.sqlite")
    make_whatsapp_contacts(fake_mac_wa / "ContactsV2.sqlite")
    tiny_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
    (fake_mac_wa / "Media" / "Profile" / "5511900001111-1700000000.jpg").write_bytes(tiny_jpg)

    # Pre-plant stale -wal/-shm files in destination to verify they are cleaned up
    dst_wa = workspace / "sources" / "whatsapp"
    dst_wa.mkdir(parents=True, exist_ok=True)
    (dst_wa / "ChatStorage.sqlite-wal").write_bytes(b"stale-wal")
    (dst_wa / "ContactsV2.sqlite-shm").write_bytes(b"stale-shm")

    monkeypatch.setattr(intake, "whatsapp_desktop_dir", lambda: fake_mac_wa)
    counts = intake.copy_whatsapp_desktop()
    assert counts == {"threads": 1, "messages": 1, "photos": 1}
    assert (dst_wa / "ChatStorage.sqlite").is_file()
    assert (dst_wa / "ContactsV2.sqlite").is_file()
    assert not (dst_wa / "ChatStorage.sqlite-wal").exists()
    assert not (dst_wa / "ContactsV2.sqlite-shm").exists()
    assert (dst_wa / "Profile" / "5511900001111-1700000000.jpg").read_bytes() == tiny_jpg

    # `photos.build` reads the copied Profile photo cleanly
    con = db.connect()
    try:
        sources.import_whatsapp(con)
        ph_counts = photos.build(con, quiet=True)
        assert ph_counts["whatsapp"] == 1
    finally:
        con.close()

    # 4. Simulated PermissionError and sqlite3.OperationalError (cross-platform, works on Windows too)
    def deny_read_only(_path):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(intake.db, "read_only", deny_read_only)
    with pytest.raises(intake.IntakeError) as exc_op:
        intake.copy_whatsapp_desktop()
    assert exc_op.value.code == "whatsapp_no_permission"

    def deny_open(*_a, **_kw):
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr("builtins.open", deny_open)
    with pytest.raises(intake.IntakeError) as exc_perm:
        intake.copy_whatsapp_desktop()
    assert exc_perm.value.code == "whatsapp_no_permission"


# ---------------------------------------------------------------- Instagram (Frente 23)


def test_instagram_recognize_three_layouts_facebook_disambiguation_mixed_signals_and_place(workspace, tmp_path):
    from contacts import sources_instagram as ig
    from test_instagram import layout_a_files, layout_b_files, layout_c_files, write_zip

    staging = tmp_path / "staging"
    staging.mkdir()

    # 1. Layout A (JSON folders), including a split zip holding only `your_instagram_activity/messages/...`
    za = write_zip(staging / "ig_a.zip", layout_a_files(prefix="instagram-export"))
    ra = intake.recognize(za)
    assert ra["ok"] and ra["kind"] == "instagram" and ra["detail"]["layout"] == "json_folders"

    za_msgs_only = write_zip(
        staging / "ig_a_msgs.zip",
        {k: v for k, v in layout_a_files().items() if "/messages/" in k},
    )
    ra_msgs = intake.recognize(za_msgs_only)
    assert ra_msgs["ok"] and ra_msgs["kind"] == "instagram"

    # 2. Layout B (legacy root JSON) vs unrelated zip containing a generic `profile.json`
    zb = write_zip(staging / "ig_b.zip", layout_b_files())
    rb = intake.recognize(zb)
    assert rb["ok"] and rb["kind"] == "instagram" and rb["detail"]["layout"] == "json_legacy"

    not_ig = write_zip(staging / "other_app.zip", {"profile.json": '{"theme": "dark", "version": 2}'})
    assert intake.recognize(not_ig)["kind"] is None

    # 3. Layout C (HTML folders, even when Meta's shared `logged_information/location/timezone.html` is present)
    zc = write_zip(staging / "ig_c.zip", layout_c_files())
    rc = intake.recognize(zc)
    assert rc["ok"] and rc["kind"] == "instagram" and rc["detail"]["layout"] == "html_folders"

    # 4. Pure Facebook HTML and Facebook JSON remain Facebook
    fb_html = make_facebook_zip(staging / "fb.zip")
    assert intake.recognize(fb_html)["kind"] == "facebook"
    fb_json = write_zip(
        staging / "fb_json.zip",
        {
            "personal_information/profile_information/profile_information.json": '{"profile_v2": {}}',
            "your_facebook_activity/messages/inbox/clara_1/message_1.json": '{"messages": []}',
        },
    )
    res_fb_j = intake.recognize(fb_json)
    assert not res_fb_j["ok"] and res_fb_j["reason"] == "facebook_json"

    # 5. Mixed-signal zips: dominant source wins
    ig_dominant = dict(layout_a_files())
    ig_dominant["personal_information/profile_information/profile_information.json"] = '{"profile_v2": {}}'
    z_ig_dom = write_zip(staging / "mixed_ig.zip", ig_dominant)
    assert intake.recognize(z_ig_dom)["kind"] == "instagram"

    fb_dominant = {
        "personal_information/profile_information/profile_information.html": "<html><body>Nome</body></html>",
        "connections/friends/your_friends.html": "<html><body>Clara</body></html>",
        "your_facebook_activity/messages/inbox/clara_1/message_1.html": "<html><body>oi</body></html>",
        "connections/followers_and_following/followers_1.json": "[]",
    }
    z_fb_dom = write_zip(staging / "mixed_fb.zip", fb_dominant)
    assert intake.recognize(z_fb_dom)["kind"] == "facebook"

    # 6. Placement in `sources/instagram/`, multi-zip coexistence, and state transitions
    p1 = write_zip(staging / "p1.part", layout_a_files())
    p2 = write_zip(staging / "p2.part", layout_a_files())
    intake.place(p1, "instagram", name="../../instagram.zip")
    intake.place(p2, "instagram", name="../../instagram.zip")
    placed = sorted(p.name for p in (workspace / "sources" / "instagram").glob("*.zip"))
    assert placed == ["instagram-2.zip", "instagram.zip"]

    con = db.connect()
    try:
        st_before = next(s for s in intake.state(con)["sources"] if s["key"] == "instagram")
        assert st_before["status"] == "received" and st_before["files_count"] == 2

        ig.import_instagram(con)
        intake.mark_imported_fingerprints(con)
        st_after = next(s for s in intake.state(con)["sources"] if s["key"] == "instagram")
        assert st_after["status"] == "imported" and not st_after["has_new_files"]
        assert st_after["imported"]["messages"] == 6
    finally:
        con.close()


def test_an_instagram_download_with_media_only_is_refused_with_its_own_reason_and_counts(workspace, tmp_path):
    from test_instagram import MEDIA_ONLY, MEDIA_ONLY_COUNTS, layout_a_files, write_zip

    media = write_zip(tmp_path / "meta-2026.zip", MEDIA_ONLY)   # the name says nothing: the content decides
    seen = intake.recognize(media)
    assert (seen["ok"], seen["kind"], seen["reason"]) == (False, None, "instagram_media_only")
    assert seen["detail"] == MEDIA_ONLY_COUNTS
    with pytest.raises(intake.IntakeError) as refused:
        intake.place(media, "instagram")
    assert refused.value.code == "instagram_media_only"
    assert not list((workspace / "sources").glob("instagram/*.zip"))

    # Any folder of photos stays unknown, and Facebook's media is not taken for Instagram's.
    photos = write_zip(tmp_path / "fotos.zip", {"media/posts/a.jpg": b"x", "media/b.jpg": b"x"})
    assert intake.recognize(photos)["reason"] == "unknown"
    facebook = write_zip(tmp_path / "fb.zip", {
        "your_facebook_activity/messages/inbox/alguem_1/photos/1.jpg": b"x",
        "media/reels/a.mp4": b"x", "media/stories/b.jpg": b"x"})
    assert intake.recognize(facebook)["reason"] != "instagram_media_only"

    # The same media beside the data files is an ordinary download.
    whole = write_zip(tmp_path / "inteiro.zip", {**layout_a_files(), **MEDIA_ONLY})
    assert intake.recognize(whole)["kind"] == "instagram"


def test_a_media_only_instagram_file_copied_into_the_folder_shows_as_a_problem_not_as_ready(workspace, tmp_path):
    from contacts import i18n
    from test_instagram import MEDIA_ONLY, layout_a_files, write_zip

    folder = workspace / "sources" / "instagram"
    folder.mkdir(parents=True)
    write_zip(folder / "copiado-a-mao.zip", MEDIA_ONLY)
    con = db.connect()
    try:
        card = next(s for s in intake.state(con)["sources"] if s["key"] == "instagram")
        assert (card["status"], card["problem"]) == ("problem", "instagram_media_only")
        assert "só traz fotos e vídeos" in card["problem_text"]
        with i18n.using("en"):
            english = next(s for s in intake.state(con)["sources"] if s["key"] == "instagram")
        assert "holds photos and videos only" in english["problem_text"]

        # With the data part of the same download beside it, the card is ready to import.
        write_zip(folder / "copiado-a-mao-dados.zip", layout_a_files())
        ready = next(s for s in intake.state(con)["sources"] if s["key"] == "instagram")
        assert (ready["status"], ready["problem"]) == ("received", None)
    finally:
        con.close()



def test_exported_chats_are_read_once_and_again_when_one_changes(workspace, monkeypatch):
    """Every visit to the first steps read all the exported chats from start to end."""
    from contacts import whatsapp_export

    folder = workspace / "sources" / "whatsapp" / "exports"
    folder.mkdir(parents=True)
    one = folder / "a.txt"
    one.write_text("10/03/2024 10:00 - Dono Exemplo: Oi\n10/03/2024 10:01 - Ana Exemplo: Olá\n")
    reads = []
    parse = whatsapp_export.parse
    monkeypatch.setattr(whatsapp_export, "parse", lambda path, **kw: reads.append(path.name) or parse(path, **kw))

    def seen():
        disk = intake._inspect_source_disk("whatsapp")
        return disk["problem"], disk["extra"]["whatsapp_files"]["exports"], sorted(disk["extra"]["whatsapp_candidates"])

    unsure = ("whatsapp_who_is_me", 1, ["Ana Exemplo", "Dono Exemplo"])
    assert seen() == seen() == unsure and reads == ["a.txt"]
    (folder / "b.txt").write_text("11/03/2024 10:00 - Dono Exemplo: Oi\n11/03/2024 10:01 - Beto Exemplo: Olá\n")
    assert seen() == seen() == (None, 2, []) and reads == ["a.txt", "a.txt", "b.txt"]   # in both: the owner
    (folder / "b.txt").write_text("not a chat")
    assert seen()[0] == "corrupt_file"
    (folder / "b.txt").unlink()
    assert seen() == unsure
