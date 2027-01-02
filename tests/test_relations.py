"""Relations between people (contacts.relations) on a synthetic archive: invented people only.
No model (a stub answers), no network, no real data."""

import json
import time

import pytest

from contacts import classify, db, owner, relations as rel, tags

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
    monkeypatch.setattr(classify, "_owner_surnames", lambda con: {"quaresmal"})
    c = db.connect()
    c.executescript(db.CARD_SCHEMA + db.PEOPLE_SCHEMA + tags.SCHEMA + EXTRA)
    classify.ensure_schema(c)
    rel.ensure_schema(c)
    add(c, 1, "Dono Quaresmal", ("email:dono@quaresmal.example",))
    c.execute("UPDATE people SET is_me = 1 WHERE id = 1")
    yield c
    c.close()


def add(con, pid, name, idents=None, close=None):
    """An invented person; identities 'kind:value' (default one e-mail of their own)."""
    con.execute("INSERT INTO people(id, uid, name) VALUES (?, ?, ?)", (pid, f"u{pid:03d}", name))
    for ident in idents or (f"email:p{pid}@mail.example",):
        kind, value = ident.split(":", 1)
        iid = db.identity_id(con, kind, value)
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    if close is not None:
        con.execute("INSERT INTO closeness VALUES (?, ?, ?, '2020-01', '2022-01', '2015-01-01', '2026-10-01', 50)",
                    (pid, close, close))


def group(con, tid, title, pids, writers=()):
    con.execute("INSERT INTO chat_threads VALUES (?, 'whatsapp', ?, ?, 1)", (tid, f"g{tid}", title))
    for pid in pids:
        iid = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (pid,)).fetchone()[0]
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid))
    for pid in writers:
        iid = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (pid,)).fetchone()[0]
        for n in range(3):
            con.execute("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text)"
                        " VALUES (?, ?, ?, 0, 'text', ?)", (tid, Y(2024) + n, iid, f"mensagem {n} de {pid}"))


def work_mail(con, pid, email, first, last):
    """An address at an organisation domain, used from `first` to `last` (years)."""
    iid = db.identity_id(con, "email", email)
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    aid = con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)", (email, email.split("@")[1])).lastrowid
    con.execute("INSERT INTO address_stats VALUES (?, 5, 5, 5, 5, 5, ?, ?, 0)", (aid, Y(first), Y(last)))


def get(con, a, b):
    return rel.pair_view(con, a, b)


def rows(con, a, b):
    ua, ub = sorted((f"u{a:03d}", f"u{b:03d}"))
    return {r: p for r, p in con.execute("SELECT relation, p FROM person_relations WHERE uid_a = ? AND uid_b = ?"
                                         " AND source = 'regra'", (ua, ub))}


