"""Multilingual people, kinship, couples and organisations (Italian and Spanish) plus
false-friend safety on Portuguese text (front D2). Invented names and .example domains only."""

from __future__ import annotations

import json
import sqlite3
import time

import pytest

from contacts import classify, db, lexicon, orgs, owner, relations as rel, resolve, roles_estimate as est, settings, tags

Y = lambda year: int(time.mktime((year, 6, 1, 12, 0, 0, 0, 0, 0)))  # noqa: E731

EXTRA = """
CREATE TABLE closeness (person_id INTEGER PRIMARY KEY, today REAL, peak REAL, peak_from TEXT, peak_to TEXT,
                        first_day TEXT, last_day TEXT, days INTEGER);
CREATE TABLE addresses (id INTEGER PRIMARY KEY, email TEXT, domain TEXT);
CREATE TABLE address_stats (address_id INTEGER, n_in INTEGER, n_in_personal INTEGER, n_out INTEGER,
                            n_out_small INTEGER, n_out_direct INTEGER, first_ts INTEGER, last_ts INTEGER,
                            is_machine INTEGER);
"""


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "synthetic.db")
    monkeypatch.setattr(owner, "positions", lambda: [])
    monkeypatch.setattr(classify, "_owner_surnames", lambda con: {"valenti"})
    c = db.connect()
    c.executescript(db.CARD_SCHEMA + db.PEOPLE_SCHEMA + tags.SCHEMA + EXTRA)
    classify.ensure_schema(c)
    rel.ensure_schema(c)
    add(c, 1, "Marco Valenti", ("email:marco@valenti.example",))
    c.execute("UPDATE people SET is_me = 1 WHERE id = 1")
    yield c
    c.close()


def add(con, pid: int, name: str, idents=None):
    con.execute("INSERT INTO people(id, uid, name) VALUES (?, ?, ?)", (pid, f"u{pid:03d}", name))
    for ident in idents or (f"email:p{pid}@mail.example",):
        kind, value = ident.split(":", 1)
        iid = db.identity_id(con, kind, value)
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))


def group(con, tid: int, title: str, pids: list[int], writers=()):
    con.execute("INSERT INTO chat_threads VALUES (?, 'whatsapp', ?, ?, 1)", (tid, f"g{tid}", title))
    for pid in pids:
        iid = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (pid,)).fetchone()[0]
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid))
    for pid in writers:
        iid = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (pid,)).fetchone()[0]
        con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text)"
                    " VALUES (?, ?, ?, 0, 'text', 'ciao')", (tid, Y(2024), iid))


# --- names: particles, titles and suffixes in Italian and Spanish -------------------------------

def test_italian_and_spanish_name_particles_titles_and_suffixes():
    # Italian particles and titles.
    assert resolve.tokens("Dott. Marco Dell'Acqua") == (("marco", "acqua"), "")
    assert resolve.tokens("Dott.ssa Giulia Della Valle") == (("giulia", "valle"), "")
    assert resolve.tokens("Avv. Carlo Degli Esposti") == (("carlo", "esposti"), "")
    assert resolve.tokens("Arch. Elena Dal Pozzo") == (("elena", "pozzo"), "")
    assert resolve.tokens("Ing. Paolo Dalle Molle") == (("paolo", "molle"), "")
    assert resolve.tokens("Sig. Marco Di Maria") == (("marco", "maria"), "")
    assert resolve.tokens("Sigra Chiara Di Maria") == (("chiara", "maria"), "")
    assert resolve.tokens("Prof.ssa Silvia Dello Russo") == (("silvia", "russo"), "")
    assert rel._tokens("Marco Dell'Acqua") == ["marco", "acqua"]
    assert rel._tokens("Carlo Degli Esposti") == ["carlo", "esposti"]

    # Spanish particles, titles and generational suffix.
    assert resolve.tokens("Lic. Juan de los Santos") == (("juan", "santos"), "")
    assert resolve.tokens("Ing. María de las Casas") == (("maria", "casas"), "")
    assert resolve.tokens("Arq. José Ortega y Gasset") == (("jose", "ortega", "gasset"), "")
    assert resolve.tokens("Dra. Ana Núñez e Ibáñez") == (("ana", "nunez", "ibanez"), "")
    assert resolve.tokens("Juan García hijo") == (("juan", "garcia"), "hijo")
    assert resolve.tokens("Juan García") == (("juan", "garcia"), "")
    assert rel._tokens("Juan García hijo") == ["juan", "garcia"]
    assert rel._tokens("Juan de los Santos") == ["juan", "santos"]

    # Non-Romance surnames and first names must not be eaten by Italian/Spanish particles or titles.
    assert resolve.tokens("Wei Li") == (("wei", "li"), "")
    assert resolve.tokens("Mei Lo") == (("mei", "lo"), "")
    assert resolve.tokens("Don Smith") == (("don", "smith"), "")


