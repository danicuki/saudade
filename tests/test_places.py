"""Tests for `contacts.places` (Step 1: embedded GeoNames + Natural Earth lookup, 200-text
synthetic benchmark, offline phone geocoding, multi-source evidence combination, and
identity-anchored `owner_place` overrides).

All names, addresses, handles, and phone numbers are synthetic (`.example`, NANPA 555-01xx,
Ofcom TV/drama ranges, and synthetic zero-padded subscriber numbers)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from contacts import backup, db, i18n, identity, kinds, people, pipeline, places

T0 = 1_750_000_000

# 200 synthetic free-text strings across 7 realistic categories:
# (text, expected_country_or_None, expected_canonical_city_or_None)
# When expected_country is not None and expected_city is None, expects country-level or region-level
# resolution (`city is None`).
BENCHMARK_200: tuple[tuple[str, str | None, str | None], ...] = (
    # --- A. 40 unambiguous world cities & exonyms (accents, casing, languages) ---
    ("Lisboa", "PT", "Lisbon"),
    ("lisbon", "PT", "Lisbon"),
    ("Porto", "PT", "Porto"),
    ("Coimbra", "PT", "Coimbra"),
    ("Braga", "PT", "Braga"),
    ("Funchal", "PT", "Funchal"),
    ("São Paulo", "BR", "São Paulo"),
    ("sao paulo", "BR", "São Paulo"),
    ("RIO DE JANEIRO", "BR", "Rio de Janeiro"),
    ("Campinas", "BR", "Campinas"),
    ("Belo Horizonte", "BR", "Belo Horizonte"),
    ("Florianópolis", "BR", "Florianópolis"),
    ("florianopolis", "BR", "Florianópolis"),
    ("Curitiba", "BR", "Curitiba"),
    ("Porto Alegre", "BR", "Porto Alegre"),
    ("Recife", "BR", "Recife"),
    ("Salvador", "BR", "Salvador"),
    ("Brasília", "BR", "Brasília"),
    ("Fortaleza", "BR", "Fortaleza"),
    ("Manaus", "BR", "Manaus"),
    ("Madrid", "ES", "Madrid"),
    ("Barcelona", "ES", "Barcelona"),
    ("Sevilla", "ES", "Sevilla"),
    ("Bilbao", "ES", "Bilbao"),
    ("Milano", "IT", "Milan"),
    ("Milão", "IT", "Milan"),
    ("Torino", "IT", "Turin"),
    ("Firenze", "IT", "Florence"),
    ("Florença", "IT", "Florence"),
    ("Napoli", "IT", "Naples"),
    ("München", "DE", "Munich"),
    ("Munique", "DE", "Munich"),
    ("Köln", "DE", "Köln"),
    ("Zürich", "CH", "Zürich"),
    ("Zurique", "CH", "Zürich"),
    ("Genève", "CH", "Geneva"),
    ("København", "DK", "Copenhagen"),
    ("Tóquio", "JP", "Tokyo"),
    ("Buenos Aires", "AR", "Buenos Aires"),
    ("Montevideo", "UY", "Montevideo"),
    # --- B. 40 city + state/region/country & punctuation formats ---
    ("São Paulo - SP", "BR", "São Paulo"),
    ("São Paulo, SP, Brasil", "BR", "São Paulo"),
    ("Campinas - SP", "BR", "Campinas"),
    ("Campinas (SP)", "BR", "Campinas"),
    ("Vitória - ES", "BR", "Vitória"),
    ("Vitória, ES, Brasil", "BR", "Vitória"),
    ("Belém - PA", "BR", "Belém"),
    ("Niterói, RJ", "BR", "Niterói"),
    ("Joinville, SC", "BR", "Joinville"),
    ("Uberlândia - MG", "BR", "Uberlândia"),
    ("Ribeirão Preto, SP", "BR", "Ribeirão Preto"),
    ("São José dos Campos - SP", "BR", "São José dos Campos"),
    ("João Pessoa, PB", "BR", "João Pessoa"),
    ("Maceió, AL", "BR", "Maceió"),
    ("Natal - RN", "BR", "Natal"),
    ("Lisboa, Portugal", "PT", "Lisbon"),
    ("Porto, PT", "PT", "Porto"),
    ("Coimbra - Portugal", "PT", "Coimbra"),
    ("San Francisco, CA", "US", "San Francisco"),
    ("Austin, TX", "US", "Austin"),
    ("Austin, TX, USA", "US", "Austin"),
    ("Seattle, WA", "US", "Seattle"),
    ("Chicago, IL", "US", "Chicago"),
    ("Miami, FL", "US", "Miami"),
    ("Denver, CO", "US", "Denver"),
    ("Atlanta, GA", "US", "Atlanta"),
    ("Toronto, ON", "CA", "Toronto"),
    ("Toronto, ON, Canada", "CA", "Toronto"),
    ("Vancouver, BC", "CA", "Vancouver"),
    ("Montréal, QC", "CA", "Montréal"),
    ("Melbourne, VIC", "AU", "Melbourne"),
    ("Sydney, NSW, Australia", "AU", "Sydney"),
    ("Guadalajara, Jalisco, México", "MX", "Guadalajara"),
    ("Córdoba, Argentina", "AR", "Córdoba"),
    ("Córdoba, España", "ES", "Córdoba"),
    ("Bologna, Italia", "IT", "Bologna"),
    ("Lyon, France", "FR", "Lyon"),
    ("Lisboa (Remoto)", "PT", "Lisbon"),
    ("Sao Paulo SP", "BR", "São Paulo"),
    ("Austin TX", "US", "Austin"),
    # --- C. 30 countries, states/provinces, city-states & flag emojis ---
    ("Brasil", "BR", None),
    ("Brazil", "BR", None),
    ("Portugal", "PT", None),
    ("Espanha", "ES", None),
    ("Itália", "IT", None),
    ("Alemanha", "DE", None),
    ("França", "FR", None),
    ("Reino Unido", "GB", None),
    ("UK", "GB", None),
    ("USA", "US", None),
    ("EUA", "US", None),
    ("Estados Unidos", "US", None),
    ("Canadá", "CA", None),
    ("Argentina", "AR", None),
    ("Japão", "JP", None),
    ("Austrália", "AU", None),
    ("Irlanda", "IE", None),
    ("Suíça", "CH", None),
    ("Países Baixos", "NL", None),
    ("SP, Brasil", "BR", None),
    ("RJ, Brasil", "BR", None),
    ("Minas Gerais", "BR", None),
    ("Minas Gerais, Brasil", "BR", None),
    ("Santa Catarina", "BR", None),
    ("Goiás, Brasil", "BR", None),
    ("California", "US", None),
    ("California, USA", "US", None),
    ("Ontario", "CA", None),
    ("Singapore", "SG", "Singapore"),
    ("🇧🇷", "BR", None),
    # --- D. 25 metropolitan wrappers & colloquial abbreviations ---
    ("Bay Area", "US", "San Francisco"),
    ("SF Bay Area", "US", "San Francisco"),
    ("Silicon Valley", "US", "San Jose"),
    ("NYC", "US", "New York City"),
    ("Nova York", "US", "New York City"),
    ("Nova Iorque", "US", "New York City"),
    ("Manhattan", "US", "New York City"),
    ("Brooklyn", "US", "New York City"),
    ("Washington, DC", "US", "Washington"),
    ("GTA", "CA", "Toronto"),
    ("Greater London", "GB", "London"),
    ("Greater Boston", "US", "Boston"),
    ("São Paulo e Região", "BR", "São Paulo"),
    ("Região Metropolitana de Campinas", "BR", "Campinas"),
    ("Grande Porto", "PT", "Porto"),
    ("Sampa", "BR", "São Paulo"),
    ("Floripa", "BR", "Florianópolis"),
    ("BH", "BR", "Belo Horizonte"),
    ("POA", "BR", "Porto Alegre"),
    ("BSB", "BR", "Brasília"),
    ("CDMX", "MX", "Mexico City"),
    ("Ciudad de México", "MX", "Mexico City"),
    ("CABA", "AR", "Buenos Aires"),
    ("BCN", "ES", "Barcelona"),
    ("Município de Curitiba", "BR", "Curitiba"),
    # --- E. 25 homonyms (15 explicitly disambiguated + 10 by clear population ratio) ---
    ("Cambridge, MA", "US", "Cambridge"),
    ("Cambridge, UK", "GB", "Cambridge"),
    ("Cambridge (United Kingdom)", "GB", "Cambridge"),
    ("Valência, Espanha", "ES", "Valencia"),
    ("Valencia, Venezuela", "VE", "Valencia"),
    ("San José, Costa Rica", "CR", "San José"),
    ("San Jose, CA", "US", "San Jose"),
    ("Alexandria, Egypt", "EG", "Alexandria"),
    ("Alexandria, VA", "US", "Alexandria"),
    ("Toledo, PR", "BR", "Toledo"),
    ("Toledo, Spain", "ES", "Toledo"),
    ("Santiago, Chile", "CL", "Santiago"),
    ("Santiago de Compostela, Espanha", "ES", "Santiago de Compostela"),
    ("Springfield, IL", "US", "Springfield"),
    ("Lisboa 🇵🇹", "PT", "Lisbon"),
    ("Paris", "FR", "Paris"),
    ("London", "GB", "London"),
    ("Londres", "GB", "London"),
    ("Roma", "IT", "Rome"),
    ("Rome", "IT", "Rome"),
    ("Berlim", "DE", "Berlin"),
    ("Moscou", "RU", "Moscow"),
    ("Dublin", "IE", "Dublin"),
    ("Lima", "PE", "Lima"),
    ("Viena", "AT", "Vienna"),
    # --- F. 10 ambiguous homonyms (2 same-country -> country-only, 8 cross-country -> None) ---
    ("Springfield", "US", None),
    ("Springfield, USA", "US", None),
    ("Cambridge", None, None),
    ("San José", None, None),
    ("Valência", None, None),
    ("Georgetown", "GY", "Georgetown"),
    ("Victoria", None, None),
    ("Santa Maria", None, None),
    ("Brest", None, None),
    ("Toledo", None, None),
    # --- G. 30 jokes, vague strings, remote-only, continents, URLs & handles -> None ---
    ("o mundo", None, None),
    ("cidadão do mundo", None, None),
    ("internet", None, None),
    ("na internet", None, None),
    ("remote", None, None),
    ("remoto", None, None),
    ("100% remoto", None, None),
    ("work from home", None, None),
    ("home office", None, None),
    ("em casa", None, None),
    ("anywhere", None, None),
    ("everywhere", None, None),
    ("nowhere", None, None),
    ("por aí", None, None),
    ("Earth", None, None),
    ("Planeta Terra", None, None),
    ("Mars", None, None),
    ("Marte", None, None),
    ("na Lua", None, None),
    ("Narnia", None, None),
    ("Wakanda", None, None),
    ("Hogwarts", None, None),
    ("Gotham City", None, None),
    ("no seu coração", None, None),
    ("Europa", None, None),
    ("América Latina", None, None),
    ("https://exemplo.example/perfil", None, None),
    ("www.site.example", None, None),
    ("@usuario_falso", None, None),
    ("N/A", None, None),
)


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
    con.execute("INSERT INTO addresses VALUES (1, 'eu@prado.example', 'prado.example')")
    con.execute("INSERT INTO identities VALUES (1, 'email', 'eu@prado.example')")
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (1, 'pme00001', 'Alex Prado', 1, 'pessoa')")
    con.execute("INSERT INTO person_identities VALUES (1, 1)")
    con.commit()
    return con


def _add_person(
    con,
    pid: int,
    uid: str,
    name: str,
    *,
    email: str | None = None,
    phones: tuple[str, ...] = (),
    kind: str = "pessoa",
    n_in: int = 1,
    n_out: int = 1,
):
    con.execute(
        "INSERT OR IGNORE INTO people(id, uid, name, is_me, kind, n_in_personal, n_out) VALUES (?, ?, ?, 0, ?, ?, ?)",
        (pid, uid, name, kind, n_in, n_out),
    )
    if email:
        aid = pid * 20
        iid = pid * 20
        con.execute("INSERT INTO addresses VALUES (?, ?, ?)", (aid, email, email.split("@")[1]))
        con.execute("INSERT INTO identities VALUES (?, 'email', ?)", (iid, email))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    for idx_p, ph in enumerate(phones):
        iid_p = pid * 20 + 1 + idx_p
        con.execute("INSERT INTO identities VALUES (?, 'phone', ?)", (iid_p, ph))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid_p))


def test_resolve_200_synthetic_benchmark():
    assert len(BENCHMARK_200) == 200
    mismatches: list[str] = []
    for raw, want_cc, want_city in BENCHMARK_200:
        got = places.resolve(raw)
        if want_cc is None:
            if got is not None:
                mismatches.append(f"{raw!r}: expected None, got {got}")
        else:
            if got is None:
                mismatches.append(f"{raw!r}: expected ({want_cc}, {want_city}), got None")
                continue
            assert -90.0 <= got.lat <= 90.0 and -180.0 <= got.lon <= 180.0, (raw, got)
            if got.country != want_cc or got.city != want_city:
                mismatches.append(f"{raw!r}: expected ({want_cc}, {want_city}), got ({got.country}, {got.city})")

    accuracy = (len(BENCHMARK_200) - len(mismatches)) / len(BENCHMARK_200)
    assert accuracy >= 0.98, f"accuracy={accuracy:.1%} ({len(mismatches)} mismatches):\n" + "\n".join(mismatches)


def test_phone_place_offline_geocoding():
    # NANPA 555-01xx FCC fictional numbers + Ofcom UK drama numbers
    sf = places.phone_place("+14155550101")
    assert sf is not None and sf.country == "US" and sf.region == "CA" and sf.city == "San Francisco"

    # Area code 617 spans Boston/Cambridge/Newton, so libphonenumber gives state-level "Massachusetts"
    bos = places.phone_place("+16175550102")
    assert bos is not None and bos.country == "US" and bos.region == "MA" and bos.city is None

    lon = places.phone_place("+442079460001")
    assert lon is not None and lon.country == "GB" and lon.city == "London"

    uk_mob = places.phone_place("+447700900001")
    assert uk_mob is not None and uk_mob.country == "GB" and uk_mob.city is None

    # Synthetic zero-padded numbers for BR mobile (state-only, never false city) vs BR/PT landlines
    br_mob = places.phone_place("+5511900000001")
    assert br_mob is not None and br_mob.country == "BR" and br_mob.region == "SP" and br_mob.city is None

    br_fix = places.phone_place("+551930000001")
    assert br_fix is not None and br_fix.country == "BR" and br_fix.region == "SP" and br_fix.city == "Vinhedo"

    pt_fix = places.phone_place("+351210000001")
    assert pt_fix is not None and pt_fix.country == "PT" and pt_fix.city == "Lisbon"

    assert places.phone_place("") is None
    assert places.phone_place("lid:123456") is None
    assert places.phone_place("not-a-phone") is None


def test_evidence_rules_two_country_phones_declared_recency_and_homonyms(tmp_path):
    con = _base_db(tmp_path / "ev.db")
    try:
        # 2: Lone phone -> likely ("provável"), never silence
        _add_person(con, 2, "pphone_only", "Clara Inventada", phones=("+447700900002",))

        # 3: Two phones from two different countries, no declared place -> two evidences, no winner!
        _add_person(con, 3, "ptwo_phones", "Bruno Fictício", phones=("+447700900003", "+14155550103"))

        # 4: Declared place ("Lisboa") beats old foreign phone ("+447700900004") -> PT, Lisbon, sure
        _add_person(con, 4, "pdecl_vs_ph", "Helena Exemplo", email="helena@mail.example", phones=("+447700900004",))
        con.execute("INSERT INTO cards(id, origin, source, name, city) VALUES (1, 'agenda', 'contacts.vcf', 'Helena Exemplo', 'Lisboa')")
        con.execute("INSERT INTO person_cards VALUES (4, 1)")

        # 5: Declared place ("Lisboa") agreeing with Portuguese phone ("+351210000002") -> sure, n_sources = 2
        _add_person(con, 5, "pagree", "Diogo Exemplo", email="diogo@mail.example", phones=("+351210000002",))
        con.execute("INSERT INTO cards(id, origin, source, name, city, country) VALUES (2, 'linkedin', 'contact_info.jsonl', 'Diogo Exemplo', 'Lisboa', 'Portugal')")
        con.execute("INSERT INTO person_cards VALUES (5, 2)")

        # 6: Recency: newer Twitter profile (seen_on 2025-04-10, Berlin) beats 2018 LinkedIn (Porto) & archival ICQ (Curitiba)
        _add_person(con, 6, "precent", "Marina Exemplo", email="marina@mail.example")
        con.executescript("""
            CREATE TABLE twitter_profiles (
                identity_id INTEGER PRIMARY KEY, handle TEXT, location TEXT, seen_on TEXT
            );
        """)
        con.execute("INSERT INTO identities VALUES (605, 'twitter', 'marina_ex')")
        con.execute("INSERT INTO person_identities VALUES (6, 605)")
        con.execute("INSERT INTO twitter_profiles(identity_id, handle, location, seen_on) VALUES (605, 'marina_ex', 'Berlim, Alemanha', '2025-04-10')")
        con.execute("INSERT INTO cards(id, origin, source, name, city) VALUES (3, 'twitter', 'twitter', 'Marina Exemplo', 'Berlim, Alemanha')")
        con.execute("INSERT INTO cards(id, origin, source, name, city, country) VALUES (4, 'linkedin', 'Connections_2018.csv', 'Marina Exemplo', 'Porto', 'Portugal')")
        con.execute("INSERT INTO cards(id, origin, source, name, city, country) VALUES (5, 'icq', '2003.db', 'Marina Exemplo', 'Curitiba', 'Brasil')")
        con.executemany("INSERT INTO person_cards VALUES (6, ?)", [(3,), (4,), (5,)])

        # 7: Bare archival ICQ card alone -> likely ("provável")
        _add_person(con, 7, "picq_only", "Rafael Antigo", email="rafa@mail.example")
        con.execute("INSERT INTO cards(id, origin, source, name, city, country) VALUES (6, 'icq', 'icq', 'Rafael Antigo', 'Recife', 'Brasil')")
        con.execute("INSERT INTO person_cards VALUES (7, 6)")

        # 10: Archival ICQ card (Curitiba) plus a phone of the same country but another state ->
        #     still likely: the phone does not confirm a city of twenty years ago
        _add_person(con, 10, "picq_phone_far", "Otávio Antigo", email="otavio@mail.example", phones=("+5511900000002",))
        con.execute("INSERT INTO cards(id, origin, source, name, city, country) VALUES (8, 'icq', 'icq', 'Otávio Antigo', 'Curitiba', 'Brasil')")
        con.execute("INSERT INTO person_cards VALUES (10, 8)")

        # 11: Archival ICQ card (Campinas, SP) plus a phone of that same state -> sure
        _add_person(con, 11, "picq_phone_near", "Noêmia Antiga", email="noemia@mail.example", phones=("+5511900000003",))
        con.execute("INSERT INTO cards(id, origin, source, name, city, country) VALUES (9, 'icq', 'icq', 'Noêmia Antiga', 'Campinas', 'Brasil')")
        con.execute("INSERT INTO person_cards VALUES (11, 9)")

        # 8: GitHub enrichment `location` ("Bay Area") -> US, CA, San Francisco
        _add_person(con, 8, "pgithub", "Lívia Dev", email="livia@dev.example")
        con.executescript("""
            CREATE TABLE person_enrichment (
                uid TEXT NOT NULL, provider TEXT NOT NULL, field TEXT NOT NULL,
                value TEXT, fetched_at INTEGER NOT NULL, PRIMARY KEY (uid, provider, field)
            );
        """)
        con.execute("INSERT INTO person_enrichment VALUES ('pgithub', 'github', 'location', 'Bay Area', ?)", (T0,))

        # 9: Organisation with card & phone -> NEVER gets a row in person_place or person_place_evidence
        _add_person(con, 9, "porg", "Editora Fictícia", email="contato@editora.example", phones=("+14155550109",), kind="organizacao")
        con.execute("INSERT INTO cards(id, origin, source, name, city) VALUES (7, 'agenda', 'vcf', 'Editora Fictícia', 'Lisboa')")
        con.execute("INSERT INTO person_cards VALUES (9, 7)")

        con.commit()
        summary = places.build(con, quiet=True)
        assert summary["PT"] >= 2

        p2 = places.of_person(con, 2)
        assert p2 is not None and p2["country"] == "GB" and p2["city"] is None
        assert p2["source"] == "phone" and p2["sure"] is False and p2["confidence"] < places.SURE_CONFIDENCE
        assert p2["since_year"] is None and p2["until_year"] is None

        # Two phones from two different countries: neither wins alone, both evidences kept
        assert places.of_person(con, 3) is None
        ev3 = places.evidences_of_person(con, 3)
        assert {e["country"] for e in ev3} == {"GB", "US"}

        p4 = places.of_person(con, 4)
        assert p4 is not None and p4["country"] == "PT" and p4["city"] == "Lisbon"
        assert p4["source"] == "agenda" and p4["sure"] is True and p4["n_sources"] == 1

        p5 = places.of_person(con, 5)
        assert p5 is not None and p5["country"] == "PT" and p5["city"] == "Lisbon"
        assert p5["sure"] is True and p5["confidence"] >= 0.90 and p5["n_sources"] == 2

        p6 = places.of_person(con, 6)
        assert p6 is not None and p6["country"] == "DE" and p6["city"] == "Berlin" and p6["source"] == "twitter"
        ev6 = places.evidences_of_person(con, 6)
        assert {e["country"] for e in ev6} == {"DE", "PT", "BR"}

        p7 = places.of_person(con, 7)
        assert p7 is not None and p7["country"] == "BR" and p7["city"] == "Recife"
        assert p7["source"] == "icq" and p7["sure"] is False

        p10 = places.of_person(con, 10)
        assert p10 is not None and p10["country"] == "BR" and p10["city"] == "Curitiba"
        assert p10["source"] == "icq" and p10["sure"] is False and p10["n_sources"] == 2

        p11 = places.of_person(con, 11)
        assert p11 is not None and p11["country"] == "BR" and p11["city"] == "Campinas"
        assert p11["source"] == "icq" and p11["sure"] is True and p11["n_sources"] == 2

        p8 = places.of_person(con, 8)
        assert p8 is not None and p8["country"] == "US" and p8["region"] == "CA" and p8["city"] == "San Francisco"
        assert p8["source"] == "github" and p8["sure"] is True

        # Owner (1) and organisation (9) excluded
        assert places.of_person(con, 1) is None
        assert places.of_person(con, 9) is None
        assert places.evidences_of_person(con, 9) == []
    finally:
        con.close()


def test_owner_place_override_clear_restore_backup_kinds_and_rebuild(tmp_path):
    con = _base_db(tmp_path / "own.db")
    try:
        # Contact 2: saved-only contact (n_in=0, n_out=0) with US phone
        _add_person(con, 2, "psaved", "Sofia Guardada", email="sofia@mail.example", phones=("+16175550110",), n_in=0, n_out=0)
        # Contact 3: active contact with agenda card in Lisbon
        _add_person(con, 3, "pactive", "Tomás Ativo", email="tomas@mail.example")
        con.execute("INSERT INTO cards(id, origin, source, name, city) VALUES (1, 'agenda', 'vcf', 'Tomás Ativo', 'Lisboa')")
        con.execute("INSERT INTO person_cards VALUES (3, 1)")
        con.commit()

        places.build(con, quiet=True)
        assert places.of_person(con, 2)["country"] == "US"
        assert places.of_person(con, 3)["city"] == "Lisbon"

        # Before override, contact 2 (n_in=0, n_out=0) is not in `kinds.owner_kept`
        assert 2 not in kinds.owner_kept(con)

        # Unrecognized place text raises a clean ValueError
        with pytest.raises(ValueError):
            places.set_said(con, 2, 40, "Wakanda")

        # Owner sets contact 2 to Tokyo, Japan, and clears contact 3 ("não sei / apagar")
        prev2 = places.said(con, 2)
        assert prev2 is None
        res = places.set_said(con, 2, 40, "Tóquio, Japão")
        assert res is not None and res.country == "JP" and res.city == "Tokyo"
        places.set_said(con, 3, 60, None, clear=True)
        con.commit()

        p2 = places.of_person(con, 2)
        assert p2 is not None and p2["country"] == "JP" and p2["city"] == "Tokyo"
        assert p2["source"] == "owner" and p2["confidence"] == 1.0 and p2["sure"] is True
        assert places.automatic_of_person(con, 2)["country"] == "US"

        assert places.of_person(con, 3) is None
        assert places.automatic_of_person(con, 3)["city"] == "Lisbon"

        # Positive owner_place override marks contact 2 as owner-kept (visible in `scope=known`)!
        assert 2 in kinds.owner_kept(con)

        # Exported in backup.OWNER_TABLES
        exported = backup.export(con)
        assert "owner_place" in exported["tables"]
        assert len(exported["tables"]["owner_place"]["rows"]) == 2

        # Survives full table drop + `places.ensure(con)` rebuild
        con.execute("DROP TABLE person_place_evidence")
        con.execute("DROP TABLE person_place")
        assert places.ensure(con) is True
        assert places.ensure(con) is False
        assert places.of_person(con, 2)["country"] == "JP" and places.of_person(con, 2)["source"] == "owner"
        assert places.of_person(con, 3) is None

        # Flipping contact 2 to an organisation removes `person_place`; flipping back restores `owner` place
        kinds.set_said(con, 2, 40, kinds.ORGANIZACAO)
        kinds.apply(con, [2])
        con.commit()
        assert places.of_person(con, 2) is None
        kinds.set_said(con, 2, 40, kinds.PESSOA)
        kinds.apply(con, [2])
        con.commit()
        assert places.of_person(con, 2)["country"] == "JP"

        # Undo (`restore_said`) back to automatic
        snap2 = places.said(con, 2)
        places.restore_said(con, 2, 40, None)
        assert places.of_person(con, 2)["country"] == "US" and places.of_person(con, 2)["source"] == "phone"
        places.restore_said(con, 2, 40, snap2)
        assert places.of_person(con, 2)["country"] == "JP" and places.of_person(con, 2)["source"] == "owner"

        # A snapshot with made-up fields cannot write them: the text is resolved again, and a
        # snapshot without a text that resolves is refused
        forged = {**snap2, "country": "<x>", "city": '"><svg onload=1>', "lat": "a", "lon": "b"}
        places.restore_said(con, 2, 40, forged)
        again = places.of_person(con, 2)
        assert again["country"] == "JP" and again["city"] == places.of_person(con, 2)["city"]
        assert "<" not in json.dumps([list(r) for r in con.execute("SELECT * FROM owner_place")])
        for bad_snap in ({**snap2, "text": None}, {**snap2, "text": "Lugar Que Nao Existe Xyzzy"}, {"mode": "place"}):
            with pytest.raises(ValueError):
                places.restore_said(con, 2, 40, bad_snap)
        assert places.of_person(con, 2)["country"] == "JP"

        # Removing clear override (`text=None, clear=False`) restores automatic Lisbon on contact 3
        places.set_said(con, 3, 60, None, clear=False)
        con.commit()
        assert places.of_person(con, 3)["city"] == "Lisbon" and places.of_person(con, 3)["source"] == "agenda"
    finally:
        con.close()


def test_format_place_suggest_world_shapes_and_build_people_integration(tmp_path, monkeypatch):
    # No numbered step added to `pipeline.STEPS`
    assert all(cmd not in ("lugares", "places") for cmd, _ in pipeline.STEPS)

    assert places.format_place("PT", "Lisbon", "Lisbon", lang="pt") == "Lisboa, Portugal"
    assert places.format_place("PT", "Lisbon", "Lisbon", lang="en") == "Lisbon, Portugal"
    assert places.format_place("BR", "SP", "Campinas", lang="pt") == "Campinas, SP, Brasil"
    assert places.format_place("BR", "SP", "Campinas", lang="en") == "Campinas, SP, Brazil"
    assert places.format_place("BR", "SP", "São Paulo", lang="pt") == "São Paulo, Brasil"
    assert places.format_place("BR", "SP", None, lang="pt") == "São Paulo, Brasil"

    with i18n.using("pt"):
        sug_pt = places.suggest("Lisb")
        assert any(s["country"] == "PT" and s["city"] == "Lisbon" and "Lisboa" in s["label"] for s in sug_pt)
    with i18n.using("en"):
        sug_en = places.suggest("Lisb")
        assert any(s["country"] == "PT" and s["city"] == "Lisbon" and "Lisbon" in s["label"] for s in sug_en)

    world = places.world_shapes()
    codes = {c["id"] for c in world["countries"]}
    assert len(codes) >= 170
    assert {"BR", "PT", "US", "GB", "FR", "NO", "DE", "IT", "ES", "JP", "AU"} <= codes

    # `people.build_people()` automatically builds `person_place`
    db_path = tmp_path / "people_places.db"
    monkeypatch.setattr(db, "DB", db_path)
    con = db.connect()
    db.ddl(con, db.RAW_SCHEMA + db.CARD_SCHEMA + identity._DERIVED_SCHEMA)
    con.execute("INSERT INTO me(email, source, confirmed) VALUES ('eu@prado.example', 'seed', 1)")
    con.execute("INSERT INTO addresses VALUES (1, 'eu@prado.example', 'prado.example'), (2, 'bia@lima.example', 'lima.example')")
    con.execute("INSERT INTO messages(id, gm_msgid, gm_thrid, ts, subject, body, body_new) VALUES (1, 'g1', 't1', ?, 'Oi', 'Oi', 'Oi')", (T0,))
    con.execute("INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (1, 2, 'from', 'Beatriz Lima'), (1, 1, 'to', 'Alex Prado')")
    db.add_card(con, "agenda", "contacts.vcf", [("email", "bia@lima.example", "", "bia@lima.example")], name="Beatriz Lima", city="Florianópolis", country="Brasil")
    identity._derive(con)
    db.set_meta(con, "ingested_at", T0)
    db.set_meta(con, "identified_at", T0)
    con.commit()
    con.close()

    people.build_people()
    con = db.connect()
    try:
        row = con.execute(
            "SELECT pp.country, pp.region, pp.city, pp.source, pp.confidence"
            " FROM people p JOIN person_place pp ON pp.person_id = p.id WHERE p.is_me = 0"
        ).fetchone()
        assert row == ("BR", "SC", "Florianópolis", "agenda", 0.86)
    finally:
        con.close()


def test_places_web_api_scope_consistency_and_person_place_endpoint(tmp_path):
    import json
    import threading
    import urllib.error
    import urllib.request

    from contacts import demo, paths
    from contacts.web import server

    keep = (db.DB, paths.DB)
    db_path = tmp_path / "web_places.db"
    demo.generate(db_path, n_people=90, showcase=True, quiet=True)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def req(path: str, body=None, lang: str = "pt"):
        headers = {"Accept": "application/json", "X-Contatos-Key": srv.key, "X-Contatos-Lang": lang}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Origin"] = base
        r = urllib.request.Request(base + path, data=payload, headers=headers, method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(r, timeout=20) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read() or b"{}")

    try:
        # 1. Scope & filter totals on `/api/places` match `/api/people` to the single person
        for sc in ("known", "all"):
            st, pl = req(f"/api/places?scope={sc}")
            assert st == 200
            _, pp = req(f"/api/people?scope={sc}&size=1")
            assert pl["total_people"] == pp["total"]
            assert pl["stored_out"] == pp["stored_out"]
            assert pl["stored_in"] == pp["stored_in"]
            assert pl["with_place"] + pl["unknown_count"] == pl["total_people"]
            assert pl["sure_count"] + pl["likely_count"] == pl["with_place"]
            assert sum(c["count"] for c in pl["countries"]) == pl["with_place"]

            # Clicking "sem lugar conhecido" (`country=none`) matches `unknown_count`
            _, unk = req(f"/api/people?scope={sc}&country=none&size=1")
            assert unk["total"] == pl["unknown_count"]

            # Clicking "só provável" (`place_sure=likely`) matches `likely_count`
            _, lik = req(f"/api/people?scope={sc}&place_sure=likely&size=1")
            assert lik["total"] == pl["likely_count"]

            # Clicking the top country and top city matches `/api/people`
            if pl["countries"]:
                top_cc = pl["countries"][0]
                _, by_cc = req(f"/api/people?scope={sc}&country={top_cc['country']}&size=1")
                assert by_cc["total"] == top_cc["count"]
            if pl["cities"]:
                top_city = pl["cities"][0]
                _, by_ct = req(
                    f"/api/people?scope={sc}&country={top_city['country']}&city={urllib.parse.quote(top_city['city'])}&size=1"
                )
                assert by_ct["total"] == top_city["count"]

        # Circle & role filters also match `/api/people`
        _, pl_close = req("/api/places?scope=known&circle=proximos")
        _, pp_close = req("/api/people?scope=known&circle=proximos&size=1")
        assert pl_close["total_people"] == pp_close["total"]

        # World outlines, filter lists, and suggestions
        st_w, world = req("/api/places/world")
        assert st_w == 200 and len(world["countries"]) >= 170
        st_f, flt = req("/api/places/filters?scope=known")
        assert st_f == 200 and len(flt["countries"]) >= 2
        _, sug_en = req("/api/places/suggest?q=Lisb", lang="en")
        assert any("Lisbon" in item["label"] for item in sug_en["items"])

        # 2. Profile place state, correction, clear, and undo
        _, first_page = req("/api/people?size=5")
        uid = first_page["rows"][0]["uid"]
        _, d0 = req(f"/api/person/{uid}")
        assert "place" in d0["web"]

        # Invalid place text -> 400
        st_bad, _ = req(f"/api/person/{uid}/place", {"place": "Wakanda"})
        assert st_bad == 400

        # Set to Tokyo, Japan
        st_set, r_set = req(f"/api/person/{uid}/place", {"place": "Tóquio, Japão"})
        assert st_set == 200
        assert r_set["place"]["country"] == "JP" and r_set["place"]["city"] == "Tokyo"
        assert r_set["place"]["source"] == "owner" and r_set["place"]["sure"] is True
        assert r_set["place"]["label"] == "Tóquio, Japão"
        _, d_en = req(f"/api/person/{uid}", lang="en")
        assert d_en["web"]["place"]["label"] == "Tokyo, Japan"
        assert any(f["field"] == "location" and f["source"] == "owner" and f["value"] == "Tokyo, Japan" for f in d_en["facts"])

        # Clear ("não sei / apagar")
        st_clr, r_clr = req(f"/api/person/{uid}/place", {"clear": True})
        assert st_clr == 200
        assert r_clr["place"]["country"] is None and r_clr["place"]["owner_said"]["mode"] == "none"
        _, d_clr = req(f"/api/person/{uid}")
        assert not [f for f in d_clr["facts"] if f["field"] == "location"]

        # Undo back to Tokyo snapshot (`restore`)
        st_undo, r_undo = req(f"/api/person/{uid}/place", {"restore": r_clr["previous"]})
        assert st_undo == 200 and r_undo["place"]["country"] == "JP"

        # Return to automatic (`{"place": null}`)
        st_auto, r_auto = req(f"/api/person/{uid}/place", {"place": None})
        assert st_auto == 200 and r_auto["place"]["owner_said"] is None
    finally:
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep

