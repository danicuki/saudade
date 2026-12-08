"""More than one Gmail account: each account's Takeout goes in sources/gmail-<conta>/, is
extracted beside all-mail.mbox and indexed with it. A message both accounts hold is one
message, with the labels of both copies. Every address is made up."""

import sqlite3
import zipfile

import pytest

from contacts import db, extract, ingest
from test_mail_i18n import _InlinePool


def message(gm: int, labels: str, sender: str, to: str, msgid: str, subject: str) -> bytes:
    return (f"From {gm}@xxx Thu Dec 02 15:01:35 +0000 2021\nX-Gmail-Labels: {labels}\n"
            f"Date: Mon, 05 Mar 2018 10:30:00 +0100\nMessage-ID: <{msgid}>\nFrom: {sender}\nTo: {to}\n"
            f"Subject: {subject}\n\nTexto de exemplo.\n\n").encode()


@pytest.fixture()
def place(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path / "data")
    monkeypatch.setattr(db, "DB", tmp_path / "data" / "contacts.db")
    takeout = tmp_path / "data" / "takeout"
    takeout.mkdir(parents=True)
    for module in (ingest, extract):
        monkeypatch.setattr(module, "MBOX", takeout / "all-mail.mbox")
    monkeypatch.setattr(extract, "TAKEOUT", takeout)
    monkeypatch.setattr(extract, "SOURCES", tmp_path / "sources")
    monkeypatch.setattr(ingest.mp, "Pool", _InlinePool)
    return tmp_path


def test_a_second_account_is_extracted_and_indexed_once_per_message(place):
    takeout = place / "data" / "takeout"
    (takeout / "all-mail.mbox").write_bytes(
        message(1638457295838578591, "Inbox", "Ana <ana@mail.example>", "dono@mail.example", "a1@x", "primeira")
        + message(1638457295838578592, "Sent", "Dono <dono@mail.example>", "dono@antiga.example", "a2@x", "entre contas"))
    folder = place / "sources" / "gmail-antiga"
    folder.mkdir(parents=True)
    with zipfile.ZipFile(folder / "takeout-antiga.zip", "w") as z:
        z.writestr("Takeout/E-mail/Todos os e-mails.mbox",
                   message(1700000000000000001, "Caixa de entrada", "Dono <dono@mail.example>", "dono@antiga.example",
                           "a2@x", "entre contas")
                   + message(1700000000000000002, "Enviados", "Dono <dono@antiga.example>", "Beto <beto@mail.example>",
                             "b1@x", "da conta antiga"))
        z.writestr("__MACOSX/Takeout/E-mail/._Todos os e-mails.mbox", b"metadados do Mac")
    extract.extract()
    assert (takeout / "gmail-antiga.mbox").exists()
    assert ingest.mboxes() == [takeout / "all-mail.mbox", takeout / "gmail-antiga.mbox"]

    ingest.ingest(workers=1)
    con = sqlite3.connect(db.DB)
    try:
        rows = {s: f for s, f in con.execute("SELECT subject, mbox_file FROM messages")}
        assert rows == {"primeira": None, "entre contas": None, "da conta antiga": "gmail-antiga.mbox"}
        labels = {r[0] for r in con.execute(
            "SELECT l.label FROM message_labels l JOIN messages m ON m.id = l.message_id WHERE m.subject = 'entre contas'")}
        assert labels == {"Sent", "Caixa de entrada"}
        assert db.get_meta(con, "ingested_messages") == "3"
        assert con.execute("SELECT COUNT(*) FROM sqlite_stat1 WHERE tbl = 'message_addresses'").fetchone()[0]
    finally:
        con.close()


def test_a_cut_download_is_said_plainly(place):
    folder = place / "sources" / "gmail-antiga"
    folder.mkdir(parents=True)
    (folder / "takeout.zip").write_bytes(b"PK\x03\x04 incompleto")
    (place / "data" / "takeout" / "all-mail.mbox").write_bytes(b"")
    with pytest.raises(SystemExit, match="não é um zip completo"):
        extract.extract()
