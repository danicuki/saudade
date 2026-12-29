"""Person or organisation (kinds.py): one decision, the owner's word first, and every screen
about people shows people only. On the invented demo base (tests/demo.py): its "Atendimento"
desks are organisations, the rest people.

- the precedence: the owner's explicit word > his roles > person_org > a person;
- organisations leave the people list, the search, the counts, the map, the campaigns, the
  relations, the circles and the review queues; they have their own screen (Companies);
- "é uma pessoa" survives a rebuild of people;
- the layers of the home page add up to the people;
- the Companies screen renders in a headless browser and "é uma pessoa" works from it.
"""

import json
import shutil
import threading
import time

import pytest

from contacts import kinds


# ---------------------------------------------------------------- the rule alone

def test_the_owners_word_wins_then_person_org_then_a_person():
    decide = lambda *a: kinds.decide(*a, threshold=0.6)[0]  # noqa: E731
    assert decide(None, None, None) == "pessoa"                           # nothing said: a person
    assert decide(None, None, 0.59) == "pessoa"
    assert decide(None, None, 0.6) == "organizacao"                       # the model or a name rule
    assert decide(None, False, 0.95) == "pessoa"                          # he gave a person's role
    assert decide(None, True, 0.05) == "organizacao"                      # he said "não é pessoa"
    assert decide("pessoa", True, 0.95) == "pessoa"                       # his explicit word, over all
    assert decide("organizacao", False, 0.0) == "organizacao"
    assert kinds.decide(None, None, 0.9, "regra:nome", threshold=0.6) == ("organizacao", "regra:nome")
    assert kinds.decide(None, None, 0.9, "gemma", threshold=0.6) == ("organizacao", "modelo")
    assert kinds.decide("pessoa", None, None, threshold=0.6) == ("pessoa", "dono")


def test_ensure_preserves_caller_transaction_and_ignores_duplicate_column(tmp_path):
    import sqlite3

    db_path = tmp_path / "old.db"
    c1 = sqlite3.connect(db_path)
    c1.execute("CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT, is_me INTEGER DEFAULT 0)")
    c1.execute("CREATE TABLE notes(x TEXT)")
    c1.execute("INSERT INTO people(id, name) VALUES (1, 'Ana')")
    c1.commit()
    # Inside an open caller transaction, ensure() must not commit the caller's uncommitted writes.
    c1.execute("INSERT INTO notes VALUES ('pendente')")
    assert c1.in_transaction
    assert kinds.ensure(c1) is True
    assert c1.in_transaction
    c1.rollback()
    assert c1.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 0
    c1.close()

    # Duplicate-column race: if another connection added the column between PRAGMA table_info and ALTER TABLE.
    c2 = sqlite3.connect(db_path)
    c2.execute("CREATE TABLE people2(id INTEGER PRIMARY KEY)")
    c2.close()
    c3 = sqlite3.connect(":memory:")
    c3.execute("CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT, is_me INTEGER DEFAULT 0)")
    real_exec = c3.execute

    class RacingCon:
        in_transaction = False

        def execute(self, sql, params=()):
            if "ALTER TABLE people ADD COLUMN" in sql:
                raise sqlite3.OperationalError("duplicate column name: kind")
            return real_exec(sql, params)

        def commit(self):
            raise AssertionError("should not commit when nothing was added")

    assert kinds.ensure(RacingCon()) is False
    c3.close()


def test_set_said_rejects_null_anchor_and_forget_contrary_handles_shared_identity():
    import sqlite3

    from contacts import db

    c = sqlite3.connect(":memory:")
    c.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA)
    c.execute("INSERT INTO people(id, uid, name, is_me) VALUES (1, 'u1', 'Firma Alfa', 0), (2, 'u2', 'Ana Beta', 0)")
    shared = db.identity_id(c, "phone", "+551133330001")
    own_a = db.identity_id(c, "email", "contato@firma.example")
    own_b = db.identity_id(c, "email", "ana@beta.example")
    c.executemany("INSERT INTO person_identities VALUES (?, ?)", [(1, shared), (1, own_a), (2, shared), (2, own_b)])
    c.commit()

    # anchor=None with non-None kind must raise ValueError instead of inserting auto-rowid 1.
    kinds.ensure_schema(c)
    with pytest.raises(ValueError, match="identidade ausente"):
        kinds.set_said(c, 2, None, kinds.ORGANIZACAO)
    assert c.execute("SELECT COUNT(*) FROM owner_kind").fetchone()[0] == 0

    # Shared identity has owner_kind='organizacao': forget_contrary on person 2 must override on
    # own_b without erasing person 1's verdict on the shared identity.
    c.execute("INSERT INTO owner_kind VALUES (?, 'organizacao', 100)", (shared,))
    assert kinds.said(c, 1) == kinds.ORGANIZACAO and kinds.said(c, 2) == kinds.ORGANIZACAO
    kinds.forget_contrary(c, 2, kinds.PESSOA)
    assert kinds.said(c, 1) == kinds.ORGANIZACAO
    assert kinds.said(c, 2) == kinds.PESSOA
    c.close()


def test_set_not_person_false_flips_owner_org_back_to_person(con):
    from contacts.web import actions

    pid, uid = con.execute(
        "SELECT id, uid FROM people WHERE kind = 'pessoa' AND is_me = 0"
        " AND NOT EXISTS (SELECT 1 FROM profile_overrides o JOIN person_identities pi ON pi.identity_id = o.anchor"
        "                 WHERE pi.person_id = people.id) ORDER BY id LIMIT 1").fetchone()
    actions.set_kind(con, uid, "organizacao")
    assert con.execute("SELECT kind FROM people WHERE id = ?", (pid,)).fetchone()[0] == "organizacao"
    # Unchecking "não é pessoa" with no other roles must clear owner_kind='organizacao' too.
    res = actions.set_not_person(con, uid, False)
    assert res["not_person"] is False
    assert con.execute("SELECT kind FROM people WHERE id = ?", (pid,)).fetchone()[0] == "pessoa"


# ---------------------------------------------------------------- on the demo base

@pytest.fixture(scope="module")
def demo_file(tmp_path_factory):
    import demo
    from contacts import db, paths

    keep = (db.DB, paths.DB)
    path = tmp_path_factory.mktemp("kinds") / "demo.db"
    demo.generate(path, n_people=160, quiet=True)
    db.DB, paths.DB = keep
    return path


@pytest.fixture
def con(demo_file, tmp_path):
    from contacts import db, paths

    keep = (db.DB, paths.DB)
    copy = tmp_path / "demo.db"
    shutil.copy(demo_file, copy)
    db.DB = paths.DB = copy
    c = db.connect()
    yield c
    c.close()
    db.DB, paths.DB = keep


def _org(con):
    """An organisation of the demo with messages, and one of its e-mail addresses."""
    pid, uid, name = con.execute(
        "SELECT id, uid, name FROM people WHERE kind = 'organizacao' AND kind_by = 'modelo'"
        " ORDER BY n_in_personal DESC, id LIMIT 1").fetchone()
    email = con.execute("SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                        " WHERE pi.person_id = ? AND i.kind = 'email' ORDER BY i.id LIMIT 1", (pid,)).fetchone()[0]
    return pid, uid, name, email


def test_organisations_are_decided_and_stored(con):
    by = dict(con.execute("SELECT kind, COUNT(*) FROM people WHERE is_me = 0 GROUP BY kind"))
    assert by["organizacao"] >= 3 and by["pessoa"] > 100
    # The stored column is the rule: decide_all on the spot agrees with it.
    stored = dict(con.execute("SELECT id, kind FROM people"))
    assert {pid: k for pid, (k, _) in kinds.decide_all(con).items()} == stored
    # The demo's "não é pessoa" (the owner's word) is an organisation, said by him.
    assert con.execute("SELECT COUNT(*) FROM people WHERE kind = 'organizacao' AND kind_by = 'dono'").fetchone()[0] == 2
    # A model verdict the owner contradicts with a role: a person.
    pid = con.execute("SELECT id FROM people WHERE kind = 'organizacao' AND kind_by = 'modelo' LIMIT 1").fetchone()[0]
    anchor = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (pid,)).fetchone()[0]
    con.execute("INSERT OR REPLACE INTO profile_overrides(anchor, relation, roles) VALUES (?, 'amigo', ?)",
                (anchor, json.dumps({"amigo": "atual"})))
    assert kinds.decide_all(con, [pid])[pid] == ("pessoa", "dono")