def test_spanish_hijo_suffix_prevents_merging_father_and_son():
    a = resolve.Person(1, "u1", False, idents=[1])
    b = resolve.Person(2, "u2", False, idents=[2])
    resolve._add_name(a, "Carlos Mendoza", "saved")
    resolve._add_name(b, "Carlos Mendoza hijo", "saved")
    matcher = resolve.Matcher({1: a, 2: b})
    matcher.generate()
    pair = matcher.pairs[(1, 2)]
    features = matcher.features(1, 2, pair)
    assert features.get("suffix_clash") is True
    assert features["points"]["suffix_clash"] == resolve.POINTS["suffix_clash"]
    assert not resolve.auto_ok(features, resolve.prior_of(features), None)


# --- kinship and couples in Italian and Spanish -------------------------------------------------

def test_italian_kinship_cards_groups_and_owner_vocabulary(con):
    settings.save({"language": "it", "data_languages": ["it"]})
    add(con, 2, "Giulia Bianchi")
    add(con, 3, "Matteo Rossi")
    add(con, 4, "Sofia Rossi")
    add(con, 5, "Lorenzo Verdi")
    add(con, 6, "Chiara Conti")
    add(con, 7, "Paolo Conti")
    add(con, 8, "Elena Neri")

    # Italian cards naming another person with Italian connectors ("di", "della", "del").
    for pid, card_name in (
        (2, "Giulia (moglie di Matteo Rossi)"),
        (4, "Sofia (figlia di Matteo Rossi)"),
        (5, "Lorenzo (cognato della Giulia Bianchi)"),
        (6, "Chiara (nipote del Matteo Rossi)"),
    ):
        cid = db.add_card(con, "agenda", "rubrica.vcf", [], name=card_name)
        con.execute("INSERT INTO person_cards VALUES (?, ?)", (pid, cid))

    # Italian family group title ("Cugini e zii") recognised by both relations and roles_estimate.
    group(con, 1, "Cugini e zii", [1, 7, 8], writers=(7, 8))
    con.commit()

    rel.build(con, quiet=True)
    assert rel.pair_view(con, 3, 2)["relation"] == "conjuge"
    assert rel.pair_view(con, 3, 4)["relation"] == "filha"
    assert rel.pair_view(con, 2, 5)["relation"] == "cunhado"
    # Italian "nipote" is ambiguous (grandchild or nephew/niece): stays generic family asking which kin.
    nipote = rel.pair_view(con, 3, 6)
    assert nipote["relation"] == "familia" and nipote["ask_kin"] is True

    # Group title recognised in both relations (stored grupo_familia piece) and roles_estimate.
    fam_rows = con.execute(
        "SELECT relation, p, reason_codes FROM person_relations WHERE uid_a = 'u007' AND uid_b = 'u008'"
        " AND relation = 'familia' AND source = 'regra'"
    ).fetchall()
    assert fam_rows and any(r["code"] == "grupo_familia" for r in json.loads(fam_rows[0][2]))
    assert {7, 8} <= est.family_group_people(con, set())

    # Owner's own Italian words (address-book names and notes).
    assert rel._kin_word("Mamma") == ("genitor", "f")
    assert rel._kin_word("Babbo") == ("genitor", "m")
    assert rel._kin_word("Papà") == ("genitor", "m")
    assert rel._kin_word("Padre") == ("genitor", "m")
    assert rel._kin_word("Madre") == ("genitor", "f")
    assert rel._kin_word("Zio Gianni") == ("tio", "m")
    assert rel._kin_word("Nipote Marco") == ("parente", None)
    assert rel._kin_word("Vive a Torino; mia cognata, medico", note=True) == ("cunhado", "f")
    assert rel._kin_word("Mio cugino, abita a Bologna", note=True) == ("primo", "m")
    assert rel._kin_word("Sento sempre mio papà la domenica", note=True) == ("genitor", "m")
    assert rel._kin_word("Amico dei miei fratelli", note=True) is None
    # Connectors and business names must not trigger owner kinship.
    assert rel._kin_word("Madre dello sposo") is None
    assert rel._kin_word("Figlio dell'amico") is None
    assert rel._kin_word("Compagno di classe") is None
    assert rel._kin_word("Fratello Ristorante") is None


