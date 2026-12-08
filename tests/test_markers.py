"""Protocol markers (src/contacts/markers.py): the fixed words written into model prompts and
stored text and read back (EU, CONTATO, "(assunto:", P1). Never translated: changing one would
break the readers and rerun the local model for everyone. Everything here is invented."""


def test_protocol_markers_are_written_and_read_back_unchanged():
    from contacts import campaigns, markers

    assert (markers.ME, markers.CONTACT, markers.SUBJECT, markers.PASSAGE) == ("EU", "CONTATO", "(assunto:", "P")
    mine = f"[2019-03-04 e-mail] {markers.who(1)}: {markers.subject('Reunião')} Até amanhã"
    theirs = f"[2019-03-04 whatsapp] {markers.who(0)}: Oi"
    assert mine == "[2019-03-04 e-mail] EU: (assunto: Reunião) Até amanhã"
    assert markers.SNIPPET_HEAD.sub("", mine) == "Até amanhã" and markers.SNIPPET_HEAD.sub("", theirs) == "Oi"
    assert campaigns._HEAD is markers.SNIPPET_HEAD
    assert markers.by_contact(theirs) and not markers.by_contact(mine)
    assert markers.stamp(theirs) == "[2019-03-04 whatsapp]" and markers.stamp("no stamp") == ""
    assert markers.passage(3) == "P3"
    assert markers.PASSAGE_CODE.sub(lambda m: m.group(1).lower(), "Sim [P1], e P12.") == "Sim p1, e p12."


def test_snippets_carry_the_markers(tmp_path, monkeypatch):
    from contacts import classify, db

    monkeypatch.setattr(db, "DB", tmp_path / "x.db")
    con = db.connect()
    con.executescript(db.RAW_SCHEMA + db.PEOPLE_SCHEMA + "CREATE TABLE message_flags (message_id INTEGER, from_me INTEGER,"
                      " is_bulk INTEGER, is_spam INTEGER, is_draft INTEGER, n_rcpt INTEGER);")
    con.execute("INSERT INTO people(id, uid, name) VALUES (1, 'p1', 'Ana')")
    iid = db.identity_id(con, "email", "ana@mail.example")
    con.execute("INSERT INTO person_identities VALUES (1, ?)", (iid,))
    aid = con.execute("INSERT INTO addresses(email, domain) VALUES ('ana@mail.example', 'mail.example')").lastrowid
    con.execute("INSERT INTO messages(id, ts, subject, body, body_new) VALUES (1, 1551700000, 'Reunião', 'x', 'Até')")
    con.execute("INSERT INTO message_addresses VALUES (1, ?, 'from', 'Ana')", (aid,))
    con.execute("INSERT INTO message_flags VALUES (1, 0, 0, 0, 0, 1)")
    snippets = [text_ for _, text_ in classify.snippets(con, 1)]
    assert snippets and snippets[0].endswith("] CONTATO: (assunto: Reunião) Até")
