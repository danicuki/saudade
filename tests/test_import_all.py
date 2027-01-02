"""`contacts import`: one bad source neither stops the others nor gets stamped as imported.
Synthetic files only, in a temporary folder."""

import base64
import json
import os
import sqlite3
import zipfile

import pytest

from contacts import db, paths, sources, sources_facebook as fb, sources_icq as icq, sources_instagram as ig
from contacts import sources_twitter as tw

VCARD = "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ana Souza\r\nN:Souza;Ana;;;\r\nTEL;TYPE=CELL:+55 11 98765-4321\r\nEND:VCARD\r\n"
OLD = 1_000_000_000


def telegram(chat: dict) -> dict:
    return {"personal_information": {"user_id": 1}, "contacts": {"list": []}, "chats": {"list": [chat]}}


GOOD_CHAT = {"id": 10, "name": "Ana Souza", "type": "personal_chat", "messages": [
    {"id": 1, "type": "message", "date_unixtime": "1700000100", "from_id": 10, "text": "Oi!"},
    {"id": 2, "type": "message", "date_unixtime": "1700000200", "from_id": 1, "text": "Oi, Ana"}]}
BROKEN_CHAT = {"name": "Ana Souza", "type": "personal_chat", "messages": [  # no id: the export is damaged
    {"id": 1, "type": "message", "date_unixtime": "1700000100", "from_id": 10, "text": "Oi!"}]}


def twitter_zip(path) -> None:
    files = {"account": [{"account": {"accountId": "100"}}], "direct-messages": [{"dmConversation": {
        "conversationId": "100-201", "messages": [
            {"messageCreate": {"id": "1", "createdAt": "2015-01-01T10:00:00.000Z", "senderId": "201",
                               "recipientId": "100", "text": "Oi!"}},
            {"messageCreate": {"id": "2", "createdAt": "2015-01-01T11:00:00.000Z", "senderId": "100",
                               "recipientId": "201", "text": "Tudo bem?"}}]}}]}
    with zipfile.ZipFile(path, "w") as z:
        for name, rows in files.items():
            z.writestr(f"data/{name}.js", f"window.YTD.{name}.part0 = " + json.dumps(rows))


@pytest.fixture
def root(tmp_path, monkeypatch):
    src = tmp_path / "sources"
    for module in (sources, fb, icq, ig, tw):
        monkeypatch.setattr(module, "SOURCES", src)
    monkeypatch.setattr(paths, "CONFIG", tmp_path / "data" / "config.json")
    monkeypatch.setattr(db, "DATA", tmp_path / "data")
    monkeypatch.setattr(db, "SOURCES", src)
    monkeypatch.setattr(db, "DB", tmp_path / "data" / "contacts.db")
    for folder in ("contacts", "telegram", "twitter"):
        (src / folder).mkdir(parents=True)
    (src / "contacts" / "agenda.vcf").write_text(VCARD)
    (src / "telegram" / "result.json").write_text(json.dumps(telegram(GOOD_CHAT)))
    twitter_zip(src / "twitter" / "twitter-2026-11-22.zip")
    return src


def stamps() -> dict:
    con = sqlite3.connect(db.DB)
    try:
        return {k.split(":", 1)[1]: int(v) for k, v in con.execute("SELECT key, value FROM meta WHERE key LIKE 'imported_at:%'")}
    finally:
        con.close()


def count(sql: str) -> int:
    con = sqlite3.connect(db.DB)
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


def test_only_rebuilt_sources_are_stamped(root):
    sources.import_all()
    # Signal, WhatsApp, LinkedIn and Facebook have no files: nothing was imported, nothing is stamped.
    assert set(stamps()) == {"agenda", "telegram", "twitter"}
    assert count("SELECT COUNT(*) FROM cards WHERE origin = 'agenda'") == 1  # the address book is committed too


def test_a_bad_source_keeps_its_rows_and_the_others_still_run(root, capsys):
    sources.import_all()
    con = sqlite3.connect(db.DB)
    con.execute("UPDATE meta SET value = ? WHERE key LIKE 'imported_at:%'", (OLD,))
    con.commit()
    con.close()
    telegram_rows = count("SELECT COUNT(*) FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
                          " WHERE t.source = 'telegram'")
    assert telegram_rows == 2

    (root / "telegram" / "result.json").write_text(json.dumps(telegram(BROKEN_CHAT)))   # fails halfway
    (root / "twitter" / "twitter-2026-11-22.zip").write_bytes(b"PK\x03\x04 still downloading")
    (root / "facebook").mkdir()
    (root / "facebook" / "facebook-eu.zip").write_bytes(b"PK\x03\x04 still copying")
    with pytest.raises(SystemExit) as exit_:
        sources.import_all()
    assert "telegram" in str(exit_.value)
    out = capsys.readouterr().out
    assert "Telegram: falhou (KeyError)" in out
    assert "Facebook: um zip não abre" in out and "Twitter: o zip não abre" in out  # still ran after Telegram
    after = stamps()
    assert after["agenda"] > OLD  # rebuilt: stamped today
    assert after["telegram"] == after["twitter"] == OLD  # kept the old rows: the date stays
    assert "facebook" not in after
    assert count("SELECT COUNT(*) FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
                 " WHERE t.source = 'telegram'") == telegram_rows
    assert count("SELECT COUNT(*) FROM chat_threads WHERE source = 'twitter'") == 1


def test_a_second_import_with_the_same_photos_still_commits_what_follows(root):
    """Photos that did not change left the transaction open: the search index built next was
    thrown away when the connection closed."""
    from contacts import photos, text_index

    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00photo\xff\xd9"
    photo = f"PHOTO;ENCODING=b;TYPE=JPEG:{base64.b64encode(jpeg).decode()}\r\nEND:VCARD"
    (root / "contacts" / "agenda.vcf").write_text(VCARD.replace("END:VCARD", photo))
    sources.import_all()
    (root / "telegram" / "result.json").write_text(json.dumps(telegram(
        {**GOOD_CHAT, "messages": [*GOOD_CHAT["messages"], {"id": 3, "type": "message", "date_unixtime": "1700000300",
                                                          "from_id": 10, "text": "jabuticaba"}]})))
    sources.import_all()
    con = db.connect()
    try:
        assert photos.build(con, quiet=True)["total"] == 1 and not con.in_transaction
        if text_index.supported():
            assert con.execute("SELECT COUNT(*) FROM text_index_dirty").fetchone()[0] == 0
            assert con.execute("SELECT COUNT(*) FROM chat_text_fts WHERE chat_text_fts MATCH 'jabuticaba'").fetchone()[0] == 1
    finally:
        con.close()


def rows_of(source: str) -> list:
    con = sqlite3.connect(db.DB)
    try:
        return con.execute("SELECT t.ext_id, m.ts, m.from_me, m.kind, m.text, cm.sha256 FROM chat_messages m"
                           " JOIN chat_threads t ON t.id = m.thread_id LEFT JOIN chat_media cm ON cm.message_id = m.id"
                           " WHERE t.source = ? ORDER BY m.id", (source,)).fetchall()
    finally:
        con.close()


def test_a_source_is_read_again_only_when_something_it_is_made_from_changed(root, capsys, monkeypatch):
    clip = b"OggS" + b"\x01" * 60
    (root / "telegram" / "voz.ogg").write_bytes(clip)
    (root / "telegram" / "result.json").write_text(json.dumps(telegram({**GOOD_CHAT, "messages": [
        *GOOD_CHAT["messages"], {"id": 3, "type": "message", "date_unixtime": "1700000300", "from_id": 10, "text": "",
                                 "media_type": "voice_message", "file": "voz.ogg", "duration_seconds": 3}]})))
    sources.import_all()
    said = rows_of("telegram")
    assert len(said) == 3 and said[2][-1]
    con = sqlite3.connect(db.DB)
    con.execute("UPDATE meta SET value = ? WHERE key LIKE 'imported_at:%'", (OLD,))
    con.commit()
    con.close()

    def again(**how) -> bool:
        """Import once more: was Telegram read again? What the rows say stays the same either way."""
        capsys.readouterr()
        sources.import_all(**how)
        assert rows_of("telegram") == said
        out = capsys.readouterr().out
        assert ("Telegram: nada mudou" in out) != ("Telegram: 0 contatos" in out)
        return "Telegram: 0 contatos" in out

    assert not again()
    assert min(stamps().values()) > OLD          # still said to be as new as its files
    assert again(force=True) and not again()
    os.utime(root / "telegram" / "result.json", (OLD, OLD))         # a file with another date
    assert again() and not again()
    paths.CONFIG.parent.mkdir(exist_ok=True)
    paths.CONFIG.write_text(json.dumps({"default_region": "PT"}))   # a setting
    assert again() and not again()
    from contacts import voice
    kept = voice.path(said[2][-1], "ogg", sources_dir=root)
    kept.unlink()                                                   # an audio file that got lost comes back
    assert again() and kept.is_file() and not again()
    con = db.connect()
    sources.import_telegram(con)                                    # read outside `import_all`: no mark to trust
    con.close()
    assert again() and not again()
    monkeypatch.setattr(sources, "_code_mark", lambda: b"another version")
    assert again() and not again()


def test_an_audio_file_that_could_not_be_kept_is_tried_again(root, monkeypatch):
    from contacts import voice

    (root / "telegram" / "voz.ogg").write_bytes(b"OggS" + b"\x01" * 60)
    (root / "telegram" / "result.json").write_text(json.dumps(telegram({**GOOD_CHAT, "messages": [
        {"id": 3, "type": "message", "date_unixtime": "1700000300", "from_id": 10, "text": "",
         "media_type": "voice_message", "file": "voz.ogg", "duration_seconds": 3}]})))

    def full_disk(*args, **kw):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(voice, "store", full_disk)
        sources.import_all()
    assert rows_of("telegram")[0][-1] is None
    sources.import_all()
    assert rows_of("telegram")[0][-1]


