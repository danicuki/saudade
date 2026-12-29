"""Tests for `contacts.gender` (Step 1: name table, archive cues, overrides, cache, setting).

All names, addresses, phone numbers, and messages are synthetic (`.example`)."""

from __future__ import annotations

import sqlite3

import pytest

from contacts import backup, closeness, db, gender, identity, interactions, kinds, languages, people, pipeline, relations, settings

T0 = 1_750_000_000


def _base_db(path) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.executescript(
        db.CURATED_SCHEMA
        + db.CHAT_SCHEMA
        + db.SOCIAL_SCHEMA
        + db.REGISTRY_SCHEMA
        + db.CARD_SCHEMA
        + db.PEOPLE_SCHEMA
        + db.RAW_SCHEMA
        + identity._DERIVED_SCHEMA
    )
    con.execute("INSERT INTO me(email, source, confirmed) VALUES ('eu@prado.example', 'seed', 1)")
    con.executemany("INSERT INTO label_kinds VALUES (?, ?, 0)", [("Sent", "sent"), ("Drafts", "draft"), ("Spam", "spam")])
    con.execute("INSERT INTO addresses VALUES (1, 'eu@prado.example', 'prado.example')")
    con.execute("INSERT INTO identities VALUES (1, 'email', 'eu@prado.example')")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'pme00001', 'Alex Prado', 1, 'pessoa')")
    con.execute("INSERT INTO person_identities VALUES (1, 1)")
    con.commit()
    return con


def _add_person(con, pid: int, uid: str, name: str, *, email: str | None = None, phone: str | None = None, kind: str = "pessoa"):
    if email:
        aid = pid * 10
        iid = pid * 10
        con.execute("INSERT INTO addresses VALUES (?, ?, ?)", (aid, email, email.split("@")[1]))
        con.execute("INSERT INTO identities VALUES (?, 'email', ?)", (iid, email))
        con.execute("INSERT OR IGNORE INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, ?)", (pid, uid, name, kind))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    if phone:
        iid_p = pid * 10 + 1
        con.execute("INSERT INTO identities VALUES (?, 'phone', ?)", (iid_p, phone))
        con.execute("INSERT OR IGNORE INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, ?)", (pid, uid, name, kind))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid_p))


def _add_mail(con, mid: int, ts: int, from_aid: int, to_aids: list[int], subject: str, body_new: str, *, full_body: str | None = None):
    from_me = 1 if from_aid == 1 else 0
    con.execute(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (mid, f"gm{mid}", f"th{mid}", ts, subject, full_body if full_body is not None else body_new, body_new),
    )
    con.execute("INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, 'from', '')", (mid, from_aid))
    for ta in to_aids:
        con.execute("INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, 'to', '')", (mid, ta))
    n_other_rcpt = sum(1 for ta in to_aids if ta != 1)
    con.execute(
        "INSERT INTO message_flags(message_id, from_me, is_sent, is_draft, is_spam, is_trash, is_chat, is_bulk, n_rcpt)"
        " VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?)",
        (mid, from_me, from_me, n_other_rcpt),
    )


def test_name_table_common_rare_ambiguous_and_cross_country():
    synth = {
        "ana": {"BR": (997, 65), "US": (994, 50)},
        "aaline": {"BR": (1000, 18)},  # rare (< 200 in national census -> likely)
        "ariel": {"BR": (480, 40), "US": (550, 45)},  # used by both -> None
        "andrea": {"BR": (993, 52), "US": (987, 56), "IT": (17, 33)},
        "nicola": {"IT": (0, 26), "GB": (991, 37), "US": (638, 39)},
    }
    in_t, ev = gender.lookup_name("ana", (("BR",),), table=synth)
    assert in_t and ev and ev.gender == "f" and ev.sure is True and ev.source == "name"

    in_t, ev = gender.lookup_name("aaline", (("BR",),), table=synth)
    assert in_t and ev and ev.gender == "f" and ev.sure is False

    in_t, ev = gender.lookup_name("ariel", (("BR",),), table=synth)
    assert in_t and ev is None

    # Cross-country "Andrea": no country context -> None; BR -> f; IT -> m
    in_t, ev_none = gender.lookup_name("andrea", (), table=synth)
    assert in_t and ev_none is None
    _, ev_br = gender.lookup_name("andrea", (("BR",),), table=synth)
    _, ev_it = gender.lookup_name("andrea", (("IT",),), table=synth)
    assert ev_br and ev_br.gender == "f" and ev_br.sure is True
    assert ev_it and ev_it.gender == "m" and ev_it.sure is True

    # Cross-country "Nicola": GB -> f, IT -> m, US -> None (stops at US without falling through to IT!)
    _, nic_gb = gender.lookup_name("nicola", (("GB",),), table=synth)
    _, nic_it = gender.lookup_name("nicola", (("IT",),), table=synth)
    _, nic_us = gender.lookup_name("nicola", (("US",), ("IT",)), table=synth)
    assert nic_gb and nic_gb.gender == "f"
    assert nic_it and nic_it.gender == "m"
    assert nic_us is None