def test_spanish_kinship_cards_groups_and_owner_vocabulary(con):
    settings.save({"language": "es", "data_languages": ["es"]})
    add(con, 2, "Lucía Morales")
    add(con, 3, "Diego Navarro")
    add(con, 4, "Sofía Navarro")
    add(con, 5, "Javier Herrera")
    add(con, 6, "Carmen Ruiz")
    add(con, 7, "Pablo Ruiz")

    for pid, card_name in (
        (2, "Lucía (pareja de Diego Navarro)"),
        (4, "Sofía (hija del Diego Navarro)"),
        (5, "Javier (cuñado de la Lucía Morales)"),
    ):
        cid = db.add_card(con, "agenda", "contactos.vcf", [], name=card_name)
        con.execute("INSERT INTO person_cards VALUES (?, ?)", (pid, cid))

    group(con, 1, "Los abuelos y nietos", [1, 6, 7], writers=(6, 7))
    con.commit()

    rel.build(con, quiet=True)
    assert rel.pair_view(con, 3, 2)["relation"] == "conjuge"
    assert rel.pair_view(con, 3, 4)["relation"] == "filha"
    assert rel.pair_view(con, 2, 5)["relation"] == "cunhado"
    assert {6, 7} <= est.family_group_people(con, set())

    # Owner's own Spanish words (address-book names and notes).
    assert rel._kin_word("Mamá") == ("genitor", "f")
    assert rel._kin_word("Papá") == ("genitor", "m")
    assert rel._kin_word("Padre") == ("genitor", "m")
    assert rel._kin_word("Madre") == ("genitor", "f")
    assert rel._kin_word("Hermana Lucía") == ("irmao", "f")
    assert rel._kin_word("Abuela Rosa") == ("avo", "f")
    assert rel._kin_word("Vive en Valencia; mi cuñada", note=True) == ("cunhado", "f")
    assert rel._kin_word("Mi primo, vive en Sevilla", note=True) == ("primo", "m")
    assert rel._kin_word("Hablo con mi papá todos los días", note=True) == ("genitor", "m")
    assert rel._kin_word("Mi pareja desde 2019", note=True) == ("conjuge", None)
    assert rel._kin_word("Amiga de mis primos", note=True) is None
    assert rel._kin_word("Hermana de Carlos") is None
    assert rel._kin_word("Hermano Tienda") is None


def test_italian_nipote_in_owner_kin_does_not_deduce_wrong_inverse(con):
    """Italian 'nipote' (grandchild OR nephew/niece) maps to 'parente' in kin.owner so deduce()
    never invents an uncle or grandparent fact from it."""
    settings.save({"language": "it", "data_languages": ["it"]})
    add(con, 2, "Giulia Valenti")
    add(con, 3, "Matteo Valenti")
    cid = db.add_card(con, "agenda", "rubrica.vcf", [], name="Nipote Giulia")
    con.execute("INSERT INTO person_cards VALUES (2, ?)", (cid,))
    rel.set_owner(con, 1, 3, "conjuge")
    con.commit()

    assert rel.owner_kin(con)[2] == ("parente", None)
    rel.deduce(con)
    assert rel.pair_view(con, 3, 2) is None


