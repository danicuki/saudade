"""Relationship circles (circles.py) on a synthetic database with invented names: a community
seen in WhatsApp groups and an e-mail list, a company seen in its domain and its people's cards,
a family group too small to be a circle. A circle is a set of sources holding the same people:
an audience group does not glue two worlds, a person can be in two circles, a big world is
split into sub-circles. The owner is never a member, nor whoever is not a person; the owner's
renames and hides survive a rebuild; the screens and the dossier read them. No model (a fake
one where naming is tested), no network."""

import json
import random
import sqlite3
import threading
import urllib.request

import pytest

from contacts import backup, circles, cli, closeness, db, orgs, pipeline

YEAR = 365 * 86400
T0 = 1_600_000_000   # 2020-09


def _ts(year: int) -> int:
    return int((year - 1970) * 365.25 * 86400) + 86400 * 40


@pytest.fixture
def world(tmp_path, monkeypatch):
    path = tmp_path / "circles.db"
    monkeypatch.setattr(db, "DB", path)
    con = db.connect()
    db.ddl(con, db.RAW_SCHEMA + db.PEOPLE_SCHEMA + db.CARD_SCHEMA + closeness.SCHEMA + orgs.SCHEMA)
    con.execute("CREATE TABLE message_flags (message_id INTEGER, from_me, is_sent, is_draft, is_spam, is_trash,"
                " is_chat, is_bulk, n_rcpt)")
    con.execute("CREATE TABLE email_lists (address_id INTEGER PRIMARY KEY, email TEXT, why TEXT)")
    w = {"con": con, "pids": {}, "msg": 0}

    def person(pid, name, ids, is_me=0, today=None):
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, ?)", (pid, f"u{pid}", name, is_me))
        for kind, value in ids:
            con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, db.identity_id(con, kind, value)))
        if today is not None:
            con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (?, ?, ?)", (pid, today, today))
        w["pids"][name] = pid

    def address(email):
        con.execute("INSERT OR IGNORE INTO addresses(email, domain) VALUES (?, ?)", (email, email.split("@")[1]))
        return con.execute("SELECT id FROM addresses WHERE email = ?", (email,)).fetchone()[0]

    def mail(sender, to, year, thread, from_me=0):
        w["msg"] += 1
        mid = w["msg"]
        con.execute("INSERT INTO messages(id, gm_thrid, ts, subject) VALUES (?, ?, ?, 'assunto inventado')",
                    (mid, thread, _ts(year)))
        con.execute("INSERT INTO message_addresses VALUES (?, ?, 'from', NULL)", (mid, address(sender)))
        for email in to:
            con.execute("INSERT INTO message_addresses VALUES (?, ?, 'to', NULL)", (mid, address(email)))
        con.execute("INSERT INTO message_flags VALUES (?, ?, 0, 0, 0, 0, 0, 0, ?)", (mid, from_me, len(to)))

    def group(title, members, years, source="whatsapp"):
        cur = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES (?, ?, ?, 1)",
                          (source, f"g-{title}", title))
        for pid in members:
            for (iid,) in con.execute("SELECT identity_id FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                                      " WHERE pi.person_id = ? AND i.kind = 'phone'", (pid,)).fetchall():
                con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, iid))
        for year in years:
            con.execute("INSERT INTO chat_messages(thread_id, ts, from_me, kind, text) VALUES (?, ?, 0, 'text', 'oi')",
                        (cur.lastrowid, _ts(year)))
        return cur.lastrowid

    # The owner, on WhatsApp and with an address at the company.
    person(1, "Rafa Dono", [("phone", "+5511900000001"), ("email", "eu@acme.example")], is_me=1)
    # The community: twelve people, two WhatsApp groups, a mailing list.
    first = ["Ana", "Bia", "Caio", "Davi", "Eva", "Fábio", "Gil", "Hugo", "Iara", "Jonas", "Kika", "Lia"]
    community = []
    for n, name in enumerate(first, start=2):
        person(n, f"{name} Comunidade", [("phone", f"+55119000001{n:02d}"), ("email", f"{name.lower()}.c@gmail.com")],
               today=25.0 if n in (2, 3) else 3.0)
        community.append(n)
    person(14, "Robô Avisos", [("phone", "+5511900000199")])          # a bot in the group: not a person
    con.execute("INSERT INTO person_org VALUES (?, 0.95, 'm', 0)",
                (con.execute("SELECT identity_id FROM person_identities WHERE person_id = 14").fetchone()[0],))
    group("Web3 Dev Exemplo", [1, 14, *community], range(2019, 2025))
    group("Web3 Dev eventos", [1, *community[4:]], range(2021, 2024))
    group("Web3 Dev organização", [1, 2, 5, 9, 12], [2022])
    lst = address("comunidade@lista.example")
    con.execute("INSERT INTO email_lists VALUES (?, 'comunidade@lista.example', 'List-Id')", (lst,))
    for n, name in enumerate(first[:6], start=2):
        mail(f"{name.lower()}.c@gmail.com", ["comunidade@lista.example"], 2018 + n % 3, f"lista-{n}")

    # The company: ten people at acme.example, eight with the company on their LinkedIn card.
    company = []
    for n, name in enumerate(["Marta", "Nino", "Olga", "Pedro", "Quim", "Rosa", "Saulo", "Tânia", "Ugo", "Vera"], start=20):
        person(n, f"{name} Empresa", [("email", f"{name.lower()}@acme.example")], today=9.0 if n == 20 else 1.0)
        company.append(n)
        if n < 28:
            card = db.add_card(con, "linkedin", "linkedin", [], name=f"{name} Empresa", org="Acme Exemplo Ltda")
            con.execute("INSERT INTO person_cards VALUES (?, ?)", (n, card))
    rnd = random.Random(1)
    for k in range(14):
        a, b, c = rnd.sample(["marta", "nino", "olga", "pedro", "quim", "rosa", "saulo", "tânia", "ugo", "vera"], 3)
        mail("eu@acme.example", [f"{a}@acme.example", f"{b}@acme.example", f"{c}@acme.example"], 2012 + k % 4,
             f"acme-{k}", from_me=1)

    # A family group of three: too small to be a circle.
    for n in (40, 41, 42):
        person(n, f"Parente {n}", [("phone", f"+55119000004{n}")], today=40.0)
    group("Família Inventada", [1, 40, 41, 42], range(2015, 2026))
    con.commit()
    w["community"], w["company"] = set(community), set(company)
    w["person"], w["group"] = person, group

    def phone(pid):
        """A phone for one of the company's people, so they can be in WhatsApp groups."""
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, db.identity_id(con, "phone", f"+55119000003{pid}")))

    def join(title, pids):
        thread = con.execute("SELECT id FROM chat_threads WHERE title = ?", (title,)).fetchone()[0]
        for pid in pids:
            for (iid,) in con.execute("SELECT pi.identity_id FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                                      " WHERE pi.person_id = ? AND i.kind = 'phone'", (pid,)).fetchall():
                con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, iid))

    w["phone"], w["join"] = phone, join
    yield w
    con.close()


def members(con, key, core=1):
    return {r[0] for r in con.execute(
        "SELECT m.person_id FROM circle_members m JOIN circles c ON c.id = m.circle_id WHERE c.key = ? AND m.core = ?",
        (key, core))}