def test_organisations_leave_every_screen_about_people(con):
    from contacts import campaigns, circles, relations, resolve
    from contacts.web import actions, data

    pid, uid, name, email = _org(con)
    total_known, rows_known = data.people_list(con, limit=1000)
    total, rows = data.people_list(con, limit=1000, scope="all")
    assert uid not in {r["uid"] for r in rows} and uid not in {r["uid"] for r in rows_known}
    assert total == con.execute("SELECT COUNT(*) FROM people WHERE is_me = 0 AND kind = 'pessoa'").fetchone()[0]
    assert total_known == kinds.layers(con)["conhecidas"] < total
    assert data.people_list(con, q=name)[0] == 0 and data.people_list(con, q=email)[0] == 0   # search too
    for circle in ("ranking", "proximos", "presentes", "passado", "distantes", "fora"):
        assert uid not in {r["uid"] for r in data.people_list(con, circle_key=circle, limit=1000)[1]}
    home = data.home(con)
    assert home["people"]["total"] == total and home["orgs"] == con.execute(
        "SELECT COUNT(*) FROM people WHERE is_me = 0 AND kind = 'organizacao'").fetchone()[0]
    assert uid not in {p[0] for p in data.map_points(con)["points"]}
    assert uid not in {p["uid"] for p in data.uncertain_roles(con, limit=1000)}
    assert pid not in campaigns._people(con) and campaigns.excluded_people(con)[pid] == campaigns.NOT_PERSON
    assert pid in relations.left_out(con) and pid in circles._excluded(con)
    # Sources count people, not organisations.
    assert all(s["people"] <= total for s in data.sources(con)["sources"] if s["kind"] != "email")

    # "Mesma pessoa?": a pair with an organisation on a side is not asked, nor counted.
    person = con.execute("SELECT id FROM people WHERE kind = 'pessoa' AND is_me = 0 ORDER BY id LIMIT 1").fetchone()[0]
    ia = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (pid,)).fetchone()[0]
    ib = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (person,)).fetchone()[0]
    resolve.ensure_schema(con)
    before = actions.match_count(con)
    cid = con.execute("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status)"
                      " VALUES (?, ?, '{}', 0.5, 'pending')", (ia, ib)).lastrowid
    con.commit()
    assert cid not in {c["id"] for c in resolve.review_queue(con, 1000)}
    assert actions.match_count(con) == before
    # The weak joins inside an organisation are not reviewed with the people's.
    assert pid not in {pid_ for pid_, *_ in resolve._open_links(con)}


def test_the_home_layers_add_up(con):
    from contacts.web import data

    n = kinds.layers(con)
    assert sum(n[key] for key, *_ in kinds.LAYERS) == n["pessoas"] > 0
    assert all(n[key] > 0 for key, *_ in kinds.LAYERS)
    assert n["conhecidas"] > sum(n[key] for key in kinds.KNOWN_LAYERS)
    assert n["guardadas"] > 0 and n["conhecidas"] + n["guardadas"] == n["pessoas"]
    assert n["conversou"] > 0 and n["empresas"] > 0
    home = data.home(con)
    assert sum(layer["n"] for layer in home["layers"]) == home["people"]["total"] == n["pessoas"]
    assert home["people"]["known"] == n["conhecidas"] and home["people"]["stored"] == n["guardadas"]
    assert all(layer["hint"] for layer in home["layers"])
    # Each layer is a filter of the people list, and the filters add up to everyone (scope=all),
    # while the default People list opens on known people only.
    assert sum(data.people_list(con, layer=key)[0] for key, *_ in kinds.LAYERS) == data.people_list(con, scope="all")[0]
    assert data.people_list(con)[0] == n["conhecidas"]
    assert "empresas" in kinds.summary(con)


