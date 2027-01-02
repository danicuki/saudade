"""Parsing tests on synthetic messages only. No real mail is ever used here."""

from contacts.mbox import decode_words, parse_addresses, parse_message, scan_boundaries
from contacts.text import html_to_text, json_lines, smart_decode, strip_quotes

SEP = b"From 1638457295838578593@xxx Thu Dec 02 15:01:35 +0000 2021\n"


def msg(headers: bytes, body: bytes = b"oi\n") -> bytes:
    return SEP + headers.strip(b"\n") + b"\n\n" + body


def test_scan_ignores_non_gmail_from_lines():
    a = msg(b"Subject: a", b"texto\n\nFrom here on it is body text\n")
    b = msg(b"Subject: b")
    offsets, ignored = scan_boundaries(a + b"\n" + b)
    assert offsets == [0, len(a) + 1]
    assert ignored == 1


def test_basic_fields():
    raw = msg(
        b"X-GM-THRID: 123\n"
        b"X-Gmail-Labels: Sent,Opened\n"
        b"Message-ID: <abc@mail.example>\n"
        b"In-Reply-To: <prev@mail.example>\n"
        b"Date: Mon, 05 Mar 2001 10:30:00 +0100\n"
        b'From: "Ana Souza" <Ana@Example.com>\n'
        b"To: Beto <beto@example.org>, carla@example.net\n"
        b"Cc: beto@example.org\n"
        b"Subject: =?iso-8859-1?Q?Not=EDcias_da_It=E1lia?=\n"
    )
    r = parse_message(raw)
    assert r["gm_msgid"] == "1638457295838578593"
    assert r["gm_thrid"] == "123"
    assert r["labels"] == ["Sent", "Opened"]
    assert r["message_id"] == "abc@mail.example"
    assert r["in_reply_to"] == "prev@mail.example"
    assert r["tz_min"] == 60
    assert r["ts"] == 983784600
    assert r["subject"] == "Notícias da Itália"
    assert ("from", "Ana Souza", "ana@example.com") in r["addrs"]
    assert ("to", "Beto", "beto@example.org") in r["addrs"]
    assert ("to", "", "carla@example.net") in r["addrs"]
    assert ("cc", "", "beto@example.org") in r["addrs"]
    assert r["body"] == "oi"


def test_raw_8bit_headers_from_the_nineties():
    raw = msg("From: João Araújo <joao@example.com>\nSubject: Olá, amanhã".encode("latin-1"))
    r = parse_message(raw)
    assert r["subject"] == "Olá, amanhã"
    assert r["addrs"] == [("from", "João Araújo", "joao@example.com")]


def test_bad_date_falls_back_to_gmail_internal_date():
    r = parse_message(msg(b"Date: not a date\nSubject: x"))
    assert r["ts"] == 1638457295
    assert r["tz_min"] is None


def test_encoded_name_with_comma_stays_one_address():
    pairs = parse_addresses(["=?utf-8?q?Souza=2C_Ana?= <ana@example.com>, x@example.com"])
    assert pairs == [("Souza, Ana", "ana@example.com"), ("", "x@example.com")]


def test_garbage_addresses_are_dropped():
    assert parse_addresses(["undisclosed-recipients:;", "not an address", "a@b"]) == []


def test_decode_words_mixed():
    assert decode_words("Re: =?utf-8?b?w6FndWE=?= fria") == "Re: água fria"


def test_half_an_emoji_in_a_header_or_body_never_reaches_the_database():
    """Broken mailers leave half of an emoji (a lone surrogate). SQLite refuses such a text, and
    one message of theirs used to stop the whole `contacts ingest`."""
    subject = parse_message(msg(b"Subject: =?utf-8?q?oi?= \\ud83d tudo\nFrom: =?utf-7?q?Ana_+2D0-?= <ana@um.example>"))
    assert subject["subject"] == "oi \ufffd tudo" and subject["addrs"] == [("from", "Ana \ufffd", "ana@um.example")]
    body = parse_message(msg(b"Content-Type: text/plain; charset=utf-7", b"+2D0- oi\n"))["body"]
    assert body == "\ufffd oi"
    assert decode_words("=?utf-8?q?oi?= \\ud83d\\ude00") == "oi \U0001f600"   # both halves: the emoji