@pytest.fixture
def world(con):
    # A married couple, she with his surname, in a small family group with his sister and others.
    add(con, 2, "Ana Corvelo Valente")
    add(con, 3, "Bruno Valente")
    add(con, 4, "Carla Valente")
    for pid, name in ((5, "Davi Corvelo"), (6, "Elisa Moura"), (7, "Fabio Lins")):
        add(con, pid, name)
    group(con, 1, "Família Valente", [1, 2, 3, 4, 5, 6, 7], writers=(2, 3, 4))
    # Two colleagues at the same company domain in overlapping years.
    add(con, 8, "Gustavo Nery")
    add(con, 9, "Helena Prates")
    work_mail(con, 8, "gustavo@acmetec.com.br", 2014, 2018)
    work_mail(con, 9, "helena@acmetec.com.br", 2015, 2019)
    # A shared landline (São Paulo), and nothing else.
    add(con, 10, "Igor Tavares", ("email:igor@mail.example", "phone:+551133334444"), close=30)
    add(con, 11, "Julia Barros", ("email:julia@mail.example", "phone:+551133334444"), close=25)
    # A big group and nothing else.
    for pid in range(20, 50):
        tag = "abcdefghijklmnopqrstuvwxyz"[pid % 26] + "xyz"[pid // 26 - 0]
        add(con, pid, f"Atleta{tag} Corredor{tag}")
    group(con, 2, "Corrida de Domingo", [1, *range(20, 50)], writers=(20, 21))
    con.commit()
    return con


def test_married_couple_in_a_small_family_group_is_a_likely_couple(world):
    rel.build(world, quiet=True)
    couple = get(world, 2, 3)
    assert couple["relation"] == "conjuge" and couple["p"] >= rel.SURE and couple["band"] == "provável"
    assert "usa o sobrenome de" in couple["reason"] and "Valente" in couple["reason"]
    assert "grupo de família de 7 pessoas" in couple["reason"]
    siblings = get(world, 3, 4)                     # same surname, same family group, no married name
    assert siblings["relation"] == "familia" and siblings["p"] >= rel.SHOW
    assert rows(world, 3, 4).get("conjuge", 0) < siblings["p"]
    assert get(world, 1, 2) is None                 # the owner is never paired


def test_same_company_in_overlapping_years_is_colleagues(world):
    rel.build(world, quiet=True)
    found = get(world, 8, 9)
    assert found["relation"] == "colega" and found["p"] >= rel.SHOW
    assert "acmetec.com.br" in found["reason"] and "de 2015 a 2018" in found["reason"]


def test_a_shared_landline_suggests_family_or_couple(world):
    rel.build(world, quiet=True)
    found = get(world, 10, 11)
    assert found["relation"] in ("familia", "conjuge") and found["band"] == "talvez"
    assert "telefone fixo" in found["reason"]
    assert {o["relation"] for o in found["others"]} & {"familia", "conjuge"}


def test_a_big_group_alone_is_only_the_same_group_and_low(world):
    rel.build(world, quiet=True)
    got = rows(world, 20, 21)
    assert set(got) == {"mesmo_grupo"} and got["mesmo_grupo"] < rel.SHOW
    assert get(world, 20, 21) is None               # nothing shown
    assert not any(e[:2] == (20, 21) for e in rel.edges(world))
    assert any(e[:3] == (20, 21, "mesmo_grupo") for e in rel.edges(world, min_p=0.01))


def test_the_owners_word_survives_a_rebuild_and_wins(world):
    rel.build(world, quiet=True)
    rel.set_owner(world, 8, 9, "amigos")             # he knows better than the domain
    rel.set_owner(world, 2, 3, "nenhuma")            # and hides a guess
    # A rebuild of people: every person id changes, identities and uids stay.
    world.execute("UPDATE people SET id = id + 100")
    world.execute("UPDATE person_identities SET person_id = person_id + 100")
    world.execute("UPDATE chat_members SET thread_id = thread_id")
    world.commit()
    rel.build(world, quiet=True)
    said = get(world, 108, 109)
    assert said["relation"] == "amigos" and said["band"] == "dono" and said["p"] == 1.0
    assert any(o["relation"] == "colega" for o in said["others"])           # the guess is still known
    hidden = get(world, 102, 103)
    assert hidden["relation"] == "nenhuma"
    assert not any(e[:2] == (102, 103) for e in rel.edges(world))
    assert all(o["uid"] != "u003" for o in rel.for_person(world, 102)["of"])
    assert (108, 109, "amigos", 1.0, rel.TYPE_WEIGHT["amigos"]) in rel.edges(world)
    rel.set_owner(world, 108, 109, None)            # taken back: the inference returns
    assert get(world, 108, 109)["relation"] == "colega"


def test_the_owners_answers_teach_the_rules(world):
    for pid, phone in ((60, "+551122220000"), (62, "+551122221111"), (64, "+551122223333")):
        add(world, pid, f"Morador{pid} Alfa", (f"email:m{pid}@mail.example", f"phone:{phone}"))
        add(world, pid + 1, f"Vizinho{pid} Beta", (f"email:v{pid}@mail.example", f"phone:{phone}"))
    world.commit()
    rel.build(world, quiet=True)
    before = rows(world, 10, 11)["familia"]
    for pid in (60, 62, 64):
        rel.set_owner(world, pid, pid + 1, "nenhuma")   # three shared landlines that meant nothing
    summary = rel.build(world, quiet=True)
    assert summary["answers"] == 3
    assert rows(world, 10, 11)["familia"] < before


def test_a_card_naming_the_other(con):
    add(con, 2, "Katia Werneck")
    add(con, 3, "Lauro Yunes")
    card = db.add_card(con, "agenda", "x.vcf", [], name="Katia (esposa do Lauro Yunes)", note="nunca lido")
    con.execute("INSERT INTO person_cards VALUES (2, ?)", (card,))
    con.commit()
    rel.build(con, quiet=True)
    found = get(con, 2, 3)
    assert found["relation"] == "conjuge" and found["p"] >= rel.SURE and "esposa" in found["reason"]


def test_for_person_lists_the_likely_and_the_owners(world):
    rel.build(world, quiet=True)
    found = rel.for_person(world, 3, [2, 4, 6])
    assert found["by_pid"][2]["relation"] == "conjuge"
    assert found["of"][0]["uid"] == "u002" and found["of"][0]["phrase"] == "cônjuge de"
    assert set(found["by_pid"]) >= {2, 4, 6}


def test_review_queue_and_the_model_with_a_stub(world):
    rel.build(world, quiet=True)
    queue = rel.review_queue(world)
    assert [(i["a"]["uid"], i["b"]["uid"]) for i in queue["items"]] == [("u010", "u011")]   # both close to him
    asked = []

    def stub(model, state, question, ctx, system=None):
        asked.append(state)
        assert "PESSOA A" in state and "telefone fixo" in state and system == rel.SYSTEM
        return 0.92 if "casal" in question else 0.1

    out = rel.ask_model(world, ask=stub, quiet=True)
    assert out["asked"] == 1 and len(asked) == len(rel.QUESTIONS) + len(rel.KIN_QUESTIONS)   # family: which kin too
    found = get(world, 10, 11)
    assert found["relation"] == "conjuge" and found["source"] == "modelo" and found["band"] == "provável"
    assert rel.review_queue(world)["total"] == 0
    rel.build(world, quiet=True)                    # a rebuild of the rules keeps the model's answers
    assert get(world, 10, 11)["source"] == "modelo"
    with pytest.raises(SystemExit):
        rel.ask_model(world, model="gemma4:cloud", ask=stub, quiet=True)


def test_model_skips_a_pair_whose_input_did_not_change(world):
    rel.build(world, quiet=True)
    calls = []
    stub = lambda *a, **k: calls.append(1) or 0.5  # noqa: E731
    rel.ask_model(world, ask=stub, quiet=True)
    n = len(calls)
    out = rel.ask_model(world, ask=stub, quiet=True)
    assert len(calls) == n and out["skipped"] == 1


def test_graph_data(world):
    rel.build(world, quiet=True)
    g = rel.graph(world)
    uids = {n["uid"] for n in g["nodes"]}
    assert {"u002", "u003", "u008", "u009"} <= uids
    assert all(e["a"] in uids and e["b"] in uids and e["p"] >= rel.SHOW for e in g["edges"])


def test_owner_relations_are_backed_up():
    from contacts import backup

    assert backup.OWNER_TABLES["owner_relations"] == ("ident_a", "ident_b", "holder")


def test_married_name_patterns():
    assert rel.gender("ana") == "f" and rel.gender("bruno") == "m" and rel.gender("david") == "m"
    assert rel.gender("luca") == "m" and rel.gender("beatriz") == "f"


# --- the web interface, on the invented demo database (tests/demo.py) ------------------------------

@pytest.fixture(scope="module")
def web(tmp_path_factory):
    import demo
    from test_web import start_server

    from contacts import paths

    keep = (db.DB, paths.DB)
    demo.generate(tmp_path_factory.mktemp("relations") / "demo.db", n_people=160, quiet=True)
    c = db.connect()
    rel.build(c, quiet=True)
    c.close()
    srv, url = start_server()
    yield url
    srv.shutdown()
    srv.server_close()
    db.DB, paths.DB = keep


def test_relation_routes(web):
    from test_web import call, get

    c = db.connect()
    found = rel.edges(c)
    assert found, "the demo has a family group: some relation is inferred"
    a, b = found[0][:2]
    ua, ub = (c.execute("SELECT uid FROM people WHERE id = ?", (p,)).fetchone()[0] for p in (a, b))
    c.close()
    status, _, out = call(web, "/api/relations", {"a": ua, "b": ub, "relation": "conjuge"})
    assert status == 200 and out["relation"]["relation"] == "conjuge" and out["relation"]["band"] == "dono"
    person = get(web, f"/api/person/{ua}")
    assert person["web"]["relations"]["available"]
    assert any(r["uid"] == ub and r["phrase"] == "cônjuge de" and r["band"] == "dono" for r in person["web"]["relations"]["of"])
    groups = person["web"]["relations"]["choices"]
    assert [g["group"] for g in groups] == ["Família", "Outros", ""]
    assert {c["relation"] for g in groups for c in g["items"]} == set(rel.OWNER_CHOICES)
    assert groups[0]["items"][0]["relation"] == "conjuge"                       # spouse (`conjuge`) is family
    for m in person["mutual"]:
        assert "relation" in m
        if m["uid"] == ub:
            assert m["relation"]["band"] == "dono"
    assert any(r["uid"] == ua for r in get(web, f"/api/person/{ub}/relations")["of"])   # and on the other's dossier
    assert call(web, "/api/relations", {"a": ua, "b": ub, "relation": "inimigo"})[0] == 400
    assert call(web, "/api/relations", {"a": ua, "b": "naoexiste", "relation": "amigos"})[0] == 404
    assert call(web, "/api/relations", {"a": ua, "b": ua, "relation": "amigos"})[0] == 400
    status, _, out = call(web, "/api/relations", {"a": ua, "b": ub, "relation": "nenhuma"})
    assert out["relation"]["relation"] == "nenhuma"
    assert not any(r["uid"] == ub for r in get(web, f"/api/person/{ua}")["web"]["relations"]["of"])
    status, _, out = call(web, "/api/relations", {"a": ua, "b": ub, "relation": None})     # taken back
    assert status == 200 and (out["relation"] is None or out["relation"]["band"] != "dono")
    queue = get(web, "/api/review/relations?limit=5")
    assert queue["available"] and queue["total"] >= len(queue["items"])
    for item in queue["items"]:
        assert set(item) >= {"a", "b", "relation", "label", "p", "reason"}
        assert rel.REVIEW_BAND[0] <= item["p"] < rel.SURE or item["ask_kin"]    # or: family, but which kin?
    assert [g["code"] for g in queue["choices"]] == ["familia", "outros", "nenhuma"]
    assert [{k: v for k, v in g.items() if k != "code"} for g in queue["choices"]] == [
        {k: v for k, v in g.items() if k != "code"} for g in rel.menu()
    ]
    graph = get(web, "/api/relations/graph?min_p=0.5&limit=50")
    uids = {n["uid"] for n in graph["nodes"]}
    assert len(uids) <= 50 and all(e["a"] in uids and e["b"] in uids for e in graph["edges"])
    assert get(web, "/api/relations/graph?min_p=abc")["min_p"] == 0.5


def test_the_dossier_and_the_review_tab_in_a_browser(web):
    """In headless Chromium (skipped without one): the chip and the one-click answers among the
    people in common, the relation under the other person's name, and the Relations tab."""
    cdp = pytest.importorskip("cdp")
    if not cdp.chromium():
        pytest.skip("sem Chromium nesta máquina")
    from test_web import KEYS

    from test_web import get

    c = db.connect()
    uids = [tuple(c.execute("SELECT uid FROM people WHERE id = ?", (p,)).fetchone()[0] for p in e[:2]) for e in rel.edges(c)]
    c.close()
    # A person whose people in common include someone they relate to.
    pair = next(p for p in uids if p[1] in {m["uid"] for m in get(web, f"/api/person/{p[0]}")["mutual"]})
    browser = cdp.Browser(1280, 900)
    try:
        browser.go(f"{web}/?t={KEYS[web]}")
        browser.wait("document.querySelector('#view .page')")
        other = pair[1]
        browser.run(f"location.hash = '#/p/{pair[0]}'")
        row = f'li[data-mutual="{other}"]'
        browser.wait(f"document.querySelector('{row} .rel-picker')")
        assert browser.run(f"document.querySelector('{row} .rel-palette').hidden")
        browser.run(f"document.querySelector('{row} [data-more]').click()")             # "mais…": every kind
        assert not browser.run(f"document.querySelector('{row} .rel-palette').hidden")
        assert browser.run(f"document.querySelectorAll('{row} .rel-palette .rel-group').length") == 3
        browser.run(f"document.querySelector('{row} .rel-palette [data-pick=\"pai\"]').click()")   # one click saves
        browser.wait(f"(document.querySelector('{row} .rel-opt.on') || {{}}).textContent === 'pai'")
        assert not browser.run("document.querySelector('select.rel-pick')")              # no select boxes
        browser.run(f"location.hash = '#/p/{other}'")
        browser.wait("document.querySelector('a.chip.rel-chip.owner')")
        assert "pai de" in browser.run("document.querySelector('a.chip.rel-chip.owner').textContent")   # he is the father
        browser.run(f"location.hash = '#/p/{pair[0]}'")
        browser.wait(f"document.querySelector('{row} .rel-opt.on')")
        browser.run(f"document.querySelector('{row} .rel-opt.on').click()")              # clicked again: undone
        browser.wait(f"!document.querySelector('{row} .rel-opt.on')")
        assert get(web, f"/api/person/{pair[0]}")["web"]["relations"]["of"] == [] or all(
            r["band"] != "dono" for r in get(web, f"/api/person/{pair[0]}")["web"]["relations"]["of"])
        fam = get(web, "/api/people?role=familia&size=1")["rows"][0]["uid"]      # his own kinship, one click
        browser.run(f"location.hash = '#/p/{fam}'")
        browser.wait("document.querySelector('.kin-block [data-pick]')")
        browser.run("document.querySelector('.kin-block [data-pick]').click()")
        browser.wait("document.querySelector('.kin-block .rel-opt.on')")
        browser.run("document.querySelector('#deduce').click()")
        browser.wait("document.querySelector('#view .page') && !document.querySelector('#deduce[disabled]')")
        browser.run("location.hash = '#/review/relations'")
        browser.wait("document.querySelector('#view .rel-card, #view .empty')")
        assert browser.run("[...document.querySelectorAll('.tabs a')].some(a => a.textContent.startsWith('Relações'))")
        if browser.run("!!document.querySelector('.rel-card .rel-opt[data-pick]')"):
            browser.run("document.querySelector('.rel-card .rel-opt[data-pick]').click()")   # one click
            browser.wait("document.querySelector('.rel-card.done .rel-opt.on')")
            browser.run("document.querySelector('.rel-card.done .rel-opt.on').click()")      # and back
            browser.wait("!document.querySelector('.rel-card .rel-opt.on')")
        errors = [e for e in (browser.run("window.__errors") or []) if "ResizeObserver" not in e]
        assert errors == []
    finally:
        browser.close()


def test_a_provider_domain_is_not_a_company(con):
    """Six customers of an internet provider missing from the webmail list never meet: no colleagues.
    Six people of a firm, three of them in a group: the firm is an organisation."""
    for n in range(6):
        add(con, 70 + n, f"Cliente{'abcdef'[n]} Provedor{'abcdef'[n]}")
        work_mail(con, 70 + n, f"c{n}@provedorx.com.br", 2005, 2010)
        add(con, 80 + n, f"Socio{'abcdef'[n]} Firma{'abcdef'[n]}")
        work_mail(con, 80 + n, f"f{n}@firmaz.com.br", 2005, 2010)
    group(con, 3, "Projeto", [1, 80, 81, 82])
    con.commit()
    rel.build(con, quiet=True)
    assert "colega" not in rows(con, 70, 71)
    assert get(con, 83, 84)["relation"] == "colega"


def test_mails_with_only_the_two_of_them_suggest_a_household(con):
    """The owner writes to the two of them at once, again and again, and nobody else is on it."""
    con.executescript(db.RAW_SCHEMA.replace("CREATE TABLE addresses", "CREATE TABLE IF NOT EXISTS addresses")
                      + """CREATE TABLE message_flags (message_id INTEGER PRIMARY KEY, from_me INTEGER,
        is_sent INTEGER, is_draft INTEGER, is_spam INTEGER, is_trash INTEGER, is_chat INTEGER, is_bulk INTEGER,
        n_rcpt INTEGER);""")
    add(con, 2, "Marina Souto", ("email:marina@mail.example",))
    add(con, 3, "Paulo Dantas", ("email:paulo@correio.example",))
    add(con, 4, "Rita Lago", ("email:rita@mail.example",))
    ids = {}
    for email in ("dono@quaresmal.example", "marina@mail.example", "paulo@correio.example", "rita@mail.example"):
        ids[email] = con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)", (email, email.split("@")[1])).lastrowid
    for n in range(5):
        con.execute("INSERT INTO messages(id, gm_thrid, ts) VALUES (?, ?, ?)", (n + 1, f"t{n}", Y(2020 + n)))
        con.execute("INSERT INTO message_flags VALUES (?, 1, 1, 0, 0, 0, 0, 0, 2)", (n + 1,))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (n + 1, ids["dono@quaresmal.example"]))
        for who in ("marina@mail.example", "paulo@correio.example") + (("rita@mail.example",) if n == 0 else ()):
            con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (n + 1, ids[who]))
    con.commit()
    rel.build(con, quiet=True)
    found = get(con, 2, 3)
    assert found["relation"] == "conjuge" and found["band"] == "talvez" and "só com os dois" in found["reason"]
    assert get(con, 2, 4) is None                   # one mail with three people: only co-occurrence


# --- precise kinship, merges and the owner's exclusive words ---------------------------------------

def row(con, a, b, relation, p, holder=None, source="modelo"):
    """A stored guess between persons a and b (holder: the person a kinship word describes)."""
    ua, ub = sorted((f"u{a:03d}", f"u{b:03d}"))
    con.execute("INSERT OR REPLACE INTO person_relations(uid_a, uid_b, relation, p, source, reason, created_at,"
                " input_hash, holder_uid) VALUES (?, ?, ?, ?, ?, 'pista', 0, NULL, ?)",
                (ua, ub, relation, p, source, f"u{holder:03d}" if holder else None))
    con.commit()


def join(con, keep, gone):
    """A rebuild that joins two profiles of one person: -> how to split them back."""
    moved = [r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (gone,))]
    name = con.execute("SELECT name FROM people WHERE id = ?", (gone,)).fetchone()[0]
    con.execute("UPDATE person_identities SET person_id = ? WHERE person_id = ?", (keep, gone))
    con.execute("DELETE FROM people WHERE id = ?", (gone,))
    con.commit()

    def split():
        con.execute("INSERT INTO people(id, uid, name) VALUES (?, ?, ?)", (gone, f"u{gone:03d}", name))
        con.executemany("UPDATE person_identities SET person_id = ? WHERE identity_id = ?", [(gone, i) for i in moved])
        con.commit()
    return split


def test_a_directed_kinship_reads_from_both_sides(con):
    add(con, 2, "Marta Leme")
    add(con, 3, "Ricardo Leme")
    add(con, 4, "Xu Leme")                        # a first name that does not tell the gender
    rel.set_owner(con, 2, 3, "pai")               # in Marta's page: Ricardo is her father
    rel.set_owner(con, 4, 3, "pai")
    assert get(con, 2, 3)["label"] == "pai" and get(con, 2, 3)["band"] == "dono"
    assert get(con, 3, 2)["label"] == "filha" and get(con, 3, 4)["label"] == "filho(a)"
    marta = rel.for_person(con, 2)["of"][0]
    assert marta["uid"] == "u003" and marta["phrase"] == "filha de"   # under Marta's name: filha de Ricardo
    assert rel.for_person(con, 3)["of"][0]["phrase"] == "pai de"
    assert con.execute("SELECT holder FROM owner_relations WHERE relation = 'pai' AND ident_a IN"
                       " (SELECT identity_id FROM person_identities WHERE person_id = 2)").fetchone()[0] == \
        con.execute("SELECT identity_id FROM person_identities WHERE person_id = 3").fetchone()[0]
    g = rel.graph(con, limit=10)
    assert any(e["kind"] == "pai" and e["holder"] == "u003" and e["relation"] == "familia" for e in g["edges"])
    with pytest.raises(ValueError):
        rel.set_owner(con, 2, 3, "inimigo")


def test_the_owners_table_is_migrated_in_place(tmp_path):
    import sqlite3

    c = sqlite3.connect(tmp_path / "old.db")
    c.executescript("""CREATE TABLE owner_relations (ident_a INTEGER NOT NULL, ident_b INTEGER NOT NULL,
        relation TEXT NOT NULL, created_at INTEGER, PRIMARY KEY (ident_a, ident_b));
        INSERT INTO owner_relations VALUES (1, 2, 'conjuge', 100);
        CREATE TABLE person_relations (uid_a TEXT NOT NULL, uid_b TEXT NOT NULL, relation TEXT NOT NULL, p REAL NOT NULL,
        source TEXT NOT NULL, reason TEXT, created_at INTEGER, input_hash TEXT, PRIMARY KEY (uid_a, uid_b, relation, source));""")
    rel.ensure_schema(c)
    assert c.execute("SELECT ident_a, ident_b, relation, created_at, holder FROM owner_relations").fetchall() == \
        [(1, 2, "conjuge", 100, None)]
    assert "holder_uid" in {r[1] for r in c.execute("PRAGMA table_info(person_relations)")}
    rel.ensure_schema(c)                          # twice is fine
    c.close()


def test_a_word_on_one_profile_survives_a_join(con):
    add(con, 2, "Dora Nunes")
    add(con, 3, "Caio Nunes")
    add(con, 4, "Caio N")
    rel.set_owner(con, 2, 3, "irmao", now=100)
    split = join(con, 4, 3)
    said = get(con, 2, 4)
    assert said["label"] == "irmão" and said["band"] == "dono" and said["conflict"] is None
    split()
    assert get(con, 2, 3)["label"] == "irmão" and get(con, 2, 4) is None


def test_two_words_meeting_in_a_join_show_the_newest_and_the_conflict(con):
    add(con, 2, "Dora Nunes")
    add(con, 3, "Caio Nunes")
    add(con, 4, "Caio N")
    rel.set_owner(con, 2, 3, "irmao", now=100)
    rel.set_owner(con, 2, 4, "primo", now=200)
    split = join(con, 4, 3)
    said = get(con, 2, 4)
    assert said["label"] == "primo" and said["conflict"] == "você marcou irmão antes e primo depois"
    assert len(rel.edges(con)) == 1               # one pair, one word
    split()                                       # each word back to its profile
    assert get(con, 2, 3)["label"] == "irmão" and get(con, 2, 4)["label"] == "primo"
    assert get(con, 2, 3)["conflict"] is None
    split = join(con, 4, 3)
    rel.set_owner(con, 2, 4, "cunhado", now=300)  # he answers again: the conflict is settled
    assert get(con, 2, 4)["conflict"] is None and get(con, 2, 4)["label"] == "cunhado"
    split()                                       # and both profiles keep his newest word
    assert get(con, 2, 3)["label"] == get(con, 2, 4)["label"] == "cunhado"
    assert con.execute("SELECT COUNT(*) FROM owner_relations").fetchone()[0] == 2   # nothing lost or doubled


def test_a_confirmed_spouse_rules_out_other_spouse_guesses(world):
    rel.build(world, quiet=True)
    row(world, 10, 11, "conjuge", 0.9)            # Igor and Julia: a likely couple...
    assert get(world, 10, 11)["relation"] == "conjuge"
    add(world, 15, "Lia Prado")
    rel.set_owner(world, 10, 15, "conjuge")       # ...until he says Igor's spouse is Lia
    after = get(world, 10, 11)
    assert after["relation"] != "conjuge" and all(o["relation"] != "conjuge" for o in after["others"])
    assert not any(e[:3] == (10, 11, "conjuge") for e in rel.edges(world))
    rel.set_owner(world, 10, 15, None)
    assert get(world, 10, 11)["relation"] == "conjuge"


def test_the_owners_own_partner_has_no_other_spouse_guess(world):
    rel.build(world, quiet=True)
    row(world, 10, 11, "conjuge", 0.9)
    iid = world.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = 11").fetchone()[0]
    world.execute("INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, 'romance', ?)",
                  (iid, json.dumps({"romance": "atual"})))
    world.commit()
    assert get(world, 10, 11)["relation"] != "conjuge"


def test_a_named_parent_rules_out_other_guesses_for_that_parent_only(con):
    add(con, 16, "Tomas Bragadin")
    add(con, 17, "Otavio Bragadin")
    add(con, 18, "Ricardo Lima")
    add(con, 19, "Clara Bragadin")
    row(con, 16, 17, "pai", 0.85, holder=17)      # guess: Otavio is Tomas's father
    row(con, 16, 19, "mae", 0.85, holder=19)      # guess: Clara is his mother
    assert get(con, 16, 17)["label"] == "pai"
    rel.set_owner(con, 16, 18, "pai")             # he says Ricardo is the father
    assert get(con, 16, 17) is None               # one father
    assert get(con, 16, 19)["label"] == "mãe"     # the mother guess stays
    rel.set_owner(con, 16, 17, "pai")             # unless he names more himself
    assert get(con, 16, 17)["label"] == "pai"


def test_the_owners_relatives_relate_to_each_other(con):
    add(con, 2, "Rosa Telles")
    add(con, 3, "Clara Telles")
    card = db.add_card(con, "agenda", "x.vcf", [], name="Mãe")
    con.execute("INSERT INTO person_cards VALUES (2, ?)", (card,))
    iid = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = 3").fetchone()[0]
    con.execute("INSERT INTO profile_overrides(anchor, note) VALUES (?, 'Irmã mais nova; mora em Lisboa.')", (iid,))
    con.commit()
    assert rel.owner_kin(con) == {2: ("genitor", "f"), 3: ("irmao", "f")}
    rel.build(con, quiet=True)
    assert get(con, 2, 3)["label"] == "filha" and get(con, 2, 3)["band"] == "talvez"   # his sister is his mother's daughter
    assert get(con, 3, 2)["label"] == "mãe" and "mãe" in get(con, 3, 2)["reason"]


def test_a_card_with_a_kinship_word_is_precise_and_family_alone_asks_which(con):
    add(con, 2, "Bia Paiva")
    add(con, 3, "Roberto Paiva")
    card = db.add_card(con, "agenda", "x.vcf", [], name="Bia (filha do Roberto Paiva)")
    con.execute("INSERT INTO person_cards VALUES (2, ?)", (card,))
    con.commit()
    rel.build(con, quiet=True)
    assert get(con, 3, 2)["label"] == "filha" and get(con, 3, 2)["band"] == "provável"
    assert get(con, 2, 3)["label"] == "pai"
    add(con, 4, "Gil Moraes")
    add(con, 5, "Ivo Moraes")
    row(con, 4, 5, "familia", 0.7, source="regra")
    found = get(con, 4, 5)
    assert found["relation"] == "familia" and found["label"] == rel.ASK_KIN and found["ask_kin"]


def test_the_model_names_the_kinship_of_a_family_pair(world):
    rel.build(world, quiet=True)

    def stub(model, state, question, ctx, system=None):
        return 0.9 if ("irmão ou irmã" in question or "são parentes" in question) else 0.05

    rel.ask_model(world, ask=stub, quiet=True)
    assert get(world, 10, 11)["label"] == "irmã" and get(world, 11, 10)["label"] == "irmão"


def test_one_click_suggestions_follow_the_evidence(world):
    rel.build(world, quiet=True)
    couple = get(world, 3, 2)                       # in Bruno's page, Ana
    assert couple["suggest"][0] == {"relation": "conjuge", "label": "cônjuge"}
    assert {"irma", "mae", "filha"} <= {c["relation"] for c in couple["suggest"]}   # her gender
    assert len(couple["suggest"]) <= rel.MAX_SUGGEST
    work = get(world, 8, 9)
    assert work["suggest"][0]["relation"] == "colega" and len(work["suggest"]) >= 3
    rel.set_owner(world, 3, 2, "conjuge")
    assert get(world, 3, 2)["suggest"][0]["relation"] == "conjuge"   # his word stays among the chips


def test_an_old_table_is_brought_up_to_date_on_first_use(con):
    add(con, 2, "Marta Leme")
    add(con, 3, "Ricardo Leme")
    con.executescript("""DROP TABLE owner_relations; CREATE TABLE owner_relations (ident_a INTEGER NOT NULL,
        ident_b INTEGER NOT NULL, relation TEXT NOT NULL, created_at INTEGER, PRIMARY KEY (ident_a, ident_b));""")
    rel._READY.clear()
    assert rel.pair_view(con, 2, 3) is None         # a read on the old table works
    rel._READY.clear()
    con.executescript("ALTER TABLE owner_relations DROP COLUMN holder;")
    rel._READY.clear()
    rel.set_owner(con, 2, 3, "pai")                 # and so does a save
    assert get(con, 2, 3)["label"] == "pai"


# --- kinship by logic (relations.deduce) ------------------------------------------------------------

def family(con, people):
    for pid, name in people.items():
        add(con, pid, name)
    con.commit()


def test_the_owners_sogra_and_spouse_make_the_sogra_her_mother(con):
    family(con, {2: "Daniella Corvelo", 3: "Sara Corvelo"})
    rel.set_owner(con, 1, 3, "sogra")             # in his own page: Sara is his mother-in-law
    rel.set_owner(con, 1, 2, "conjuge")           # and Daniella his spouse
    out = rel.deduce(con)
    assert out["found"] >= 1
    mother = get(con, 2, 3)
    assert (mother["label"], mother["band"], mother["source"]) == ("mãe", "provável", rel.DEDUCED)
    assert mother["p"] == rel.DEDUCE_P
    assert "Sara é sua sogra" in mother["reason"] and "Daniella é sua cônjuge" in mother["reason"]
    assert get(con, 3, 2)["label"] == "filha"


def test_a_spouse_and_a_mother_make_an_in_law_and_parents_make_siblings(con):
    family(con, {2: "Ana Werneck", 3: "Bruno Werneck", 4: "Marta Werneck", 5: "Paulo Werneck", 6: "Pedro Werneck",
                 7: "Lia Werneck", 8: "Rosa Dias", 9: "Caio Werneck"})
    rel.set_owner(con, 2, 3, "conjuge")
    rel.set_owner(con, 2, 4, "mae")
    for child in (2, 6, 7, 9):
        rel.set_owner(con, child, 5, "pai")
    rel.set_owner(con, 6, 4, "mae")
    rel.set_owner(con, 7, 8, "mae")               # Lia: same father, another mother
    rel.deduce(con)
    assert get(con, 3, 4)["label"] == "sogra" and get(con, 4, 3)["label"] == "genro"
    assert get(con, 2, 6)["label"] == "irmão" and get(con, 2, 6)["p"] == rel.DEDUCE_P      # both parents
    assert get(con, 2, 7)["label"] == "meia-irmã"                                         # one each
    likely = get(con, 2, 9)                                                               # one known
    assert likely["label"] == "irmão" and rel.SHOW <= likely["p"] < rel.DEDUCE_P
    assert get(con, 3, 6)["label"] == "cunhado"                                           # the spouse's brother


def test_siblings_share_parents_but_half_siblings_do_not(con):
    family(con, {2: "Ana Werneck", 5: "Paulo Werneck", 10: "Vera Werneck", 11: "Igor Werneck"})
    rel.set_owner(con, 2, 5, "pai")
    rel.set_owner(con, 2, 10, "irma")
    rel.set_owner(con, 2, 11, "meio_irmao")
    rel.deduce(con)
    assert get(con, 10, 5)["label"] == "pai"
    assert get(con, 11, 5) is None                 # a half-brother may have another father


def test_grandparents_uncles_cousins_and_by_marriage(con):
    family(con, {2: "Ana Werneck", 5: "Paulo Werneck", 12: "Otto Werneck", 13: "Ugo Werneck", 14: "Iara Werneck",
                 15: "Bruna Werneck"})
    rel.set_owner(con, 2, 5, "pai")
    rel.set_owner(con, 5, 12, "pai")
    rel.set_owner(con, 5, 13, "irmao")
    rel.set_owner(con, 13, 14, "filha")
    rel.set_owner(con, 13, 15, "conjuge")
    rel.deduce(con)
    assert get(con, 2, 12)["label"] == "avô" and get(con, 12, 2)["label"] == "neta"
    assert get(con, 2, 13)["label"] == "tio" and get(con, 13, 2)["label"] == "sobrinha"
    assert get(con, 2, 14)["label"] == "prima"
    by_marriage = get(con, 2, 15)
    assert by_marriage["label"] == "tia" and by_marriage["p"] < rel.DEDUCE_P


def test_divorced_parents_who_married_again(con):
    """His parents separated and both married again: a stepfather, a stepmother, and the
    stepfather's daughter, his sister "de criação"; his father stays his father."""
    family(con, {20: "Renato Prates", 21: "Ines Prates", 22: "Jorge Melo", 23: "Tatiana Melo", 24: "Sonia Bragadin"})
    rel.set_owner(con, 1, 20, "pai")
    rel.set_owner(con, 1, 21, "mae")
    rel.set_owner(con, 20, 21, "ex_conjuge")
    rel.set_owner(con, 21, 22, "conjuge")
    rel.set_owner(con, 20, 24, "conjuge")
    rel.set_owner(con, 22, 23, "filha")
    rel.deduce(con)
    assert get(con, 1, 22)["label"] == "padrasto" and get(con, 1, 24)["label"] == "madrasta"
    assert get(con, 22, 1)["label"].startswith("enteado")
    assert get(con, 1, 23)["label"] == "irmã de criação"
    assert get(con, 1, 20)["label"] == "pai" and get(con, 20, 21)["label"] == "ex-mulher"
    assert get(con, 21, 20)["label"] == "ex-marido"


def test_logic_never_overrides_his_word_and_shows_the_disagreement(con):
    family(con, {2: "Daniella Corvelo", 3: "Sara Corvelo"})
    rel.set_owner(con, 1, 3, "sogra")
    rel.set_owner(con, 1, 2, "conjuge")
    rel.set_owner(con, 2, 3, "tia")               # he says aunt; logic says mother
    out = rel.deduce(con)
    said = get(con, 2, 3)
    assert said["label"] == "tia" and said["band"] == "dono"
    assert "pela lógica seria mãe" in said["conflict"] and out["conflicts"] == 1
    assert rel.deductions(con)["conflicts"][0]["b"]["uid"] == "u003"


def test_no_deduction_from_or_against_nenhuma(con):
    family(con, {2: "Daniella Corvelo", 3: "Sara Corvelo"})
    rel.set_owner(con, 1, 3, "nenhuma")
    rel.set_owner(con, 1, 2, "conjuge")
    assert rel.deduce(con)["found"] == 0
    rel.set_owner(con, 1, 3, "sogra")
    rel.set_owner(con, 2, 3, "nenhuma")           # he hid this pair: logic stays quiet there
    rel.deduce(con)
    assert get(con, 2, 3)["relation"] == "nenhuma" and get(con, 2, 3)["conflict"] is None


def test_one_father_one_mother_in_deductions(con):
    family(con, {2: "Ana Werneck", 5: "Paulo Werneck", 6: "Pedro Werneck", 25: "Tiago Neves"})
    rel.set_owner(con, 2, 5, "pai")
    rel.set_owner(con, 2, 6, "irmao")
    rel.set_owner(con, 6, 25, "pai")              # Pedro's father is someone else: not deduced over it
    rel.deduce(con)
    assert get(con, 6, 5) is None or get(con, 6, 5)["relation"] != "pai"


def test_a_deduction_from_a_guess_is_weaker(con):
    family(con, {2: "Daniella Corvelo", 3: "Sara Corvelo"})
    rel.set_owner(con, 1, 2, "conjuge")
    row(con, 1, 3, "sogra", 0.85, holder=3, source="regra")
    rel.deduce(con)
    assert get(con, 2, 3)["label"] == "mãe" and get(con, 2, 3)["p"] < rel.SURE
    assert not rel.deduce(con, use_guesses=False)["found"]


def test_new_kinds_in_the_menu():
    family_items = {c["relation"]: c for c in rel.menu()[0]["items"]}
    assert {"ex_conjuge", "meio_irmao", "meia_irma", "irmao_criacao", "irma_criacao"} <= set(family_items)
    assert family_items["irmao_criacao"]["hint"] == "filho do padrasto ou da madrasta"
    assert rel.kin_menu() == rel.menu()[:1]


def test_the_owners_own_kinship_keeps_his_roles_consistent(con):
    from contacts.web import actions

    family(con, {2: "Daniella Corvelo", 3: "Sara Corvelo", 4: "Clara Neves"})
    out = actions.set_kin(con, "u002", "conjuge")
    assert out["kin"]["relation"] == "conjuge" and out["kin"]["band"] == "dono"
    assert tags.owner_said(con, 2)["roles"] == {"romance": "atual"}
    actions.set_kin(con, "u003", "sogra")
    assert tags.owner_said(con, 3)["roles"] == {"familia": "atual"}
    assert get(con, 2, 3)["label"] == "mãe"          # logic ran after the save
    actions.set_kin(con, "u004", "ex_conjuge")
    assert tags.owner_said(con, 4)["roles"] == {"romance": "passado"}
    view = rel.kin_view(con, 1, 3)
    assert view["suggest"][0]["relation"] == "sogra" and len(view["suggest"]) <= 7
    with pytest.raises(actions.BadRequest):
        actions.set_kin(con, "u001", "pai")           # himself


def test_kinship_and_deduction_routes(web):
    from test_web import call, get

    c = db.connect()
    me = c.execute("SELECT uid FROM people WHERE is_me = 1 ORDER BY id LIMIT 1").fetchone()[0]
    c.close()
    other = get(web, "/api/people?size=5&circle=ranking")["rows"][0]["uid"]
    status, _, out = call(web, f"/api/person/{other}/parentesco", {"kind": "sogra"})
    assert status == 200 and out["kin"]["relation"] == "sogra" and out["kin"]["band"] == "dono"
    assert any(r["tag"] == "familia" and r["source"] == "owner" for r in out["roles"])
    rels = get(web, f"/api/person/{other}")["web"]["relations"]
    assert rels["kin"]["band"] == "dono" and [g["code"] for g in rels["kin_choices"]] == ["familia"]
    assert [{k: v for k, v in g.items() if k != "code"} for g in rels["kin_choices"]] == [
        {k: v for k, v in g.items() if k != "code"} for g in rel.kin_menu()
    ]
    assert call(web, f"/api/person/{other}/parentesco", {"kind": "inimigo"})[0] == 400
    assert call(web, f"/api/person/{me}/parentesco", {"kind": "pai"})[0] == 400
    status, _, out = call(web, "/api/relations/deduce", {})
    assert status == 200 and out["available"] and "found" in out
    assert [g["code"] for g in out["choices"]] == ["familia", "outros", "nenhuma"]
    assert [{k: v for k, v in g.items() if k != "code"} for g in out["choices"]] == [
        {k: v for k, v in g.items() if k != "code"} for g in rel.menu()
    ]
    assert get(web, "/api/relations/deductions")["available"]
    status, _, out = call(web, f"/api/person/{other}/parentesco", {"kind": "nenhuma"})
    assert status == 200 and out["kin"]["relation"] == "nenhuma" and out["kin"]["band"] == "dono"
    assert call(web, f"/api/person/{other}/parentesco", {"kind": None})[0] == 200


def test_a_business_saved_under_a_kin_like_name_is_nobodys_relative():
    assert rel._kin_word("Mano") == ("irmao", "m")                 # "mano" is a brother in an address book
    assert rel._kin_word("Mano 13 Pastelaria") is None             # a pastry shop, with a number
    assert rel._kin_word("Tio Restaurante") is None                # a business word
    assert rel._kin_word("Meu tio, restaurante da esquina", note=True) == rel._kin_word("meu tio", note=True)


def test_set_kin_allows_nenhuma_without_touching_roles(con):
    from contacts.web import actions

    family(con, {2: "Ana Corvelo", 3: "Maria Corvelo"})
    rel.set_owner(con, 1, 2, "conjuge")
    rel.set_owner(con, 2, 3, "mae")
    rel.deduce(con)
    assert get(con, 1, 3)["label"] == "sogra"

    out = actions.set_kin(con, "u003", "nenhuma")
    assert out["kin"]["relation"] == "nenhuma" and out["kin"]["band"] == "dono"
    assert tags.owner_said(con, 3) is None                         # did not add familia/romance role
    assert get(con, 1, 3)["relation"] == "nenhuma" and get(con, 1, 3)["conflict"] is None


def test_deduce_respects_model_rejection_and_owner_constraints(con):
    family(con, {2: "Ana Corvelo", 3: "Bruno Dias", 4: "Marta Corvelo", 5: "Carlos Lins", 6: "Vera Lins"})
    # Case 1: rule guessed conjuge >= SURE, but model rejected it -> must not enter premises.
    row(con, 2, 3, "conjuge", 0.85, source="regra")
    row(con, 2, 3, "conjuge", 0.05, source="modelo")
    rel.set_owner(con, 2, 4, "mae")
    rel.deduce(con)
    assert get(con, 3, 4) is None

    # Case 2: model rejected familia (< SHOW) -> rule's non-conjuge KIN must not enter premises.
    row(con, 5, 6, "mae", 0.85, holder=6, source="regra")
    row(con, 5, 6, "familia", 0.05, source="modelo")
    rel.set_owner(con, 1, 5, "conjuge")
    rel.deduce(con)
    assert get(con, 1, 6) is None

    # Case 3: owner confirmed spouse (1, 5) + sogra (1, 4), while rule guessed a second spouse (1, 2).
    # Constraints blocks (1, 2) so len(sp[1]) == 1 stays intact and 4 is deduced as mother of 5 (not blocked!).
    row(con, 1, 2, "conjuge", 0.88, source="regra")
    rel.set_owner(con, 1, 4, "sogra")
    rel.deduce(con)
    assert get(con, 5, 4)["label"] == "mãe"
    assert get(con, 2, 4)["label"] == "mãe"                        # owner's word still holds


def test_deduce_enforces_at_most_two_parents_even_with_unknown_gender(con):
    family(con, {2: "Ana Werneck", 3: "Paulo Werneck", 4: "Xu Leme", 5: "Pedro Werneck", 6: "Marta Neves"})
    rel.set_owner(con, 2, 3, "pai")                                # gender 'm'
    rel.set_owner(con, 2, 4, "genitor")                            # unknown gender
    rel.set_owner(con, 2, 5, "irmao")
    rel.set_owner(con, 5, 6, "mae")                                # gender 'f'
    rel.deduce(con)
    assert get(con, 2, 6) is None                                  # Ana already has 2 parents


def test_half_siblings_no_false_conflict_and_retract_weak_sib(con):
    # Owner marked half-siblings sharing 1 known parent: no false conflict ("seria irmão").
    family(con, {2: "Ana Werneck", 3: "Bruno Werneck", 4: "Paulo Werneck"})
    rel.set_owner(con, 2, 4, "pai")
    rel.set_owner(con, 3, 4, "pai")
    rel.set_owner(con, 2, 3, "meio_irmao")
    out = rel.deduce(con)
    assert out["conflicts"] == 0 and get(con, 2, 3)["conflict"] is None

    # Multi-round retraction: round 1 guesses weak sib(10, 11) from 1 shared parent while also
    # deducing different mothers for 10 and 11; round 2 deduces half(10, 11) and retracts weak sib.
    family(con, {10: "Caio Dias", 11: "Dora Dias", 12: "Igor Dias", 13: "Lia Dias", 14: "Rosa Dias",
                 15: "Otto Dias", 16: "Vera Melo"})
    rel.set_owner(con, 10, 12, "pai")
    rel.set_owner(con, 11, 12, "pai")
    rel.set_owner(con, 10, 13, "irma")
    rel.set_owner(con, 13, 14, "mae")
    rel.set_owner(con, 11, 15, "irmao")
    rel.set_owner(con, 15, 16, "mae")
    rel.deduce(con)
    assert get(con, 10, 11)["label"] == "meia-irmã"
    ua, ub = sorted(("u010", "u011"))
    deduced_rels = [r for (r,) in con.execute(
        "SELECT relation FROM person_relations WHERE uid_a = ? AND uid_b = ? AND source = ?",
        (ua, ub, rel.DEDUCED))]
    assert deduced_rels == ["meio_irmao"]