# --- organisations, desk emails and landline labels in Italian and Spanish ----------------------

def test_italian_and_spanish_desk_addresses_and_business_names():
    settings.save({"data_languages": ["it"]})
    for local in ("assistenza", "supporto", "info", "contatti", "vendite", "commerciale", "amministrazione",
                  "fatturazione", "contabilita", "prenotazioni", "ufficio", "ufficiostampa", "segreteria",
                  "servizioclienti", "risorseumane", "acquisti", "ordini", "ciao"):
        assert orgs.desk_address(local), local
    for name in ("Rossi S.r.l.", "Rossi Srl", "Ferrari S.p.A.", "Bianchi S.n.c.", "Verdi S.a.s.",
                 "Fondazione Arte", "Associazione Musica", "Azienda Agricola Sole", "Studio Legale Conti",
                 "Impresa Edile Nord", "Speranza Onlus", "Ristorante Da Mario"):
        assert orgs.business_name(name), name
    assert not orgs.business_name("Marco Rossi")
    assert not orgs.desk_address("marco.rossi")
    assert not orgs.desk_address("soporte")        # Spanish off when only Italian is enabled

    settings.save({"data_languages": ["es"]})
    for local in ("soporte", "atencion", "atencionclientes", "ayuda", "contacto", "info", "ventas",
                  "comercial", "administracion", "facturacion", "contabilidad", "reservas", "oficina",
                  "secretaria", "prensa", "rrhh", "compras", "pedidos", "hola"):
        assert orgs.desk_address(local), local
    for name in ("Talleres Sur S.L.", "Soluciones Norte S.L.U.", "Iberia S.A.U.", "Grupo Norte S.A. de C.V.",
                 "Comercial Sur S. de R.L.", "Fundación Cultura", "Asociación Vecinos", "Empresa Textil Sol",
                 "Sociedad Médica", "Estudio Jurídico Soler", "Tienda Central"):
        assert orgs.business_name(name), name
    assert not orgs.business_name("Ana García")
    assert not orgs.desk_address("assistenza")     # Italian off when only Spanish is enabled


def test_italian_and_spanish_org_keys_company_keys_and_landline_labels():
    settings.save({"data_languages": ["pt", "en", "it", "es"]})
    assert rel.org_key("Rossi S.r.l.") == rel.org_key("Rossi Srl") == "rossi"
    assert rel.org_key("Ferrari S.p.A.") == "ferrari"
    assert rel.org_key("Talleres Sur S.L.") == "talleres sur"
    assert rel.org_key("Grupo Norte S.A. de C.V.") == "norte"
    assert rel.org_key("Libero professionista") == ""
    assert rel.org_key("Pensionato") == ""
    assert rel.org_key("Jubilado") == ""
    assert rel.org_key("Por cuenta propia") == ""

    assert "ferrari" in est.company_keys("Ferrari Automobili S.p.A.")
    assert "banca" not in est.company_keys("Banca Intesa S.p.A.")
    assert "soler" in est.company_keys("Soler Ingeniería S.L.")
    assert "estudio" not in est.company_keys("Estudio Jurídico Soler S.L.")
    assert est.org_tokens("R&D Labs") == ["r", "d", "labs"]

    for label in ("Fisso", "Abitazione", "Fijo", "Domicilio"):
        assert rel._landline("+39021234567", label), label


# --- false-friend safety on Portuguese text (and cross-language notes) --------------------------