def test_a_huge_part_cut_inside_a_letter_still_reads_as_utf8():
    from contacts.mbox import MAX_PART_BYTES

    for lead in ("", "a"):
        raw = msg(b"Content-Type: text/plain; charset=utf-8\nContent-Transfer-Encoding: 8bit",
                  (lead + "é" * (MAX_PART_BYTES // 2 + 10)).encode())
        assert parse_message(raw)["body"][:5] == (lead + "ééééé")[:5]


def test_json_lines_keeps_odd_line_marks_and_mends_cut_emojis(tmp_path):
    path = tmp_path / "x.jsonl"
    assert json_lines(path) == []
    path.write_bytes('{"text": "um\u2028dois"}\r\n{"text": "fim \\ud83d", "l": ["\\ud83d\\ude00"]}\n[1]\n{"text": "cor'.encode()
                     + b"\xc3")
    assert json_lines(path) == [{"text": "um\u2028dois"}, {"text": "fim \ufffd", "l": ["\U0001f600"]}]


def test_smart_decode_wrong_declared_charset():
    assert smart_decode("ação".encode("latin-1"), "utf-8") == "ação"
    assert smart_decode("ação".encode("utf-8"), "us-ascii") == "ação"
    assert smart_decode("ação".encode("utf-8"), "x-unknown") == "ação"


def test_multipart_prefers_plain_and_lists_attachments():
    body = (
        b"--XX\nContent-Type: text/plain; charset=utf-8\n\nOl\xc3\xa1 mundo\n"
        b"--XX\nContent-Type: text/html\n\n<p>Ol&aacute; <b>mundo</b></p>\n"
        b'--XX\nContent-Type: image/jpeg\nContent-Disposition: attachment; filename="foto.jpg"\n'
        b"Content-Transfer-Encoding: base64\n\nAAAAAAAA\n--XX--\n"
    )
    r = parse_message(msg(b"Content-Type: multipart/mixed; boundary=XX\nSubject: x", body))
    assert r["body"] == "Olá mundo"
    assert r["body_kind"] == "plain"
    assert r["attachments"] == [("foto.jpg", "image/jpeg", 6)]


def test_html_only_body_and_blockquote():
    html = (
        "<html><head><style>p{color:red}</style><title>t</title></head><body>"
        "<div>Oi Ana,</div><div>tudo   bem?</div>"
        '<div class="gmail_quote">Em seg, 5 de mar de 2001, Ana &lt;ana@example.com&gt; escreveu:'
        "<blockquote>linha antiga<br>outra linha</blockquote></div></body></html>"
    )
    text = html_to_text(html)
    assert text.startswith("Oi Ana,\ntudo bem?")
    assert "> linha antiga\n> outra linha" in text
    assert "color" not in text
    assert strip_quotes(text) == "Oi Ana,\ntudo bem?"


def test_unclosed_style_falls_back_instead_of_returning_nothing():
    html = "<style>p{}" + "<p>conteudo importante aqui</p>" * 20
    assert "conteudo importante aqui" in html_to_text(html)


def test_strip_quotes_variants():
    assert strip_quotes("Valeu!\n\nOn Mon, Jan 1, 2020 at 10:00 AM Ana <a@b.com> wrote:\n> oi") == "Valeu!"
    assert (
        strip_quotes("Valeu!\n\nOn Mon, Jan 1, 2020 at 10:00 AM Ana Souza <a@b.com>\nwrote:\n> oi")
        == "Valeu!"
    )
    assert strip_quotes("Grazie\n\nIl giorno 5 mar 2001, Ana ha scritto:\ntesto") == "Grazie"
    assert strip_quotes("Ok\n\n2012/3/4 Ana Souza <a@b.com>\n> oi") == "Ok"
    assert strip_quotes("Ok\n\n-----Original Message-----\nFrom: x") == "Ok"
    assert strip_quotes("Ok\n\nDe: Ana\nEnviada em: segunda\nPara: Beto\nAssunto: x\n\ntexto") == "Ok"
    assert strip_quotes("Abraço\n-- \nAna Souza\nTel 123") == "Abraço"
    assert strip_quotes("Chego já\n\nEnviado do meu iPhone") == "Chego já"
    assert strip_quotes("> antes\nresposta no meio\n> depois\nfim") == "resposta no meio\nfim"


def test_strip_quotes_keeps_ordinary_text():
    text = "Em 2001 eu morava na Itália.\nDe lá eu escrevia toda semana.\nOn the road again."
    assert strip_quotes(text) == text


def test_phone_normalization():
    from contacts.phones import normalize_phone

    assert normalize_phone("+55 (11) 98765-4321") == "+5511987654321"
    assert normalize_phone("(11) 98765-4321") == "+5511987654321"
    assert normalize_phone("011 8765-4321") == "+5511987654321"      # pre ninth-digit mobile
    assert normalize_phone("+55 11 8765-4321") == "+5511987654321"
    assert normalize_phone("5511987654321") == "+5511987654321"      # country code without plus
    assert normalize_phone("(11) 3456-7890") == "+551134567890"      # landline keeps 8 digits
    assert normalize_phone("+39 347 123 4567") == "+393471234567"
    assert normalize_phone("8765-4321") is None                      # no area code: unresolvable
    assert normalize_phone("ramal 12") is None


def test_vcard_parsing():
    from contacts.vcard import parse_vcards

    text = (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ana Souza\r\nN:Souza;Ana;;;\r\n"
        "item1.TEL:+55 11 98765-4321\r\nitem1.X-ABLABEL:_$!<Mobile>!$_\r\n"
        "TEL;TYPE=HOME:(11) 3456-7890\r\nEMAIL;TYPE=INTERNET;TYPE=WORK:Ana@Example.com\r\n"
        "ORG:Acme\\, Ltda;Vendas\r\nNOTE:linha um\\nlinha\r\n  dois\r\n"
        "ADR;TYPE=HOME:;;Rua X\\, 10;Torino;TO;10100;Italia\r\nCATEGORIES:Familia,myContacts\r\n"
        "END:VCARD\r\nBEGIN:VCARD\r\nVERSION:3.0\r\nN:Lima;Beto;;;\r\nEND:VCARD\r\n"
    )
    ana, beto = parse_vcards(text)
    assert ana["name"] == "Ana Souza" and ana["family"] == "Souza"
    assert ana["phones"] == [
        {"value": "+55 11 98765-4321", "types": ["mobile"]},
        {"value": "(11) 3456-7890", "types": ["home"]},
    ]
    assert ana["emails"] == [{"value": "Ana@Example.com", "types": ["work"]}]
    assert ana["org"] == "Acme, Ltda / Vendas"
    assert ana["note"] == "linha um\nlinha dois"
    assert ana["places"] == [{"city": "Torino", "region": "TO", "country": "Italia", "types": ["home"]}]
    assert ana["categories"] == ["Familia", "myContacts"]
    assert beto["name"] == "Beto Lima"


def test_vcard_base64_photo_padding_does_not_fuse_cards():
    """iPhone/Mac exports inline the photo in base64; its '=' padding before END:VCARD is
    not a quoted-printable soft break, so each card keeps its own phone."""
    from contacts.vcard import parse_vcards

    def card(name: str, phone: str, after_photo: str = "") -> str:
        return (f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:{name}\r\nTEL;TYPE=CELL:{phone}\r\n"
                "PHOTO;ENCODING=b;TYPE=JPEG:/9j/4AAQSkZJRgABAQAAAQABAAD\r\n"
                " 2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIs\r\n"
                f" IxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIy==\r\n{after_photo}"
                "END:VCARD\r\n")

    two = parse_vcards(card("Ana Souza", "+55 11 98765-4321") + card("Beto Lima", "+55 21 99876-5432"))
    assert [(c["name"], [p["value"] for p in c["phones"]]) for c in two] == [
        ("Ana Souza", ["+55 11 98765-4321"]), ("Beto Lima", ["+55 21 99876-5432"])]
    three = parse_vcards("".join(card(n, f"+55 11 9876-543{i}") for i, n in enumerate(("Ana", "Beto", "Caio"))))
    assert [c["name"] for c in three] == ["Ana", "Beto", "Caio"]
    # A property after the padded photo is its own line, not part of the photo.
    (caio,) = parse_vcards(card("Caio Prado", "+55 31 91111-2222", after_photo="TEL;TYPE=HOME:(31) 3333-4444\r\n"))
    assert [p["value"] for p in caio["phones"]] == ["+55 31 91111-2222", "(31) 3333-4444"]


def test_vcard_quoted_printable_soft_breaks_still_join():
    from contacts.vcard import parse_vcards

    text = ("BEGIN:VCARD\r\nVERSION:2.1\r\nN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:Ara=C3=BAjo;Jo=\r\n"
            "=C3=A3o;;;\r\nNOTE;ENCODING=QUOTED-PRINTABLE:primeira linha=0D=0A=\r\nsegunda linha\r\n"
            "TEL;CELL:+55 11 98765-4321\r\nEND:VCARD\r\n"
            "BEGIN:VCARD\r\nVERSION:2.1\r\nN:Lima;Beto;;;\r\nEND:VCARD\r\n")
    joao, beto = parse_vcards(text)
    assert (joao["given"], joao["family"], joao["name"]) == ("João", "Araújo", "João Araújo")
    assert joao["note"] == "primeira linha\r\nsegunda linha"
    assert joao["phones"] == [{"value": "+55 11 98765-4321", "types": ["cell"]}]
    assert beto["name"] == "Beto Lima"


def test_vcard_files_in_the_encodings_address_books_write():
    from contacts.vcard import parse_vcards, read_text

    card = "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:João Conceição\r\nNOTE:um\u2028dois\r\nEND:VCARD\r\n"
    want = [("João Conceição", "um\u2028dois")]
    for raw in (card.encode(), card.encode("utf-8-sig"), card.encode("utf-16")):
        assert [(c["name"], c["note"]) for c in parse_vcards(read_text(raw))] == want
    outlook = parse_vcards(read_text(card.replace("\u2028", " e ").encode("cp1252")))
    assert [(c["name"], c["note"]) for c in outlook] == [("João Conceição", "um e dois")]
    folded = card.encode().replace(b"Jo\xc3\xa3o", b"Jo\xc3\r\n \xa3o")   # a long line folded inside a letter
    assert parse_vcards(read_text(folded))[0]["name"] == "João Conceição"
    phone = ("BEGIN:VCARD\r\nVERSION:2.1\r\nN;CHARSET=ISO-8859-1;ENCODING=QUOTED-PRINTABLE:Concei=E7=E3o;Jo=E3o\r\n"
             "NOTE;ENCODING=QUOTED-PRINTABLE:ol=C3=A1\r\nEND:VCARD\r\n")
    assert [(c["name"], c["note"]) for c in parse_vcards(phone)] == [("João Conceição", "olá")]


def test_person_names():
    from contacts.people import name_key, person_name

    assert person_name('"SOUZA, ANA"') == "Ana Souza"
    assert person_name("Ana Souza (Acme)") == "Ana Souza"
    assert person_name("ana@example.com") == ""
    assert name_key("Ána  Souza") == name_key("Souza, Ana") == "ana souza"
    assert name_key("Ana") == ""


def test_signal_key_derivation_matches_libsignal_vectors():
    from contacts import signal_backup as sb

    # Published test vectors from libsignal (rust/message-backup/src/key.rs).
    key = sb.backup_key("dtjs858asj6tv0jzsqrsmj0ubp335pisj98e9ssnss8myoc08drhtcktyawvx45l")
    backup_id = sb.backup_id_for(key, bytes.fromhex("659aa5f4a28dfcc11ea1b997537a3d95"))
    hmac_key, aes_key = sb.message_keys(key, backup_id)
    assert hmac_key.hex() == "f425e22a607c529717e1e1b29f9fe139f9d1c7e7d01e371c7753c544a3026649"
    assert aes_key.hex() == "e143f4ad5668d8bfed2f88562f0693f53bda2c0e55c9d71730f30e24695fd6df"


def _delimited(message) -> bytes:
    data = message.SerializeToString()
    size, out = len(data), b""
    while True:
        out += bytes([(size & 0x7F) | (0x80 if size > 0x7F else 0)])
        size >>= 7
        if not size:
            return out + data


def test_signal_backup_round_trip_and_import(tmp_path, monkeypatch):
    import sqlite3

    from contacts import db, signal_backup as sb, sources
    from contacts.proto import signal_backup_pb2 as pb

    recovery = "a1b2c3d4" * 8
    aci = bytes(range(16))
    key = sb.backup_key(recovery)
    backup_id = sb.backup_id_for(key, aci)
    hmac_key, aes_key = sb.message_keys(key, backup_id)

    stream = _delimited(pb.BackupInfo(version=1))
    me = pb.Frame(recipient=pb.Recipient(id=1, self=pb.Self()))
    ana = pb.Frame(recipient=pb.Recipient(id=2, contact=pb.Contact(
        aci=b"\x01" * 16, e164=5511987654321, profileGivenName="Ana", systemGivenName="Ana", systemFamilyName="Souza")))
    group = pb.Recipient(id=3)
    group.group.masterKey = b"\x05" * 32   # the group's own key: its ref survives a new backup
    group.group.snapshot.title.title = "Turma"
    group.group.snapshot.members.add(userId=b"\x01" * 16)
    hello = pb.ChatItem(chatId=10, authorId=2, dateSent=1_700_000_000_000)
    hello.incoming.SetInParent()
    hello.standardMessage.text.body = "oi"
    reply = pb.ChatItem(chatId=10, authorId=1, dateSent=1_700_000_060_000)
    reply.outgoing.SetInParent()
    reply.standardMessage.text.body = "oi, Ana"
    timer = pb.ChatItem(chatId=10, authorId=1, dateSent=1_700_000_070_000)
    timer.updateMessage.expirationTimerChange.SetInParent()
    in_group = pb.ChatItem(chatId=11, authorId=2, dateSent=1_700_000_080_000)
    in_group.incoming.SetInParent()
    in_group.standardMessage.text.body = "bom dia, turma"
    for frame in (
        me, ana, pb.Frame(recipient=group),
        pb.Frame(chat=pb.Chat(id=10, recipientId=2)), pb.Frame(chat=pb.Chat(id=11, recipientId=3)),
        pb.Frame(chatItem=hello), pb.Frame(chatItem=reply), pb.Frame(chatItem=timer), pb.Frame(chatItem=in_group),
    ):
        stream += _delimited(frame)

    folder = tmp_path / "signal" / "signal-backup-2026-01-01-00-00-00"
    folder.mkdir(parents=True)
    (folder / "main").write_bytes(sb.encrypt_main(stream, hmac_key, aes_key, b"\x07" * 16))
    (folder / "metadata").write_bytes(sb.encrypt_metadata(key, backup_id, b"\x09" * 12))

    frames = list(sb.open_backup(tmp_path / "signal", recovery))
    assert len(frames) == 10 and frames[6].chatItem.standardMessage.text.body == "oi"
    try:
        list(sb.open_backup(tmp_path / "signal", "z9" * 32))
        raise AssertionError("wrong key accepted")
    except sb.BadKey:
        pass

    (tmp_path / "signal" / "key.txt").write_text(recovery + "\n")
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    sources.import_signal(con)
    sources.import_signal(con)  # re-importing replaces, never duplicates
    (tmp_path / "signal" / "key.txt").unlink()
    sources.import_signal(con)  # without the key, what was imported stays
    assert con.execute("SELECT name, nickname FROM cards").fetchall() == [("Ana Souza", "Ana")]
    assert sorted(con.execute("SELECT kind, value FROM identities").fetchall()) == [
        ("phone", "+5511987654321"), ("signal", "01010101-0101-0101-0101-010101010101")]
    assert con.execute("SELECT is_group, title, ext_id FROM chat_threads ORDER BY id").fetchall() == [
        (0, None, "10"), (1, "Turma", sources.signal_group_ref(b"\x05" * 32))]
    assert con.execute("SELECT thread_id, from_me, kind, text FROM chat_messages ORDER BY ts").fetchall() == [
        (1, 0, "text", "oi"), (1, 1, "text", "oi, Ana"), (2, 0, "text", "bom dia, turma")]
    assert con.execute("SELECT COUNT(*) FROM chat_members").fetchone()[0] == 2


def test_signal_missed_calls_and_blocks(tmp_path, monkeypatch):
    """A call that did not connect is not a call (as for Telegram and Facebook); a contact the
    owner blocked, or who left Signal, is recorded as a social event."""
    import sqlite3

    from contacts import db, signal_backup as sb, sources
    from contacts.proto import signal_backup_pb2 as pb

    recovery = "f0e1d2c3" * 8
    key = sb.backup_key(recovery)
    backup_id = sb.backup_id_for(key, bytes(range(16)))
    hmac_key, aes_key = sb.message_keys(key, backup_id)
    ana = pb.Contact(aci=b"\x01" * 16, systemGivenName="Ana")
    beto = pb.Contact(aci=b"\x02" * 16, systemGivenName="Beto", blocked=True, blockedAtTimestamp=1_600_000_000_000)
    caio = pb.Contact(aci=b"\x03" * 16, systemGivenName="Caio", blocked=True)  # block time unknown
    caio.notRegistered.unregisteredTimestamp = 1_650_000_000_000
    group = pb.Recipient(id=5)
    group.group.snapshot.title.title = "Turma"
    group.group.snapshot.members.add(userId=b"\x01" * 16)
    frames = [pb.Frame(recipient=pb.Recipient(id=1, self=pb.Self())),
              *(pb.Frame(recipient=pb.Recipient(id=n, contact=c)) for n, c in ((2, ana), (3, beto), (4, caio))),
              pb.Frame(recipient=group), pb.Frame(chat=pb.Chat(id=10, recipientId=2)),
              pb.Frame(chat=pb.Chat(id=11, recipientId=5))]
    I, G = pb.IndividualCall, pb.GroupCall
    calls = [(10, I.OUTGOING, I.ACCEPTED), (10, I.INCOMING, I.MISSED), (10, I.OUTGOING, I.NOT_ACCEPTED),
             (10, I.INCOMING, I.UNKNOWN_STATE), (10, I.INCOMING, I.MISSED_NOTIFICATION_PROFILE),
             (11, None, G.JOINED), (11, None, G.DECLINED)]
    for n, (chat, direction, state) in enumerate(calls):
        item = pb.ChatItem(chatId=chat, authorId=1 if direction == I.OUTGOING else 2,
                           dateSent=1_700_000_000_000 + 60_000 * n)
        (item.outgoing if direction == I.OUTGOING else item.incoming).SetInParent()
        if direction is None:
            item.updateMessage.groupCall.state = state
        else:
            item.updateMessage.individualCall.direction = direction
            item.updateMessage.individualCall.state = state
        frames.append(pb.Frame(chatItem=item))
    stream = _delimited(pb.BackupInfo(version=1)) + b"".join(_delimited(f) for f in frames)
    folder = tmp_path / "signal" / "signal-backup-2026-01-01-00-00-00"
    folder.mkdir(parents=True)
    (folder / "main").write_bytes(sb.encrypt_main(stream, hmac_key, aes_key, b"\x07" * 16))
    (folder / "metadata").write_bytes(sb.encrypt_metadata(key, backup_id, b"\x09" * 12))
    (tmp_path / "signal" / "key.txt").write_text(recovery)
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    assert sources.import_signal(con) is True
    sources.import_signal(con)  # re-importing replaces, never duplicates
    assert con.execute("SELECT from_me, kind FROM chat_messages ORDER BY ts").fetchall() == [
        (1, "call"), (0, "other"), (1, "other"), (0, "call"), (0, "other"), (0, "call"), (0, "other")]
    events = con.execute("SELECT c.name, e.kind, e.ts, e.direction FROM social_events e"
                         " JOIN card_identities ci ON ci.identity_id = e.identity_id JOIN cards c ON c.id = ci.card_id"
                         " WHERE e.source = 'signal' ORDER BY c.name, e.kind").fetchall()
    assert events == [("Beto", "block", 1_600_000_000, "out"), ("Caio", "block", None, "out"),
                      ("Caio", "not_registered", 1_650_000_000, "in")]


def _pb_field(number: int, value: int | bytes) -> bytes:
    """One protobuf field: a varint for an int, length-delimited for bytes."""
    def varint(n: int) -> bytes:
        out = b""
        while True:
            out += bytes([(n & 0x7F) | (0x80 if n > 0x7F else 0)])
            n >>= 7
            if not n:
                return out
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    return varint(number << 3 | 2) + varint(len(value)) + value


def test_proto_reader():
    from contacts.sources import _proto

    blob = _pb_field(1, 300) + _pb_field(87, _pb_field(1, b"oi")) + _pb_field(1, 5)
    assert _proto(blob) == {1: [300, 5], 87: [_pb_field(1, b"oi")]}
    for broken in (b"\x08", _pb_field(2, b"abc")[:-1], b"\x0b"):  # truncated varint, short field, wire type 3
        try:
            _proto(broken)
            raise AssertionError("malformed protobuf accepted")
        except ValueError:
            pass


def test_whatsapp_calls_and_blocks(tmp_path, monkeypatch):
    """Type 59 is a call: connected ones count as calls, missed ones do not. Numbers the owner
    blocked become 'block' events, for identities already known only."""
    import sqlite3

    from contacts import db, sources

    def call(outcome: int | None) -> bytes:
        inner = _pb_field(3, 42) + (_pb_field(2, outcome) if outcome is not None else b"")  # 3: duration, made up
        return _pb_field(5, b"x") + _pb_field(87, _pb_field(1, inner))

    folder = tmp_path / "whatsapp"
    folder.mkdir()
    wa = sqlite3.connect(folder / "ChatStorage.sqlite")
    wa.executescript("""
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
        CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT);
        CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
            ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER, ZMEDIAITEM INTEGER);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMETADATA BLOB);
        CREATE TABLE ZWABLACKLISTITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZJID TEXT);
        INSERT INTO ZWACHATSESSION VALUES (1, '551187654321@s.whatsapp.net', 'Ana Souza');
        INSERT INTO ZWABLACKLISTITEM VALUES (1, 1, 1, '551187654321@s.whatsapp.net'),
            (2, 1, 1, '999@lid'), (3, 1, 1, '5531977776666@s.whatsapp.net'), (4, 1, 1, '888@lid');
    """)
    wa.executemany("INSERT INTO ZWAMEDIAITEM VALUES (?, ?, ?)",
                   [(1, 1, call(0)), (2, 2, call(None)), (3, 3, call(1)), (4, 4, call(5)), (5, 5, b"\xff\xff"),
                    (7, 7, call(1))])
    wa.executemany("INSERT INTO ZWAMESSAGE VALUES (?, 1, ?, ?, ?, ?, NULL, ?)", [
        (1, 700000000, 1, 59, None, 1),     # connected
        (2, 700000060, 0, 59, None, 2),     # connected (the outcome left at its default)
        (3, 700000120, 0, 59, None, 3),     # missed
        (4, 700000180, 1, 59, None, 4),     # not answered
        (5, 700000240, 0, 59, None, 5),     # metadata that does not parse: still a call
        (6, 700000300, 0, 59, None, None),  # no media item: still a call
        (7, 700000360, 0, 1, None, 7),      # a photo: its metadata is not read as a call's
        (8, 700000420, 1, 0, "oi", None)])
    wa.commit(); wa.close()
    book = sqlite3.connect(folder / "ContactsV2.sqlite")
    book.executescript("""
        CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID TEXT, ZLID TEXT, ZFULLNAME TEXT, ZBUSINESSNAME TEXT);
        INSERT INTO ZWAADDRESSBOOKCONTACT VALUES ('551187654321@s.whatsapp.net', NULL, 'Ana Souza', NULL),
            ('5521988887777@s.whatsapp.net', '999@lid', 'Beto Lima', NULL);
    """)
    book.commit(); book.close()

    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    db.clear_cards(con, "agenda")
    db.add_card(con, "agenda", "agenda.vcf", [("phone", "+5531977776666", "", "")], name="Caio Prado")
    sources.import_whatsapp(con)
    sources.import_whatsapp(con)  # idempotent
    assert [k for (k,) in con.execute("SELECT kind FROM chat_messages ORDER BY ts")] == [
        "call", "call", "other", "other", "call", "call", "media", "text"]
    blocked = sorted(v for (v,) in con.execute(
        "SELECT i.kind || ':' || i.value FROM social_events e JOIN identities i ON i.id = e.identity_id"
        " WHERE e.source = 'whatsapp' AND e.kind = 'block' AND e.direction = 'out'"))
    # Ana (a chat), Beto (his hidden id is his phone) and Caio (known from the address book only);
    # the unknown hidden id makes no identity.
    assert blocked == ["phone:+5511987654321", "phone:+5521988887777", "phone:+5531977776666"]
    assert con.execute("SELECT COUNT(*) FROM identities WHERE value = 'lid:888'").fetchone()[0] == 0


def test_whatsapp_import(tmp_path, monkeypatch):
    import sqlite3

    from contacts import db, sources

    folder = tmp_path / "whatsapp"
    folder.mkdir()
    wa = sqlite3.connect(folder / "ChatStorage.sqlite")
    wa.executescript("""
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
        CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT);
        CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
            ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER);
        INSERT INTO ZWACHATSESSION VALUES (1, '551187654321@s.whatsapp.net', 'Ana Souza'),
            (2, '123-456@g.us', 'Turma'), (3, 'status@broadcast', NULL), (4, '999@lid', 'Beto');
        INSERT INTO ZWAGROUPMEMBER VALUES (1, 2, '551187654321@s.whatsapp.net'), (2, 2, '777@lid');
        INSERT INTO ZWAPROFILEPUSHNAME VALUES ('551187654321@s.whatsapp.net', 'Aninha'), ('777@lid', 'Caio');
        INSERT INTO ZWAMESSAGE VALUES (1, 1, 700000000, 0, 0, 'oi', NULL), (2, 1, 700000060, 1, 0, 'oi, Ana', NULL),
            (3, 2, 700000120, 0, 0, 'bom dia', 2), (4, 2, 700000180, 0, 6, NULL, 2),
            (5, 2, 700000240, 0, 1, NULL, 1), (6, 3, 700000300, 0, 0, 'status', NULL),
            (7, 4, 700000360, 0, 0, 'e ai', NULL);
    """)
    wa.commit(); wa.close()
    book = sqlite3.connect(folder / "ContactsV2.sqlite")
    book.executescript("""
        CREATE TABLE ZWAADDRESSBOOKCONTACT (ZWHATSAPPID TEXT, ZLID TEXT, ZFULLNAME TEXT, ZBUSINESSNAME TEXT);
        INSERT INTO ZWAADDRESSBOOKCONTACT VALUES ('551187654321@s.whatsapp.net', NULL, 'Ana Souza', NULL),
            ('5521988887777@s.whatsapp.net', '999@lid', 'Beto Lima', NULL);
    """)
    book.commit(); book.close()

    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    sources.import_whatsapp(con)
    sources.import_whatsapp(con)  # idempotent
    ident = dict(con.execute("SELECT id, kind || ':' || value FROM identities"))
    assert sorted(ident.values()) == [
        "phone:+5511987654321", "phone:+5521988887777", "whatsapp:lid:777", "whatsapp:lid:999"]
    assert sorted(con.execute("SELECT name, nickname FROM cards").fetchall()) == [
        ("", "Caio"), ("Ana Souza", "Aninha"), ("Beto Lima", "")]
    assert con.execute("SELECT is_group, title FROM chat_threads ORDER BY id").fetchall() == [
        (0, None), (1, "Turma"), (0, None)]
    msgs = con.execute("SELECT thread_id, sender_id, from_me, kind, text FROM chat_messages ORDER BY ts").fetchall()
    senders = [ident.get(m[1]) for m in msgs]
    assert [m[3:] for m in msgs] == [("text", "oi"), ("text", "oi, Ana"), ("text", "bom dia"), ("media", None), ("text", "e ai")]
    assert senders == ["phone:+5511987654321", None, "whatsapp:lid:777", "phone:+5511987654321", "phone:+5521988887777"]


def test_classify_sampling_and_cloud_refusal():
    import pytest

    from contacts import classify

    items = [(i, "x" * (i % 7 + 1) + f" #{i}") for i in range(400)]
    picked = classify.sample(items)
    assert len(picked) == classify.MAX_SNIPPETS
    order = [int(t.split("#")[1]) for t in picked]
    assert order == sorted(order) and order[0] < 10 and order[-1] >= 390   # whole history, in order
    assert classify.sample(items[:5]) == [t for _, t in items[:5]]
    with pytest.raises(SystemExit):
        classify.ask("gemma4:31b-cloud", "oi")


def test_classify_normalizes_inconsistent_answers():
    from contacts.classify import normalize, weigh

    r = normalize({"papeis": [{"papel": "socio_proximo", "peso": 20}, {"papel": "Amigo", "peso": 60},
                              {"papel": "amigo", "peso": 20}], "proximidade": 4})
    assert r["papeis"] == {"amigo": 80, "socio": 20} and r["principal"] == "amigo"
    assert weigh(["amigo", "socio", "equipe"]) == {"amigo": 34, "socio": 33, "equipe": 33}
    assert weigh([{"papel": "amigo", "peso": "95"}, {"papel": "socio", "peso": 5}]) == {"amigo": 95, "socio": 5}
    assert weigh([{"papel": "coisa", "peso": 50}, {"papel": "familia", "peso": 50}]) == {"familia": 100}
    assert weigh(None) == {"desconhecido": 100}
    assert normalize({"papeis": [{"papel": "conhecido", "peso": 100}], "proximidade": 4})["proximidade"] == 2
    assert normalize({"papeis": [{"papel": "conjuge_ou_namoro", "peso": 100}], "proximidade": 2})["proximidade"] == 5


def test_review_letters_and_wording():
    from contacts.people import said
    from contacts.review import parse
    import json

    assert parse("a") == {"amigo": "atual"}
    assert parse("as-") == {"amigo": "atual", "socio": "passado"}
    assert parse("c- a") == {"conjuge_ou_namoro": "passado", "amigo": "atual"}
    assert parse("z") is None and parse("-") is None
    assert said(json.dumps(parse("as-")), None) == "amigo, ex-socio"
    assert said(None, "familia") == "familia"
    assert said(json.dumps({"amigo": 95, "socio": 5}), "amigo") == "amigo 95%, socio 5%"


def test_closeness_fades_with_time(tmp_path):
    import sqlite3
    from datetime import date

    from contacts import closeness, db

    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.PEOPLE_SCHEMA + db.RAW_SCHEMA + """
        CREATE TABLE message_flags (message_id INTEGER, from_me, is_spam, is_bulk, is_draft, n_rcpt);
        INSERT INTO people(id, name, chat_in, chat_out) VALUES (1, 'recente', 1, 1), (2, 'antigo', 1, 1);
        INSERT INTO identities(id, kind, value) VALUES (1, 'phone', '+1'), (2, 'phone', '+2');
        INSERT INTO person_identities VALUES (1, 1), (2, 2);
        INSERT INTO chat_threads(id, source, is_group) VALUES (1, 'signal', 0), (2, 'signal', 0);
        INSERT INTO chat_members VALUES (1, 1), (2, 2);
    """)
    day = 86400
    now = date(2026, 11, 20)
    base = int(__import__("datetime").datetime(2026, 11, 20, 12).timestamp())
    rows = [(1, base - i * day) for i in range(100)]                    # last hundred days
    rows += [(2, base - (3650 + i) * day) for i in range(100)]          # a hundred days, ten years ago
    con.executescript("""
        INSERT INTO people(id, name, chat_in, chat_out) VALUES (3, 'banco', 1, 1);
        INSERT INTO identities(id, kind, value) VALUES (3, 'phone', '+3');
        INSERT INTO person_identities VALUES (3, 3);
        INSERT INTO chat_threads(id, source, is_group) VALUES (3, 'whatsapp', 0);
        INSERT INTO chat_members VALUES (3, 3);
    """)
    both = [(t, ts, me) for t, ts in rows for me in (0, 1)]             # each side writes every day
    both += [(3, base - i * day, 0) for i in range(100)] + [(3, base, 1)]  # a bank: 100 notices, one reply
    con.executemany("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, ?, 'text', 'oi tudo bem')", both)
    closeness.build(con, today=now)
    assert con.execute("SELECT COUNT(*) FROM closeness WHERE person_id = 3").fetchone()[0] == 0   # one-sided: left out
    recent, old = con.execute("SELECT today, peak, days FROM closeness ORDER BY person_id").fetchall()
    assert recent[2] == old[2] == 100
    assert recent[0] > 5 * old[0]            # same amount of contact, very different today
    assert abs(recent[1] - old[1]) < 1       # but the same peak


def test_linkedin_import(tmp_path, monkeypatch):
    import sqlite3
    import zipfile

    from contacts import db, sources

    folder = tmp_path / "linkedin"
    folder.mkdir()
    connections = (
        "Notes:\n\"When exporting your connection data, you may notice...\"\n\n"
        "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
        "Ana,Souza,https://www.linkedin.com/in/ana-souza,ana@example.com,Acme,CTO,01 Mar 2015\n"
        "Beto,Lima,https://www.linkedin.com/in/betolima,,Foo,Dev,02 Apr 2020\n"
    )
    messages = (
        '"CONVERSATION ID","CONVERSATION TITLE","FROM","SENDER PROFILE URL","TO","RECIPIENT PROFILE URLS","DATE","SUBJECT","CONTENT","FOLDER","ATTACHMENTS"\n'
        '"c1","","Ana Souza","https://www.linkedin.com/in/ana-souza","Eu","https://www.linkedin.com/in/me","2020-01-01 10:00:00 UTC","","Oi! Tudo bem?","INBOX",""\n'
        '"c1","","Eu","https://www.linkedin.com/in/me","Ana Souza","https://www.linkedin.com/in/ana-souza","2020-01-01 11:00:00 UTC","","Tudo ótimo","INBOX",""\n'
        '"c2","","Eu","https://www.linkedin.com/in/me","Caio","https://www.linkedin.com/in/caio","2021-05-05 09:00:00 UTC","Proposta","Vamos conversar?","INBOX",""\n'
        '"c3","","Spammer","https://www.linkedin.com/in/spam","Eu","https://www.linkedin.com/in/me","2021-05-05 09:00:00 UTC","","Compre","SPAM",""\n'
    )
    with zipfile.ZipFile(folder / "export.zip", "w") as z:
        z.writestr("Connections.csv", connections)
        z.writestr("messages.csv", messages)
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    sources.import_linkedin(con)
    sources.import_linkedin(con)  # idempotent
    assert sorted(con.execute("SELECT name, org, title FROM cards").fetchall()) == [
        ("", None, None), ("Ana Souza", "Acme", "CTO"), ("Beto Lima", "Foo", "Dev")]
    assert sorted(con.execute("SELECT kind || ':' || value FROM identities").fetchall()) == [
        ("email:ana@example.com",), ("linkedin:ana-souza",), ("linkedin:betolima",), ("linkedin:caio",)]
    assert con.execute("SELECT COUNT(*), SUM(is_group) FROM chat_threads").fetchone() == (2, 0)
    assert con.execute("SELECT from_me, text FROM chat_messages ORDER BY ts").fetchall() == [
        (0, "Oi! Tudo bem?"), (1, "Tudo ótimo"), (1, "(assunto: Proposta) Vamos conversar?")]


def test_telegram_import(tmp_path, monkeypatch):
    import json
    import sqlite3
    import zipfile

    from contacts import db, sources

    folder = tmp_path / "telegram"
    folder.mkdir()
    export = {
        "personal_information": {"user_id": 1, "first_name": "Eu"},
        "contacts": {"list": [
            {"first_name": "Ana", "last_name": "Souza", "phone_number": "+55 11 98765-4321"},
            {"first_name": "Beto", "last_name": "", "phone_number": "+55 21 99876-5432"},
            {"first_name": "Beto", "last_name": "", "phone_number": "+55 31 99876-5432"},  # same name twice
        ]},
        "chats": {"list": [
            {"id": 10, "name": "Ana Souza", "type": "personal_chat", "messages": [
                {"id": 1, "type": "service", "date_unixtime": "1700000000", "action": "Ana Souza joined Telegram"},
                {"id": 2, "type": "message", "date_unixtime": "1700000100", "from_id": 10, "text": "Oi!"},
                {"id": 3, "type": "message", "date_unixtime": "1700000200", "from_id": 1,
                 "text": ["Veja ", {"type": "link", "text": "x.com"}]},
                {"id": 4, "type": "service", "date_unixtime": "1700000300", "action": "Outgoing Call (5 min)"},
                {"id": 5, "type": "service", "date_unixtime": "1700000400", "action": "Missed Call"},
            ]},
            {"id": 20, "name": "Beto", "type": "personal_chat", "messages": [
                {"id": 1, "type": "message", "date_unixtime": "1700000500", "from_id": 20, "text": ""}]},
            {"id": 30, "name": "Deleted Account", "type": "personal_chat", "messages": [
                {"id": 1, "type": "message", "date_unixtime": "1700000600", "from_id": 30, "text": "x"}]},
            {"id": 1, "name": "", "type": "saved_messages", "messages": [
                {"id": 1, "type": "message", "date_unixtime": "1700000700", "from_id": 1, "text": "nota"}]},
        ]},
    }
    with zipfile.ZipFile(folder / "Telegram_Export.zip", "w") as z:
        z.writestr("Telegram_Export/result.json", json.dumps(export))
        z.writestr("__MACOSX/Telegram_Export/._result.json", "junk")
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    sources.import_telegram(con)
    sources.import_telegram(con)  # idempotent
    # A chat takes the phones of the contact saved under its name; "Beto", saved twice, gets both.
    assert sorted(con.execute(
        "SELECT c.name, group_concat(i.kind, '+') FROM cards c JOIN card_identities ci ON ci.card_id = c.id"
        " JOIN identities i ON i.id = ci.identity_id WHERE c.source = 'chats' GROUP BY c.id").fetchall()) == [
        ("Ana Souza", "telegram+phone"), ("Beto", "telegram+phone+phone")]
    assert con.execute("SELECT COUNT(*) FROM chat_threads WHERE source = 'telegram'").fetchone()[0] == 2
    assert con.execute("SELECT from_me, kind, text FROM chat_messages ORDER BY ts").fetchall() == [
        (0, "text", "Oi!"), (1, "text", "Veja x.com"), (1, "call", None), (0, "other", None), (0, "media", None)]


def test_telegram_name_shared_by_two_chats_bridges_no_phone(tmp_path, monkeypatch):
    """A saved contact 'Zélia' and two chats named 'Zélia' (two people, or a stranger's own
    display name): neither chat takes her phone. A name only one chat carries still bridges."""
    import json
    import sqlite3

    from contacts import db, sources

    folder = tmp_path / "telegram"
    folder.mkdir()
    chat = lambda cid, name: {"id": cid, "name": name, "type": "personal_chat", "messages": [  # noqa: E731
        {"id": 1, "type": "message", "date_unixtime": "1700000100", "from_id": cid, "text": "Oi!"}]}
    export = {
        "personal_information": {"user_id": 1},
        "contacts": {"list": [{"first_name": "Zélia", "last_name": "", "phone_number": "+55 11 98765-4321"},
                              {"first_name": "Ana", "last_name": "Souza", "phone_number": "+55 21 99876-5432"}]},
        "chats": {"list": [chat(10, "Zélia"), chat(20, "Zélia"), chat(30, "Ana Souza")]},
    }
    (folder / "result.json").write_text(json.dumps(export), encoding="utf-8")
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    sources.import_telegram(con)
    assert sorted(con.execute(
        "SELECT c.name, group_concat(i.kind, '+') FROM cards c JOIN card_identities ci ON ci.card_id = c.id"
        " JOIN identities i ON i.id = ci.identity_id WHERE c.source = 'chats' GROUP BY c.id").fetchall()) == [
        ("Ana Souza", "telegram+phone"), ("Zélia", "telegram"), ("Zélia", "telegram")]


def test_own_text_keeps_signature_drops_quotes():
    from contacts.people import own_text

    body = "Fechado!\nAna Souza\nCel (11) 98765-4321\n\nOn Mon, Jan 1, 2020 at 10:00 AM Eu <eu@x.com> wrote:\n> Eu Mesmo\n> Tel (11) 91111-2222"
    assert "98765-4321" in own_text(body) and "91111-2222" not in own_text(body)


def test_uids_survive_rebuilds_merges_and_splits():
    import sqlite3

    from contacts import db
    from contacts.people import assign_uids

    con = sqlite3.connect(":memory:")
    first = assign_uids(con, {1: {10, 11, 12}, 2: {20}})
    assert first[1] != first[2]
    again = assign_uids(con, {7: {20}, 8: {10, 11, 12}})  # ids renumbered, same groups
    assert again == {7: first[2], 8: first[1]}
    merged = assign_uids(con, {1: {10, 11, 12, 20}})  # the bigger side's uid wins
    assert merged == {1: first[1]}
    split = assign_uids(con, {1: {10, 11}, 2: {12}, 3: {99}})
    assert split[1] == first[1] and split[2] not in (first[1],) and len(set(split.values())) == 3
    assert con.execute("SELECT uid FROM person_registry WHERE identity_id = 12").fetchone()[0] == split[2]
    del db


def test_owner_roles_replace_model_guesses_and_old_runs_do_not_linger():
    import json
    import sqlite3

    from contacts import tags

    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE person_identities(person_id, identity_id);"
        "CREATE TABLE profile_overrides(anchor INTEGER PRIMARY KEY, relation TEXT, closeness INTEGER, roles TEXT, note TEXT);")
    tags._schema(con)
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(1, 10), (1, 11), (2, 20)])
    rows = [(10, "romance", 0.9, 0.1, "m", "h", 1), (10, "socio", 0.8, 0.2, "m", "h", 1),   # an old run
            (11, "socio", 0.3, None, "m", "h", 2), (11, "equipe", 0.7, 0.9, "m", "h", 2),   # the newest run
            (20, "familia", 0.9, None, "m", "h", 2), (20, "romance", 0.8, 0.7, "m", "h", 2)]
    con.executemany("INSERT INTO person_tags VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    assert [(r["tag"], r["when"]) for r in tags.effective_roles(con, 1)] == [("equipe", "hoje")]
    con.execute("INSERT INTO profile_overrides VALUES (20, NULL, NULL, ?, NULL)",
                (json.dumps({"amigo": "atual", "conjuge_ou_namoro": "passado"}),))
    got = {(r["tag"], r["when"], r["source"]) for r in tags.effective_roles(con, 2)}
    assert got == {("amigo", "hoje", "owner"), ("romance", "passado", "owner")}   # the model's family guess is gone
    assert tags.is_not_a_person(con, 2) is False and tags.is_not_a_person(con, 1) is None


def test_telegram_desktop_export_knows_the_owner(tmp_path, monkeypatch):
    """Telegram Desktop writes from_id as "user<id>" (user_id stays a number) and calls as
    'phone_call' service lines with the caller in actor_id."""
    import json
    import sqlite3

    from contacts import db, sources

    folder = tmp_path / "telegram" / "DataExport_2026-11-22"
    folder.mkdir(parents=True)
    export = {
        "personal_information": {"user_id": 1, "first_name": "Eu"},
        "contacts": {"list": []},
        "chats": {"list": [{"id": 10, "name": "Ana Souza", "type": "personal_chat", "messages": [
            {"id": 1, "type": "message", "date_unixtime": "1700000100", "from": "Ana Souza", "from_id": "user10",
             "text": "Oi!", "text_entities": [{"type": "plain", "text": "Oi!"}]},
            {"id": 2, "type": "message", "date_unixtime": "1700000200", "from": "Eu", "from_id": "user1",
             "text": "Oi, Ana", "text_entities": [{"type": "plain", "text": "Oi, Ana"}]},
            {"id": 3, "type": "service", "date_unixtime": "1700000300", "actor": "Eu", "actor_id": "user1",
             "action": "phone_call", "duration_seconds": 300, "discard_reason": "hangup", "text": ""},
            {"id": 4, "type": "service", "date_unixtime": "1700000400", "actor": "Ana Souza", "actor_id": "user10",
             "action": "phone_call", "discard_reason": "missed", "text": ""},
            {"id": 5, "type": "service", "date_unixtime": "1700000500", "actor": "Ana Souza", "actor_id": "user10",
             "action": "phone_call", "duration_seconds": 60, "discard_reason": "hangup", "text": ""},
        ]}]},
    }
    (folder / "result.json").write_text(json.dumps(export), encoding="utf-8")
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    assert sources.import_telegram(con) is True
    ana = db.identity_id(con, "telegram", "10")
    assert con.execute("SELECT from_me, kind, text, sender_id FROM chat_messages ORDER BY ts").fetchall() == [
        (0, "text", "Oi!", ana), (1, "text", "Oi, Ana", None), (1, "call", None, None), (0, "other", None, ana),
        (0, "call", None, ana)]
    assert db.get_meta(con, "imported_at:telegram") is not None


def test_an_interrupted_reset_keeps_the_old_rows():
    import sqlite3

    from contacts import db

    con = sqlite3.connect(":memory:")
    con.executescript("CREATE TABLE t (x); INSERT INTO t VALUES (1);")
    db.reset(con, ("t",), "CREATE TABLE t (x, y);")
    con.execute("INSERT INTO t VALUES (2, 3)")
    con.rollback()   # the rebuild died before committing
    assert con.execute("SELECT * FROM t").fetchall() == [(1,)]


def test_linkedin_daily_visits_add_to_the_export(tmp_path, monkeypatch):
    """New connections and the last message of recent conversations, seen by a daily visit
    (sources/linkedin/recentes/), join the export without repeating what it has."""
    import calendar
    import json
    import sqlite3
    import zipfile

    from contacts import db, sources

    folder = tmp_path / "linkedin"
    folder.mkdir()
    with zipfile.ZipFile(folder / "export.zip", "w") as z:
        z.writestr("Connections.csv", "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
                                      "Ana,Souza,https://www.linkedin.com/in/ana-souza,,Acme,CTO,01 Mar 2015\n")
        z.writestr("messages.csv",
                   '"CONVERSATION ID","CONVERSATION TITLE","FROM","SENDER PROFILE URL","TO","RECIPIENT PROFILE URLS","DATE","SUBJECT","CONTENT","FOLDER","ATTACHMENTS"\n'
                   '"c1","","Ana Souza","https://www.linkedin.com/in/ana-souza","Eu","https://www.linkedin.com/in/me","2026-11-01 10:00:00 UTC","","Oi!","INBOX",""\n'
                   '"c1","","Eu","https://www.linkedin.com/in/me","Ana Souza","https://www.linkedin.com/in/ana-souza","2026-11-01 10:30:00 UTC","","E aí?","INBOX",""\n'
                   '"c1","","Eu","https://www.linkedin.com/in/me","Ana Souza","https://www.linkedin.com/in/ana-souza","2026-11-01 11:00:00 UTC","","Tudo ótimo","INBOX",""\n')
    recent = folder / "recentes"
    recent.mkdir()
    at = lambda s: calendar.timegm(__import__("time").strptime(s, "%Y-%m-%d %H:%M:%S")) * 1000
    (recent / "connections.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"slug": "ana-souza", "name": "Ana S.", "headline": "outra coisa", "connected_on": "05 Dec 2026"},
        {"slug": "dani-bragadin", "name": "Dani Bragadin", "headline": "Professora", "connected_on": "05 Dec 2026"},
    ]) + "\n{cortada")
    (recent / "messages.jsonl").write_text("\n".join(json.dumps(r) for r in [
        # the export's last message, seen again by the visit: once
        {"conversation": "c1", "group": False, "title": None, "members": [{"slug": "ana-souza", "name": "Ana Souza"}],
         "from": None, "from_me": True, "at": at("2026-11-01 11:00:00") + 400, "text": "Tudo ótimo"},
        {"conversation": "c1", "group": False, "title": None, "members": [{"slug": "ana-souza", "name": "Ana Souza"}],
         "from": "ana-souza", "from_me": False, "at": at("2026-12-06 09:00:00"), "text": "Vamos marcar?"},
        {"conversation": "c9", "group": False, "title": None,
         "members": [{"slug": "eva-lins", "name": "Eva Lins", "headline": "Recrutadora"}],
         "from": "eva-lins", "from_me": False, "at": at("2026-12-07 08:00:00"), "text": "Olá!"},
    ]) + "\n")
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    assert sources.import_linkedin(con) is True
    sources.import_linkedin(con)  # idempotent
    cards = dict(con.execute("SELECT name, note FROM cards WHERE name != ''"))
    assert cards["Ana Souza"] == "Conexão no LinkedIn desde 01 Mar 2015"  # the export's word stays
    assert cards["Dani Bragadin"] == "Conexão no LinkedIn desde 05 Dec 2026"
    assert "Eva Lins" in cards
    ident = dict(con.execute("SELECT id, value FROM identities"))
    assert [(t, ident.get(s), f) for t, s, f in con.execute(
        "SELECT text, sender_id, from_me FROM chat_messages ORDER BY ts")] == [
        ("Oi!", "ana-souza", 0), ("E aí?", None, 1), ("Tudo ótimo", None, 1), ("Vamos marcar?", "ana-souza", 0),
        ("Olá!", "eva-lins", 0)]
    assert con.execute("SELECT COUNT(*) FROM chat_threads").fetchone()[0] == 2  # c1 once, c9 new
    # Only the visits, no export: they are enough.
    (folder / "export.zip").unlink()
    assert sources.import_linkedin(con) is True
    assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 3