def test_kinds_layers_summary_and_errors_translate_to_english(con):
    from contacts import i18n
    from contacts.web import data

    with i18n.using("en"):
        home = data.home(con)
        labels = {layer["key"]: layer["label"] for layer in home["layers"]}
        hints = {layer["key"]: layer["hint"] for layer in home["layers"]}
        assert labels["conversou"] == "people you talked with"
        assert labels["so_voce"] == "you wrote, no reply"
        assert labels["so_elas"] == "they wrote, no reply from you"
        assert labels["so_grupos"] == "only in groups with you"
        assert labels["so_listas"] == "only on mailing lists with you"
        assert labels["so_contatos"] == "only in your contacts"
        assert "one-on-one chat" in hints["conversou"]
        text = kinds.summary(con)
        assert text.startswith("People: ") and "companies and services" in text and "mailing lists." in text
        with pytest.raises(ValueError, match="invalid kind"):
            kinds.set_said(con, 1, 1, "nope")
        with pytest.raises(ValueError, match="missing identity"):
            kinds.set_said(con, 1, None, kinds.ORGANIZACAO)
    # Module table stays in Portuguese msgids
    assert kinds.LAYERS[0][1] == "pessoas com quem você conversou"


def test_is_a_person_survives_a_rebuild(con):
    import contextlib
    import io

    from contacts import people
    from contacts.web import actions, data

    pid, uid, name, email = _org(con)
    out = actions.set_kind(con, uid, "pessoa")
    assert out["kind"] == "pessoa" and out["kind_by"] == "dono"
    assert uid in {r["uid"] for r in data.people_list(con, q=email)[1]}      # back in the list at once
    con.close()
    with contextlib.redirect_stdout(io.StringIO()):
        people.build_people()
    from contacts import db

    con2 = db.connect()
    try:
        kind, by, uid2 = con2.execute(
            "SELECT p.kind, p.kind_by, p.uid FROM identities i JOIN person_identities pi ON pi.identity_id = i.id"
            " JOIN people p ON p.id = pi.person_id WHERE i.kind = 'email' AND i.value = ?", (email,)).fetchone()
        assert (kind, by, uid2) == ("pessoa", "dono", uid)
        # The owner's word can be taken back the same way: an organisation again.
        assert actions.set_kind(con2, uid, "organizacao")["kind"] == "organizacao"
        assert uid not in {r["uid"] for r in data.people_list(con2, q=email)[1]}
        # Marking "não é pessoa" in the roles after "é uma pessoa": his newest word wins.
        actions.set_kind(con2, uid, "pessoa")
        actions.set_not_person(con2, uid, True)
        assert con2.execute("SELECT kind FROM people WHERE uid = ?", (uid,)).fetchone()[0] == "organizacao"
    finally:
        con2.close()


def test_neither_a_person_nor_an_organisation(con):
    """A bot or an AI agent: the owner says "outro"; it leaves the people like an organisation,
    without being called one, and survives as his word."""
    from contacts.web import actions, data, orgs_api

    pid, uid, email = con.execute(
        "SELECT p.id, p.uid, i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
        " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
        " WHERE p.kind = 'pessoa' AND p.is_me = 0 ORDER BY p.id LIMIT 1").fetchone()
    total = data.people_list(con)[0]
    out = actions.set_kind(con, uid, "outro")
    assert (out["kind"], out["kind_by"]) == ("outro", "dono")
    assert data.people_list(con)[0] == total - 1 and data.people_list(con, q=email)[0] == 0
    assert pid in kinds.organisations(con, [pid]) and pid in {r[0] for r in con.execute(kinds.ORG_IDS)}
    assert orgs_api.detail(con, uid)["kind"] == "outro"
    assert uid in {r["uid"] for r in orgs_api.listing(con, q=email)["rows"]}
    assert actions.set_kind(con, uid, "pessoa")["kind"] == "pessoa"
    assert data.people_list(con)[0] == total