def test_an_importer_that_looks_people_up_runs_again_when_they_change(root):
    """A number WhatsApp blocked is linked once any source knows it; an ICQ history is read by
    which addresses are the owner's."""
    for folder in ("whatsapp", "icq"):
        (root / folder).mkdir()
        (root / folder / "any").write_bytes(b"x")
    con = db.connect()
    try:
        con.execute("CREATE TABLE IF NOT EXISTS me (email TEXT PRIMARY KEY, source TEXT, n_sent INTEGER, confirmed INTEGER)")
        before = {o: sources._inputs_mark(con, o) for o in ("whatsapp", "icq", "telegram")}
        db.identity_id(con, "phone", "+5511900000001")
        con.execute("INSERT INTO me(email, source, n_sent, confirmed) VALUES ('dono@exemplo.example', 'seed', 0, 1)")
        after = {o: sources._inputs_mark(con, o) for o in before}
    finally:
        con.close()
    assert before["whatsapp"] != after["whatsapp"] and before["icq"] != after["icq"]
    assert before["telegram"] == after["telegram"]


def test_standalone_commands_stamp_their_source(root):
    import argparse

    con = db.connect()
    con.close()
    tw.run(argparse.Namespace(cmd="twitter"))
    assert set(stamps()) == {"twitter"}


def age(path, days: float):
    """Set a file's modification time `days` ago, as if downloaded then."""
    import os
    import time

    when = time.time() - days * 86400
    os.utime(path, (when, when))
    return path


def linkedin_zip(path, slug: str):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Connections.csv", "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
                                      f"Ana,Souza,https://www.linkedin.com/in/{slug},,Acme,CTO,01 Mar 2015\n")
    return path


def test_linkedin_reads_the_newest_download_by_date_not_by_name(root, capsys):
    """Export names put the month first and start with Basic_ or Complete_: an older Complete
    zip sorts after a newer Basic one. The newest file on disk wins, and its name is shown."""
    (root / "linkedin").mkdir()
    age(linkedin_zip(root / "linkedin" / "Complete_LinkedInDataExport_12-01-2025.zip", "antigo"), 300)
    linkedin_zip(root / "linkedin" / "Basic_LinkedInDataExport_11-20-2026.zip", "novo")
    con = db.connect()
    assert sources.import_linkedin(con) is True
    assert [v for (v,) in con.execute("SELECT value FROM identities WHERE kind = 'linkedin'")] == ["novo"]
    assert con.execute("SELECT DISTINCT source FROM cards WHERE origin = 'linkedin'").fetchall() == [
        ("Basic_LinkedInDataExport_11-20-2026.zip",)]
    con.close()
    assert "lido só o mais recente, Basic_LinkedInDataExport_11-20-2026.zip" in capsys.readouterr().out


def test_several_vcf_files_are_merged_with_a_warning(root, capsys):
    con = db.connect()
    sources.import_agenda(con)
    assert "aviso" not in capsys.readouterr().out
    (root / "contacts" / "agenda-antiga.vcf").write_text(VCARD.replace("Ana Souza", "Beto Lima"))
    sources.import_agenda(con)
    out = capsys.readouterr().out
    assert "2 arquivos .vcf" in out and "remova a exportação antiga" in out
    assert con.execute("SELECT COUNT(*) FROM cards WHERE origin = 'agenda'").fetchone()[0] == 2
    con.close()


@pytest.mark.skipif(os.name == "nt", reason="permission bits are a Unix notion; Windows keeps a profile private by its own rules")
def test_private_folders_and_files_are_owner_only(root, tmp_path):
    """Another login on the machine must not read the data: folders 0700, new files 0600."""
    import os

    data = tmp_path / "data"
    data.mkdir()
    for folder in (data, root):
        folder.chmod(0o755)
    con = db.connect()
    con.close()
    assert (data.stat().st_mode & 0o777) == (root.stat().st_mode & 0o777) == 0o700
    assert (db.DB.stat().st_mode & 0o777) == 0o600   # contacts sets umask 077 on import
    previous = os.umask(0o077)
    os.umask(previous)
    assert previous == 0o077


def test_the_import_command_reads_everything_again_when_asked(monkeypatch):
    from contacts import accents, cli

    asked = []
    monkeypatch.setattr(sources, "import_all", lambda force=False: asked.append(force))
    monkeypatch.setattr(accents, "report", lambda **_: None)
    cli.main(["import"])
    cli.main(["import", "--force"])
    assert asked == [False, True]