def test_linkedin_contact_info_adds_the_addresses_a_profile_shows(tmp_path, monkeypatch, capsys):
    """What a profile shows in its own contact window (sources/linkedin/recentes/contact_info.jsonl)
    joins that connection: not a desk address, and not a profile nobody knows here."""
    import json
    import sqlite3
    import zipfile

    from contacts import db, sources

    folder = tmp_path / "linkedin"
    (folder / "recentes").mkdir(parents=True)
    with zipfile.ZipFile(folder / "export.zip", "w") as z:
        z.writestr("Connections.csv", "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
                                      "Ana,Souza,https://www.linkedin.com/in/ana-souza,,Acme,CTO,01 Mar 2015\n"
                                      "Eva,Lins,https://www.linkedin.com/in/eva-lins,eva@trabalho.example,Acme,CEO,02 Mar 2015\n")
    (folder / "recentes" / "contact_info.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"slug": "ana-souza", "emails": ["Ana.Pessoal@webmail.example", "contato@acme.example"], "seen": "2026-12-08"},
        {"slug": "ana-souza", "emails": ["ana.pessoal@webmail.example"], "seen": "2026-12-20"},   # seen again: once
        {"slug": "eva-lins", "emails": ["eva@trabalho.example", "eva.casa@webmail.example"]},
        {"slug": "desconhecida-daqui", "emails": ["outra@webmail.example"]},
        {"slug": "eva-lins", "emails": "nao-e-lista"}, {"emails": ["sem@slug.example"]},
    ]) + "\n{cortada")
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA)
    assert sources.import_linkedin(con) is True
    assert "3 e-mails de 2 conexões" in capsys.readouterr().out
    sources.import_linkedin(con)  # idempotent

    def emails_of(slug: str) -> set[str]:
        return {v for (v,) in con.execute(
            "SELECT DISTINCT e.value FROM identities e JOIN card_identities ce ON ce.identity_id = e.id"
            " JOIN card_identities cl ON cl.card_id = ce.card_id JOIN identities l ON l.id = cl.identity_id"
            " WHERE e.kind = 'email' AND l.kind = 'linkedin' AND l.value = ?", (slug,))}

    assert emails_of("ana-souza") == {"ana.pessoal@webmail.example"}
    assert emails_of("eva-lins") == {"eva@trabalho.example", "eva.casa@webmail.example"}
    assert con.execute("SELECT COUNT(*) FROM cards WHERE source = 'contact_info'").fetchone()[0] == 2
    known = {v for (v,) in con.execute("SELECT value FROM identities")}
    assert not known & {"contato@acme.example", "outra@webmail.example", "desconhecida-daqui", "sem@slug.example"}
    # No file, no line about it.
    (folder / "recentes" / "contact_info.jsonl").unlink()
    capsys.readouterr()
    sources.import_linkedin(con)
    assert "janela de contato" not in capsys.readouterr().out
    assert emails_of("ana-souza") == set()