def test_compound_brazilian_surnames_father_daughter_not_likely_couple(con):
    con.executescript(db.RAW_SCHEMA.replace("CREATE TABLE addresses", "CREATE TABLE IF NOT EXISTS addresses")
                      + """CREATE TABLE message_flags (message_id INTEGER PRIMARY KEY, from_me INTEGER,
        is_sent INTEGER, is_draft INTEGER, is_spam INTEGER, is_trash INTEGER, is_chat INTEGER, is_bulk INTEGER,
        n_rcpt INTEGER);""")
    # Brazilian [Mother, Father] surnames in a small family group: father and daughter share last surname only.
    add(con, 2, "Carlos Zamith Silveira", ("email:carlos@mail.example",))
    add(con, 3, "Ana Costa Silveira", ("email:ana@outro.example",))
    add(con, 4, "Beatriz Yunes Silveira", ("email:beatriz@correio.example",))
    for pid, name in ((5, "Davi Prado"), (6, "Elisa Nery"), (7, "Fabio Lins")):
        add(con, pid, name)
    group(con, 1, "Família Silveira", [1, 2, 3, 4, 5, 6, 7], writers=(2, 3, 4))
    # Carlos and Beatriz (the actual married couple) also receive 4 pair-only e-mails from the owner.
    aids = {}
    for email in ("dono@quaresmal.example", "carlos@mail.example", "beatriz@correio.example"):
        aids[email] = con.execute("INSERT INTO addresses(email, domain) VALUES (?, ?)", (email, email.split("@")[1])).lastrowid
    for n in range(4):
        con.execute("INSERT INTO messages(id, gm_thrid, ts) VALUES (?, ?, ?)", (n + 1, f"t{n}", Y(2021 + n)))
        con.execute("INSERT INTO message_flags VALUES (?, 1, 1, 0, 0, 0, 0, 0, 2)", (n + 1,))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (n + 1, aids["dono@quaresmal.example"]))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (n + 1, aids["carlos@mail.example"]))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (n + 1, aids["beatriz@correio.example"]))
    con.commit()
    rel.build(con, quiet=True)

    father_daughter = get(con, 2, 3)
    assert father_daughter["relation"] == "familia" and rows(con, 2, 3).get("conjuge", 0) < rel.SHOW
    couple = get(con, 2, 4)
    assert couple["relation"] == "conjuge" and couple["p"] >= rel.SURE and couple["band"] == "provável"


def test_owner_words_canonicalizes_inverse_kin_without_false_conflict(con):
    add(con, 2, "Marta Leme")
    add(con, 3, "Ricardo Leme")
    add(con, 4, "Ricardo L")
    rel.set_owner(con, 2, 3, "pai", now=100)                       # Ricardo1 is father of Marta
    rel.set_owner(con, 4, 2, "filha", now=200)                     # Marta is daughter of Ricardo2 (same fact!)
    join(con, 4, 3)
    said = get(con, 2, 4)
    assert said["label"] == "pai" and said["conflict"] is None

    # Symmetric kin from opposite sides: irmao / irma on the same pair.
    add(con, 5, "Dora Nunes")
    add(con, 6, "Caio Nunes")
    add(con, 7, "Caio N")
    rel.set_owner(con, 5, 6, "irmao", now=100)
    rel.set_owner(con, 7, 5, "irma", now=200)
    join(con, 7, 6)
    assert get(con, 5, 7)["label"] == "irmão" and get(con, 5, 7)["conflict"] is None


def test_newly_marked_organisation_leaves_relations_immediately(world):
    from contacts.web import actions

    rel.build(world, quiet=True)
    # Set up a deduction involving person 8 as well.
    rel.set_owner(world, 1, 8, "conjuge")
    rel.set_owner(world, 1, 9, "sogra")
    rel.deduce(world)
    assert any(it["a"]["uid"] == "u010" or it["b"]["uid"] == "u010" for it in rel.review_queue(world)["items"])
    assert any(n["uid"] == "u010" for n in rel.graph(world)["nodes"])
    assert any(it["a"]["uid"] == "u008" or it["b"]["uid"] == "u008" for it in rel.deductions(world)["items"])

    # Mark 8 and 10 as organisations WITHOUT rebuilding relations.
    actions.set_kind(world, "u008", "organizacao")
    actions.set_kind(world, "u010", "organizacao")
    assert all(o["uid"] != "u008" for o in rel.for_person(world, 9)["of"])
    assert rel.for_person(world, 9, [8])["by_pid"][8] is None
    assert all(a != 10 and b != 10 for _, _, a, b, _ in rel.doubtful(world, 0.0, 1.0))
    assert all(it["a"]["uid"] != "u010" and it["b"]["uid"] != "u010" for it in rel.review_queue(world)["items"])
    assert all(it["a"]["uid"] != "u008" and it["b"]["uid"] != "u008" for it in rel.deductions(world)["items"])
    assert all(n["uid"] not in ("u008", "u010") for n in rel.graph(world)["nodes"])
    assert all(e[0] not in (8, 10) and e[1] not in (8, 10) for e in rel.edges(world, min_p=0.0))


def _many_pairs(con):
    """Invented rows of every kind for many pairs, with words of the owner on a few."""
    import random

    rnd = random.Random(3)
    first = ["Ana", "Bruno", "Carla", "Davi", "Elisa", "Fabio", "Gina", "Hugo"]
    for pid in range(2, 42):
        add(con, pid, f"{first[pid % 8]} Inventado{pid}", close=pid)
    words = list(rel.SPECIFIC) + ["mesmo_grupo"] + list(rel.KIN)
    for a in range(2, 42):
        for b in range(a + 1, 42):
            if rnd.random() < 0.5:
                continue
            for _ in range(rnd.randint(1, 4)):
                word = rnd.choice(words)
                row(con, a, b, word, round(rnd.random(), 2), rnd.choice((a, b)) if word in rel.KIN else None,
                    rnd.choice(("regra", "modelo", rel.DEDUCED)))
    for a, b, word in ((2, 3, "conjuge"), (4, 5, "pai"), (6, 7, "nenhuma"), (8, 9, "amigos")):
        rel.set_owner(con, a, b, word)


def test_the_edges_of_everybody_are_what_each_pairs_page_shows(con):
    _many_pairs(con)
    said = rel.owner_words(con)
    cons = rel.Constraints(con, said)
    found = rel._rows_by_pair(con)
    genders = rel._genders(con, {p for k in found for p in k})
    for min_p in (0.0, rel.SHOW, 0.7):
        edges = {e[:2]: e[2:] for e in rel._all_edges(con, min_p)}
        for pair, items in found.items():
            page = rel._effective(items, said.get(pair), *pair, genders, cons, min_show=min_p)
            if page is None or page["_kind"] == "nenhuma":
                assert pair not in edges or edges[pair][0] == "mesmo_grupo"
                continue
            kind, p, weight, precise, holder = edges[pair]
            assert (kind, p, precise) == (page["type"], page["p"], page["_kind"])
            assert holder == (page["_holder"] if precise in rel.KIN else None)
            assert weight == round(page["p"] * rel.TYPE_WEIGHT[kind], 4)


def test_deductions_read_only_the_pairs_with_one_and_say_the_same(con, monkeypatch):
    _many_pairs(con)
    got = rel.deductions(con)
    read = rel._rows_by_pair
    monkeypatch.setattr(rel, "_rows_by_pair", lambda con, source=None: read(con))
    assert got["items"] and got == rel.deductions(con)