def test_cross_country_resolution_and_ending_fallback_in_db(tmp_path):
    con = _base_db(tmp_path / "g.db")
    try:
        # 2: Andrea speaking Italian -> male
        _add_person(con, 2, "pandrea_it", "Andrea Rossi", email="andrea.r@posta.example")
        # 3: Andrea with Brazilian phone (+55) -> female
        _add_person(con, 3, "pandrea_br", "Andrea Lima", phone="+5511900000003")
        # 4: Name absent from embedded table ("Zorblaxina") -> ending fallback ('f', likely)
        _add_person(con, 4, "pzorblax", "Zorblaxina Exemplo", email="z@mail.example")
        # 5: Ambiguous name in table ending in 'a' ("Sasha" / "Nikita" / "Andrea" with conflicting context)
        # With default_region="JP" and data_languages=["pt", "it"], Andrea has no person cue and BR vs IT conflict -> None (no ending fallback!)
        _add_person(con, 5, "pandrea_unk", "Andrea Exemplo", email="andrea.x@mail.example")

        db.ddl(con, languages.SCHEMA)
        con.execute("INSERT INTO person_language VALUES (2, 'it', 1.0, 120, 4, NULL, NULL, 1)")
        con.commit()

        settings.save({"default_region": "JP", "data_languages": ["pt", "it"]})
        gender.build(con, quiet=True)

        g2 = gender.of_person(con, 2)
        g3 = gender.of_person(con, 3)
        g4 = gender.of_person(con, 4)
        g5 = gender.of_person(con, 5)

        assert g2 and g2["gender"] == "m" and g2["sure"] is True and g2["source"] == "name"
        assert g3 and g3["gender"] == "f" and g3["sure"] is True and g3["source"] == "name"
        assert g4 and g4["gender"] == "f" and g4["sure"] is False and g4["source"] == "name_ending"
        assert g5 is None  # in table -> ending fallback never runs on cross-country conflict
    finally:
        con.close()