def test_linkedin_contact_info_reads_location_with_or_without_emails(tmp_path, monkeypatch):
    """`contact_info.jsonl` lines may carry an optional `location`, including lines with only
    `slug` and `location` and no `emails`; unknown slugs stay out."""
    import json
    import sqlite3
    import zipfile

    from contacts import db, places, sources

    folder = tmp_path / "linkedin"
    (folder / "recentes").mkdir(parents=True)
    with zipfile.ZipFile(folder / "export.zip", "w") as z:
        z.writestr(
            "Connections.csv",
            "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
            "Ana,Souza,https://www.linkedin.com/in/ana-souza,,Acme,CTO,01 Mar 2021\n"
            "Eva,Lins,https://www.linkedin.com/in/eva-lins,,Acme,CEO,02 Mar 2021\n",
        )
    (folder / "recentes" / "contact_info.jsonl").write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"slug": "ana-souza", "location": "Porto, Portugal"},
                {"slug": "ana-souza", "location": "Lisboa, Portugal"},  # newer line wins
                {"slug": "eva-lins", "emails": ["eva@pessoal.example"], "location": "Florianópolis, Brasil"},
                {"slug": "desconhecido", "location": "Berlim, Alemanha"},
            ]
        )
    )
    monkeypatch.setattr(sources, "SOURCES", tmp_path)
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.CHAT_SCHEMA + db.PEOPLE_SCHEMA)
    assert sources.import_linkedin(con) is True

    rows = con.execute(
        "SELECT i.value, c.city FROM cards c"
        " JOIN card_identities ci ON ci.card_id = c.id"
        " JOIN identities i ON i.id = ci.identity_id AND i.kind = 'linkedin'"
        " WHERE c.source = 'contact_info' ORDER BY i.value"
    ).fetchall()
    assert rows == [("ana-souza", "Lisboa, Portugal"), ("eva-lins", "Florianópolis, Brasil")]

    # Build people linkage and verify `places.build` resolves both LinkedIn locations
    for idx_p, (slug, name) in enumerate((("ana-souza", "Ana Souza"), ("eva-lins", "Eva Lins")), start=2):
        iid = con.execute("SELECT id FROM identities WHERE kind = 'linkedin' AND value = ?", (slug,)).fetchone()[0]
        con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, 'pessoa')", (idx_p, f"p{idx_p}", name))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (idx_p, iid))
        for (cid,) in con.execute("SELECT card_id FROM card_identities WHERE identity_id = ?", (iid,)):
            con.execute("INSERT OR IGNORE INTO person_cards VALUES (?, ?)", (idx_p, cid))
    con.commit()
    places.build(con, quiet=True)
    assert places.of_person(con, 2)["country"] == "PT" and places.of_person(con, 2)["city"] == "Lisbon"
    assert places.of_person(con, 3)["country"] == "BR" and places.of_person(con, 3)["city"] == "Florianópolis"
    con.close()
