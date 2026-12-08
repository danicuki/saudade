"""Company detection rules and the targeted Companies workplaces lookup, on invented data."""

import sqlite3

import pytest

from contacts import classify, closeness, db, kinds, orgs, paths, settings
from contacts.web import orgs_api


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CONFIG", tmp_path / "config.json")
    settings.reset_cache()
    yield
    settings.reset_cache()


def _base_db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript(
        db.CURATED_SCHEMA + db.SOCIAL_SCHEMA + db.CARD_SCHEMA + db.PEOPLE_SCHEMA
        + classify.PROFILE_SCHEMA + orgs.SCHEMA + kinds.SCHEMA + closeness.SCHEMA
    )
    return con


def test_name_rules_anchor_on_exclusive_identity_so_shared_landline_stays_clean():
    con = _base_db()
    shared = db.identity_id(con, "phone", "+551130000001")
    biz_mail = db.identity_id(con, "email", "contato@salao.example")
    person_mail = db.identity_id(con, "email", "maria@mail.example")
    con.executemany("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", [
        (1, "porg000001", "Salão Exemplo"),
        (2, "ppess00002", "Maria Exemplo"),
    ])
    # Both share the smallest identity_id (shared landline); each also has an own email.
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [
        (1, shared), (1, biz_mail),
        (2, shared), (2, person_mail),
    ])
    assert orgs.name_rules(con) == 1
    anchors = dict(con.execute("SELECT anchor, model FROM person_org"))
    assert anchors == {biz_mail: "regra:nome"}   # written to exclusive anchor, NOT shared landline
    assert kinds.organisations(con) == {1}       # Maria is NOT contaminated


def test_stale_rule_rows_are_cleared_when_preferences_change():
    con = _base_db()
    i1 = db.identity_id(con, "email", "equipe@coop.example")
    i2 = db.identity_id(con, "email", "portaria@predio.example")
    i3 = db.identity_id(con, "email", "clinica@saude.example")
    con.executemany("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", [
        (1, "p1", "Cooperativa Sol"),
        (2, "p2", "Prédio Norte"),
        (3, "p3", "Clínica Exemplo"),
    ])
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(1, i1), (2, i2), (3, i3)])

    settings.save({"org_name_words": ["cooperativa"], "org_desk_addresses": ["portaria"]})
    assert orgs.name_rules(con) == 3

    # Removing custom words cleans up their stale regra:* rows while keeping built-in matches.
    settings.save({"org_name_words": [], "org_desk_addresses": []})
    assert orgs.name_rules(con) == 1
    assert [r[0] for r in con.execute("SELECT anchor FROM person_org")] == [i3]

    # Turning off org_name_rules clears all regra:nome / regra:e-mail rows without touching model rows.
    con.execute("INSERT INTO person_org VALUES (?, 0.9, 'modelo', 1)", (i1,))
    con.commit()
    settings.save({"org_name_rules": False})
    assert orgs.name_rules(con) == 0
    assert dict(con.execute("SELECT anchor, model FROM person_org")) == {i1: "modelo"}


def test_person_name_guard_cleans_stale_rows_and_uses_threshold(monkeypatch):
    con = _base_db()
    names = ["Carlos Exemplo", "Carlos Silva", "Carlos Lima", "Carlos Dias"]
    for pid, name in enumerate(names, start=1):
        iid = db.identity_id(con, "email", f"p{pid}@work.example")
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"u{pid}", name))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    # Give person 1 a model verdict at THRESHOLD; bump THRESHOLD to prove it is not hardcoded to 0.6.
    con.execute("INSERT INTO person_org VALUES (1, 0.7, 'modelo', 1)")
    con.commit()
    monkeypatch.setattr(orgs, "THRESHOLD", 0.75)
    assert orgs.person_name_guard(con, min_count=3) == 0
    monkeypatch.setattr(orgs, "THRESHOLD", 0.6)
    assert orgs.person_name_guard(con, min_count=3) == 1
    assert con.execute("SELECT p, model FROM person_org WHERE anchor = 1").fetchone() == (0.2, "regra:nome de pessoa")

    # Turning person_name_guard off removes stale guard rows so contacts orgs can re-evaluate.
    settings.save({"person_name_guard": False})
    assert orgs.person_name_guard(con) == 0
    assert con.execute("SELECT COUNT(*) FROM person_org").fetchone()[0] == 0


