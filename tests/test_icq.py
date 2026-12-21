"""ICQ 99a-2003a databases: a synthetic `<uin>.idx` + `<uin>.dat` pair built byte by byte,
with invented people and numbers only."""

import sqlite3
import struct
import zipfile

from contacts import db, sources, sources_icq as icq

TAIL = icq._TAIL
OWNER, QUITERIA, STRANGER, THIRD, ZEBEDEU = 100001, 200002, 300003, 400004, 500005
T0 = 1_020_000_000                                     # May 2002


def _text(raw: bytes) -> bytes:
    return struct.pack("<H", len(raw) + 1) + raw + b"\0"


def message(uin: int, ts: int, sent: int, text: str = "", *, sub: int = 1, long: bool = False,
            utf8: bool = True) -> bytes:
    ansi = text.encode("cp1252")
    body = struct.pack("<HIHI", 545, 1, sub, uin) + _text(ansi) + struct.pack("<iiHI", 0, sent, 545, ts)
    if long:
        rich = rb"{\rtf1\ansi\ansicpg1252\deff0 " + ansi + b"}"
        body += bytes(19) + _text(rich) + _text(text.encode("utf-8") if utf8 else b"")
        signature = icq.LONG_MESSAGE
    else:
        body += bytes(27)
        signature = bytes([0xE0]) + TAIL
    return struct.pack("<ii", 0, 7) + signature + body


def prop(name: str, kind: int, value) -> bytes:
    head = _text(name.encode()) + bytes([kind])
    if kind == 0x69:
        return head + struct.pack("<i", value)
    if kind == 0x67:
        return head + struct.pack("<h", value)
    if kind == 0x6B:
        return head + _text(value.encode("cp1252"))
    if kind == 0x6D and value is None:                 # a list of one property block
        return head + struct.pack("<IBHI", 1, 0x6E, 545, 1) + prop("Ignored", 0x69, 1)
    if kind == 0x6D:                                   # a list of strings
        return head + struct.pack("<IB", len(value), 0x6B) + b"".join(_text(v.encode()) for v in value)
    raise ValueError(kind)


def details(first: int, uin: int, given: str, family: str, email: str = "", *, padding: str = "",
            nickname: str | None = None, handle: str | None = None, company: str = "", more: tuple = ()) -> bytes:
    """A contact entry. ICQ fills the owner's name for a contact (MyDefinedHandle) with their
    nickname until the owner renames them."""
    nickname = given.lower() if nickname is None else nickname
    props = [prop("UIN", 0x69, uin), prop("FirstName", 0x6B, given), prop("LastName", 0x6B, family),
             prop("NickName", 0x6B, nickname), prop("MyDefinedHandle", 0x6B, nickname if handle is None else handle),
             prop("PrimaryEmail", 0x6B, email), prop("MoreEmails", 0x6D, list(more)), prop("WorkCompany", 0x6B, company),
             prop("BirthYear", 0x67, 1980), prop("Groups", 0x6D, None), prop("About", 0x6B, padding)]
    body = struct.pack("<H", 545) + b"RESU" + struct.pack("<IIHIH", 2, 0, 545, 0, 545)  # 2002a on: one more field
    body += struct.pack("<IHI", 1, 545, len(props)) + b"".join(props) + struct.pack("<HI", 545, T0)
    return struct.pack("<ii", -1 if first == 0xE4 else 1, 1005) + bytes([first]) + TAIL + body