def test_two_circles_are_found_and_named_from_their_groups(world):
    con = world["con"]
    out = circles.build(con)
    found = {c["key"]: c for c in out["circles"]}
    assert len(found) == 2
    by_size = sorted(found.values(), key=lambda c: -c["size"])
    web3, acme = by_size
    assert members(con, web3["key"]) == world["community"]
    assert members(con, acme["key"]) == world["company"]
    # Named from the data: the community's most representative WhatsApp group, the company's domain or card.
    assert web3["auto_name"] == "Web3 Dev Exemplo" and web3["name_kind"] == "whatsapp"
    assert (acme["auto_name"], acme["name_kind"]) in {("acme.example", "domain"), ("Acme Exemplo Ltda", "org")}
    assert {s["kind"] for s in web3["sources"]} >= {"whatsapp", "list"}
    assert {s["kind"] for s in acme["sources"]} == {"domain", "org"}
    # The owner, the bot and the family are in no circle.
    everyone = {r[0] for r in con.execute("SELECT person_id FROM circle_members")}
    assert not everyone & {1, 14, 40, 41, 42}
    # Described from the data: period, how many are close today.
    assert (web3["first_year"], web3["last_year"]) == (2018, 2024)
    assert web3["n_close"] == 2 and acme["n_close"] == 0 and acme["n_present"] == 1
    assert (acme["first_year"], acme["last_year"]) == (None, None)    # no interactions table, no group: no dates


def test_the_owners_names_and_hides_survive_a_rebuild(world):
    con = world["con"]
    circles.build(con)
    listed = circles.listing(con)["circles"]
    web3 = next(c for c in listed if c["name"] == "Web3 Dev Exemplo")
    acme = next(c for c in listed if c is not web3)
    assert web3["faces"][0]["name"] in ("Ana Comunidade", "Bia Comunidade")   # the closest today first
    assert circles.set_override(con, web3["key"], name="  Comunidade   Web3 ") ["name"] == "Comunidade Web3"
    assert circles.set_override(con, acme["key"], hidden=True)["hidden"] is True
    with pytest.raises(ValueError):
        circles.set_override(con, web3["key"], name="x" * 81)
    assert circles.set_override(con, "cnaoexiste", name="x") is None

    # A newcomer joins the community and the circles are rebuilt: same keys, the owner's word kept.
    con.execute("INSERT INTO people(id, uid, name) VALUES (50, 'u50', 'Novata Comunidade')")
    iid = db.identity_id(con, "phone", "+5511900000250")
    con.execute("INSERT INTO person_identities VALUES (50, ?)", (iid,))
    thread = con.execute("SELECT id FROM chat_threads WHERE title = 'Web3 Dev Exemplo'").fetchone()[0]
    con.execute("INSERT INTO chat_members VALUES (?, ?)", (thread, iid))
    con.commit()
    out = circles.build(con)
    assert {c["key"] for c in out["circles"]} == {web3["key"], acme["key"]}
    assert all(c["kept"] for c in out["circles"]) and out["hidden"] == 1
    assert 50 in members(con, web3["key"])

    shown = circles.listing(con)
    assert [c["name"] for c in shown["circles"]] == ["Comunidade Web3"] and shown["n_hidden"] == 1
    assert {c["key"] for c in circles.listing(con, include_hidden=True)["circles"]} == {web3["key"], acme["key"]}
    one = circles.detail(con, web3["key"])
    assert one["renamed"] and one["auto_name"] == "Web3 Dev Exemplo"
    assert [m["uid"] for m in one["members"][:2]] in (["u2", "u3"], ["u3", "u2"])   # ranked by closeness today
    assert circles.detail(con, "cnaoexiste") is None
    # The person's circles: the hidden one is left out.
    assert circles.of_person(con, 2) == [{"key": web3["key"], "name": "Comunidade Web3", "size": 13, "core": True}]
    assert circles.of_person(con, 20) == []
    # The automatic name back.
    assert circles.set_override(con, web3["key"], name="")["name"] == "Web3 Dev Exemplo"
    # The overrides are the owner's: in the backup's tables.
    assert "circle_overrides" in backup.OWNER_TABLES
    assert backup.export(con)["tables"]["circle_overrides"]["rows"]


def test_a_circle_that_changes_a_lot_gets_a_new_key(world):
    con = world["con"]
    circles.build(con)
    old = {r[0] for r in con.execute("SELECT key FROM circles")}
    con.execute("DELETE FROM chat_members")   # the community's groups are gone
    con.commit()
    out = circles.build(con)
    assert len(out["circles"]) == 1 and out["circles"][0]["key"] in old   # the company keeps its key


def test_a_person_can_be_in_two_circles_or_just_near_one(world):
    con = world["con"]
    # The company also talks in two WhatsApp groups. Two of its people are in the community's groups:
    # one only in its big group (mostly the company's: listed apart), one in two of them (a member of both).
    for pid in world["company"]:
        world["phone"](pid)
    world["group"]("Acme Time", sorted(world["company"]), range(2014, 2020))
    world["group"]("Acme Almoço", sorted(world["company"]), range(2015, 2019))
    world["join"]("Web3 Dev Exemplo", [20, 22])
    world["join"]("Web3 Dev eventos", [22])
    con.commit()
    out = circles.build(con)
    assert len(out["circles"]) == 2 and not any(c["n_sub"] for c in out["circles"])
    web3 = next(c for c in out["circles"] if c["auto_name"] == "Web3 Dev Exemplo")
    acme = next(c for c in out["circles"] if c is not web3)
    assert members(con, web3["key"]) == world["community"] | {22}
    assert members(con, web3["key"], core=0) == {20}
    assert members(con, acme["key"]) == world["company"]
    # The dossier: the circle the person is most part of first; the one they are only near last.
    assert [(c["key"], c["core"]) for c in circles.of_person(con, 22)] == [(acme["key"], True), (web3["key"], True)]
    assert [(c["key"], c["core"]) for c in circles.of_person(con, 20)] == [(acme["key"], True), (web3["key"], False)]
    near = circles.detail(con, web3["key"])
    assert [p["uid"] for p in near["nearby"]] == ["u20"] and near["parent"] is None and near["subs"] == []


def test_an_audience_group_does_not_glue_two_worlds(world):
    con = world["con"]
    # A 400-person neighbourhood group holds four people of the community, four of the company
    # and 392 others: three circles, the audience one only of its own people.
    for pid in world["company"]:
        world["phone"](pid)
    crowd = list(range(1000, 1392))
    for pid in crowd:
        world["person"](pid, f"Vizinho {pid}", [("phone", f"+5511800{pid:06d}")])
    world["group"]("Avisos do Bairro", [1, 2, 3, 4, 5, 20, 21, 22, 23, *crowd], range(2020, 2026))
    con.commit()
    out = circles.build(con)
    assert len(out["circles"]) == 3 and not any(c["n_sub"] or c["parent"] is not None for c in out["circles"])
    web3 = next(c for c in out["circles"] if c["auto_name"] == "Web3 Dev Exemplo")
    hood = next(c for c in out["circles"] if c["auto_name"] == "Avisos do Bairro")
    acme = next(c for c in out["circles"] if c not in (web3, hood))
    assert members(con, web3["key"]) == world["community"]
    assert members(con, acme["key"]) == world["company"]
    assert members(con, hood["key"]) == set(crowd)
    assert members(con, hood["key"], core=0) == {2, 3, 4, 5, 20, 21, 22, 23}
    assert hood["top_share"] == 1.0 and hood["size"] > circles.CAP


def test_a_big_world_is_split_into_sub_circles(world, monkeypatch):
    con = world["con"]
    # A community with two big groups of 250 sharing 100 people: together 400, above the cap, so
    # one circle with two sub-circles. The people in both groups are members of both.
    both, only_a, only_b = range(2000, 2100), range(2100, 2250), range(2250, 2400)
    for pid in [*both, *only_a, *only_b]:
        world["person"](pid, f"Membro {pid}", [("phone", f"+5511700{pid:06d}")])
    world["group"]("Clube Inventado Norte", [1, *both, *only_a], range(2021, 2026))
    world["group"]("Clube Inventado Sul", [*both, *only_b], range(2022, 2026))
    con.commit()
    out = circles.build(con)
    parent = next(c for c in out["circles"] if c["n_sub"])
    subs = [c for c in out["circles"] if c["parent_key"] == parent["key"]]
    assert parent["n_sub"] == 2 and parent["size"] == 400 and parent["parent"] is None
    assert sorted(c["size"] for c in subs) == [250, 250]
    assert {c["auto_name"] for c in subs} == {"Clube Inventado Norte", "Clube Inventado Sul"}
    assert not [c for c in out["circles"] if c["size"] > circles.CAP and not c["n_sub"]]
    # The screens: the parent on top with its sub-circles, each sub-circle knows its parent.
    listed = circles.listing(con)
    top = next(c for c in listed["circles"] if c["key"] == parent["key"])
    assert {s["key"] for s in top["subs"]} == {c["key"] for c in subs}
    assert not {c["key"] for c in subs} & {c["key"] for c in listed["circles"]}
    assert listed["n_people"] == 400 + 12 + 10
    one = circles.detail(con, subs[0]["key"])
    assert one["parent"]["key"] == parent["key"] and one["subs"] == []
    assert {s["key"] for s in circles.detail(con, parent["key"])["subs"]} == {c["key"] for c in subs}
    assert {c["key"] for c in circles.of_person(con, 2000)} >= {parent["key"], *(c["key"] for c in subs)}
    # Rebuilt: the same keys; the model names a sub-circle knowing its parent, from titles only.
    from contacts import topics

    asked = []
    monkeypatch.setattr(topics, "generate", lambda model, system, prompt, **o: asked.append(prompt) or "Clube")
    again = circles.build(con, name_with_model=True)
    assert all(c["kept"] for c in again["circles"])
    assert {c["key"] for c in again["circles"]} == {c["key"] for c in out["circles"]}
    sub_prompts = [p for p in asked if "parte de um círculo maior" in p]
    assert len(asked) == len(out["circles"]) and len(sub_prompts) == 2
    assert all("Membro" not in p and "oi" not in p.split() for p in asked)


def test_two_identical_rebuilds_give_the_same_circles(world):
    con = world["con"]
    first = circles.build(con)
    again = circles.build(con)
    shape = lambda out: sorted((c["key"], c["size"], tuple(m[:2] for m in c["members"])) for c in out["circles"])
    assert shape(first) == shape(again) and all(c["kept"] for c in again["circles"])


def test_the_command_prints_counts_only(world, capsys, monkeypatch):
    from contacts import topics

    def no_model(*a, **k):
        raise AssertionError("--sem-nomear asked the model")

    monkeypatch.setattr(topics, "generate", no_model)
    cli.main(["circulos", "--sem-nomear", "--fios", "0.3"])   # the synthetic domain needs its threads to look coherent
    out = capsys.readouterr().out
    assert "Círculos: 2 com 8+ pessoas" in out
    assert "1 por título de grupo" in out and "modelo" not in out
    for secret in ("Web3", "Acme", "acme.example", "Comunidade", "Empresa", "@", "+55"):
        assert secret not in out
    cli.main(["circulos", "--show", "--sem-nomear", "--fios", "0.3"])
    assert "Web3 Dev Exemplo" in capsys.readouterr().out   # names only when the owner asks


def test_the_command_names_with_the_local_model_by_default(world, capsys, monkeypatch):
    import urllib.error

    from contacts import topics

    asked = []
    monkeypatch.setattr(topics, "generate", lambda model, system, prompt, **o: asked.append(model) or "Um nome")
    cli.main(["circulos", "--fios", "0.3"])
    assert asked == [circles.NAME_MODEL] * 2 and "2 com nome do modelo local" in capsys.readouterr().out
    # The local model is down: the circles are still built, with the names from the data.
    con = world["con"]
    con.execute("UPDATE circles SET model_hash = 'antigo'")   # their titles "changed": ask again
    con.commit()

    def down(*a, **k):
        raise urllib.error.URLError("recusado")

    monkeypatch.setattr(topics, "generate", down)
    cli.main(["circulos", "--fios", "0.3"])
    out = capsys.readouterr().out
    assert "Círculos: 2 com 8+ pessoas" in out and "o modelo local não respondeu" in out


def test_the_model_names_from_titles_only_and_never_a_cloud_model(world, monkeypatch):
    from contacts import topics

    asked = []

    def generate(model, system, prompt, **options):
        asked.append((model, prompt))
        return '"Comunidade Web3."'

    monkeypatch.setattr(topics, "generate", generate)
    con = world["con"]
    out = circles.build(con, name_with_model=True)
    assert len(asked) == 2 and all(model == circles.NAME_MODEL for model, _ in asked)
    prompt = next(p for _, p in asked if "Web3 Dev Exemplo" in p)
    assert "oi" not in prompt.split() and "Ana" not in prompt and "assunto inventado" not in prompt
    assert {c["model_name"] for c in out["circles"]} == {"Comunidade Web3"}
    # Not asked again while the titles stay the same; the owner's name still wins.
    key = out["circles"][0]["key"]
    circles.set_override(con, key, name="Meu nome")
    circles.build(con, name_with_model=True)
    assert len(asked) == 2
    assert circles.detail(con, key)["name"] == "Meu nome"
    monkeypatch.setattr(circles, "NAME_MODEL", "gemma4:31b-cloud")
    with pytest.raises(SystemExit):
        circles.ask_name(out["circles"][0])


def test_circles_run_after_the_final_people_and_the_model_names_them_on_the_gpu(monkeypatch):
    fast, gpu = [c for c, _ in pipeline.FAST], [c for c, _ in pipeline.GPU]
    assert fast[-1] == "circulos"
    assert gpu.index("circulos") == gpu.index("orgs") + 1    # final people, companies out
    assert "circles" in cli.PLUGINS
    assert "circulos" in pipeline.gpu_models()[circles.NAME_MODEL]
    ran = []
    monkeypatch.setattr(cli, "main", lambda argv: ran.append(list(argv)))
    monkeypatch.setattr(pipeline, "missing_models", lambda: [])
    pipeline.run_all(gpu=False, skip_import=True, backup=False)
    assert [a for a in ran if a[0] == "circulos"] == [["circulos", "--sem-nomear"]]   # the fast steps: no model
    ran.clear()
    pipeline.run_all(gpu=True, skip_import=True, backup=False)
    assert [a for a in ran if a[0] == "circulos"] == [["circulos", "--sem-nomear"], ["circulos"]]


def test_agglomerate_joins_overlapping_sets_and_respects_the_cap():
    rnd = random.Random(3)
    people = range(300)
    weight = dict.fromkeys(people, 1.0)
    # Three planted worlds of groups (each group a random half of its world) and a few strays.
    worlds = [range(0, 40), range(40, 100), range(100, 130)]
    parts = [set(rnd.sample(list(w), len(w) // 2)) for w in worlds for _ in range(4)]
    parts += [{200, 201, 202}, {210, 211, 212}, {220, 221, 222}]
    found = circles.agglomerate(parts, weight, 0.25)
    assert sorted(found[:3]) == [[0, 1, 2, 3], [4, 5, 6, 7], [8, 9, 10, 11]]
    assert circles.agglomerate(parts, weight, 0.25) == found              # same sets, same answer
    # Two groups of 100 sharing 60: one circle, unless the cap refuses a union of 140 ...
    a, b = set(range(100)), set(range(40, 140))
    assert circles.agglomerate([a, b], weight, 0.25) == [[0, 1]]
    assert circles.agglomerate([a, b], weight, 0.25, cap=120) == [[0], [1]]
    # ... while a group mostly inside a big one always joins it.
    assert circles.agglomerate([set(range(130)), set(range(110, 135))], weight, 0.25, cap=120) == [[0, 1]]
    # Two people in common are not enough when the world level asks for five.
    assert circles.agglomerate([set(range(10)), set(range(8, 18))], weight, 0.12, min_shared=5) == [[0], [1]]


def test_domains_and_organisations_are_made_comparable():
    assert circles.base_domain("dept.uni.edu.br") == "uni.edu.br"
    assert circles.base_domain("mail.acme.com") == "acme.com"
    assert circles.base_domain("cs.uni.ac.uk") == "uni.ac.uk"
    assert circles.base_domain("empresa.com.br") == "empresa.com.br"
    assert circles.org_key("Acme Exemplo Ltda.") == circles.org_key("ACME EXEMPLO") == "acme exemplo"
    assert circles.org_key("Autônomo") == "" and circles.org_key("Self-employed") == ""


# --- the screens -------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def demo_server(tmp_path_factory):
    import demo
    from contacts import paths
    from contacts.web import server

    keep = (db.DB, paths.DB)
    demo.generate(tmp_path_factory.mktemp("circles-web") / "demo.db", n_people=160, quiet=True)
    con = db.connect()
    circles.build(con, min_size=5, cap=40)   # a small cap: the demo gets a circle with sub-circles
    con.close()
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, srv.key
    srv.shutdown()
    srv.server_close()
    db.DB, paths.DB = keep


def call(base, key, path, body=None):
    headers = {"X-Contatos-Key": key, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers.update({"Content-Type": "application/json", "Origin": base})
    request = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"{}")


def test_the_circles_api_lists_opens_renames_and_hides(demo_server):
    base, key = demo_server
    status, listed = call(base, key, "/api/circles")
    assert status == 200 and listed["built"] and listed["circles"]
    first = listed["circles"][0]
    assert first["faces"] and all("pid" not in f and "main_role" in f for f in first["faces"])
    status, one = call(base, key, f"/api/circles/{first['key']}")
    assert status == 200 and len(one["members"]) == first["size"] and one["sources"]
    # A circle with sub-circles: they are listed inside it, and each knows its parent.
    parent = next(c for c in listed["circles"] if c["subs"])
    assert listed["n_people"] <= sum(c["size"] for c in listed["circles"])
    status, sub = call(base, key, f"/api/circles/{parent['subs'][0]['key']}")
    assert status == 200 and sub["parent"]["key"] == parent["key"] and sub["subs"] == []
    assert {s["key"] for s in call(base, key, f"/api/circles/{parent['key']}")[1]["subs"]} == {s["key"] for s in parent["subs"]}
    status, renamed = call(base, key, f"/api/circles/{first['key']}", {"name": "Um nome meu"})
    assert status == 200 and renamed["name"] == "Um nome meu" and renamed["renamed"]
    assert call(base, key, f"/api/circles/{first['key']}", {"hidden": "sim"})[0] == 400
    assert call(base, key, f"/api/circles/{first['key']}", {"hidden": True})[1]["hidden"] is True
    status, listed = call(base, key, "/api/circles")
    assert first["key"] not in {c["key"] for c in listed["circles"]} and listed["n_hidden"] == 1
    assert call(base, key, "/api/circles/cnaoexiste")[0] == 404
    # The dossier of a member shows the circle while it is visible.
    uid = one["members"][0]["uid"]
    assert first["key"] not in {c["key"] for c in call(base, key, f"/api/person/{uid}")[1]["web"]["circles"]}
    call(base, key, f"/api/circles/{first['key']}", {"hidden": False})
    assert first["key"] in {c["key"] for c in call(base, key, f"/api/person/{uid}")[1]["web"]["circles"]}


def test_the_circles_screens_render(demo_server):
    cdp = pytest.importorskip("cdp")
    if not cdp.chromium():
        pytest.skip("sem Chromium nesta máquina")
    base, key = demo_server
    browser = cdp.Browser(1280, 900)
    try:
        browser.go(f"{base}/?t={key}")
        browser.wait("document.querySelector('#view .page')")
        browser.run("location.hash = '#/circles'")
        assert browser.wait("document.querySelectorAll('.circle-card').length > 0")
        first = browser.run("document.querySelector('.circle-card').dataset.key")
        browser.run("document.querySelector('[data-rename]').click()")
        assert browser.wait("document.querySelector('.rename input')")
        browser.run("const i = document.querySelector('.rename input'); i.value = 'Turma renomeada';"
                    " i.form.requestSubmit()")
        assert browser.wait("[...document.querySelectorAll('.circle-name h2')].some(h => h.textContent === 'Turma renomeada')")
        browser.run(f"location.hash = '#/circles/{first}'")
        assert browser.wait("document.querySelector('.circle-top h1') && document.querySelectorAll('table.data tbody tr').length > 0")
        assert browser.run("document.querySelector('.circle-top h1').textContent") == "Turma renomeada"
        uid = browser.run("document.querySelector('table.data tbody tr').dataset.uid")
        browser.run(f"location.hash = '#/p/{uid}'")
        assert browser.wait(f"document.querySelector('.circle-chip[href=\"#/circles/{first}\"]')")
        assert not browser.run("!!document.querySelector('.error-box')")
        # A sub-circle from its parent's card, and back up through "parte de".
        browser.run("location.hash = '#/circles'")
        assert browser.wait("document.querySelector('.circle-card a.circle-chip')")
        sub = browser.run("document.querySelector('.circle-card a.circle-chip').getAttribute('href')")
        browser.run(f"location.hash = '{sub}'")
        assert browser.wait("[...document.querySelectorAll('a.back')].some(a => a.textContent.includes('parte de'))")
        parent = browser.run("[...document.querySelectorAll('a.back')].find(a => a.textContent.includes('parte de')).getAttribute('href')")
        browser.run(f"location.hash = '{parent}'")
        assert browser.wait(f"document.querySelector('.list-plain a[href=\"{sub}\"]')")
        assert not browser.run("!!document.querySelector('.error-box')")
        errors = [e for e in (browser.run("window.__errors") or []) if "ResizeObserver" not in e]
        assert errors == []
    finally:
        browser.close()


# ---------------------------------------------------------------- ties and the owner's word

def test_members_need_ties_with_the_rest_of_the_circle():
    tie = {1: {2: 1.0, 3: 1.0}, 2: {1: 1.0, 3: 1.0}, 3: {1: 1.0, 2: 1.0},
           4: {9: 5.0, 1: 0.1},          # tied elsewhere, a thread with one member
           5: {}}                         # no ties at all
    for a, near in list(tie.items()):
        for b, w in near.items():
            tie.setdefault(b, {})[a] = w
    assert circles._supported({1, 2, 3, 4, 5}, tie) == {1, 2, 3}


def _owner_db():
    import sqlite3

    from contacts import db
    con = sqlite3.connect(":memory:")
    con.executescript(db.CURATED_SCHEMA + db.PEOPLE_SCHEMA)
    for pid in range(1, 9):
        iid = db.identity_id(con, "email", f"p{pid}@mail.example")
        con.execute("INSERT INTO people(id, uid, name, is_me) VALUES (?, ?, ?, 0)", (pid, f"u{pid}", f"Pessoa {pid}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
    circles.ensure_overrides(con)
    return con


def test_the_owner_takes_people_out_and_their_group_follows():
    con = _owner_db()
    # Family: 1-4 from the family group; 5-8 came through a theatre group (and 4 is in both).
    found = [{"key": "cfam", "members": [(p, f"u{p}", 1.0, 1) for p in range(1, 9)],
              "_held": {**{p: ["g:familia"] for p in (1, 2, 3)}, 4: ["g:familia", "g:teatro"],
                        **{p: ["g:teatro"] for p in (5, 6, 7, 8)}}}]
    anchor = lambda p: con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (p,)).fetchone()[0]  # noqa: E731
    for p in (5, 6):
        con.execute("INSERT INTO circle_member_overrides VALUES ('cfam', ?, 0, 0)", (anchor(p),))
    con.execute("INSERT INTO circle_member_overrides VALUES ('cfam', ?, 1, 0)", (anchor(8),))   # he keeps 8
    circles._apply_owner(con, found)
    core = {p for p, _, _, k in found[0]["members"] if k}
    # 5 and 6 out by his word; 7 out with its group; 8 kept by his word; 4 stays (half family).
    assert core == {1, 2, 3, 4, 8} and found[0]["size"] == 5
    assert {p for p, _, _, k in found[0]["members"] if not k} == {5, 6, 7}


def test_set_member_is_kept_by_identity_and_shown_at_once():
    con = _owner_db()
    con.executescript(circles.SCHEMA)
    con.execute("INSERT INTO circles(id, key, size, n_close, n_present, presence) VALUES (1, 'ck', 2, 0, 0, 0)")
    con.executemany("INSERT INTO circle_members VALUES (1, ?, ?, 1.0, 1)", [(1, "u1"), (2, "u2")])
    assert circles.set_member(con, "ck", "u2", False) == {"key": "ck", "uid": "u2", "member": False}
    assert con.execute("SELECT size FROM circles WHERE key = 'ck'").fetchone()[0] == 1
    assert circles.owner_members(con) == {"ck": {2: False}}
    circles.set_member(con, "ck", "u3", True)          # someone not listed at all
    assert con.execute("SELECT size FROM circles WHERE key = 'ck'").fetchone()[0] == 2
    circles.set_member(con, "ck", "u2", None)          # taken back
    assert circles.owner_members(con) == {"ck": {3: True}}
    assert circles.set_member(con, "nada", "u1", True) is None


def test_newly_marked_organisation_leaves_circles_immediately():
    from contacts.web import actions

    con = _owner_db()
    con.executescript(circles.SCHEMA)
    con.execute("INSERT INTO circles(id, key, size, n_close, n_present, presence) VALUES (1, 'ck', 3, 0, 0, 0)")
    con.executemany("INSERT INTO circle_members VALUES (1, ?, ?, 1.0, 1)", [(1, "u1"), (2, "u2"), (3, "u3")])
    con.commit()
    assert circles.listing(con)["n_people"] == 3
    assert {f["uid"] for f in circles.listing(con)["circles"][0]["faces"]} == {"u1", "u2", "u3"}
    assert {m["uid"] for m in circles.detail(con, "ck")["members"]} == {"u1", "u2", "u3"}
    assert len(circles.of_person(con, 2)) == 1

    # Mark u2 as organisation without rebuilding circles: immediately leaves listing, detail, of_person.
    actions.set_kind(con, "u2", "organizacao")
    listed = circles.listing(con)
    assert listed["n_people"] == 2
    assert {f["uid"] for f in listed["circles"][0]["faces"]} == {"u1", "u3"}
    assert {m["uid"] for m in circles.detail(con, "ck")["members"]} == {"u1", "u3"}
    assert circles.of_person(con, 2) == []


def test_circle_counts_update_live_when_closeness_thresholds_or_overrides_change(world):
    from contacts import settings

    con = world["con"]
    out = circles.build(con)
    web3 = next(c for c in out["circles"] if c["auto_name"] == "Web3 Dev Exemplo")
    acme = next(c for c in out["circles"] if c is not web3)

    # Default thresholds (close=20, present=8): web3 has 2 at 25.0 (others 3.0); acme has 1 at 9.0 (others 1.0).
    listed = {c["key"]: c for c in circles.listing(con)["circles"]}
    assert (listed[web3["key"]]["n_close"], listed[web3["key"]]["n_present"]) == (2, 2)
    assert (listed[acme["key"]]["n_close"], listed[acme["key"]]["n_present"]) == (0, 1)
    assert (circles.detail(con, web3["key"])["n_close"], circles.detail(con, web3["key"])["n_present"]) == (2, 2)
    assert (circles.detail(con, acme["key"])["n_close"], circles.detail(con, acme["key"])["n_present"]) == (0, 1)

    # Lower thresholds in Preferences WITHOUT rebuilding circles -> counts update immediately on read.
    settings.save({"closeness_close": 8, "closeness_present": 2})
    listed = {c["key"]: c for c in circles.listing(con)["circles"]}
    assert (listed[web3["key"]]["n_close"], listed[web3["key"]]["n_present"]) == (2, 12)
    assert (listed[acme["key"]]["n_close"], listed[acme["key"]]["n_present"]) == (1, 1)
    assert (circles.detail(con, web3["key"])["n_close"], circles.detail(con, web3["key"])["n_present"]) == (2, 12)
    assert (circles.detail(con, acme["key"])["n_close"], circles.detail(con, acme["key"])["n_present"]) == (1, 1)

    # Raise thresholds -> counts shrink immediately on read.
    settings.save({"closeness_close": 30, "closeness_present": 15})
    listed = {c["key"]: c for c in circles.listing(con)["circles"]}
    assert (listed[web3["key"]]["n_close"], listed[web3["key"]]["n_present"]) == (0, 2)
    assert (listed[acme["key"]]["n_close"], listed[acme["key"]]["n_present"]) == (0, 0)
    assert (circles.detail(con, web3["key"])["n_close"], circles.detail(con, web3["key"])["n_present"]) == (0, 2)

    # Owner removing/adding a member via override also reflects immediately in live counts.
    settings.save({"closeness_close": 20, "closeness_present": 8})
    circles.set_member(con, web3["key"], "u2", False)   # Ana (today=25) removed
    assert circles.detail(con, web3["key"])["n_close"] == 1
    assert {c["key"]: c for c in circles.listing(con)["circles"]}[web3["key"]]["n_close"] == 1
    circles.set_member(con, acme["key"], "u40", True)   # Parente 40 (today=40) added
    assert circles.detail(con, acme["key"])["n_close"] == 1
    assert {c["key"]: c for c in circles.listing(con)["circles"]}[acme["key"]]["n_close"] == 1


LEGACY_KIND_PT = {
    "whatsapp": "grupo de WhatsApp", "telegram": "grupo de Telegram", "signal": "grupo de Signal",
    "facebook": "grupo do Facebook", "linkedin": "conversa em grupo no LinkedIn", "twitter": "grupo no Twitter",
    "instagram": "grupo do Instagram", "list": "lista de e-mail", "org": "empresa ou organização",
    "domain": "domínio de e-mail",
}
LEGACY_NAME_SYSTEM_PT = "Você dá nomes curtos a grupos de pessoas. Responda só com o nome, em português."
LEGACY_NAME_PROMPT_PT = (
    "As pessoas de um círculo da vida de alguém aparecem juntas nestes lugares (com quantas pessoas do "
    "círculo há em cada um):\n{lines}\n{parent}\n"
    "Dê a este círculo um nome curto, de 1 a 4 palavras, que diga o que ele é: uma comunidade, uma empresa, "
    "uma escola, uma turma, uma família, um bairro. Use o nome próprio quando houver um. Responda só com o nome."
)
LEGACY_NAME_PARENT_PT = (
    "Ele é uma parte de um círculo maior, que aparece em: {titles}. O nome deve dizer que parte é esta "
    "(um time, um grupo, uma turma, um ano), junto com o nome do círculo maior se couber.\n"
)


def test_portuguese_prompts_and_model_hash_are_byte_identical_to_legacy(monkeypatch):
    """Rule 1 (docs/I18N.md): existing PT prompts and model_hash must stay byte-for-byte
    identical so existing Portuguese databases never re-name circles."""
    import hashlib

    from contacts import topics

    assert circles.KIND_PT == LEGACY_KIND_PT
    assert circles.NAME_SYSTEM == LEGACY_NAME_SYSTEM_PT
    assert circles.NAME_PROMPT == LEGACY_NAME_PROMPT_PT
    assert circles.NAME_PARENT == LEGACY_NAME_PARENT_PT

    circle = {"sources": [
        {"kind": "whatsapp", "title": "Web3 Dev Exemplo", "n_in": 12},
        {"kind": "list", "title": "comunidade@lista.example", "n_in": 6},
    ]}
    parent = {"sources": [
        {"kind": "whatsapp", "title": "Clube Inventado Norte", "n_in": 250},
        {"kind": "whatsapp", "title": "Clube Inventado Sul", "n_in": 250},
    ]}
    expected_lines = [
        "- grupo de WhatsApp: Web3 Dev Exemplo (12 pessoas)",
        "- lista de e-mail: comunidade@lista.example (6 pessoas)",
    ]
    expected_parent = LEGACY_NAME_PARENT_PT.format(titles="Clube Inventado Norte; Clube Inventado Sul")
    legacy_top = hashlib.sha256("\n".join([*expected_lines, ""]).encode()).hexdigest()[:16]
    legacy_sub = hashlib.sha256("\n".join([*expected_lines, expected_parent]).encode()).hexdigest()[:16]

    assert circles._model_hash(circle) == legacy_top
    assert circles._model_hash(circle, parent) == legacy_sub

    seen = []
    monkeypatch.setattr(topics, "generate", lambda model, system, prompt, **kw: seen.append((system, prompt)) or "Web3")
    assert circles.ask_name(circle) == "Web3"
    assert circles.ask_name(circle, parent) == "Web3"
    assert seen == [
        (LEGACY_NAME_SYSTEM_PT, LEGACY_NAME_PROMPT_PT.format(lines="\n".join(expected_lines), parent="")),
        (LEGACY_NAME_SYSTEM_PT, LEGACY_NAME_PROMPT_PT.format(lines="\n".join(expected_lines), parent=expected_parent)),
    ]

    # Output language enters _model_hash only when non-Portuguese.
    h_en = circles._model_hash(circle, parent, lang="en")
    h_it = circles._model_hash(circle, parent, lang="it")
    h_es = circles._model_hash(circle, parent, lang="es")
    assert len({legacy_sub, h_en, h_it, h_es}) == 4


def test_circle_naming_prompts_in_english_italian_and_spanish(monkeypatch):
    from contacts import i18n, topics

    circle = {"sources": [
        {"kind": "whatsapp", "title": "Web3 Dev Example", "n_in": 12},
        {"kind": "list", "title": "community@list.example", "n_in": 6},
    ]}
    parent = {"sources": [
        {"kind": "whatsapp", "title": "Club North", "n_in": 250},
        {"kind": "whatsapp", "title": "Club South", "n_in": 250},
    ]}
    seen = []
    monkeypatch.setattr(topics, "generate", lambda m, s, p, **kw: seen.append((s, p)) or "Web3 Community")

    with i18n.using("en"):
        assert circles.ask_name(circle, parent) == "Web3 Community"
        assert circles._model_hash(circle, parent) == circles._model_hash(circle, parent, lang="en")
    assert "in English" in seen[-1][0]
    assert "- WhatsApp group: Web3 Dev Example (12 people)" in seen[-1][1]
    assert "- mailing list: community@list.example (6 people)" in seen[-1][1]
    assert "It is part of a larger circle, which appears in: Club North; Club South." in seen[-1][1]

    for lang, phrase in (("it", "Write in Italian"), ("es", "Write in Spanish")):
        seen.clear()
        with i18n.using(lang):
            assert circles.ask_name(circle) == "Web3 Community"
        assert phrase in seen[0][0] and phrase in seen[0][1]
        assert "- WhatsApp group: Web3 Dev Example (12 people)" in seen[0][1]


def test_circles_model_lang_migration_preservation_overrides_and_rename(world, monkeypatch):
    """Older circles tables migrate to model_lang='pt'; switching interface language preserves
    existing PT model names (even on build without model or when the model is down), flags them
    as other_language unless overridden by the owner, and renames cleanly in EN when asked."""
    from contacts import i18n, topics

    con = world["con"]
    asked = []

    def fake_generate(model, system, prompt, **kw):
        asked.append((system, prompt))
        if "in English" in system:
            return "Web3 Community" if "Web3 Dev" in prompt else "Acme Company"
        return "Comunidade Web3" if "Web3 Dev" in prompt else "Empresa Acme"

    monkeypatch.setattr(topics, "generate", fake_generate)

    # 1. Build with model in PT -> model_lang='pt', other_language=False.
    out = circles.build(con, name_with_model=True)
    assert len(asked) == 2
    web3 = next(c for c in out["circles"] if c["auto_name"] == "Web3 Dev Exemplo")
    acme = next(c for c in out["circles"] if c is not web3)
    assert circles.detail(con, web3["key"])["model_lang"] == "pt"
    assert circles.detail(con, web3["key"])["other_language"] is False
    assert circles.listing(con)["n_other_language"] == 0

    # Simulate a legacy `circles` table without `model_lang`: reads and idempotent migration work.
    cols = [r[1] for r in con.execute("PRAGMA table_info(circles)") if r[1] != "model_lang"]
    saved_rows = con.execute(f"SELECT {', '.join(cols)} FROM circles").fetchall()
    legacy_ddl = circles.SCHEMA.replace("    model_lang TEXT DEFAULT 'pt', -- language model_name was written in ('pt' for older rows)\n", "")
    con.execute("DROP TABLE circles")
    db.ddl(con, legacy_ddl.split("CREATE TABLE circle_members")[0])
    con.executemany(f"INSERT INTO circles({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", saved_rows)
    con.commit()

    with i18n.using("en"):
        assert circles.detail(con, web3["key"])["model_lang"] == "pt"
        assert circles.detail(con, web3["key"])["other_language"] is True
        assert circles.listing(con)["n_other_language"] == 2

    circles.ensure_schema(con)
    circles.ensure_schema(con)  # idempotent
    assert "model_lang" in {r[1] for r in con.execute("PRAGMA table_info(circles)")}
    assert {r[0] for r in con.execute("SELECT model_lang FROM circles")} == {"pt"}

    # 2. Switch interface to EN: owner override is sovereign (other_language=False).
    with i18n.using("en"):
        renamed = circles.set_override(con, web3["key"], name="Minha Comunidade")
        assert renamed["name"] == "Minha Comunidade" and renamed["renamed"] is True and renamed["other_language"] is False
        assert circles.listing(con)["n_other_language"] == 1

        # Rebuilding without model preserves the existing PT model name (never deletes it).
        circles.build(con, name_with_model=False)
        acme_detail = circles.detail(con, acme["key"])
        assert acme_detail["name"] == "Empresa Acme" and acme_detail["model_lang"] == "pt" and acme_detail["other_language"] is True
        assert circles.detail(con, web3["key"])["name"] == "Minha Comunidade"

        # Model down during EN build: preserves prior PT model names instead of erasing them.
        monkeypatch.setattr(topics, "generate", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
        down = circles.build(con, name_with_model=True)
        assert down["model_down"] is True
        assert circles.detail(con, acme["key"])["name"] == "Empresa Acme"
        assert circles.detail(con, acme["key"])["other_language"] is True

        # Model available in EN: renames cleanly in English; owner override still wins!
        asked.clear()
        monkeypatch.setattr(topics, "generate", fake_generate)
        circles.build(con, name_with_model=True)
        assert len(asked) == 2 and all("in English" in sys_p for sys_p, _ in asked)
        acme_en = circles.detail(con, acme["key"])
        assert acme_en["name"] == "Acme Company" and acme_en["model_lang"] == "en" and acme_en["other_language"] is False
        web3_en = circles.detail(con, web3["key"])
        assert web3_en["name"] == "Minha Comunidade" and web3_en["renamed"] is True and web3_en["other_language"] is False
        assert circles.listing(con)["n_other_language"] == 0

        # Clearing the owner override reveals the new EN model name.
        restored = circles.set_override(con, web3["key"], name="")
        assert restored["name"] == "Web3 Community" and restored["model_lang"] == "en" and restored["other_language"] is False

        # Re-running in EN with unchanged titles asks nothing.
        asked.clear()
        circles.build(con, name_with_model=True)
        assert asked == []

    # 3. Switching back to PT reuses the stored PT names from `circle_names` immediately on read
    #    (listing, detail, of_person) and on rebuild, with zero extra model calls.
    assert circles.detail(con, acme["key"])["name"] == "Empresa Acme"
    assert circles.detail(con, acme["key"])["model_lang"] == "pt"
    assert circles.detail(con, acme["key"])["other_language"] is False
    assert circles.detail(con, web3["key"])["name"] == "Comunidade Web3"
    assert circles.listing(con)["n_other_language"] == 0
    pid_in_acme = next(m[0] for m in acme["members"] if m[3])
    assert any(c["name"] == "Empresa Acme" for c in circles.of_person(con, pid_in_acme))
    with i18n.using("en"):
        assert any(c["name"] == "Acme Company" for c in circles.of_person(con, pid_in_acme))

    asked.clear()
    circles.build(con, name_with_model=True)  # PT rebuild reuses `circle_names`: 0 model calls
    assert asked == []
    assert circles.detail(con, acme["key"])["name"] == "Empresa Acme"
    with i18n.using("en"):
        circles.build(con, name_with_model=True)  # EN rebuild reuses `circle_names`: 0 model calls
        assert asked == []
        assert circles.detail(con, acme["key"])["name"] == "Acme Company"

    # Data-only circles (no model_name) are never marked other_language.
    con.execute("UPDATE circles SET model_name = NULL, model_lang = NULL")
    con.commit()
    with i18n.using("en"):
        assert circles.detail(con, acme["key"])["model_lang"] is None
        assert circles.detail(con, acme["key"])["other_language"] is False
        assert circles.listing(con)["n_other_language"] == 0


def test_circles_errors_and_cli_translate_to_english(world, capsys, monkeypatch, demo_server):
    from contacts import i18n, topics

    con = world["con"]
    out = circles.build(con)
    key = out["circles"][0]["key"]
    with i18n.using("en"):
        with pytest.raises(ValueError, match="invalid name"):
            circles.set_override(con, key, name=123)
        with pytest.raises(ValueError, match="name is too long"):
            circles.set_override(con, key, name="x" * 81)
        with pytest.raises(ValueError, match="hidden must be true or false"):
            circles.set_override(con, key, hidden="yes")

        monkeypatch.setattr(topics, "generate", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model")))
        cli.main(["circulos", "--sem-nomear", "--fios", "0.3"])
        printed = capsys.readouterr().out
        assert "Circles: 2 with 8+ people" in printed and "from group title" in printed
        for secret in ("Web3", "Acme", "acme.example", "@", "+55"):
            assert secret not in printed
        cli.main(["circulos", "--show", "--sem-nomear", "--fios", "0.3"])
        shown = capsys.readouterr().out
        assert "WhatsApp group:" in shown and " of " in shown

        monkeypatch.setattr(circles, "NAME_MODEL", "gemma4:31b-cloud")
        with pytest.raises(SystemExit, match="runs off this machine; refused"):
            circles.ask_name(out["circles"][0])

    # Web API returns English error message when X-Contatos-Lang: en is sent.
    base, api_key = demo_server
    _, listed = call(base, api_key, "/api/circles")
    first_key = listed["circles"][0]["key"]
    req = urllib.request.Request(
        f"{base}/api/circles/{first_key}",
        data=json.dumps({"hidden": "yes"}).encode(),
        headers={"X-Contatos-Key": api_key, "X-Contatos-Lang": "en", "Content-Type": "application/json",
                 "Origin": base, "Accept": "application/json"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=30)
    assert err.value.code == 400
    assert json.loads(err.value.read())["error"] == "hidden must be true or false"


def test_english_demo_circles_read_naturally_in_english(tmp_path, monkeypatch):
    import demo
    from contacts import i18n, paths

    path = tmp_path / "en_demo.db"
    monkeypatch.setattr(db, "DB", path)
    monkeypatch.setattr(paths, "DB", path)
    demo.generate(path, n_people=120, quiet=True, lang="en")
    con = db.connect()
    try:
        out = circles.build(con, min_size=5, name_with_model=False)
        assert out["circles"]
        with i18n.using("en"):
            listed = circles.listing(con)
            names = [c["name"] for c in listed["circles"]]
            assert names and all(names)
            assert all(not c["other_language"] for c in listed["circles"])
            assert listed["n_other_language"] == 0
            # Natural English group/company titles from the EN demo, no PT fallback noise.
            assert not any("(sem nome)" in n or "Família" in n for n in names)
    finally:
        con.close()


def test_circle_member_emails_only_core_live_and_contactable(world):
    from contacts import campaigns, deliverability
    from contacts.web import actions, server

    con = world["con"]
    # Give company members phones + company groups so u20 joined to Web3 stays nearby (core=0) there.
    for pid in world["company"]:
        world["phone"](pid)
    world["group"]("Acme Time", sorted(world["company"]), range(2014, 2020))
    world["group"]("Acme Almoço", sorted(world["company"]), range(2015, 2019))
    world["join"]("Web3 Dev Exemplo", [20])

    # Add 105 extra members with no closeness row (quiet, and well past the 100-row screen page).
    extra = list(range(200, 305))
    for pid in extra:
        world["person"](pid, f"Extra {pid}", [("phone", f"+551170000{pid:04d}"), ("email", f"extra{pid}@mail.example")])
    world["join"]("Web3 Dev Exemplo", extra)
    world["join"]("Web3 Dev eventos", extra)
    con.commit()

    out = circles.build(con)
    web3 = next(c for c in out["circles"] if c["auto_name"] == "Web3 Dev Exemplo")
    key = web3["key"]

    # Owner takes u2 out, puts phone-only u40 in, and puts u41 (given a live email) in.
    con.execute("INSERT INTO person_identities VALUES (41, ?)", (db.identity_id(con, "email", "parente41@mail.example"),))
    circles.set_member(con, key, "u2", False)
    circles.set_member(con, key, "u40", True)
    circles.set_member(con, key, "u41", True)

    # Deliverability: u3's old address is dead, newer one is active; u4's only address is dead.
    deliverability.ensure_schema(con)
    con.execute("INSERT INTO person_identities VALUES (3, ?)", (db.identity_id(con, "email", "bia.nova@mail.example"),))
    con.executemany(
        "INSERT INTO email_status(email, status, rule, reason) VALUES (?, ?, 'test', 'teste')",
        [("bia.c@gmail.com", "dead"), ("bia.nova@mail.example", "active"), ("caio.c@gmail.com", "dead")],
    )

    # Do not contact: u5 marked by owner, u6 blocked on an app, u7 marked as past romance.
    db.ddl(con, db.SOCIAL_SCHEMA)
    campaigns.ensure_schema(con)
    campaigns.add_do_not_contact(con, "u5")
    u6_iid = con.execute("SELECT identity_id FROM person_identities WHERE person_id = 6 LIMIT 1").fetchone()[0]
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction) VALUES ('twitter', 'block', 1, ?, 'out')",
                (u6_iid,))
    actions.set_roles(con, "u7", {"romance": "passado"})
    con.commit()

    detail = circles.detail(con, key)
    emails = detail["emails"]
    assert emails == circles.member_emails(con, key)
    assert circles.member_emails(con, "cnaoexiste") is None

    by_uid = {e["uid"]: e for e in emails}
    # Excluded: nearby (u20), taken out (u2), phone-only (u40), dead-only (u4), DNC (u5), blocked (u6), past romance (u7).
    assert not (set(by_uid) & {"u20", "u2", "u40", "u4", "u5", "u6", "u7"})
    # Included: owner-added with email (u41), u3 with best live email, remaining community u8..u13, and all 105 extras.
    assert by_uid["u41"]["email"] == "parente41@mail.example"
    assert by_uid["u3"] == {"uid": "u3", "name": "Bia Comunidade", "email": "bia.nova@mail.example"}
    for pid in (*range(8, 14), *extra):
        assert f"u{pid}" in by_uid
    assert len(emails) == 1 + 1 + 6 + len(extra)   # u41 + u3 + u8..u13 + 105 extras = 113 (> 100 screen page)
    # Closest today come first: u41 (today=40), then u3 (today=25).
    assert [e["uid"] for e in emails[:2]] == ["u41", "u3"]

    # HTTP routes (/api/circles/<key> and /api/circles/<key>/emails) return the exact same list.
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        status, got_detail = call(base, srv.key, f"/api/circles/{key}")
        assert status == 200 and got_detail["emails"] == emails
        status, got_only = call(base, srv.key, f"/api/circles/{key}/emails")
        assert status == 200 and got_only == {"emails": emails}
        assert call(base, srv.key, "/api/circles/cnaoexiste/emails")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_circles_read_the_places_and_work_out_the_ties_once(world, monkeypatch):
    """The ties, the members' support and the circles come from one reading of the archive, and
    give what each gives when it reads by itself."""
    from contacts import ties

    con = world["con"]
    alone = circles.compute(con)
    ties.build(con)
    rows = con.execute("SELECT * FROM ties ORDER BY a, b").fetchall()
    calls = []
    for module, name in ((circles, "collect"), (ties, "compute")):
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *a, _real=real, _name=name, **k: calls.append(_name) or _real(*a, **k))
    out = circles.build(con)
    assert calls == ["collect", "compute"]
    assert rows and con.execute("SELECT * FROM ties ORDER BY a, b").fetchall() == rows
    assert [c["members"] for c in out["circles"]] == [c["members"] for c in alone["circles"]]
    assert [c["sources"] for c in out["circles"]] == [c["sources"] for c in alone["circles"]]


def test_naming_circles_never_holds_the_base_and_keeps_what_the_owner_says_meanwhile(world, monkeypatch):
    from contacts import topics

    con = world["con"]
    path = con.execute("PRAGMA database_list").fetchone()[2]
    circles.build(con)
    keys = [r[0] for r in con.execute("SELECT key FROM circles ORDER BY id")]
    taken_out = con.execute("SELECT uid FROM circle_members WHERE circle_id = 1 AND core = 1").fetchone()[0]
    names = iter(["Nome Um", "Nome Dois"])

    def slow_model(*args, **options):
        web = sqlite3.connect(path, timeout=0.2)     # a click on the screen while the model thinks
        circles.set_override(web, keys[0], name="Nome do dono")
        circles.set_member(web, keys[0], taken_out, False)
        web.close()
        try:
            return next(names)
        except StopIteration:
            raise OSError("offline") from None

    monkeypatch.setattr(topics, "generate", slow_model)
    circles.build(con, name_with_model=True)
    first = circles.detail(con, keys[0])
    assert first["name"] == "Nome do dono"
    assert con.execute("SELECT m.core FROM circle_members m JOIN circles c ON c.id = m.circle_id"
                       " WHERE c.key = ? AND m.uid = ?", (keys[0], taken_out)).fetchone() == (0,)


def test_an_interrupted_naming_keeps_the_names_the_model_already_gave(world, monkeypatch):
    from contacts import topics

    con = world["con"]
    circles.build(con)
    answers = iter(["Nome Um"])

    def generate(*args, **options):
        try:
            return next(answers)
        except StopIteration:
            raise KeyboardInterrupt from None

    monkeypatch.setattr(topics, "generate", generate)
    with pytest.raises(KeyboardInterrupt):
        circles.build(con, name_with_model=True)
    con.rollback()
    assert con.execute("SELECT model_name FROM circle_names").fetchall() == [("Nome Um",)]