def test_the_organisations_api(con):
    from contacts.web import actions, orgs_api

    pid, uid, name, email = _org(con)
    out = orgs_api.listing(con, limit=500)
    assert out["all"] == out["total"] == con.execute(
        "SELECT COUNT(*) FROM people WHERE is_me = 0 AND kind = 'organizacao'").fetchone()[0]
    row = next(r for r in out["rows"] if r["uid"] == uid)
    assert row["n_in"] > 0 and row["domains"] and row["why"] == "o modelo local leu as mensagens" and row["last"]
    assert [r["uid"] for r in orgs_api.listing(con, q=email)["rows"]] == [uid]
    one = orgs_api.detail(con, uid)
    assert one["kind"] == "organizacao" and email in {i["value"] for i in one["identities"]}
    # Who of the owner's people works there: a person at the organisation's own domain.
    domain = email.split("@")[1]
    worker = con.execute("SELECT id, uid FROM people WHERE kind = 'pessoa' AND is_me = 0 ORDER BY id LIMIT 1").fetchone()
    iid = con.execute("INSERT INTO identities(kind, value) VALUES ('email', ?)", (f"alguem@{domain}",)).lastrowid
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (worker[0], iid))
    con.commit()
    assert worker[1] in {p["uid"] for p in orgs_api.detail(con, uid)["people"]}
    assert next(r for r in orgs_api.listing(con, limit=500)["rows"] if r["uid"] == uid)["n_people"] >= 1
    with pytest.raises(actions.BadRequest):
        actions.set_kind(con, uid, "talvez")


# ---------------------------------------------------------------- the screen, in a browser

def test_the_organisations_screen(demo_file, tmp_path):
    cdp = pytest.importorskip("cdp")
    if not cdp.chromium():
        pytest.skip("sem Chromium nesta máquina")
    from contacts import db, paths
    from contacts.web import server

    keep = (db.DB, paths.DB)
    copy = tmp_path / "demo.db"
    shutil.copy(demo_file, copy)
    db.DB = paths.DB = copy
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    browser = cdp.Browser(1280, 900)
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        browser.go(f"{base}/?t={srv.key}")
        browser.wait("document.querySelector('#view .page')")

        def show(hash_, ready):
            browser.run(f"location.hash = {json.dumps(hash_)}")
            browser.wait(f"!document.querySelector('#view .loading') && ({ready})")

        # Home shows the layers, and the organisations and lists apart.
        show("#/", "document.querySelector('.layers .layer')")
        assert browser.run("document.querySelectorAll('.layers .layer').length") == len(kinds.LAYERS) + 2
        assert browser.run("!!document.querySelector('a.layer[href=\"#/companies\"]')")
        assert browser.run("!!document.querySelector('#nav a[href=\"#/companies\"]')")
        # The list, then one organisation.
        show("#/companies", "document.querySelector('table.orgs tr[data-uid]')")
        uid = browser.run("document.querySelector('table.orgs tr[data-uid]').dataset.uid")
        browser.run("document.querySelector('table.orgs tr[data-uid]').click()")
        browser.wait("document.querySelector('#is-person')")
        assert browser.run("location.hash") == f"#/companies/{uid}"
        browser.run("document.querySelector('#is-person').click()")
        browser.wait("!document.querySelector('#is-person') && document.querySelector('#is-org')")
        con = db.connect()
        assert con.execute("SELECT kind, kind_by FROM people WHERE uid = ?", (uid,)).fetchone() == ("pessoa", "dono")
        con.close()
        # The people list shows it now, and filters by layer.
        show("#/people?layer=conversou", "document.querySelector('#layer')")
        assert browser.run("document.querySelector('#layer').value") == "conversou"
        assert not browser.run("!!document.querySelector('.error-box')")
        time.sleep(0.2)
        errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
        assert errors == []
    finally:
        browser.close()
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep


# ---------------------------------------------------------------- known vs stored people

def test_known_condition_matches_direct_message_layers_only():
    import sqlite3

    from contacts import db

    c = sqlite3.connect(":memory:")
    c.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA)
    # One person in each of the six layers, plus the owner and an organisation.
    samples = [
        (1, "me", "Owner", 1, "pessoa", 10, 10, 5, 5, 2, 1, 1),
        (2, "u_conv", "Conversou", 0, "pessoa", 3, 2, 0, 0, 0, 0, 1),
        (3, "u_voce", "So Voce", 0, "pessoa", 0, 2, 0, 0, 0, 0, 1),
        (4, "u_elas", "So Elas", 0, "pessoa", 0, 0, 4, 0, 0, 0, 0),
        (5, "u_grup", "So Grupos", 0, "pessoa", 0, 0, 0, 0, 2, 0, 0),
        (6, "u_list", "So Listas", 0, "pessoa", 0, 0, 0, 0, 0, 0, 1),
        (7, "u_card", "So Contatos", 0, "pessoa", 0, 0, 0, 0, 0, 1, 1),
        (8, "u_org", "Loja Exemplo", 0, "organizacao", 5, 5, 0, 0, 0, 0, 1),
    ]
    c.executemany(
        "INSERT INTO people(id, uid, name, is_me, kind, n_in_personal, n_out, chat_in, chat_out, n_groups, n_cards, n_emails)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        samples,
    )
    assert kinds.KNOWN_LAYERS == ("conversou", "so_voce", "so_elas")
    for pid, expected_layer in ((2, "conversou"), (3, "so_voce"), (4, "so_elas"),
                                (5, "so_grupos"), (6, "so_listas"), (7, "so_contatos")):
        matched = [
            key for key, *_ in kinds.LAYERS
            if c.execute(f"SELECT 1 FROM people p WHERE p.id = ? AND {kinds.layer_condition(key)}", (pid,)).fetchone()
        ]
        assert matched == [expected_layer]
    known_ids = {
        r[0]
        for r in c.execute(
            f"SELECT p.id FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY} AND {kinds.known_condition('p')}"
        )
    }
    assert known_ids == {2, 3, 4}
    summary = kinds.layers(c)
    assert summary["pessoas"] == 6
    assert summary["conhecidas"] == 3 and summary["guardadas"] == 3
    assert summary["empresas"] == 1
    c.close()


def test_owner_kept_includes_every_positive_owner_source_and_excludes_dnc_and_links():
    import sqlite3

    from contacts import campaigns, circles, classify, db, deliverability, gender, lists, relations

    c = sqlite3.connect(":memory:")
    c.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA + campaigns.SCHEMA)
    classify.ensure_schema(c)
    relations.ensure_schema(c)
    circles.ensure_overrides(c)
    kinds.ensure_schema(c)
    gender.ensure_owner_schema(c)
    db.ddl(c, deliverability.SCHEMA)

    # Owner (id 1), one organisation (id 90), and stored people (layer so_contatos: 0 direct msgs).
    c.execute("INSERT INTO people(id, uid, name, is_me, kind, n_cards, n_emails) VALUES (1, 'me', 'Dono', 1, 'pessoa', 1, 1)")
    me_iid = db.identity_id(c, "email", "dono@casa.example")
    c.execute("INSERT INTO person_identities VALUES (1, ?)", (me_iid,))

    iids: dict[int, int] = {}
    for pid in range(10, 31):
        kind = "organizacao" if pid == 30 else "pessoa"
        c.execute(
            "INSERT INTO people(id, uid, name, is_me, kind, n_cards, n_emails) VALUES (?, ?, ?, 0, ?, 1, 1)",
            (pid, f"u{pid}", f"Pessoa {pid}", kind),
        )
        iid = db.identity_id(c, "email", f"p{pid}@contato.example")
        c.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        iids[pid] = iid
    c.commit()

    assert kinds.owner_kept(c) == set()

    # 1. profile_overrides: role (10), note (11), closeness (12) -> kept;
    #    "desconhecido" / none-of-these-roles (13) and cleared NULL row (14) -> NOT kept.
    c.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, 'amigo', ?)",
              (iids[10], json.dumps({"amigo": "atual"})))
    c.execute("INSERT INTO profile_overrides(anchor, note) VALUES (?, 'Conheci na conferência')", (iids[11],))
    c.execute("INSERT INTO profile_overrides(anchor, closeness) VALUES (?, 40)", (iids[12],))
    c.execute("INSERT INTO profile_overrides(anchor, roles) VALUES (?, ?)",
              (iids[13], json.dumps({"desconhecido": "atual"})))
    c.execute("INSERT INTO profile_overrides(anchor, relation, roles, closeness, note) VALUES (?, NULL, NULL, NULL, NULL)",
              (iids[14],))

    # 2. owner_relations: kinship with owner (15), relation between two people (16 & 17) -> kept;
    #    'nenhuma' rejection (18 & 19) -> NOT kept.
    relations.set_owner(c, 1, 15, "tia")
    relations.set_owner(c, 16, 17, "conjuge")
    relations.set_owner(c, 18, 19, "nenhuma")

    # 3. owner_lists: manual member=1 (20) and imported address match (21) -> kept;
    #    turned-down suggestion member=0 (22) -> NOT kept.
    lid = lists.create(c, "Convidados")["id"]
    lists.set_member(c, lid, 20, True)
    lists.import_addresses(c, lid, "p21@contato.example\np22@contato.example")
    lists.set_member(c, lid, 22, False)

    # 4. circle_member_overrides: member=1 (23) -> kept; member=0 (24) -> NOT kept.
    c.execute("INSERT INTO circle_member_overrides(key, anchor, member, updated_at) VALUES ('c1', ?, 1, 100)", (iids[23],))
    c.execute("INSERT INTO circle_member_overrides(key, anchor, member, updated_at) VALUES ('c1', ?, 0, 100)", (iids[24],))

    # 5. owner_kind: explicit 'pessoa' (25) -> kept.
    c.execute("INSERT INTO owner_kind(identity_id, kind, created_at) VALUES (?, 'pessoa', 100)", (iids[25],))

    # 6. owner_gender: 'f' / 'm' (26) -> kept; 'none' clear (27) -> NOT kept.
    c.execute("INSERT INTO owner_gender(identity_id, gender, created_at) VALUES (?, 'f', 100)", (iids[26],))
    c.execute("INSERT INTO owner_gender(identity_id, gender, created_at) VALUES (?, 'none', 100)", (iids[27],))

    # 7. owner_identities: manually added email on person 28 -> kept.
    extra_iid = db.identity_id(c, "email", "p28.novo@pessoal.example")
    c.execute("INSERT INTO person_identities VALUES (28, ?)", (extra_iid,))
    c.execute(
        "INSERT INTO owner_identities(kind, value, anchor, created_at) VALUES ('email', 'p28.novo@pessoal.example', ?, 100)",
        (iids[28],),
    )

    # 8. email_owner: verdict='ok' (29) -> kept; verdict='morto' on person 14 -> NOT kept.
    deliverability.set_owner_verdict(c, "p29@contato.example", "ok")
    deliverability.set_owner_verdict(c, "p14@contato.example", "morto")

    # Excluded tables & non-person: do_not_contact (on 13, 14), link_decisions (13 <-> 14, 18 <-> 19),
    # and an owner override on organisation 30 (still kind='organizacao').
    c.execute("INSERT INTO do_not_contact(identity_id, reason, uid, created_at) VALUES (?, 'code:ui', 'u13', 100)", (iids[13],))
    c.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 0)", (min(iids[13], iids[14]), max(iids[13], iids[14])))
    c.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 1)", (min(iids[18], iids[19]), max(iids[18], iids[19])))
    c.execute("INSERT INTO profile_overrides(anchor, note) VALUES (?, 'Nota em empresa')", (iids[30],))
    c.commit()

    kept = kinds.owner_kept(c)
    assert kept == {10, 11, 12, 15, 16, 17, 20, 21, 23, 25, 26, 28, 29}
    assert 1 not in kept and 30 not in kept

    sql, args = kinds.known_where(c, "p")
    known_now = {
        r[0]
        for r in c.execute(f"SELECT p.id FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY} AND {sql}", args)
    }
    assert known_now == kept

    summary = kinds.layers(c)
    assert summary["pessoas"] == 20
    assert summary["conhecidas"] == len(kept) == 13
    assert summary["guardadas"] == 7
    assert summary["conhecidas"] + summary["guardadas"] == summary["pessoas"]
    c.close()