def database(entries: list[bytes], *, cross_page_at: int | None = None) -> tuple[bytes, bytes]:
    """An .idx and a .dat holding `entries` in order. With `cross_page_at`, that entry starts
    in the last slot of the first page, so it runs across the second page's header."""
    stream, starts = bytearray(), []
    for n, body in enumerate(entries):
        entry = struct.pack("<I", len(body)) + body
        if n == cross_page_at:
            stream += bytes(64000 - 64 - len(stream))
        starts.append(len(stream))
        stream += entry + bytes(-len(entry) % 64)
    page_header = lambda following: struct.pack("<5ii", 201, 0, 0, 0, 0, following) + bytes(205 - 24)  # noqa: E731
    dat = bytearray(struct.pack("<ii", 4, 8))
    pages = max(1, -(-len(stream) // 64000))
    for p in range(pages):
        dat += page_header(-1 if p == pages - 1 else 8 + (p + 1) * icq.DAT_PAGE)
        dat += stream[p * 64000:(p + 1) * 64000].ljust(64000, b"\0")
    physical = lambda logical: 8 + (logical // 64000) * icq.DAT_PAGE + 205 + logical % 64000  # noqa: E731
    idx = bytearray(struct.pack("<5i", 4, 20, 8, 20, 19)) + page_header(-1)
    for n, start in enumerate(starts):
        idx += struct.pack("<5i", -2, 2000 + n, -1, -1, physical(start))
    idx += struct.pack("<5i", 0, 0, -1, -1, -1) * 3        # free slots
    return bytes(idx), bytes(dat)


def write(folder, number: int, entries: list[bytes], **kw) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    idx, dat = database(entries, **kw)
    (folder / f"{number}.idx").write_bytes(idx)
    (folder / f"{number}.dat").write_bytes(dat)


def test_reads_entries_across_pages_both_encodings_links_and_drops_notices_and_stray_dates():
    chat = [message(QUITERIA, T0 + 60 * n, n % 2, f"oi {n}") for n in range(20)]
    idx, dat = database([
        details(0xE4, OWNER, "Eu", "Mesmo", "eu@acme.example"),
        details(0xE5, QUITERIA, "Quitéria", "Farfalla", "quiteria@acme.example", padding="x" * 300),
        message(QUITERIA, T0 + 5000, 1, "Olá, você está aí?", long=True),
        message(QUITERIA, T0 + 5100, 0, "Sim, já é tarde", long=True, utf8=False),
        message(QUITERIA, T0 + 5200, 0, "veja isto\xfehttp://acme.example/", sub=icq.URL),
        message(QUITERIA, T0 + 5300, 0, sub=12),           # "you were added": a notice, not a message
        message(QUITERIA, 1_900_000_000, 0, "data estragada"),   # 2030, years from the rest
        *chat,
    ], cross_page_at=1)
    assert len(dat) > icq.DAT_PAGE                         # the contact did run across a page header
    d = icq.read_database(idx, dat, now=2_000_000_000)
    assert (d.account, d.email) == (OWNER, "eu@acme.example")
    assert d.contacts[QUITERIA] == {"given": "Quitéria", "family": "Farfalla", "nickname": "quitéria",
                                    "handle": "quitéria", "org": None, "emails": ["quiteria@acme.example"],
                                    "city": None}
    texts = [m.text for m in d.messages if m.ts >= T0 + 5000]
    assert texts == ["Olá, você está aí?", "Sim, já é tarde", "veja isto http://acme.example/"]
    assert [m.from_me for m in d.messages][-3:] == [1, 0, 1]
    assert len(d.messages) == 23


def test_import_keeps_each_message_once_and_takes_only_the_owners_talks_from_other_peoples_copies(tmp_path, monkeypatch):
    root = tmp_path / "icq"
    talk = [message(QUITERIA, T0 + 10, 1, "oi, Quitéria"), message(QUITERIA, T0 + 20, 0, "oi!"),
            message(STRANGER, T0 + 30, 0, "quem é?")]
    write(root / "2002a", OWNER, [details(0xE4, OWNER, "Eu", "Mesmo", "eu@acme.example"),
                                  details(0xE5, QUITERIA, "Quitéria", "Farfalla", "quiteria@acme.example"), *talk])
    # A later copy repeats two messages and adds one; it is inside a zip.
    idx, dat = database([details(0xE4, OWNER, "Eu", "Mesmo", "eu@acme.example"),
                         details(0xE5, QUITERIA, "Quitéria", "Farfalla", "quiteria@acme.example"),
                         *talk[:2], message(QUITERIA, T0 + 40, 0, "até amanhã")])
    with zipfile.ZipFile(root / "Icq.zip", "w") as z:
        z.writestr(f"Icq/2003a/{OWNER}.idx", idx)
        z.writestr(f"Icq/2003a/{OWNER}.dat", dat)
        z.writestr(f"__MACOSX/Icq/2003a/._{OWNER}.idx", b"junk")
    # Quitéria's own database, renamed to the owner's number to open it: her side of the talk
    # (her clock ten minutes off), one older message only she kept, and her talks with others.
    write(root / "2002a_x", OWNER, [
        details(0xE4, OWNER, "Quitéria", "Farfalla"),
        details(0xE5, THIRD, "Terceiro", "Alheio", "terceiro@acme.example"),
        message(OWNER, T0 + 610, 0, "oi, Quitéria"), message(OWNER, T0 + 620, 1, "oi!"),
        message(OWNER, T0 + 650, 1, "oi!"), message(OWNER, T0 + 660, 0, "oi, Quitéria"),
        message(OWNER, T0 + 670, 1, "oi!"), message(OWNER, T0 + 680, 0, "oi, Quitéria"),
        message(OWNER, T0 - 86400, 1, "lembra de ontem?"),
        message(THIRD, T0 + 700, 1, "segredo dela"),
    ])
    # Zebedeu's database under his own number: only his talk with the owner comes in.
    write(root / "zeb", ZEBEDEU, [details(0xE4, ZEBEDEU, "Zebedeu", "Ventosa", "zebedeu@acme.example"),
                                  message(OWNER, T0 + 900, 1, "e aí?"), message(THIRD, T0 + 950, 1, "outro assunto")])
    monkeypatch.setattr(icq, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    assert icq.import_icq(con) is True
    assert icq.import_icq(con) is True                     # idempotent
    rows = con.execute("SELECT t.ext_id, m.ts, m.from_me, m.text FROM chat_messages m"
                       " JOIN chat_threads t ON t.id = m.thread_id WHERE t.source = 'icq' ORDER BY t.ext_id, m.ts").fetchall()
    assert rows == [
        (str(QUITERIA), T0 - 86400, 0, "lembra de ontem?"),   # only in her copy: seen from the owner's side
        (str(QUITERIA), T0 + 10, 1, "oi, Quitéria"), (str(QUITERIA), T0 + 20, 0, "oi!"),
        (str(QUITERIA), T0 + 40, 0, "até amanhã"),
        (str(STRANGER), T0 + 30, 0, "quem é?"),
        (str(ZEBEDEU), T0 + 900, 0, "e aí?"),
    ]
    cards = con.execute(
        "SELECT c.source, c.name, group_concat(i.kind || ':' || i.value, ' ') FROM cards c"
        " JOIN card_identities ci ON ci.card_id = c.id JOIN identities i ON i.id = ci.identity_id"
        " WHERE c.origin = 'icq' GROUP BY c.id ORDER BY c.id").fetchall()
    assert cards == [("contacts", "Quitéria Farfalla", f"icq:{QUITERIA} email:quiteria@acme.example"),
                     ("chats", None, f"icq:{STRANGER}"), ("chats", None, f"icq:{ZEBEDEU}")]
    assert not con.execute("SELECT 1 FROM identities WHERE value IN (?, 'terceiro@acme.example')",
                           (str(THIRD),)).fetchone()   # other people's contacts stay out
    assert db.get_meta(con, "imported_at:icq")


def test_the_name_the_owner_gave_a_contact_their_company_and_other_addresses_come_in(tmp_path, monkeypatch):
    """The owner renamed one contact with a full name (they wrote only a nickname) and another
    with a pet name; one listed more addresses, and a later copy knows one address more."""
    write(tmp_path / "icq" / "2002a", OWNER, [
        details(0xE4, OWNER, "Eu", "Mesmo", "eu@acme.example"),
        details(0xE5, ZEBEDEU, "", "", "zeb@acme.example", nickname="zeb", handle="Zebedeu Ventosa",
                company="Acme Ltda", more=("zeb@acme.example", "zebedeu@velho.example", "não é e-mail")),
        details(0xE5, QUITERIA, "Quitéria", "Farfalla", handle="Quica"),
        message(ZEBEDEU, T0, 0, "oi"),
    ])
    write(tmp_path / "icq" / "2003a", OWNER, [
        details(0xE4, OWNER, "Eu", "Mesmo", "eu@acme.example"),
        details(0xE5, ZEBEDEU, "", "", "zebedeu@novo.example", nickname="zeb", handle="Zebedeu Ventosa"),
        message(ZEBEDEU, T0 + 10, 1, "tudo bem?"),
    ])
    monkeypatch.setattr(icq, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    assert icq.import_icq(con) is True
    cards = con.execute(
        "SELECT c.name, c.nickname, c.org, group_concat(i.value, ' ') FROM cards c"
        " JOIN card_identities ci ON ci.card_id = c.id JOIN identities i ON i.id = ci.identity_id"
        " WHERE c.origin = 'icq' GROUP BY c.id ORDER BY c.name").fetchall()
    assert cards == [
        ("Quitéria Farfalla", "Quica", None, str(QUITERIA)),
        ("Zebedeu Ventosa", "zeb", "Acme Ltda",
         f"{ZEBEDEU} zeb@acme.example zebedeu@velho.example zebedeu@novo.example"),
    ]


def test_the_card_name_is_the_fullest_and_the_nickname_says_something_else():
    names = icq._names
    assert names({"given": "Ana", "family": "Exemplo", "nickname": "aninha", "handle": "aninha"}) == ("Ana Exemplo", "aninha")
    assert names({"given": "Ana", "nickname": "aninha", "handle": "Ana da Escola"}) == ("Ana da Escola", "aninha")
    assert names({"given": "Ana", "nickname": "aninha", "handle": "Aninha"}) == ("Ana", "Aninha")
    assert names({"nickname": "aninha", "handle": "aninha"}) == ("aninha", None)
    assert names({}) == (None, None)


def test_the_owners_address_says_which_copies_are_theirs_even_when_others_are_more():
    own = icq.Database("a", OWNER, "eu@acme.example", messages=[icq.Message(QUITERIA, T0, 1, "text", "oi")])
    others = [icq.Database(str(n), ZEBEDEU, "zebedeu@acme.example") for n in range(3)]
    assert icq.whose([own, *others], {"eu@acme.example"}, set()) == {OWNER}
    assert icq.whose([own, *others], set(), set()) == {ZEBEDEU}          # no address: most copies win
    assert icq.whose([own, *others], set(), {OWNER}) == {OWNER}          # the owner's word


def test_import_all_runs_the_icq_importer(tmp_path, monkeypatch):
    assert "icq" in sources.SOURCE_NAMES
    monkeypatch.setattr(icq, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    assert icq.import_icq(con) is None                     # nothing there: nothing touched


def test_icq_has_its_place_and_colour_in_every_timeline():
    """The person's timeline stacks channels in one order on both sides, ICQ with its own colour."""
    import re
    from pathlib import Path

    from contacts import dossier
    from contacts.web import basic

    static = Path(basic.__file__).parent / "static"
    order = re.findall(r'"(\w+)"', re.search(r"CHANNEL_ORDER = \[(.*?)\]", (static / "charts.js").read_text()).group(1))
    assert order == list(basic.TIMELINE_KEYS) == [*dossier.CHANNELS, "calls"]
    css = (static / "styles.css").read_text()
    assert all(rule in css for rule in ("--c-icq:", ".seg-icq", ".k-icq"))