def test_messages_self_reference_greetings_and_female_name_vs_obrigado(tmp_path):
    con = _base_db(tmp_path / "msgs.db")
    try:
        # 2: No personal name (initials "K. X."), writes "Obrigada!" once -> likely f
        _add_person(con, 2, "pkx1", "K. X.", email="kx1@mail.example")
        _add_mail(con, 1, T0, 20, [1], "Oi", "Segue o arquivo.\n\nObrigada!")

        # 3: No personal name ("L. Z."), writes "Obrigada" twice -> sure f; quoted "Obrigado" in old body ignored!
        _add_person(con, 3, "plz2", "L. Z.", email="lz2@mail.example")
        _add_mail(con, 2, T0 + 10, 30, [1], "Um", "Muito obrigada pela ajuda.", full_body="Muito obrigada pela ajuda.\n> Obrigado!")
        _add_mail(con, 3, T0 + 20, 30, [1], "Dois", "Fiquei encantada com o resultado.")

        # 4: No personal name ("M. W."), writes "Obrigado" once -> likely m; passive "obrigada a" ignored
        _add_person(con, 4, "pmw1", "M. W.", email="mw1@mail.example")
        _add_mail(con, 4, T0 + 30, 40, [1], "Contrato", "A empresa fica obrigada a entregar amanhã. Que grata surpresa! Obrigado.")

        # 5: No personal name ("R. Q."), writes "Obrigado" twice and never "obrigada" -> sure m
        _add_person(con, 5, "prq2", "R. Q.", email="rq2@mail.example")
        _add_mail(con, 5, T0 + 40, 50, [1], "A", "Obrigado!")
        _add_mail(con, 6, T0 + 50, 50, [1], "B", "Muito obrigado mesmo.")

        # 6: Woman with female Census name ("Beatriz") who writes "Obrigado!" twice -> female name wins!
        _add_person(con, 6, "pbeatriz", "Beatriz Prado", email="bia@mail.example")
        _add_mail(con, 7, T0 + 60, 60, [1], "A", "Obrigado!")
        _add_mail(con, 8, T0 + 70, 60, [1], "B", "Obrigado pela atenção.")

        # 7: Unnamed contact greeted 1-to-1 by owner with "Prezada," -> likely f; colloquial "Cara, tudo bem?" ignored!
        _add_person(con, 7, "pgreet_f", "", email="contato7@mail.example")
        _add_mail(con, 9, T0 + 80, 1, [70], "Convite", "Prezada,\nPodemos conversar amanhã?")

        # 8: Unnamed contact where owner writes colloquial "Cara, tudo bem?" in chat -> NOT female!
        _add_person(con, 8, "pslang", "", phone="+5511900000008")
        con.execute("INSERT INTO chat_threads(id, source, ext_id, title, is_group) VALUES (1, 'whatsapp', 'c1', '', 0)")
        con.execute("INSERT INTO chat_members VALUES (1, 81)")
        con.execute(
            "INSERT INTO chat_messages(id, thread_id, ts, from_me, sender_id, kind, text) VALUES (1, 1, ?, 1, NULL, 'text', 'Cara, tudo bem?')",
            (T0 + 90,),
        )

        # 9: Multi-recipient email ("Prezada Ana,") must NOT stain recipient 9!
        _add_person(con, 9, "pcc", "", email="cc9@mail.example")
        _add_mail(con, 10, T0 + 100, 1, [60, 90], "Grupo", "Prezada Beatriz,\nSegue para vocês dois.")

        con.commit()
        gender.build(con, quiet=True)

        assert gender.of_person(con, 2) == {"gender": "f", "sure": False, "confidence": 0.75, "source": "messages", "n_sources": 1}
        g3 = gender.of_person(con, 3)
        assert g3 and g3["gender"] == "f" and g3["sure"] is True and g3["source"] == "messages"
        g4 = gender.of_person(con, 4)
        assert g4 and g4["gender"] == "m" and g4["sure"] is False and g4["source"] == "messages"
        g5 = gender.of_person(con, 5)
        assert g5 and g5["gender"] == "m" and g5["sure"] is True and g5["source"] == "messages"
        g6 = gender.of_person(con, 6)
        assert g6 and g6["gender"] == "f" and g6["sure"] is True and g6["source"] == "name"
        g7 = gender.of_person(con, 7)
        assert g7 and g7["gender"] == "f" and g7["sure"] is False and g7["source"] == "greeting"
        assert gender.of_person(con, 8) is None
        assert gender.of_person(con, 9) is None
    finally:
        con.close()