def test_false_friend_notes_are_present_on_it_and_es_tables():
    def note(lang: str, key: str, word: str):
        found = [n for w, _, n in lexicon.entries(key, lang) if w == word]
        assert found and found[0] is not None, (lang, key, word)
        return found[0]

    for lang in ("it", "es"):
        assert "pt" in note(lang, "kin.card", "padre").not_in
        assert "pt" in note(lang, "kin.card", "madre").not_in
        assert "pt" in note(lang, "kin.card", "papa").not_in
        for word in ("padre", "madre", "papa"):
            n = note(lang, "kin.owner", word)
            assert "pt" in n.not_in and n.alone is True

    assert set(note("it", "kin.card", "genero").not_in) == {"pt", "es"}
    assert set(note("it", "kin.owner", "genero").not_in) == {"pt", "es"}
    assert note("it", "kin.card", "compagno").owner_only is True
    assert note("it", "kin.card", "nipote").why
    assert "pt" in note("es", "kin.card", "mama").not_in
    assert note("es", "kin.card", "mujer").owner_only is True
    assert note("es", "kin.card", "tia").owner_only is True
    assert note("es", "kin.owner", "tia").owner_only is True
    assert "it" in note("es", "kin.card", "primo").not_in
    assert "it" in note("es", "kin.card", "prima").not_in


def test_portuguese_false_friends_are_not_misclassified_with_it_and_es_enabled(con):
    settings.save({"language": "pt", "data_languages": ["pt", "en", "it", "es"]})

    # Portuguese owner: religious titles and Pope never become father/mother.
    for lang in ("pt", "it", "es", "fr"):
        settings.save({"language": lang, "data_languages": ["pt", "en", "it", "es"]})
        for title_name in ("Padre Marcos", "Madre Teresa", "Papa Francisco", "Papa Francesco"):
            assert rel._kin_word(title_name) is None, (lang, title_name)

    # Non-owner lookups drop owner_only names ("Nora", "Tia", "Mae", "Mujer", "Compagno").
    non_owner_kin = lexicon.mapping("kin.owner", ("pt", "en", "it", "es"), owner=False)
    for first_name in ("nora", "tia", "mae", "compagno", "compagna"):
        assert first_name not in non_owner_kin, first_name
    non_owner_card_es = lexicon.mapping("kin.card", ("es",), owner=False)
    assert "tia" not in non_owner_card_es and "mujer" not in non_owner_card_es

    # Strict mode drops cross-language false friends when Portuguese / Italian are active together.
    strict_pt = lexicon.mapping("kin.card", ("pt", "en", "it", "es"), strict=True)
    for word in ("padre", "madre", "papa", "mama", "genero"):
        assert word not in strict_pt, word
    strict_it_es = lexicon.mapping("kin.card", ("es", "it"), strict=True)
    for word in ("primo", "prima", "genero"):
        assert word not in strict_it_es, word

    # End-to-end PT owner address book: "Padre Marcos", "Madre Teresa", "Papa Francisco" never enter owner_kin.
    settings.save({"language": "pt", "data_languages": ["pt", "en", "it", "es"]})
    add(con, 2, "Padre Marcos")
    add(con, 3, "Madre Teresa")
    add(con, 4, "Papa Francisco")
    for pid, name in ((2, "Padre Marcos"), (3, "Madre Teresa"), (4, "Papa Francisco")):
        cid = db.add_card(con, "agenda", "contatos.vcf", [], name=name)
        con.execute("INSERT INTO person_cards VALUES (?, ?)", (pid, cid))
    con.commit()
    assert rel.owner_kin(con) == {}


# --- coordination with I1/I5 (menu group codes) and structured reason codes ---------------------

def test_relations_menu_carries_stable_group_codes_and_keeps_portuguese_labels():
    groups = rel.menu()
    assert [(g["code"], g["group"]) for g in groups] == [
        ("familia", "Família"),
        ("outros", "Outros"),
        ("nenhuma", ""),
    ]
    assert rel.kin_menu() == [groups[0]]
    assert groups[0]["items"][0] == {"relation": "conjuge", "label": "cônjuge"}