def test_find_orgs_skips_owner_decided_entities(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "orgs.db")
    monkeypatch.setattr(closeness, "build", lambda con=None, today=None: None)
    con = db.connect()
    db.ddl(con, db.PEOPLE_SCHEMA + db.RAW_SCHEMA + classify.PROFILE_SCHEMA + kinds.SCHEMA + closeness.SCHEMA + orgs.SCHEMA)
    con.execute("CREATE TABLE message_flags (message_id INTEGER, from_me, is_draft, is_spam, is_bulk, n_rcpt)")
    for pid, name in [(1, "Ana Decidida"), (2, "Beto Papel"), (3, "Carla Pendente")]:
        iid = db.identity_id(con, "email", f"u{pid}@mail.example")
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"u{pid}", name))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (?, 30, 30)", (pid,))
    con.execute("INSERT INTO owner_kind VALUES (1, 'pessoa', 10)")
    con.execute("INSERT INTO profile_overrides(anchor, relation) VALUES (2, 'amigo')")
    con.commit()
    con.close()

    asked = []
    monkeypatch.setattr(orgs, "noul", lambda model, state, q, ctx=0: (asked.append(state.splitlines()[0]), 0.1)[1])
    orgs.find_orgs(limit=10)
    assert asked == ["Nome do contato: Carla Pendente"]


def test_workplaces_targets_only_displayed_orgs_and_detail_distinguishes_shut():
    con = _base_db()
    # Two orgs and three people: one on org1's subdomain, one on org1 via card, one on webmail/other org.
    i_org1 = db.identity_id(con, "email", "contato@empresa.example")
    i_org2 = db.identity_id(con, "email", "sac@outra.example")
    i_sub = db.identity_id(con, "email", "ana@mail.empresa.example")
    i_card = db.identity_id(con, "email", "beto@gmail.com")
    i_other = db.identity_id(con, "email", "carla@outra.example")
    con.executemany("INSERT INTO people(id, uid, name, is_me, kind, kind_by) VALUES (?, ?, ?, 0, ?, ?)", [
        (1, "porg1", "Empresa Exemplo Ltda", "organizacao", "regra:nome"),
        (2, "porg2", "Outra Loja", "organizacao", "regra:nome"),
        (3, "p3", "Ana Silva", "pessoa", None),
        (4, "p4", "Beto Costa", "pessoa", None),
        (5, "p5", "Carla Bragadin", "pessoa", None),
    ])
    con.executemany("INSERT INTO person_identities VALUES (?, ?)", [
        (1, i_org1), (2, i_org2), (3, i_sub), (4, i_card), (5, i_other),
    ])
    con.execute("INSERT INTO cards(id, origin, source, name, org) VALUES (1, 'agenda', 'a.vcf', 'Beto Costa', 'Empresa Exemplo')")
    con.execute("INSERT INTO person_cards VALUES (4, 1)")
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                " VALUES ('twitter', 'block', 100, ?, 'out', 0)", (i_org1,))
    con.commit()

    places = orgs_api.Workplaces(con, [("Empresa Exemplo Ltda", ["empresa.example"])])
    assert places.of("Empresa Exemplo Ltda", ["empresa.example"]) == {3, 4}
    assert places.of("Outra Loja", ["outra.example"]) == set()   # not requested -> not scanned
    assert orgs_api.Workplaces(con, []).of("Empresa Exemplo Ltda", ["empresa.example"]) == set()

    det = orgs_api.detail(con, "porg1")
    assert {p["uid"] for p in det["people"]} == {"p3", "p4"}
    assert det["dnc"] is True and det["dnc_explicit"] is False and det["shut"] is True and "Twitter" in det["shut_reason"]


def test_a_name_that_is_a_web_address_or_its_domains_brand_is_a_company():
    con = _base_db()

    def entity(pid, name, *values):
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"u{pid}", name))
        for kind, value in values:
            con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, db.identity_id(con, kind, value)))

    entity(1, "Lojaexemplo.com.br", ("email", "pedidos@lojaexemplo.com.br"))
    entity(2, "Lojaexemplo", ("email", "conta@lojaexemplo.com.br"))          # several addresses on the domain
    entity(3, "Lojaexemplo Brasil", ("email", "ofertas@lojaexemplo.com.br"))
    entity(4, "Ana", ("email", "ana@anasouza.example"))                      # a person's own domain: one address
    entity(5, "ana.souza", ("email", "ana.souza@mail.example"))              # no top-level domain: a person
    entity(6, "Gmail", ("email", "fulano@gmail.com"))                        # free mail is nobody's brand
    entity(7, "Anasouza", ("email", "oi@anasouza.example"), ("phone", "+5511955550001"))   # talks on a phone
    entity(8, "Bruno Costa", ("email", "bruno@lojaexemplo.com.br"))           # works there: a person
    assert orgs.name_rules(con) == 3
    judged = {r[0] for r in con.execute(
        "SELECT pi.person_id FROM person_org g JOIN person_identities pi ON pi.identity_id = g.anchor")}
    assert judged == {1, 2, 3}
    assert orgs.domain_name("www.loja.example") and not orgs.domain_name("ana@loja.example")