def test_cards_kinship_conflicts_organisations_overrides_and_preference(tmp_path):
    con = _base_db(tmp_path / "rules.db")
    try:
        # 2: Card prefix "Dra." on ambiguous/initial name -> f, agenda, sure
        _add_person(con, 2, "pdra", "Dra. K. Silva", email="ks@mail.example")
        # 3: Generational suffix "Filho" on ambiguous name -> m, agenda, sure
        _add_person(con, 3, "pfilho", "Ariel Souza Filho", email="ariel.f@mail.example")
        # 4: Agenda card kinship "Tia" -> f, kinship, sure
        _add_person(con, 4, "ptia", "Tia", phone="+5511900000004")
        con.execute("INSERT INTO cards(id, origin, source, name) VALUES (1, 'agenda', 'vcf', 'Tia')")
        con.execute("INSERT INTO card_identities VALUES (1, 41, NULL, NULL)")
        con.execute("INSERT INTO person_cards VALUES (4, 1)")
        # 5: Equal conflicting greetings (1 Prezada vs 1 Prezado, no name) -> tie -> None
        _add_person(con, 5, "ptie", "", email="tie@mail.example")
        _add_mail(con, 1, T0, 1, [50], "A", "Prezada,\nOi.")
        _add_mail(con, 2, T0 + 10, 1, [50], "B", "Prezado,\nOi.")
        # 6: Organisation with a human-sounding first word ("Ana Clínica Ltda" marked organizacao) -> NEVER gets a row!
        _add_person(con, 6, "porg", "Ana Clínica", email="contato@anaclinica.example", kind="organizacao")

        con.commit()
        gender.build(con, quiet=True)

        assert gender.of_person(con, 2)["gender"] == "f" and gender.of_person(con, 2)["source"] == "agenda"
        assert gender.of_person(con, 3)["gender"] == "m" and gender.of_person(con, 3)["source"] == "agenda"
        assert gender.of_person(con, 4)["gender"] == "f" and gender.of_person(con, 4)["source"] == "kinship"
        assert gender.of_person(con, 5) is None
        assert gender.of_person(con, 6) is None
        assert con.execute("SELECT COUNT(*) FROM person_gender WHERE person_id IN (1, 6)").fetchone()[0] == 0

        # User override: set person 2 ("Dra. K. Silva") to 'm', set person 3 to 'none' (cleared)
        gender.set_said(con, 2, 20, "m")
        gender.set_said(con, 3, 30, "none")
        con.commit()
        assert gender.of_person(con, 2) == {"gender": "m", "sure": True, "confidence": 1.0, "source": "owner", "n_sources": 1}
        assert gender.of_person(con, 3) is None
        assert gender.automatic_of_person(con, 3)["gender"] == "m"

        # Exported in backup.OWNER_TABLES
        exported = backup.export(con)
        assert "owner_gender" in exported["tables"]
        assert len(exported["tables"]["owner_gender"]["rows"]) == 2

        # Survives full table drop + rebuild (simulating people.build_people renumbering)
        con.execute("DROP TABLE person_gender")
        assert gender.ensure(con) is True
        assert gender.ensure(con) is False  # now fresh
        assert gender.of_person(con, 2)["gender"] == "m" and gender.of_person(con, 2)["source"] == "owner"
        assert gender.of_person(con, 3) is None

        # Flipping person 2 to an organisation removes their person_gender row immediately
        kinds.set_said(con, 2, 20, kinds.ORGANIZACAO)
        kinds.apply(con, [2])
        con.commit()
        assert gender.of_person(con, 2) is None
        kinds.set_said(con, 2, 20, kinds.PESSOA)
        kinds.apply(con, [2])
        con.commit()
        assert gender.of_person(con, 2)["gender"] == "m"

        # Turning off preference `estimate_gender` empties person_gender while preserving owner_gender!
        settings.save({"estimate_gender": False})
        gender.ensure(con)
        assert con.execute("SELECT COUNT(*) FROM person_gender").fetchone()[0] == 0
        assert gender.of_person(con, 2) is None
        assert con.execute("SELECT COUNT(*) FROM owner_gender").fetchone()[0] == 2

        # Turning `estimate_gender` back on restores both overrides and automatic estimates
        settings.save({"estimate_gender": True})
        gender.ensure(con)
        assert gender.of_person(con, 2)["gender"] == "m" and gender.of_person(con, 2)["source"] == "owner"
        assert gender.of_person(con, 3) is None
        assert gender.of_person(con, 4)["gender"] == "f"

        # Removing override (`None`) restores automatic rule on person 3
        gender.set_said(con, 3, 30, None)
        con.commit()
        assert gender.of_person(con, 3)["gender"] == "m" and gender.of_person(con, 3)["source"] == "agenda"
    finally:
        con.close()


def test_pipeline_steps_unchanged_and_build_people_populates_person_gender(tmp_path, monkeypatch):
    # No numbered step was added to pipeline.STEPS
    assert all(cmd != "genero" and cmd != "gender" for cmd, _ in pipeline.STEPS)

    db_path = tmp_path / "full.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = db.connect()
    db.ddl(con, db.RAW_SCHEMA + identity._DERIVED_SCHEMA)
    con.execute("INSERT INTO me(email, source, confirmed) VALUES ('eu@prado.example', 'seed', 1)")
    con.execute("INSERT INTO addresses VALUES (1, 'eu@prado.example', 'prado.example'), (2, 'ana@lima.example', 'lima.example')")
    con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new) VALUES (1, 'g1', 't1', ?, 'Oi', 'Oi', 'Oi')", (T0,))
    con.execute("INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (1, 2, 'from', 'Ana Lima'), (1, 1, 'to', 'Alex Prado')")
    identity._derive(con)
    db.set_meta(con, "ingested_at", T0)
    db.set_meta(con, "identified_at", T0)
    con.commit()
    con.close()

    people.build_people()
    con = db.connect()
    try:
        row = con.execute(
            "SELECT p.id, g.gender, g.sure, g.source FROM people p JOIN person_gender g ON g.person_id = p.id WHERE p.is_me = 0"
        ).fetchone()
        assert row is not None
        assert row[1] == "f" and row[2] == 1 and row[3] == "name"
    finally:
        con.close()