def test_relations_structured_reason_codes_and_schema_migration(con, tmp_path):
    add(con, 2, "Ana Corvelo Valenti")
    add(con, 3, "Bruno Valenti")
    group(con, 1, "Família Valenti", [1, 2, 3], writers=(2, 3))
    con.commit()

    rel.build(con, quiet=True)
    couple = rel.pair_view(con, 2, 3)
    assert couple["relation"] == "conjuge"
    codes = {r["code"] for r in couple["reason_codes"]}
    assert "sobrenome_casado" in codes
    assert "grupo_familia" in codes

    # Owner word carries structured reason code {"code": "dono"}.
    rel.set_owner(con, 2, 3, "conjuge")
    said = rel.pair_view(con, 2, 3)
    assert said["reason"] == "você disse"
    assert said["reason_codes"] == [{"code": "dono"}]

    # Deduction carries structured premises.
    add(con, 4, "Marta Valenti")
    rel.set_owner(con, 2, 4, "mae")
    rel.deduce(con)
    inlaw = rel.pair_view(con, 3, 4)
    assert inlaw["relation"] == "sogra"
    assert inlaw["reason_codes"][0]["code"] == "deducao"
    assert len(inlaw["reason_codes"][0]["premises"]) == 2

    # Old database without reason_codes migrates cleanly and decodes NULL as [].
    old = sqlite3.connect(tmp_path / "legacy.db")
    old.executescript(db.CARD_SCHEMA + db.PEOPLE_SCHEMA)
    old.executescript("""
        CREATE TABLE owner_relations (ident_a INTEGER NOT NULL, ident_b INTEGER NOT NULL,
            relation TEXT NOT NULL, created_at INTEGER, holder INTEGER, PRIMARY KEY (ident_a, ident_b));
        CREATE TABLE person_relations (uid_a TEXT NOT NULL, uid_b TEXT NOT NULL, relation TEXT NOT NULL,
            p REAL NOT NULL, source TEXT NOT NULL, reason TEXT, created_at INTEGER, input_hash TEXT,
            holder_uid TEXT, PRIMARY KEY (uid_a, uid_b, relation, source));
    """)
    rel._READY.clear()
    rel.ensure_schema(old)
    assert "reason_codes" in {r[1] for r in old.execute("PRAGMA table_info(person_relations)")}
    old.close()


def test_relations_reasons_and_conflicts_render_in_english_without_losing_decisions(con):
    from contacts import i18n
    from contacts.web import relations_api

    add(con, 2, "Ana Corvelo Valenti")
    add(con, 3, "Bruno Valenti")
    add(con, 4, "Marta Valenti")
    group(con, 1, "Família Valenti", [1, 2, 3], writers=(2, 3))
    con.commit()

    rel.build(con, quiet=True)
    with i18n.using("en"):
        couple = relations_api.localize_relation(rel.pair_view(con, 2, 3))
        assert "uses" in couple["reason"] and "family group" in couple["reason"]
        assert "usa o sobrenome" not in couple["reason"] and "grupo de família" not in couple["reason"]

    # Owner decisions survive and deduce localized English premises and logic-conflict warnings.
    rel.set_owner(con, 2, 3, "conjuge")
    rel.set_owner(con, 2, 4, "mae")
    rel.deduce(con)
    with i18n.using("en"):
        said = relations_api.localize_relation(rel.pair_view(con, 2, 3))
        assert said["band"] == "dono" and said["reason"] == "you said"
        inlaw = relations_api.localize_relation(rel.pair_view(con, 3, 4))
        assert inlaw["label"] == "mother-in-law"
        assert inlaw["reason"].startswith("because ") and "porque " not in inlaw["reason"]

    # If the owner marks something that disagrees with deduction, his word wins and the conflict note is in English.
    rel.set_owner(con, 3, 4, "tia")
    rel.deduce(con)
    with i18n.using("en"):
        disagree = relations_api.localize_relation(rel.pair_view(con, 3, 4))
        assert disagree["band"] == "dono" and disagree["label"] == "aunt"
        assert disagree["conflict"] and "by logic this would be mother-in-law" in disagree["conflict"]
        assert "pela lógica" not in disagree["conflict"]
