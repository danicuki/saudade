"""The web interface on an invented database (tests/demo.py): every endpoint, the owner's
actions, the campaign flow with the model replaced by a stub, and the safety checks
(127.0.0.1 only, Origin and JSON on POST, nothing loaded from outside)."""

import contextlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "src" / "contacts" / "web" / "static"
KEYS: dict[str, str] = {}   # base URL -> that server's key


def start_server():
    from contacts.web import server

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    KEYS[base] = srv.key
    return srv, base


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    import demo
    from contacts import db, paths

    keep = (db.DB, paths.DB)
    path = tmp_path_factory.mktemp("web") / "demo.db"
    demo.generate(path, n_people=160, quiet=True)
    srv, url = start_server()
    yield url
    srv.shutdown()
    srv.server_close()
    db.DB, paths.DB = keep


def call(base, path, body=None, origin=True, ctype="application/json", host=None, key=True, lang=None):
    """A request as the page makes it: with the key's cookie (key=False: none; a string: that cookie)."""
    headers = {"Accept": "application/json"}
    if key:
        port = base.rsplit(":", 1)[1]
        headers["Cookie"] = f"contatos_{port}={KEYS[base] if key is True else key}"
    if lang:
        headers["X-Contatos-Lang"] = lang
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = ctype
        if origin:
            headers["Origin"] = base if origin is True else origin
    if host:
        headers["Host"] = host
    request = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, dict(response.headers), (json.loads(raw) if "json" in response.headers["Content-Type"] else raw)
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), json.loads(err.read() or b"{}")


def get(base, path):
    status, _, payload = call(base, path)
    assert status == 200, (path, payload)
    return payload


def wait(base, job_id):
    for _ in range(200):
        job = get(base, f"/api/jobs/{job_id}")
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_page_and_static_files(base):
    status, headers, page = call(base, "/")
    assert status == 200 and b'type="module"' in page
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["Referrer-Policy"] == "no-referrer"
    for name in ("app.js", "lib.js", "charts.js", "styles.css", "views/person.js", "views/map.js", "icon.svg"):
        status, headers, _ = call(base, f"/static/{name}")
        assert status == 200, name
    assert call(base, "/static/app.js")[1]["Content-Type"].startswith("text/javascript")
    assert call(base, "/static/../server.py")[0] == 404
    assert call(base, "/nada")[0] == 404


def test_nothing_is_loaded_from_outside():
    loads = re.compile(r"""(src|href)\s*=\s*["']https?:|url\(\s*["']?https?:|@import|from\s+["']https?:|fetch\(\s*["']https?:""")
    for file in STATIC.rglob("*"):
        if file.suffix in (".html", ".js", ".css", ".svg"):
            assert not loads.search(file.read_text()), file.name


def test_page_addresses_are_in_english():
    """Addresses are technical: English in every language of the interface. links.js alone knows
    the Portuguese codes behind the filters, so every code a filter can take needs its word there."""
    from contacts import campaigns, kinds
    from contacts.web import server
    from contacts.web.data import ROLES

    links = (STATIC / "links.js").read_text()
    old = re.search(r"const OLD_PAGES = \{(.*?)\};", links, re.S)[1]
    pages = [name for name in re.findall(r"(\w+): \"", old)]
    assert len(pages) == 14
    portuguese = re.compile(r"[#\"'`]/(?:api/)?(?:" + "|".join(pages) + r"|relacoes|memoria)\b")
    for file in sorted([*STATIC.rglob("*.js"), *STATIC.parent.glob("*.py")]):
        if file.name != "links.js":
            assert not portuguese.findall(file.read_text()), file.name
    assert not [p.pattern for _, p, _ in server.ROUTES if re.search(r"/(?:" + "|".join(pages) + r"|relacoes|memoria|aplicar)\b", p.pattern)]
    words = lambda key: dict(re.findall(r"(\w+): \"(\w+)\"", re.search(rf"\n  {key}: \{{(.*?)\}}", links, re.S)[1]))  # noqa: E731
    english = {"romance", "video", "substack"}
    for key, codes in (("layer", [k for k, *_ in kinds.LAYERS]), ("role", ROLES), ("kind", campaigns.KINDS)):
        assert set(codes) <= set(words(key)) | english, key
        assert len(set(words(key).values())) == len(words(key)), key   # two codes never share a word


def test_read_endpoints(base):
    home = get(base, "/api/home")
    assert home["people"]["total"] > 100 and home["people"]["ranked"] > 50
    assert {s["key"] for s in home["sources"]} >= {"gmail", "whatsapp", "signal", "facebook", "twitter"}
    assert home["matches"]["available"] and home["campaigns"]["available"]
    meta = get(base, "/api/meta")
    assert meta["roles"][0]["tag"] == "familia" and meta["topics"]
    assert get(base, "/api/sources")["identities"]
    points = get(base, "/api/map")["points"]
    assert len(points) == home["people"]["ranked"] - len([1 for p in points if p[5] == "nao_pessoa"])
    page = get(base, "/api/people?size=10")
    assert page["total"] == home["people"]["known"] and len(page["rows"]) == 10
    assert page["total"] + page["stored_out"] == home["people"]["total"]
    assert get(base, "/api/people?scope=all&size=10")["total"] == home["people"]["total"]
    row = page["rows"][0]
    assert set(row) >= {"uid", "name", "today", "peak", "peak_year", "last", "roles", "channels", "email_status", "circle"}
    for query in ("q=a", "role=familia", "role=sem_papel", "channel=signal", "email=dead", "email=none", "sort=name&dir=asc",
                  "sort=last", "sort=peak", "circle=fora", "page=2&size=20"):
        assert "rows" in get(base, f"/api/people?{query}"), query
    counts = get(base, "/api/review/counts")
    assert counts["matches"] >= 0 and counts["roles"] >= 0
    assert "items" in get(base, "/api/review/roles")


def test_email_filter_uses_the_best_address(base):
    for status in ("active", "valid", "stale", "dead", "none"):
        rows = get(base, f"/api/people?email={status}&size=200")["rows"]
        assert all(r["email_status"] == status for r in rows), status
    assert get(base, "/api/people?email=active&size=1")["total"] > 0


def test_circles_agree_between_home_and_list(base):
    home = get(base, "/api/home")["people"]
    for circle in ("proximos", "presentes", "passado", "distantes"):
        assert get(base, f"/api/people?circle={circle}&size=1")["total"] == home[circle], circle


def test_dossier_follows_the_contract(base):
    uid = get(base, "/api/people?size=1")["rows"][0]["uid"]
    d = get(base, f"/api/person/{uid}")
    for key in ("uid", "name", "aliases", "identities", "facts", "closeness", "timeline", "roles", "owner_said", "groups",
                "mutual", "topics", "story", "social", "reach", "merge", "web"):
        assert key in d, key
    assert d["timeline"] and {"year", "email"} <= set(d["timeline"][0])
    assert call(base, "/api/person/pnaoexiste")[0] == 404


def test_basic_dossier_when_the_module_is_missing(base, monkeypatch):
    from contacts.web import data

    real = data.optional
    monkeypatch.setattr(data, "optional", lambda name: None if name in ("dossier", "resolve", "campaigns") else real(name))
    uid = get(base, "/api/people?size=1")["rows"][0]["uid"]
    d = get(base, f"/api/person/{uid}")
    assert d["web"]["partial"] and d["identities"] and d["timeline"]
    # WhatsApp is a channel by default: a number WhatsApp gave opens on wa.me.
    on_whatsapp = [i["value"] for i in d["identities"] if i["kind"] == "phone" and "whatsapp" in i["sources"]]
    offered = [r for r in d["reach"] if r["channel"] == "whatsapp"]
    assert [r["value"] for r in offered] == on_whatsapp
    assert all(r["link"] == "https://wa.me/" + re.sub(r"\D", "", r["value"]) for r in offered)
    assert not any(r["channel"] == "facebook" for r in d["reach"])  # an exported Facebook identity has no link
    assert get(base, "/api/review/matches") == {"available": False}
    assert get(base, "/api/campaigns") == {"available": False}
    assert get(base, "/api/home")["matches"]["available"] is False


def test_owner_roles_note_and_not_person(base):
    from contacts import db

    rows = get(base, "/api/people?circle=ranking&size=40")["rows"]
    uid = next(r["uid"] for r in rows if not any(x["source"] == "owner" for x in r["roles"]))
    status, _, r = call(base, f"/api/person/{uid}/roles", {"roles": {"amigo": "atual", "socio": "passado"}})
    assert status == 200 and r["owner_said"]["roles"] == {"amigo": "atual", "socio": "passado"}
    assert r["owner_said"]["relation"] == "amigo"
    assert call(base, f"/api/person/{uid}/roles", {"roles": {"amigo": "sempre"}})[0] == 400
    assert call(base, f"/api/person/{uid}/roles", {"roles": {"chefe": "atual"}})[0] == 400

    con = db.connect()
    anchor, roles = con.execute(
        "SELECT o.anchor, o.roles FROM profile_overrides o JOIN person_identities pi ON pi.identity_id = o.anchor"
        " JOIN people p ON p.id = pi.person_id WHERE p.uid = ?", (uid,)).fetchone()
    assert json.loads(roles) == {"amigo": "atual", "socio": "passado"}
    # A role from the older CLI vocabulary is kept when the page rewrites the roles.
    con.execute("UPDATE profile_overrides SET roles = ? WHERE anchor = ?",
                (json.dumps({"amigo": "atual", "colega_de_estudo": "passado"}), anchor))
    con.commit()
    call(base, f"/api/person/{uid}/roles", {"roles": {"familia": "atual"}})
    assert json.loads(con.execute("SELECT roles FROM profile_overrides WHERE anchor = ?", (anchor,)).fetchone()[0]) == \
        {"familia": "atual", "colega_de_estudo": "passado"}
    con.close()

    status, _, r = call(base, f"/api/person/{uid}/note", {"note": "  conhecemos no vôlei  "})
    assert r["owner_said"]["note"] == "conhecemos no vôlei"
    assert get(base, f"/api/person/{uid}")["web"]["owner_said"]["note"] == "conhecemos no vôlei"

    on_map = lambda: uid in {p[0] for p in get(base, "/api/map")["points"]}  # noqa: E731
    assert on_map()
    status, _, r = call(base, f"/api/person/{uid}/not-person", {"value": True})
    assert r["not_person"] and not on_map()
    status, _, r = call(base, f"/api/person/{uid}/not-person", {"value": False})
    assert not r["not_person"] and on_map()
    assert r["owner_said"]["roles"] == {"familia": "atual", "colega_de_estudo": "passado"}


def test_colega_and_negocios_are_roles_the_owner_sets(base):
    """"colega" (worked with him, not for him) and "negocios" (a client, a partner, an investor)
    sit next to "equipe" in the page's roles: listed with their labels, saved, shown, filtered.
    The older CLI's "colega_de_trabalho" and "cliente" read as them; an "equipe" stays "equipe"."""
    from contacts import db

    meta = {r["tag"]: r["label"] for r in get(base, "/api/meta")["roles"]}
    assert meta["colega"] == "colega" and meta["negocios"] == "relação de negócios" and meta["equipe"] == "equipe"
    rows = get(base, "/api/people?circle=ranking&size=60")["rows"]
    free = [r["uid"] for r in rows if not any(x["source"] == "owner" for x in r["roles"])]
    uid, other, third = free[-1], free[-2], free[-3]
    status, _, r = call(base, f"/api/person/{uid}/roles", {"roles": {"colega": "passado", "negocios": "atual"}})
    assert status == 200 and r["owner_said"]["roles"] == {"colega": "passado", "negocios": "atual"}
    assert {(x["tag"], x["label"], x["when"]) for x in r["roles"]} == {
        ("colega", "colega", "passado"), ("negocios", "relação de negócios", "hoje")}
    assert r["owner_said"]["relation"] == "negocios"                   # the present role first
    assert uid in uids(base, "/api/people?role=colega&size=500") and uid in uids(base, "/api/people?role=negocios&size=500")

    con = db.connect()
    anchor = lambda u: con.execute(  # noqa: E731
        "SELECT MIN(pi.identity_id) FROM person_identities pi JOIN people p ON p.id = pi.person_id WHERE p.uid = ?"
        " AND NOT EXISTS (SELECT 1 FROM person_identities o WHERE o.identity_id = pi.identity_id"
        " AND o.person_id != pi.person_id)", (u,)).fetchone()[0]
    con.execute("INSERT OR REPLACE INTO profile_overrides(anchor, roles) VALUES (?, ?)",
                (anchor(other), json.dumps({"colega_de_trabalho": "atual", "cliente": "passado"})))
    con.execute("INSERT OR REPLACE INTO profile_overrides(anchor, roles) VALUES (?, ?)",
                (anchor(third), json.dumps({"equipe": "passado"})))
    con.commit()
    con.close()
    d = get(base, f"/api/person/{other}")
    assert d["web"]["owner_said"]["roles"] == {"colega": "atual", "negocios": "passado"}
    assert {(x["tag"], x["source"]) for x in d["roles"]} == {("colega", "owner"), ("negocios", "owner")}
    assert get(base, f"/api/person/{third}")["web"]["owner_said"]["roles"] == {"equipe": "passado"}


def test_do_not_contact(base):
    from contacts import db

    pid, uid, ids = _person(base, 5, "(SELECT COUNT(*) FROM person_identities WHERE person_id = p.id) >= 2"
                                     " AND NOT EXISTS (SELECT 1 FROM do_not_contact d JOIN person_identities pi"
                                     " ON pi.identity_id = d.identity_id WHERE pi.person_id = p.id)")
    status, _, r = call(base, f"/api/person/{uid}/dnc", {"value": True})
    assert status == 200 and r["dnc"] is True
    assert get(base, f"/api/person/{uid}")["web"]["dnc"] is True
    assert call(base, f"/api/person/{uid}/dnc", {"value": False})[2]["dnc"] is False

    # Existing original reason is preserved when marked again (and carried over to new identities),
    # and Undo after removal restores each identity's exact original reason.
    con = db.connect()
    try:
        con.execute("INSERT INTO do_not_contact(identity_id, reason, uid, created_at) VALUES (?, 'ex-colega', ?, 100)",
                    (ids[0], uid))
        con.commit()

        # Re-marking via batch DNC preserves 'ex-colega' on ids[0] and carries it over to ids[1+].
        status, _, marked = call(base, "/api/people/batch", {"uids": [uid], "action": "dnc", "value": True})
        assert status == 200 and marked["count"] == 1
        reasons = dict(con.execute(
            "SELECT identity_id, reason FROM do_not_contact WHERE identity_id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        ))
        assert reasons[ids[0]] == "ex-colega" and reasons[ids[1]] == "ex-colega"

        # Undo of that mark restores ONLY the original single row with 'ex-colega'.
        assert call(base, "/api/people/batch-undo", {"undo": marked["undo"]})[0] == 200
        reasons = dict(con.execute(
            "SELECT identity_id, reason FROM do_not_contact WHERE identity_id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        ))
        assert reasons == {ids[0]: "ex-colega"}

        # Different original reasons per identity: removing then undoing restores every exact reason.
        con.execute("INSERT INTO do_not_contact(identity_id, reason, uid, created_at) VALUES (?, 'pedido dele', ?, 200)",
                    (ids[1], uid))
        con.commit()
        status, _, removed = call(base, "/api/people/batch", {"uids": [uid], "action": "dnc", "value": False})
        assert status == 200 and not con.execute(
            "SELECT 1 FROM do_not_contact WHERE identity_id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        ).fetchone()
        assert call(base, "/api/people/batch-undo", {"undo": removed["undo"]})[0] == 200
        reasons = dict(con.execute(
            "SELECT identity_id, reason FROM do_not_contact WHERE identity_id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        ))
        assert reasons == {ids[0]: "ex-colega", ids[1]: "pedido dele"}

        # Single-person /api/person/<uid>/dnc also preserves reason when re-marked and returns undo.
        status, _, single_off = call(base, f"/api/person/{uid}/dnc", {"value": False})
        assert status == 200 and single_off["dnc"] is False and single_off["undo"]
        assert call(base, "/api/people/batch-undo", {"undo": single_off["undo"]})[0] == 200
        reasons = dict(con.execute(
            "SELECT identity_id, reason FROM do_not_contact WHERE identity_id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        ))
        assert reasons == {ids[0]: "ex-colega", ids[1]: "pedido dele"}
    finally:
        call(base, f"/api/person/{uid}/dnc", {"value": False})
        con.close()


def uids(base, path):
    return {r["uid"] for r in get(base, path)["rows"]}


def test_owner_no_drops_the_model_roles_everywhere(base):
    """The owner's "não" on a model role is kept: the role shows on no screen (tags.effective_roles)."""
    rows = get(base, "/api/people?circle=ranking&size=300")["rows"]
    guessed = [r for r in rows if r["roles"] and all(x["source"] == "model" for x in r["roles"])
               and not r["not_person"]]
    a, b = guessed[-1], guessed[-2]
    tag = a["roles"][0]["tag"]
    assert a["uid"] in uids(base, f"/api/people?role={tag}&size=500")

    # Every role left at "não" and confirmed: none of these roles, for good.
    status, _, r = call(base, f"/api/person/{a['uid']}/roles", {"roles": {}})
    assert status == 200 and r["roles"] == [] and r["owner_said"]["none"] is True
    d = get(base, f"/api/person/{a['uid']}")
    assert d["roles"] == [] and d["web"]["roles"] == []
    assert any(m["tag"] == tag for m in d["web"]["model"])   # still shown as the model's guess, next to the owner's "não"
    assert a["uid"] not in uids(base, f"/api/people?role={tag}&size=500")
    assert a["uid"] not in uids(base, "/api/people?role=sem_papel&size=500")   # answered: not "sem papel"
    assert next(p for p in get(base, "/api/map")["points"] if p[0] == a["uid"])[5] is None
    assert a["uid"] not in {i["uid"] for i in get(base, "/api/review/roles?limit=200")["items"]}
    row = next(r for r in get(base, "/api/people?circle=ranking&size=300")["rows"] if r["uid"] == a["uid"])
    assert row["roles"] == [] and row["main_role"] is None

    # Naming other roles: exactly those; the model's guess is gone from the list, the filter and the map.
    tag_b = b["roles"][0]["tag"]
    other = "amigo" if tag_b != "amigo" else "familia"
    r = call(base, f"/api/person/{b['uid']}/roles", {"roles": {other: "atual"}})[2]
    assert [(x["tag"], x["source"]) for x in r["roles"]] == [(other, "owner")]
    assert b["uid"] not in uids(base, f"/api/people?role={tag_b}&size=500")
    assert b["uid"] in uids(base, f"/api/people?role={other}&size=500")
    assert next(p for p in get(base, "/api/map")["points"] if p[0] == b["uid"])[5] == other

    # Taking the word back: the model decides again.
    r = call(base, f"/api/person/{a['uid']}/roles", {"reset": True})[2]
    assert not r["owner_said"]["roles"] and not r["owner_said"]["none"]
    assert any(x["tag"] == tag and x["source"] == "model" for x in r["roles"])
    assert a["uid"] in uids(base, f"/api/people?role={tag}&size=500")


def test_a_save_speaks_for_every_identity_of_the_person(base):
    """After merges a person can carry the owner's word on several identities: a save replaces all of it."""
    from contacts import db

    con = db.connect()
    pid, uid = con.execute(
        "SELECT p.id, p.uid FROM people p JOIN closeness c ON c.person_id = p.id WHERE p.is_me = 0"
        " AND (SELECT COUNT(*) FROM person_identities WHERE person_id = p.id) >= 2"
        " AND NOT EXISTS (SELECT 1 FROM profile_overrides o JOIN person_identities pi ON pi.identity_id = o.anchor"
        "                 WHERE pi.person_id = p.id) ORDER BY c.today LIMIT 1").fetchone()
    first, second = [r[0] for r in con.execute(
        "SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY identity_id LIMIT 2", (pid,))]
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, note) VALUES (?, NULL, NULL, 'nota um')", (first,))
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, note) VALUES (?, 'socio', ?, 'nota dois')",
                (second, json.dumps({"socio": "atual"})))
    con.commit()
    con.close()
    assert [x["tag"] for x in get(base, f"/api/person/{uid}")["roles"]] == ["socio"]
    r = call(base, f"/api/person/{uid}/roles", {"roles": {"familia": "atual"}})[2]
    assert [(x["tag"], x["source"]) for x in r["roles"]] == [("familia", "owner")]
    assert r["owner_said"]["note"] == "nota um · nota dois"
    r = call(base, f"/api/person/{uid}/note", {"note": "uma nota só"})[2]
    assert r["owner_said"]["note"] == "uma nota só"
    r = call(base, f"/api/person/{uid}/not-person", {"value": False})[2]
    assert [x["tag"] for x in r["roles"]] == ["familia"]


def test_role_review_asks_until_the_owner_names_roles(base):
    items = get(base, "/api/review/roles?limit=200")["items"]
    uid = items[-1]["uid"]
    call(base, f"/api/person/{uid}/note", {"note": "só uma nota"})
    assert uid in {i["uid"] for i in get(base, "/api/review/roles?limit=200")["items"]}  # a note does not answer
    call(base, f"/api/person/{uid}/roles", {"roles": {}})
    assert uid not in {i["uid"] for i in get(base, "/api/review/roles?limit=200")["items"]}


def test_percent_and_underscore_are_searched_as_written():
    import sqlite3

    from contacts.web import data

    con = sqlite3.connect(":memory:")
    data.register_plain(con)
    con.executescript("""
        CREATE TABLE people (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE identities (id INTEGER PRIMARY KEY, kind TEXT, value TEXT);
        CREATE TABLE person_identities (person_id INTEGER, identity_id INTEGER);
        INSERT INTO people VALUES (1, 'Bia Um'), (2, 'Davi 100% Exemplo');
        INSERT INTO identities VALUES (1, 'email', 'bia_um@exemplo.example'), (2, 'email', 'biaxum@exemplo.example');
        INSERT INTO person_identities VALUES (1, 1), (2, 2);""")

    def found(term):
        where, args = data.search_clause(term)
        return [pid for (pid,) in con.execute(f"SELECT p.id FROM people p WHERE {where} ORDER BY p.id", args)]

    assert found("bia_um") == [1]
    assert found("100%") == [2] and found("%") == [2]
    assert found("BIA") == [1, 2] and found("exemplo.example") == [1, 2]
    con.close()


def test_finished_jobs_are_forgotten_after_a_while(tmp_path, monkeypatch):
    from contacts import db
    from contacts.web import server

    monkeypatch.setattr(db, "DB", tmp_path / "jobs.db")
    monkeypatch.setattr(server, "FINISHED_KEPT", 2)
    jobs, started = server.Jobs(), []
    for n in range(5):
        started.append(jobs.start(str(n), lambda con, progress: None)["id"])
        for _ in range(200):
            if jobs.running() is None:
                break
            time.sleep(0.01)
    assert list(jobs.items) == started[-3:]   # the last one and the two finished before it


def test_phone_search_accepts_formatted_numbers(base):
    from urllib.parse import quote

    from contacts import db

    con = db.connect()
    uid, value = con.execute(
        "SELECT p.uid, i.value FROM identities i JOIN person_identities pi ON pi.identity_id = i.id"
        " JOIN people p ON p.id = pi.person_id WHERE i.kind = 'phone' AND i.value LIKE '+55__9________'"
        " AND p.is_me = 0 ORDER BY i.id LIMIT 1").fetchone()
    con.close()
    dd, rest = value[3:5], value[5:]
    for typed in (f"({dd}) {rest[:5]}-{rest[5:]}", f"+55 {dd} {rest[:5]}-{rest[5:]}", f"+55 ({dd}) {rest[:5]}-{rest[5:]}",
                  f"{dd} {rest}", f"0{dd} {rest}", f"{rest[:5]}-{rest[5:]}", value[1:], value):
        assert uid in uids(base, f"/api/people?q={quote(typed)}&size=100"), typed
    assert get(base, f"/api/people?q={quote('(99) 00000-0001')}")["total"] == 0


def test_sources_count_people_not_accounts(base):
    """A follow-only account never became a person: the Sources screen does not count it."""
    from contacts import db

    con = db.connect()
    before = next(s for s in get(base, "/api/sources")["sources"] if s["key"] == "twitter")
    for n in range(5):
        iid = db.identity_id(con, "twitter", f"seguidor_inventado_{n}")
        con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                    " VALUES ('twitter', 'follower', 1600000000, ?, 'in', 0)", (iid,))
    con.commit()
    accounts = con.execute("SELECT COUNT(DISTINCT identity_id) FROM social_events WHERE source = 'twitter'").fetchone()[0]
    con.close()
    after = next(s for s in get(base, "/api/sources")["sources"] if s["key"] == "twitter")
    assert after["social_events"] == before["social_events"] + 5
    assert 0 < after["people"] == before["people"] < accounts


def test_split_identities_from_the_dossier(base, monkeypatch):
    """The dossier can undo a weak merge (resolve.split), instead of sending the owner to a screen
    that never shows the pair."""
    from contacts import db, resolve
    from contacts.web import memo

    con = db.connect()
    uid = con.execute(
        "SELECT p.uid FROM people p WHERE p.is_me = 0 AND (SELECT COUNT(*) FROM person_identities WHERE person_id = p.id) >= 3"
        " ORDER BY p.id LIMIT 1").fetchone()[0]
    ids = {(k, v): i for i, k, v in con.execute(
        "SELECT i.id, i.kind, i.value FROM identities i JOIN person_identities pi ON pi.identity_id = i.id"
        " JOIN people p ON p.id = pi.person_id WHERE p.uid = ?", (uid,))}
    con.close()
    calls = []

    def split(con, person_uid, identity_ids):
        calls.append((person_uid, list(identity_ids)))
        return {"uids": [person_uid, "pnova"], "person_id": 1}

    monkeypatch.setattr(resolve, "split", split, raising=False)
    d = get(base, f"/api/person/{uid}")
    assert d["web"]["can_split"] is True
    one = {"kind": d["identities"][0]["kind"], "value": d["identities"][0]["value"]}
    status, _, r = call(base, f"/api/person/{uid}/split", {"identities": [one]})
    assert status == 200 and r["ok"] and r["n"] == 1 and "person_id" not in r
    assert calls == [(uid, [ids[(one["kind"], one["value"])]])]
    everything = [{"kind": k, "value": v} for k, v in ids]
    assert call(base, f"/api/person/{uid}/split", {"identities": everything})[0] == 400   # someone must stay
    assert call(base, f"/api/person/{uid}/split", {"identities": [{"kind": "email", "value": "x@outra.example"}]})[0] == 400
    assert call(base, f"/api/person/{uid}/split", {"identities": []})[0] == 400
    assert call(base, f"/api/person/{uid}/split", {"identities": "tudo"})[0] == 400
    assert call(base, "/api/person/pnaoexiste/split", {"identities": [one]})[0] == 404
    assert len(calls) == 1

    monkeypatch.delattr(resolve, "split")
    assert call(base, f"/api/person/{uid}/split", {"identities": [one]})[2] == {"available": False}
    memo.clear()   # only a test changes the program itself between two requests
    assert get(base, f"/api/person/{uid}")["web"]["can_split"] is False
    js = (STATIC / "views" / "person.js").read_text()
    assert "/split" in js and "#/review/duplicates" not in js   # no more pointing at a screen that cannot split


def test_weak_merges_listed_for_review(base, monkeypatch):
    from contacts import resolve
    from contacts.web import memo

    monkeypatch.delattr(resolve, "merged_pairs_for_review", raising=False)
    monkeypatch.delattr(resolve, "merged_pairs_count", raising=False)
    assert get(base, "/api/review/merged") == {"available": False}
    assert get(base, "/api/review/counts")["merged"] is None
    uid = get(base, "/api/people?size=1")["rows"][0]["uid"]
    side = lambda iid, kind, value, name: {  # noqa: E731  (resolve._side's shape)
        "identity_id": iid, "identities": [{"id": iid, "kind": kind, "value": value}],
        "cards": [{"origin": "agenda", "name": name, "org": "", "title": ""}], "names": [name]}
    monkeypatch.setattr(resolve, "merged_pairs_for_review", lambda con, limit: [
        {"key": "7-9", "uid": uid, "name": "Pessoa Inventada", "person_id": 7, "evidence": "name", "ident_a": 7,
         "ident_b": 9, "closeness": 3.0, "a": side(7, "email", "a@demo.example", "Pessoa Inventada"),
         "b": side(9, "phone", "+5511900000000", "Pessoa I."), "candidate": None}], raising=False)
    monkeypatch.setattr(resolve, "merged_pairs_count", lambda con, evidence=None: 1234, raising=False)
    memo.clear()
    r = get(base, "/api/review/merged")
    assert r["available"] and r["items"][0]["uid"] == uid and "person_id" not in json.dumps(r)
    assert r["items"][0]["a"]["identities"][0]["value"] == "a@demo.example" and r["items"][0]["b"]["names"] == ["Pessoa I."]
    assert get(base, "/api/review/counts")["merged"] == 1234   # counted, not capped at a page
    js = (STATIC / "views" / "review.js").read_text()
    assert "mergedSide(it.a" in js and "data-merged" in js


def test_a_weak_merge_is_kept_or_undone_from_the_review(base):
    from contacts import db

    items = get(base, "/api/review/merged?limit=5")["items"]
    assert items, "the demo has people joined by name"
    before = get(base, "/api/review/counts")["merged"]
    first = items[0]
    path = f"/api/review/merged/{first['ident_a']}-{first['ident_b']}"
    assert call(base, path, {"same": "sim"})[0] == 400
    assert call(base, path, {"same": 1})[0] == 400
    assert call(base, "/api/review/merged/999998-999999", {"same": True})[0] == 404
    status, _, r = call(base, path, {"same": True})
    assert status == 200 and "quando você aplicar" in r["message"] and r["merged"] == before - 1
    assert first["key"] not in {i["key"] for i in get(base, "/api/review/merged?limit=200")["items"]}
    con = db.connect()
    a, b = sorted((first["ident_a"], first["ident_b"]))
    assert con.execute("SELECT same FROM link_decisions WHERE a = ? AND b = ?", (a, b)).fetchone() == (1,)
    con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ?", (a, b))
    con.commit()
    con.close()


def test_empty_database_gives_empty_screens_not_errors(tmp_path):
    """Before `contacts people` runs there is no people table: empty screens and 404s, not 500s."""
    from contacts import db, paths

    keep = (db.DB, paths.DB)
    db.DB = paths.DB = tmp_path / "vazia.db"
    srv = None
    try:
        db.connect().close()   # the core schema only
        srv, url = start_server()
        assert get(url, "/api/people") == {"total": 0, "page": 1, "size": 50, "rows": []}
        assert get(url, "/api/people?q=ana&role=familia")["total"] == 0
        assert call(url, "/api/person/pqualquer")[0] == 404
        assert call(url, "/api/person/pqualquer/note", {"note": "x"})[0] == 404
        assert call(url, "/api/person/pqualquer/roles", {"roles": {}})[0] == 404
        for path in ("/api/home", "/api/map", "/api/sources", "/api/review/roles", "/api/review/counts", "/api/meta",
                     "/api/rewind/life", "/api/rewind/year?year=2015", "/api/rewind/today?day=2020-02-29"):
            get(url, path)
        assert get(url, "/api/rewind/life") == {"span": None, "shows_kept_out": False, "years": [],
                                                "eras": {"max_days": 0, "lanes": []}}
        assert get(url, "/api/rewind/year?year=2015")["empty"] is True
        assert get(url, "/api/rewind/today?day=2020-02-29") == {
            "day": "2020-02-29", "tz": 0, "total_years": 0, "total_people": 0, "years": [], "traditions": []}
    finally:
        if srv:
            srv.shutdown()
            srv.server_close()
        db.DB, paths.DB = keep


def test_api_needs_the_key(base):
    """Another account or a container on this machine reaches 127.0.0.1 too: without the key
    made at start, no /api/ request is answered, GET or POST."""
    import http.client

    port = int(base.rsplit(":", 1)[1])
    uid = get(base, "/api/people?size=1")["rows"][0]["uid"]
    assert call(base, "/api/people", key=False)[0] == 401
    assert call(base, f"/api/person/{uid}", key="chave-errada")[0] == 401
    assert call(base, "/api/home", key="çhave")[0] == 401
    assert call(base, f"/api/person/{uid}/dnc", {"value": False}, key=False)[0] == 401   # right Origin, no key
    assert call(base, f"/api/person/{uid}/note", {"note": "x"}, key=False)[0] == 401

    def raw(path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}", **(headers or {})})
        response = conn.getresponse()
        response.read()
        conn.close()
        return response

    assert raw("/api/people?size=1", {"X-Contatos-Key": KEYS[base]}).status == 200   # scripts may send the header
    assert raw("/api/people?size=1", {"X-Contatos-Key": "errada"}).status == 401
    assert call(base, "/", key=False)[0] == 200 and call(base, "/static/app.js", key=False)[0] == 200   # no data there
    first = raw(f"/?t={KEYS[base]}")   # the address the terminal shows
    cookie = first.getheader("Set-Cookie")
    assert first.status == 303 and first.getheader("Location") == "/"
    assert cookie.startswith(f"contatos_{port}={KEYS[base]};") and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert raw("/?t=errada").status == 403
    assert raw("/api/people?size=1", {"Cookie": cookie.split(";")[0]}).status == 200

    from contacts.web import server

    other = server.make_server(0)
    try:
        assert other.key != KEYS[base] and len(other.key) >= 40
        assert other.address() == f"http://127.0.0.1:{other.server_address[1]}/?t={other.key}"
    finally:
        other.server_close()


def test_identity_match_decision(base):
    first = get(base, "/api/review/matches?limit=5")
    assert first["available"] and first["items"]
    item = first["items"][0]
    assert {"id", "p", "prior", "a", "b", "facts"} <= set(item) and item["a"]["uid"] != item["b"]["uid"]
    assert {"name", "identities", "cards", "first", "last"} <= set(item["a"])
    assert call(base, f"/api/review/matches/{item['id']}", {"same": "talvez"})[0] == 400
    status, _, r = call(base, f"/api/review/matches/{item['id']}", {"same": False})
    assert status == 200 and r["pending"] == first["pending"] - 1
    assert call(base, "/api/review/matches/999999", {"same": True})[0] == 404


def test_likely_pairs_list_and_bulk_decisions(base):
    likely = get(base, "/api/review/likely?limit=5")
    assert likely["available"] and likely["total"] >= len(likely["items"]) > 0
    assert all((it["p"] >= 0.75 and it["start"] == "same") or (it["p"] <= 0.15 and it["start"] == "diff")
               for it in likely["items"])
    assert get(base, "/api/review/matches?limit=1")["likely"] == likely["total"]
    # Nothing, too much, or a malformed item is refused before anything is written.
    assert call(base, "/api/review/matches/batch", {"decisions": []})[0] == 400
    assert call(base, "/api/review/matches/batch", {"decisions": [{"id": 1, "same": True}] * 201})[0] == 400
    one, *rest = likely["items"]
    assert call(base, "/api/review/matches/batch", {"decisions": [{"id": one["id"], "same": "sim"}]})[0] == 400
    assert call(base, "/api/review/matches/batch", {"decisions": [{"id": 999999, "same": True}]})[0] == 404
    decisions = [{"id": one["id"], "same": False}] + [{"id": it["id"], "same": True} for it in rest]
    status, _, r = call(base, "/api/review/matches/batch", {"decisions": decisions})
    assert status == 200 and r["same"] == len(rest) and r["different"] == 1 and len(r["undo"]) == len(decisions)
    assert get(base, "/api/review/likely?limit=5")["total"] < likely["total"]
    status, _, back = call(base, "/api/review/undo", {"pairs": r["undo"]})
    assert status == 200 and get(base, "/api/review/likely?limit=5")["total"] == likely["total"]


def test_campaign_flow_with_a_stub_model(base, monkeypatch):
    from contacts import campaigns

    people = [r["uid"] for r in get(base, "/api/people?circle=ranking&size=5")["rows"]]

    def suggest(con, cid, limit=300, caps=None):  # stands in for the embedding model
        con.executemany("INSERT INTO campaign_people(campaign_id, uid, tier, score, reasons, channel, address, status,"
                        " updated_at) VALUES (?, ?, 'proximos', 0.9, '[\"teste\"]', 'email', 'x@demo.example', 'sugerido', 0)",
                        [(cid, uid) for uid in people])
        con.commit()
        return {"tiers": {"proximos": len(people)}}

    def draft_all(con, cid, tier=None, limit=None, model=None):  # stands in for the drafting model
        for uid in people[:2]:
            campaigns._store_draft(con, cid, uid, f"Oi! {uid}", "Assunto", "pt", "h", "stub")
        return {"done": 2}

    monkeypatch.setattr(campaigns, "suggest", suggest)
    monkeypatch.setattr(campaigns, "draft_all", draft_all)
    assert call(base, "/api/campaigns", {"title": "", "kind": "artigo"})[0] == 400
    assert call(base, "/api/campaigns", {"title": "x", "kind": "spam"})[0] == 400
    status, _, r = call(base, "/api/campaigns", {"title": "Ensaio inventado", "kind": "artigo", "url": "https://demo.example/x",
                                                 "body": "Um texto sobre privacidade."})
    assert status == 200
    cid = r["id"]
    assert wait(base, r["job"])["status"] == "done"
    detail = get(base, f"/api/campaigns/{cid}")
    assert {e["uid"] for e in detail["people"]} == set(people)
    assert all(e["link"].startswith("mailto:") and e["gmail"].startswith("https://mail.google.com/") for e in detail["people"])

    job = call(base, f"/api/campaigns/{cid}/drafts", {"tier": "proximos"})[2]["job"]
    finished = wait(base, job)
    assert finished["status"] == "done" and finished["done"] == 2
    uid = people[0]
    status, _, e = call(base, f"/api/campaigns/{cid}/people/{uid}", {"draft": "Meu texto", "subject": "Oi"})
    assert e["draft"] == "Meu texto" and e["edited"] == 1 and "Meu%20texto" in e["link"]
    status, _, e = call(base, f"/api/campaigns/{cid}/people/{uid}", {"status": "enviado"})
    assert e["status"] == "enviado"
    assert call(base, f"/api/campaigns/{cid}/people/{uid}", {"status": "spam"})[0] == 400
    assert call(base, f"/api/campaigns/{cid}/people/pnaoexiste", {"status": "pulado"})[0] == 404
    listed = next(c for c in get(base, "/api/campaigns")["items"] if c["id"] == cid)
    assert listed["by_status"]["enviado"] == 1 and listed["n_drafts"] == 2


def test_post_needs_same_origin_and_json(base):
    uid = get(base, "/api/people?size=1")["rows"][0]["uid"]
    path = f"/api/person/{uid}/note"
    assert call(base, path, {"note": "x"}, origin=False)[0] == 403
    assert call(base, path, {"note": "x"}, origin="http://evil.example")[0] == 403
    assert call(base, path, {"note": "x"}, ctype="text/plain")[0] == 415
    assert call(base, "/api/home", host="evil.example")[0] == 403  # DNS rebinding


def test_client_errors_are_logged(base, capfd):
    status, _, r = call(base, "/api/client-log", {"message": "boom", "where": "app.js:1"})
    assert status == 200 and r["ok"]
    assert "boom" in capfd.readouterr().err


def test_server_binds_to_localhost_only():
    from contacts.web import server

    srv = server.make_server(0)
    try:
        assert srv.server_address[0] == "127.0.0.1"
    finally:
        srv.server_close()


# --- campaign endpoints: regressions -----------------------------------------------------

def _campaign_count():
    from contacts import db

    con = db.connect()
    try:
        return con.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0]
    finally:
        con.close()


def test_no_campaign_is_created_while_a_job_runs(base):
    from contacts.web import server

    before = _campaign_count()
    fake = {"id": "f" * 12, "label": "campanha 999: rascunhos", "status": "running", "done": 0, "total": None,
            "started": time.time(), "finished": None, "error": None, "result": None, "poll": None, "meta": {}}
    server.JOBS.items[fake["id"]] = fake
    try:
        for _ in range(3):   # the owner clicks again after each error
            status, _, r = call(base, "/api/campaigns", {"title": "Ensaio inventado", "kind": "artigo"})
            assert status == 400 and "trabalho rodando" in r["error"]
    finally:
        fake["status"] = "done"
    assert _campaign_count() == before


def test_a_version_in_the_originals_language_is_refused(base):
    before = _campaign_count()
    status, _, r = call(base, "/api/campaigns", {"title": "Why I left", "kind": "artigo", "language": "en",
                                                 "other_language": "en", "other_title": "Por que voltei às cartas",
                                                 "other_url": "https://demo.example/pt"})
    assert status == 400 and "mesma língua" in r["error"]
    status, _, r = call(base, "/api/campaigns", {"title": "Why I left", "kind": "artigo", "other_language": "en",
                                                 "body": "Why I went back to letters: thanks for all the years, but "
                                                         "this is what I would like you to know about the time with you.",
                                                 "other_title": "Por que voltei às cartas"})
    assert status == 400 and "mesma língua" in r["error"]   # "detectar" found English: checked as well
    status, _, r = call(base, "/api/campaigns", {"title": "Ensaio", "kind": "artigo", "other_language": "",
                                                 "other_title": "An essay"})
    assert status == 400 and "língua" in r["error"]
    assert _campaign_count() == before


def test_consent_is_marked_withdrawn_and_exported_from_the_campaign_screen(base):
    from contacts import campaigns, db

    uids = [r["uid"] for r in get(base, "/api/people?circle=ranking&size=3")["rows"]]
    con = db.connect()
    cid = campaigns.create(con, "Convite inventado", "substack", url="https://demo.example/pt", language="pt",
                           versions={"en": {"title": "Invented invitation", "url": "https://demo.example/en"}})
    con.executemany("INSERT INTO campaign_people(campaign_id, uid, tier, score, reasons, channel, address, status, language)"
                    " VALUES (?, ?, 'proximos', 0.9, '[]', 'email', ?, 'enviado', ?)",
                    [(cid, u, f"{u}@demo.example", "en" if n == 0 else "pt") for n, u in enumerate(uids)])
    con.commit()
    con.close()
    detail = get(base, f"/api/campaigns/{cid}")
    gmail = {e["uid"]: e["gmail"] for e in detail["people"]}
    assert "su=Invented%20invitation" in gmail[uids[0]] and "su=Convite%20inventado" in gmail[uids[1]]

    assert get(base, f"/api/campaigns/{cid}/substack")["csv"] == "email\n"   # a reply or a send is not consent
    for uid in uids[:2]:
        status, _, e = call(base, f"/api/campaigns/{cid}/people/{uid}", {"status": "aceitou"})
        assert status == 200 and e["status"] == "aceitou" and e["accepted"] == 1
    status, _, e = call(base, f"/api/campaigns/{cid}/people/{uids[0]}", {"consent": False})
    assert status == 200 and e["status"] == "respondeu" and e["accepted"] == 0
    assert call(base, f"/api/campaigns/{cid}/people/{uids[1]}", {"consent": True})[0] == 400
    export = get(base, f"/api/campaigns/{cid}/substack")
    assert export["n"] == 1 and export["csv"].splitlines() == ["email", f"{uids[1]}@demo.example"]
    assert call(base, "/api/campaigns/999999/substack")[0] == 404


# --- the owner's rules, corrections and feedback ---------------------------------------------

def _person(base, n=0, where="1"):
    """(person id, uid, identity ids) of the n-th ranked person matching `where` (SQL over p)."""
    from contacts import db

    con = db.connect()
    try:
        pid, uid = con.execute(
            f"SELECT p.id, p.uid FROM people p JOIN closeness c ON c.person_id = p.id WHERE p.is_me = 0 AND {where}"
            " ORDER BY c.today DESC, p.id LIMIT 1 OFFSET ?", (n,)).fetchone()
        ids = [r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY 1", (pid,))]
        return pid, uid, ids
    finally:
        con.close()


def test_blocked_or_muted_on_twitter_shows_as_do_not_contact(base):
    """With the default settings, whoever the owner blocked or muted on Twitter is "do not contact"."""
    from contacts import db

    _, uid, ids = _person(base, 7, "NOT EXISTS (SELECT 1 FROM do_not_contact d JOIN person_identities pi"
                                   " ON pi.identity_id = d.identity_id WHERE pi.person_id = p.id)")
    assert get(base, f"/api/person/{uid}")["reach"]
    con = db.connect()
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                " VALUES ('twitter', 'block', 1700000000, ?, 'out', 0)", (ids[-1],))
    con.commit()
    try:
        d = get(base, f"/api/person/{uid}")
        assert d["web"]["shut"] is True and d["web"]["shut_reason"] == "bloqueado no Twitter"
        assert d["reach"] == [] and d["web"]["dnc"] is False   # his own mark stays truthful
        row = next(r for r in get(base, f"/api/people?q={uid}&size=500")["rows"] + get(base, "/api/people?size=500")["rows"]
                   if r["uid"] == uid)
        assert row["dnc"] is True and row["dnc_owner"] is False and row["shut"] is True
        assert row["shut_reason"] == "bloqueado no Twitter"
        js = (STATIC / "views" / "person.js").read_text()
        assert 'block: N_("você bloqueou")' in js and 'mute: N_("você silenciou")' in js and "shut_reason" in js
    finally:
        con.execute("DELETE FROM social_events WHERE kind = 'block' AND identity_id = ?", (ids[-1],))
        con.commit()
        con.close()


def test_the_block_reason_is_the_same_on_the_list_and_the_dossier(base):
    """One rule for "bloqueado no X e no Y": the people list and the dossier say the same."""
    from contacts import db
    from contacts.web import actions, data

    pid, uid, ids = _person(base, 9, "NOT EXISTS (SELECT 1 FROM do_not_contact d JOIN person_identities pi"
                                     " ON pi.identity_id = d.identity_id WHERE pi.person_id = p.id)")
    con = db.connect()
    con.executemany("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                    " VALUES (?, ?, 1700000000, ?, 'out', 0)",
                    [("twitter", "block", ids[0]), ("whatsapp", "mute", ids[-1])])
    con.commit()
    try:
        said = "bloqueado ou silenciado no Twitter e no WhatsApp"
        assert get(base, f"/api/person/{uid}")["web"]["shut_reason"] == said
        row = next(r for r in get(base, "/api/people?size=500")["rows"] if r["uid"] == uid)
        assert row["shut_reason"] == said and row["dnc"] is True and row["dnc_owner"] is False
        assert actions.shut_reason(con, pid) == data.kept_out_details(con, [pid])[1][pid] == said
        assert not hasattr(actions, "APP_PT")   # the app names live in data only
    finally:
        con.execute("DELETE FROM social_events WHERE kind IN ('block', 'mute') AND ts = 1700000000"
                    " AND identity_id IN (?, ?)", (ids[0], ids[-1]))
        con.commit()
        con.close()


def test_do_not_contact_is_flagged_in_the_people_list(base):
    uid = get(base, "/api/people?size=5")["rows"][4]["uid"]
    assert call(base, f"/api/person/{uid}/dnc", {"value": True})[2]["dnc"] is True
    rows = {r["uid"]: r for r in get(base, "/api/people?size=500")["rows"]}
    assert rows[uid]["dnc"] is True and sum(r["dnc"] for r in rows.values()) >= 1
    call(base, f"/api/person/{uid}/dnc", {"value": False})
    assert {r["uid"]: r for r in get(base, "/api/people?size=500")["rows"]}[uid]["dnc"] is False
    home = (STATIC / "views" / "home.js").read_text()
    assert "#/outreach/new?kind=reconnect" in home and "circle=passado&sort=peak" not in home


def test_saving_one_holder_of_a_shared_identity_leaves_the_other_alone(base):
    """A family landline in two people: the word the owner gave on one (an ex) must not change
    when he corrects the other (her mother)."""
    from contacts import db

    ex_pid, ex_uid, ex_ids = _person(base, 20)
    mom_pid, mom_uid, _ = _person(base, 21)
    shared = ex_ids[0]
    con = db.connect()
    con.execute("DELETE FROM profile_overrides WHERE anchor IN (SELECT identity_id FROM person_identities"
                " WHERE person_id IN (?, ?))", (ex_pid, mom_pid))
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (mom_pid, shared))
    con.execute("INSERT INTO profile_overrides(anchor, relation, roles, note) VALUES (?, 'romance', ?, 'nota sobre a ex')",
                (shared, json.dumps({"romance": "passado"})))
    con.execute("INSERT INTO people(uid, name, is_me) VALUES ('psocompart', 'Só o fixo', 0)")
    con.execute("INSERT INTO person_identities VALUES ((SELECT id FROM people WHERE uid = 'psocompart'), ?)", (shared,))
    con.commit()
    try:
        row = lambda: con.execute("SELECT relation, roles, note FROM profile_overrides WHERE anchor = ?",  # noqa: E731
                                  (shared,)).fetchone()
        assert call(base, f"/api/person/{mom_uid}/roles", {"roles": {"familia": "atual"}})[0] == 200
        assert call(base, f"/api/person/{mom_uid}/note", {"note": "mãe dela"})[0] == 200
        assert call(base, f"/api/person/{mom_uid}/roles", {"reset": True})[0] == 200
        assert row() == ("romance", json.dumps({"romance": "passado"}), "nota sobre a ex")
        said = get(base, f"/api/person/{ex_uid}")["web"]["owner_said"]
        assert said["roles"] == {"romance": "passado"} and said["note"] == "nota sobre a ex"
        mine = con.execute("SELECT o.note FROM profile_overrides o WHERE o.anchor = (SELECT MIN(pi.identity_id)"
                           " FROM person_identities pi WHERE pi.person_id = ? AND pi.identity_id != ?)",
                           (mom_pid, shared)).fetchone()
        assert mine == ("mãe dela",)     # written on her own identity
        status, _, r = call(base, "/api/person/psocompart/roles", {"roles": {"amigo": "atual"}})
        assert status == 400 and "compartilhada" in r["error"]
    finally:
        con.execute("DELETE FROM person_identities WHERE identity_id = ? AND person_id != ?", (shared, ex_pid))
        con.execute("DELETE FROM people WHERE uid = 'psocompart'")
        con.execute("DELETE FROM profile_overrides WHERE anchor IN (SELECT identity_id FROM person_identities"
                    " WHERE person_id IN (?, ?))", (ex_pid, mom_pid))
        con.commit()
        con.close()


def test_an_old_link_opens_the_whole_dossier(base):
    from contacts import db

    uid = get(base, "/api/people?size=1")["rows"][0]["uid"]
    live = get(base, f"/api/person/{uid}")
    con = db.connect()
    con.execute("INSERT INTO uid_alias(old_uid, uid) VALUES ('pantigo001', ?)", (uid,))
    con.commit()
    try:
        d = get(base, "/api/person/pantigo001")
        assert d["uid"] == uid and not d["web"]["partial"]
        assert d["topics"] == live["topics"] and d["story"] == live["story"]
        js = (STATIC / "views" / "person.js").read_text()
        assert "history.replaceState" in js and "const uid = d.uid" in js
    finally:
        con.execute("DELETE FROM uid_alias WHERE old_uid = 'pantigo001'")
        con.commit()
        con.close()


def test_a_changed_note_takes_the_story_written_with_it(base):
    from contacts import db, story

    _, with_note, _ = _person(base, 30)
    _, without, _ = _person(base, 31)
    con = db.connect()
    story.ensure_schema(con)
    for uid in (with_note, without):
        con.execute("DELETE FROM profile_overrides WHERE anchor IN (SELECT pi.identity_id FROM person_identities pi"
                    " JOIN people p ON p.id = pi.person_id WHERE p.uid = ?)", (uid,))
        con.execute("INSERT OR REPLACE INTO person_story(uid, text, model, input_hash, created_at, flags)"
                    " VALUES (?, 'Uma história inventada.', 'stub', 'h', 1, '[]')", (uid,))
    con.commit()
    has_story = lambda uid: bool(con.execute("SELECT 1 FROM person_story WHERE uid = ?", (uid,)).fetchone())  # noqa: E731
    try:
        call(base, f"/api/person/{with_note}/note", {"note": "separou em 2020"})
        assert has_story(with_note)                # a first note: the story did not use one
        call(base, f"/api/person/{with_note}/note", {"note": "separou em 2020"})
        assert has_story(with_note)                # the same note again changes nothing
        call(base, f"/api/person/{with_note}/note", {"note": ""})
        assert not has_story(with_note)            # cleared: the story written with it goes too
        call(base, f"/api/person/{with_note}/note", {"note": "mudou para Lisboa"})
        con.execute("INSERT OR REPLACE INTO person_story(uid, text, model, input_hash, created_at, flags)"
                    " VALUES (?, 'Outra história inventada.', 'stub', 'h', 2, '[]')", (with_note,))
        con.commit()
        call(base, f"/api/person/{with_note}/note", {"note": "mudou para o Porto"})
        assert not has_story(with_note)            # edited: the same
        call(base, f"/api/person/{with_note}/note", {"note": ""})
        call(base, f"/api/person/{without}/roles", {"roles": {"amigo": "atual"}})
        assert has_story(without)
    finally:
        con.execute("DELETE FROM person_story WHERE uid IN (?, ?) AND model = 'stub'", (with_note, without))
        con.commit()
        con.close()


def test_identity_decisions_say_when_they_apply_and_can_be_undone(base):
    """Split, Merge and the pair review store the owner's word at once; people change at the
    next rebuild, which the page says. Each answer carries what undoes it."""
    from contacts import db

    con = db.connect()
    decisions = lambda: set(con.execute("SELECT a, b, same FROM link_decisions"))  # noqa: E731
    start = decisions()
    # Join two people the matcher never paired.
    a_pid, a_uid, a_ids = _person(base, 40)
    b_pid, b_uid, b_ids = _person(base, 41)
    con.execute("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, 0)", (min(a_ids[0], b_ids[-1]), max(a_ids[0], b_ids[-1])))
    con.commit()
    status, _, r = call(base, f"/api/person/{a_uid}/join", {"other": b_uid})
    assert status == 200 and "quando você aplicar" in r["message"] and r["undo"]
    tie = (min(a_ids[0], b_ids[0]), max(a_ids[0], b_ids[0]), 1)
    assert tie in decisions() and not any(s == 0 for x, y, s in decisions() - start)   # his newer word wins
    assert get(base, f"/api/person/{a_uid}")["web"]["pending_join"] == [{"uid": b_uid, "name": get(base, f"/api/person/{b_uid}")["name"]}]
    assert call(base, "/api/review/undo", {"pairs": r["undo"]})[0] == 200
    assert decisions() == start | {(min(a_ids[0], b_ids[-1]), max(a_ids[0], b_ids[-1]), 0)}
    assert call(base, f"/api/person/{a_uid}/join", {"other": a_uid})[0] == 400
    assert call(base, f"/api/person/{a_uid}/join", {"other": "pnaoexiste"})[0] == 404
    for bad in ([], [[2, 1, None, None]], [[1, 2, 5, None]], [["1", 2, None, None]], [[1, 2]], [[1, 2, None]],
                [[1, 2, None, "talvez"]], [[1, 2, True, None]]):
        assert call(base, "/api/review/undo", {"pairs": bad})[0] == 400
    con.execute("DELETE FROM link_decisions")
    con.executemany("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, ?)", start)
    con.commit()

    # The pair review: "different people", then undo: the pair is pending again.
    item = get(base, "/api/review/matches?limit=3")["items"][0]
    status, _, r = call(base, f"/api/review/matches/{item['id']}", {"same": False})
    assert status == 200 and "quando você aplicar" in r["message"] and len(r["undo"]) == 1
    assert call(base, "/api/review/undo", {"pairs": r["undo"]})[2]["pending"] == r["pending"] + 1
    assert con.execute("SELECT status FROM match_candidates WHERE id = ?", (item["id"],)).fetchone() == ("pending",)
    assert decisions() == start
    con.close()


def test_split_answer_says_it_is_pending_and_undoes(base, monkeypatch):
    from contacts import db, resolve

    pid, uid, ids = _person(base, 3, "(SELECT COUNT(*) FROM person_identities WHERE person_id = p.id) >= 3")
    con = db.connect()
    start = set(con.execute("SELECT a, b, same FROM link_decisions"))
    d = get(base, f"/api/person/{uid}")
    one = {"kind": d["identities"][0]["kind"], "value": d["identities"][0]["value"]}
    status, _, r = call(base, f"/api/person/{uid}/split", {"identities": [one]})
    assert status == 200 and "quando você aplicar" in r["message"] and len(r["undo"]) == len(ids) - 1
    assert get(base, f"/api/person/{uid}")["web"]["pending_apart"] == len(ids) - 1
    call(base, "/api/review/undo", {"pairs": r["undo"]})
    assert set(con.execute("SELECT a, b, same FROM link_decisions")) == start
    assert get(base, f"/api/person/{uid}")["web"]["pending_apart"] == 0
    con.close()


def test_undo_gives_each_candidate_its_earlier_status(base):
    """A wrong Split on two identities that had merged by themselves, then Undo: the pair
    merges by itself again ('auto') instead of waiting in the owner's queue. A join confirms
    every candidate across the two people; its undo gives each one back."""
    from contacts import db

    con = db.connect()
    decisions = lambda: set(con.execute("SELECT a, b, same FROM link_decisions"))  # noqa: E731
    status = lambda a, b: con.execute("SELECT status FROM match_candidates WHERE ident_a = ? AND ident_b = ?",  # noqa: E731
                                      (a, b)).fetchone()[0]
    start = decisions()
    free = ("(SELECT COUNT(*) FROM person_identities WHERE person_id = p.id) >= 2 AND NOT EXISTS (SELECT 1 FROM"
            " match_candidates m JOIN person_identities x ON x.identity_id IN (m.ident_a, m.ident_b) WHERE x.person_id = p.id)")
    _, uid, ids = _person(base, 0, free)
    _, a_uid, a_ids = _person(base, 1, free)
    _, b_uid, b_ids = _person(base, 2, free)
    across = (min(a_ids[1], b_ids[1]), max(a_ids[1], b_ids[1]))
    con.executemany("INSERT INTO match_candidates(ident_a, ident_b, features, prior, status) VALUES (?, ?, '{}', 0.97, ?)",
                    [(ids[0], ids[1], "auto"), (*across, "pending")])
    con.commit()
    try:
        kind, value = con.execute("SELECT kind, value FROM identities WHERE id = ?", (ids[1],)).fetchone()
        r = call(base, f"/api/person/{uid}/split", {"identities": [{"kind": kind, "value": value}]})[2]
        assert status(ids[0], ids[1]) == "rejected" and [ids[0], ids[1], None, "auto"] in r["undo"]
        call(base, "/api/review/undo", {"pairs": r["undo"]})
        assert status(ids[0], ids[1]) == "auto" and decisions() == start

        r = call(base, f"/api/person/{a_uid}/join", {"other": b_uid})[2]
        assert status(*across) == "confirmed" and [*across, None, "pending"] in r["undo"]
        call(base, "/api/review/undo", {"pairs": r["undo"]})
        assert status(*across) == "pending" and decisions() == start
    finally:
        con.execute("DELETE FROM match_candidates WHERE prior = 0.97 AND features = '{}'")
        con.execute("DELETE FROM link_decisions")
        con.executemany("INSERT INTO link_decisions(a, b, same) VALUES (?, ?, ?)", start)
        con.commit()
        con.close()


def test_weak_merges_by_evidence_and_their_undo(base):
    from contacts import db

    top = get(base, "/api/review/merged?limit=5")
    bands = top["bands"]
    assert sum(bands.values()) == get(base, "/api/review/counts")["merged"]
    assert top["orgs_left_out"] >= 1
    org_band = get(base, "/api/review/merged?evidence=org&limit=20")
    assert len(org_band["items"]) == top["orgs_left_out"] and org_band["evidence"] == "org"
    first_item = top["items"][0]
    assert first_item["circle"] in ("proximos", "presentes", "passado", "distantes")
    assert isinstance(first_item["shared_groups"], list)
    ev = next(e for e, n in bands.items() if n)
    only = get(base, f"/api/review/merged?evidence={ev}&limit=200")["items"]
    assert len(only) == min(bands[ev], 200) and {i["evidence"] for i in only} == {ev}
    assert call(base, "/api/review/merged?evidence=palpite")[0] == 400
    con = db.connect()
    start = set(con.execute("SELECT a, b, same FROM link_decisions"))
    item = only[0]
    status, _, r = call(base, f"/api/review/merged/{item['ident_a']}-{item['ident_b']}", {"same": False})
    assert status == 200 and r["undo"] and r["merged"] == sum(bands.values()) - 1
    assert set(con.execute("SELECT a, b, same FROM link_decisions")) - start == {(a, b, 0) for a, b, *_ in r["undo"]}
    call(base, "/api/review/undo", {"pairs": r["undo"]})
    assert set(con.execute("SELECT a, b, same FROM link_decisions")) == start
    assert item["key"] in {i["key"] for i in get(base, f"/api/review/merged?evidence={ev}&limit=200")["items"]}
    con.close()
    js = (STATIC / "views" / "review.js").read_text()
    assert "data-band" in js and "undoMerged" in js


def test_the_basic_dossier_offers_no_way_in_to_someone_out_of_contact(base, monkeypatch):
    """When the full dossier fails, the basic one is shown: the owner's rules still hold there."""
    from contacts import db, dossier

    def broken(*args, **kwargs):
        raise RuntimeError("dossiê quebrado de propósito")

    monkeypatch.setattr(dossier, "build", broken)
    _, uid, ids = _person(base, 11, "NOT EXISTS (SELECT 1 FROM do_not_contact d JOIN person_identities pi"
                                    " ON pi.identity_id = d.identity_id WHERE pi.person_id = p.id)")
    d = get(base, f"/api/person/{uid}")
    assert d["web"]["partial"] and d["reach"]
    con = db.connect()
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                " VALUES ('twitter', 'mute', 1700000000, ?, 'out', 0)", (ids[0],))
    con.commit()
    try:
        d = get(base, f"/api/person/{uid}")
        assert d["web"]["partial"] and d["reach"] == [] and d["web"]["shut_reason"] == "silenciado no Twitter"
    finally:
        con.execute("DELETE FROM social_events WHERE kind = 'mute' AND identity_id = ?", (ids[0],))
        con.commit()
        con.close()


def test_none_of_these_roles_answers_someone_nobody_placed(base):
    """'Sem papel': someone neither the owner nor the model gave a role can be answered with
    "nenhum destes papéis", and then leaves both the list and the home count."""
    home = get(base, "/api/home")["roles_missing"]
    if not home["people"]:
        pytest.skip("the demo has nobody without a role among the most present")
    uid = home["people"][0]["uid"]
    assert uid in uids(base, "/api/people?role=sem_papel&size=500")
    assert call(base, f"/api/person/{uid}/roles", {"roles": {}})[0] == 200
    assert uid not in uids(base, "/api/people?role=sem_papel&size=500")
    after = get(base, "/api/home")["roles_missing"]
    assert after["n"] == home["n"] - 1 and uid not in {p["uid"] for p in after["people"]}
    call(base, f"/api/person/{uid}/roles", {"reset": True})
    js = (STATIC / "views" / "person.js").read_text()
    assert "Salvar: nenhum destes" in js


def test_owner_marks_facts_topics_and_the_story(base):
    """Right/wrong marks on dossier items, kept by hash; a wrong fact leaves the dossier and can come back."""
    from contacts import db

    uid = next(r["uid"] for r in get(base, "/api/people?size=60")["rows"]
               if [f for f in get(base, f"/api/person/{r['uid']}")["facts"] if f["source"] != "owner"])
    d = get(base, f"/api/person/{uid}")
    fact = next(f for f in d["facts"] if f["source"] != "owner")
    assert len(fact["ref"]) == 16 and fact["verdict"] is None
    before = get(base, "/api/feedback/stats")
    assert call(base, f"/api/person/{uid}/feedback", {"area": "fact", "ref": fact["ref"], "verdict": "errado"})[0] == 200
    d = get(base, f"/api/person/{uid}")
    assert fact["ref"] not in {f["ref"] for f in d["facts"]}
    assert [f["ref"] for f in d["web"]["wrong_facts"]] == [fact["ref"]]
    stats = get(base, "/api/feedback/stats")
    assert stats["items"]["fact"]["errado"] == before["items"]["fact"]["errado"] + 1
    assert call(base, f"/api/person/{uid}/feedback", {"area": "fact", "ref": fact["ref"], "verdict": None})[0] == 200
    assert fact["ref"] in {f["ref"] for f in get(base, f"/api/person/{uid}")["facts"]}
    for area, ref, verdict in (("fato", fact["ref"], "ok"), ("fact", "não-é-hash", "ok"), ("fact", fact["ref"], "talvez")):
        assert call(base, f"/api/person/{uid}/feedback", {"area": area, "ref": ref, "verdict": verdict})[0] == 400
    assert call(base, "/api/person/pnaoexiste/feedback", {"area": "fact", "ref": fact["ref"], "verdict": "ok"})[0] == 404
    with_topics = next(r["uid"] for r in get(base, "/api/people?size=60")["rows"] if get(base, f"/api/person/{r['uid']}")["topics"])
    topic = get(base, f"/api/person/{with_topics}")["topics"][0]
    call(base, f"/api/person/{with_topics}/feedback", {"area": "topic", "ref": topic["ref"], "verdict": "ok"})
    assert get(base, f"/api/person/{with_topics}")["topics"][0]["verdict"] == "ok"
    con = db.connect()
    stored = json.dumps(con.execute("SELECT * FROM owner_feedback").fetchall())
    con.close()
    assert fact["value"] not in stored and topic["label"] not in stored     # hashes only


def test_comments_from_any_screen_and_quality_counts(base, capsys, monkeypatch):
    status, _, r = call(base, "/api/feedback/comment", {"screen": "person", "uid": "p7f3a9c2", "kind": "dado errado",
                                                        "text": "O cargo no cabeçalho é antigo."})
    assert status == 200 and r["ok"]
    assert call(base, "/api/feedback/comment", {"screen": "home", "kind": "ideia", "text": "Um atalho de teclado."})[0] == 200
    for bad in ({"kind": "elogio", "text": "x"}, {"kind": "erro", "text": "   "}, {"kind": "erro"},
                {"kind": "erro", "text": "x", "uid": "<script>"}, {"kind": "erro", "text": "x" * 4001}):
        assert call(base, "/api/feedback/comment", bad)[0] == 400
    stats = get(base, "/api/feedback/stats")
    assert stats["comments"]["by_kind"]["dado errado"] >= 1 and stats["comments"]["by_status"]["novo"] >= 2
    assert set(stats["decisions"]) == {"merges_confirmed", "merges_rejected", "roles_confirmed", "roles_changed"}
    assert stats["decisions"]["roles_changed"] + stats["decisions"]["roles_confirmed"] >= 1
    assert "cabeçalho" not in json.dumps(stats)                                  # counts only

    import argparse

    from contacts import db, feedback

    sub = argparse.ArgumentParser().add_subparsers(dest="cmd")
    assert feedback.register(sub) == ["feedback"]
    feedback.run(argparse.Namespace(cmd="feedback", stats=False, status=None, set_status=None, n=50))
    out = capsys.readouterr().out
    assert "O cargo no cabeçalho é antigo." in out and "[dado errado · novo]" in out and "pessoa p7f3a9c2" in out
    con = db.connect()
    cid = con.execute("SELECT MAX(id) FROM system_feedback WHERE kind = 'dado errado'").fetchone()[0]
    con.close()
    feedback.run(argparse.Namespace(cmd="feedback", stats=False, status=None, set_status=[str(cid), "resolvido"], n=50))
    feedback.run(argparse.Namespace(cmd="feedback", stats=True, status=None, set_status=None, n=50))
    out = capsys.readouterr().out
    assert f"#{cid}: resolvido" in out and "Comentários:" in out and "cabeçalho" not in out.split("resolvido.", 1)[1]
    app = (STATIC / "app.js").read_text()
    assert "/api/feedback/comment" in app and "Comentar" in app


def test_the_owner_reads_marks_erases_and_gets_back_his_comments(base):
    """The comments are the owner's notes: listed for him, marked, erased, and put back by Undo."""
    assert call(base, "/api/feedback/comment", {"screen": "people", "kind": "ideia", "text": "Uma busca por cidade."})[0] == 200
    status, _, saved = call(base, "/api/feedback/comment", {"screen": "person", "uid": "p7f3a9c2", "kind": "erro",
                                                            "text": "A foto não abriu."})
    assert status == 200
    cid = saved["id"]
    items = get(base, "/api/feedback/comments")["items"]
    mine = next(c for c in items if c["id"] == cid)
    assert items[0]["id"] == cid                                                  # newest first
    assert {k: mine[k] for k in ("screen", "uid", "kind", "text", "status")} == {
        "screen": "person", "uid": "p7f3a9c2", "kind": "erro", "text": "A foto não abriu.", "status": "novo"}

    assert call(base, f"/api/feedback/comment/{cid}", {"status": "resolvido"})[0] == 200
    assert next(c for c in get(base, "/api/feedback/comments")["items"] if c["id"] == cid)["status"] == "resolvido"
    assert call(base, f"/api/feedback/comment/{cid}", {"status": "arquivado"})[0] == 400
    assert call(base, f"/api/feedback/comment/{cid}", {})[0] == 400                # neither a mark nor an erase
    assert call(base, "/api/feedback/comment/99999999", {"delete": True})[0] == 404

    status, _, r = call(base, f"/api/feedback/comment/{cid}", {"delete": True})
    assert status == 200 and r["removed"]["text"] == "A foto não abriu." and r["removed"]["status"] == "resolvido"
    assert cid not in [c["id"] for c in get(base, "/api/feedback/comments")["items"]]
    assert call(base, f"/api/feedback/comment/{cid}", {"delete": True})[0] == 404  # already gone

    # Undo sends back what the erase returned: the same comment, with its number, date and mark.
    status, _, back = call(base, "/api/feedback/comment/restore", r["removed"])
    assert status == 200 and back["id"] == cid
    assert next(c for c in get(base, "/api/feedback/comments")["items"] if c["id"] == cid) == r["removed"]
    # Sent twice, it does not take the place of the one already there: it gets a new number.
    status, _, again = call(base, "/api/feedback/comment/restore", r["removed"])
    assert status == 200 and again["id"] != cid
    assert call(base, f"/api/feedback/comment/{again['id']}", {"delete": True})[0] == 200
    for bad in ({**r["removed"], "kind": "elogio"}, {**r["removed"], "text": " "}, {**r["removed"], "status": "x"},
                {**r["removed"], "uid": "<script>"}, {**r["removed"], "text": "x" * 4001}):
        assert call(base, "/api/feedback/comment/restore", bad)[0] == 400

    # The screens say where the comments stay and name no terminal command.
    app, review = (STATIC / "app.js").read_text(), (STATIC / "views" / "review.js").read_text()
    assert "contacts feedback" not in app and "contacts feedback" not in review
    assert "não é enviado a ninguém" in app and "/api/feedback/comments" in review


def test_the_key_survives_a_restart(tmp_path):
    import os
    import stat

    from contacts.web import server

    path = tmp_path / "web.key"
    first = server.stored_key(path)
    assert len(first) >= 40
    assert server.stored_key(path) == first                  # the next start: the same key
    if os.name != "nt":   # permission bits: Windows keeps the user's profile private by its own rules
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        os.chmod(path, 0o644)
        second = server.stored_key(path)                     # readable by others: replaced
        assert second != first and stat.S_IMODE(path.stat().st_mode) == 0o600
    # One key per database: a key shown while serving a demo copy never opens the real base.
    real, demo = server.key_file(tmp_path / "contacts.db"), server.key_file(tmp_path / "demo.db")
    assert real.name == "contacts.db.web.key" and real != demo
    assert server.stored_key(real) != server.stored_key(demo)
    assert server.stored_key(real) == server.stored_key(real)
    src = (Path(server.__file__)).read_text()
    assert "stored_key(key_file(db.DB))" in src and 'DATA / "web.key"' not in src
    assert server.make_server.__doc__ and "new key" in server.make_server.__doc__
    app = (STATIC / "app.js").read_text()
    assert 'overlay.id = "lock"' in app and "data-unlock" in app


def test_campaign_groups_routes(base):
    """Groups come with the campaign; a group is acted on by its key; a member's card names it."""
    cid = next(c["id"] for c in get(base, "/api/campaigns")["items"] if c["title"] == "Por que voltei a escrever cartas")
    detail = get(base, f"/api/campaigns/{cid}")
    assert detail["groups"] and "groups_left_out" in detail
    group = detail["groups"][0]
    assert set(group) >= {"key", "title", "app", "n_members", "n_relevant", "reasons", "draft", "status", "link"}
    assert any(g["key"] == group["key"] for e in detail["people"] for g in e.get("groups", []))
    assert call(base, f"/api/campaigns/{cid}/groups", {"key": "whatsapp:nao-existe", "status": "pulado"})[0] == 404
    assert call(base, f"/api/campaigns/{cid}/groups", {"key": group["key"], "status": "spam"})[0] == 400
    status, _, g = call(base, f"/api/campaigns/{cid}/groups", {"key": group["key"], "draft": "Meu texto para o grupo"})
    assert status == 200 and g["draft"] == "Meu texto para o grupo" and g["edited"]
    status, _, g = call(base, f"/api/campaigns/{cid}/groups", {"key": group["key"], "status": "pulado", "note": "agora não"})
    assert status == 200 and g["status"] == "pulado" and g["note"] == "agora não"
    status, _, g = call(base, f"/api/campaigns/{cid}/groups", {"key": group["key"], "status": "sugerido"})
    assert status == 200 and g["status"] == "sugerido"
    assert call(base, f"/api/campaigns/{cid}/drafts", {"group": "whatsapp:nao-existe"})[0] == 404


def test_the_join_search_can_preview_the_latest_messages(base):
    rows = get(base, "/api/people?size=40&circle=proximos")["rows"] or get(base, "/api/people?size=40")["rows"]
    seen = 0
    for row in rows:
        p = get(base, f"/api/person/{row['uid']}/preview")
        assert {"total", "first", "items", "n_groups", "groups", "email_subjects", "work", "linkedin", "domains", "profiles", "photo"} <= set(p)
        assert len(p["items"]) <= 8
        for item in p["items"]:
            assert {"day", "channel", "from_me", "text", "subject", "gmail"} <= set(item) and len(item["text"]) <= 240
            if item["channel"] == "email":
                assert item.get("gmail", "").startswith("https://mail.google.com/")
        seen += bool(p["items"])
    assert seen, "the demo has people with messages"


def test_the_preview_carries_the_groups_in_common_for_the_pair_review(base):
    from contacts import db

    con = db.connect()
    uid, n_groups = con.execute("SELECT uid, n_groups FROM people WHERE is_me = 0 AND n_groups > 0"
                                " AND chat_in + chat_out + n_out > 0 ORDER BY n_groups DESC LIMIT 1").fetchone()
    con.close()
    p = get(base, f"/api/person/{uid}/preview?n=5")
    assert len(p["items"]) <= 5 and p["items"] and p["n_groups"] >= n_groups   # the group chats, and lists if any
    assert 0 < len(p["groups"]) <= 12
    for g in p["groups"]:
        assert set(g) == {"source", "title", "n_members", "last"} and isinstance(g["title"], str)
    assert [g["last"] or "" for g in p["groups"]] == sorted((g["last"] or "" for g in p["groups"]), reverse=True)
    assert get(base, f"/api/person/{uid}/preview?n=999")["items"] == get(base, f"/api/person/{uid}/preview?n=20")["items"]
    assert call(base, "/api/person/pnaoexiste/preview", None)[0] == 404


def test_decisions_waiting_to_be_applied_follow_each_answer_and_undo(base):
    before = get(base, "/api/decisions/pending")["waiting"]
    first = get(base, "/api/review/matches?limit=3")
    assert first["waiting"] == before
    item = first["items"][-1]
    status, _, r = call(base, f"/api/review/matches/{item['id']}", {"same": True})
    assert status == 200 and r["waiting"] == before + 1
    assert get(base, "/api/decisions/pending")["waiting"] == before + 1
    status, _, u = call(base, "/api/review/undo", {"pairs": r["undo"]})
    assert status == 200 and u["waiting"] == before
    assert get(base, "/api/decisions/pending")["waiting"] == before


def test_this_is_me_makes_a_persons_addresses_the_owners(base):
    from contacts import db

    rows = get(base, "/api/people?size=60")["rows"]
    target = next(r for r in rows if "email" in (r.get("channels") or []))
    con = db.connect()
    target_emails = [v for (v,) in con.execute(
        "SELECT i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
        " JOIN identities i ON i.id = pi.identity_id WHERE p.uid = ? AND i.kind = 'email'", (target["uid"],))]
    target_others = [iid for (iid,) in con.execute(
        "SELECT i.id FROM people p JOIN person_identities pi ON pi.person_id = p.id"
        " JOIN identities i ON i.id = pi.identity_id WHERE p.uid = ? AND i.kind != 'email'", (target["uid"],))]
    con.close()
    status, _, r = call(base, f"/api/person/{target['uid']}/this-is-me", {})
    assert status == 200 and r["emails"] == len(target_emails) and r["others"] == len(target_others)
    con = db.connect()
    stored = {x for (x,) in con.execute("SELECT identity_id FROM me_identities")}
    con.close()
    assert set(target_others) <= stored


def test_db_connect_web_cache_and_invalidation(tmp_path, monkeypatch):
    import sqlite3

    from contacts import db, paths

    keep = (db.DB, paths.DB)
    path = tmp_path / "cache.db"
    db.DB = paths.DB = path
    try:
        con_batch = db.connect()
        assert con_batch.execute("PRAGMA cache_size").fetchone()[0] == -1000000
        con_batch.close()

        calls = 0
        real_init = db._init_schema

        def spy_init(con):
            nonlocal calls
            calls += 1
            return real_init(con)

        monkeypatch.setattr(db, "_init_schema", spy_init)
        con_web = db.connect(web=True)
        assert con_web.execute("PRAGMA cache_size").fetchone()[0] == -64000
        assert calls == 0  # already cached by first connect()
        con_web.close()

        # Replacing the file at the same path invalidates the cache.
        path.unlink()
        for suffix in ("-wal", "-shm"):
            side = path.with_name(path.name + suffix)
            if side.exists():
                side.unlink()
        con_new = db.connect(web=True)
        assert calls == 1
        assert con_new.execute("SELECT 1 FROM sqlite_master WHERE name = 'identities'").fetchone()
        con_new.close()

        # External schema change adding an old-style people table triggers kinds.ensure on next connect.
        raw = sqlite3.connect(path)
        raw.execute("CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT, is_me INTEGER DEFAULT 0)")
        raw.commit()
        raw.close()
        con_migrated = db.connect(web=True)
        assert calls == 2
        assert any(r[1] == "kind" for r in con_migrated.execute("PRAGMA table_info(people)"))
        con_migrated.close()
    finally:
        db.DB, paths.DB = keep


def test_post_retries_on_transient_sqlite_lock(base, monkeypatch):
    import sqlite3

    from contacts.web import actions

    uid = get(base, "/api/people?size=1")["rows"][0]["uid"]
    real_set_note = actions.set_note
    attempts = 0

    def flaky_note(con, u, text):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise sqlite3.OperationalError("database is locked")
        return real_set_note(con, u, text)

    monkeypatch.setattr(actions, "set_note", flaky_note)
    status, _, r = call(base, f"/api/person/{uid}/note", {"note": "teste retry"})
    assert status == 200 and attempts == 3 and r["owner_said"]["note"] == "teste retry"

    # When locked permanently, returns 503 with a clear message instead of 500.
    monkeypatch.setattr(actions, "set_note", lambda con, u, text: (_ for _ in ()).throw(sqlite3.OperationalError("database is busy")))
    status, _, r = call(base, f"/api/person/{uid}/note", {"note": "ocupado"})
    assert status == 503 and "ocupada" in r["error"]
    monkeypatch.setattr(actions, "set_note", real_set_note)
    # A real concurrent writer holding BEGIN IMMEDIATE briefly does not break a POST.
    from contacts import db

    locked = threading.Event()
    released = threading.Event()
    writer_err: list[Exception] = []

    def hold_lock():
        w = db.connect()
        try:
            w.execute("BEGIN IMMEDIATE")
            w.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('lock_test', '1')")
            locked.set()
            time.sleep(0.15)
            w.commit()
        except Exception as exc:
            writer_err.append(exc)
        finally:
            w.close()
            locked.set()
            released.set()

    t = threading.Thread(target=hold_lock, daemon=True)
    t.start()
    assert locked.wait(timeout=5)
    try:
        status, _, r = call(base, f"/api/person/{uid}/note", {"note": "escritor concorrente"})
        assert status == 200 and r["owner_said"]["note"] == "escritor concorrente"
    finally:
        t.join(timeout=5)
        assert released.is_set() and not writer_err
        call(base, f"/api/person/{uid}/note", {"note": ""})


def test_malformed_content_length_nul_static_and_rebuild_uids(base):
    import socket

    port = int(base.rsplit(":", 1)[1])

    def raw_send(request_bytes: bytes) -> int:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(request_bytes)
            head = sock.recv(4096).split(b"\r\n", 1)[0]
            return int(head.split()[1])

    for bad_len in ("abc", "-5"):
        req = (
            f"POST /api/client-log HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Origin: {base}\r\n"
            f"X-Contatos-Key: {KEYS[base]}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {bad_len}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode()
        assert raw_send(req) == 400, bad_len

    # NUL byte in static path returns 404 safely.
    nul_req = (
        f"GET /static/app.js\x00.txt HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode()
    assert raw_send(nul_req) == 404

    # post_rebuild rejects non-list uids and non-string entries with 400.
    for bad_body in ({"uids": "p12345"}, {"uids": [123]}, {"uids": 42}, {"uid": 123}):
        assert call(base, "/api/people/rebuild", bad_body)[0] == 400, bad_body


def test_dossier_exposes_kind_and_ui_hides_nao_pessoa_filter_and_offers_is_person(base):
    from contacts import db

    uid = get(base, "/api/people?size=1")["rows"][0]["uid"]
    d = get(base, f"/api/person/{uid}")
    assert d["web"]["kind"] == "pessoa" and "kind_by" in d["web"]

    con = db.connect()
    org_uid = con.execute("SELECT uid FROM people WHERE kind = 'organizacao' AND is_me = 0 LIMIT 1").fetchone()[0]
    con.close()
    org_d = get(base, f"/api/person/{org_uid}")
    assert org_d["web"]["kind"] == "organizacao" and org_d["is_org"] is True

    people_js = (STATIC / "views" / "people.js").read_text()
    assert 'r !== "nao_pessoa"' in people_js
    person_js = (STATIC / "views" / "person.js").read_text()
    assert "mark-is-person" in person_js and "É uma pessoa" in person_js


def test_review_homonyms_and_stars_endpoints_with_undo(base):
    from contacts import db

    # The demo DB has homonym groups (>= 3 profiles sharing the same full name).
    hom = get(base, "/api/review/homonyms?limit=10")
    assert hom["available"] is True and hom["items"]
    grp = hom["items"][0]
    ids = [p["identity_id"] for p in grp["profiles"]]
    assert len(ids) >= 3
    con = db.connect()
    start = set(con.execute("SELECT a, b, same FROM link_decisions"))
    before_pending = hom["pending"]
    status, _, r = call(base, "/api/review/homonyms", {"piles": [ids[:2], *([x] for x in ids[2:])]})
    assert status == 200 and r["same_pairs"] == 1 and r["diff_pairs"] >= 2 and r["undo"]
    assert r["pending"] < before_pending
    # Undo restores the exact state before the homonym decision.
    assert call(base, "/api/review/undo", {"pairs": r["undo"]})[0] == 200
    assert set(con.execute("SELECT a, b, same FROM link_decisions")) == start
    con.close()

    # Invalid payloads rejected cleanly with 400.
    assert call(base, "/api/review/homonyms", {"piles": [[1, 1]]})[0] == 400
    assert call(base, "/api/review/stars", {"pairs": [], "chosen": None})[0] == 400
    assert call(base, "/api/review/stars", {"pairs": [[1, 2]], "chosen": [True]})[0] == 400
    assert get(base, "/api/review/stars?limit=10")["available"] is True

    # Multi-pick star decision confirms hub-candidate AND candidate-candidate pairs, and Undo reverts all of them.
    con = db.connect()
    start = set(con.execute("SELECT a, b, same FROM link_decisions"))
    rows = con.execute("SELECT id FROM identities ORDER BY id LIMIT 4").fetchall()
    hub_id, c1, c2, c3 = [r[0] for r in rows]
    status, _, r = call(base, "/api/review/stars", {"pairs": [[hub_id, c1], [hub_id, c2], [hub_id, c3]], "chosen": [c1, c2]})
    assert status == 200 and r["confirmed"] == 3 and r["rejected"] == 1 and len(r["undo"]) == 4
    c_pair = (min(c1, c2), max(c1, c2))
    assert con.execute("SELECT same FROM link_decisions WHERE a = ? AND b = ?", c_pair).fetchone() == (1,)
    assert call(base, "/api/review/undo", {"pairs": r["undo"]})[0] == 200
    assert set(con.execute("SELECT a, b, same FROM link_decisions")) == start
    con.close()


def test_person_preview_and_mini_expose_rich_context_and_gmail_links(base):
    from contacts import db
    from contacts.web import context

    # Pick a person with emails and a LinkedIn card if available.
    con = db.connect()
    row = con.execute(
        "SELECT p.id, p.uid FROM people p WHERE p.is_me = 0 AND p.n_in_personal + p.n_out > 0 LIMIT 1"
    ).fetchone()
    pid, uid = row
    # Add a synthetic LinkedIn card with "Conexão no LinkedIn desde ..." and verify local-only photo rule.
    cur = con.execute(
        "INSERT INTO cards(origin, source, name, org, title, note)"
        " VALUES ('linkedin', 'Connections_2025.csv', 'Teste', 'Empresa Alfa', 'Diretora', 'Conexão no LinkedIn desde 14 Mar 2021')"
    )
    cid = cur.lastrowid
    con.execute("INSERT INTO person_cards(person_id, card_id) VALUES (?, ?)", (pid, cid))
    con.commit()
    try:
        prev = get(base, f"/api/person/{uid}/preview?n=8")
        assert prev["linkedin"]["org"] == "Empresa Alfa"
        assert prev["linkedin"]["title"] == "Diretora"
        assert prev["linkedin"]["connected_on"] == "14 Mar 2021"
        assert prev["email_subjects"]
        assert all(s["gmail"].startswith("https://mail.google.com/mail/") for s in prev["email_subjects"])
        assert any(m["channel"] == "email" and m["gmail"] for m in prev["items"])
        assert "domains" in prev and "profiles" in prev
        # Gmail URL builder handles RFC Message-ID, numeric gm_thrid, and subject fallback.
        assert "rfc822msgid" in context.gmail_url(message_id="<abc@ex.example>")
        assert "#all/ff" in context.gmail_url(gm_thrid="255")
        assert "#search/" in context.gmail_url(subject="Re: Proposta", email="ana@ex.example")
    finally:
        con.execute("DELETE FROM person_cards WHERE card_id = ?", (cid,))
        con.execute("DELETE FROM cards WHERE id = ?", (cid,))
        con.commit()
        con.close()


def test_saved_views_and_duplicate_pair_lookup(base):
    esf = get(base, "/api/people?view=esfriaram&size=100")["rows"]
    assert esf, "demo has people who cooled down"
    assert all(r["peak"] >= 12 and (r["today"] or 0) < r["peak"] * 0.4 for r in esf)
    drops = [r["peak"] - (r["today"] or 0) for r in esf]
    assert drops == sorted(drops, reverse=True)

    sem_papel = get(base, "/api/people?view=sem_papel&size=50")
    by_role = get(base, "/api/people?role=sem_papel&size=50")
    assert sem_papel["total"] == by_role["total"] and all(not r["roles"] for r in sem_papel["rows"])

    sem_email = get(base, "/api/people?view=sem_email_ok&size=100")["rows"]
    assert sem_email and all(r["email_status"] not in ("active", "valid") for r in sem_email)

    dups = get(base, "/api/people?view=duplicatas&size=50")["rows"]
    assert dups, "demo has pending duplicate candidates"
    first_dup = dups[0]["duplicate"]
    assert first_dup and isinstance(first_dup["id"], int) and first_dup["n"] >= 1
    picked = get(base, f"/api/review/matches?limit=5&pair={first_dup['id']}")
    assert picked["items"] and picked["items"][0]["id"] == first_dup["id"]


def test_batch_quick_actions_and_undo(base):
    from contacts import circles, db

    rows = get(base, "/api/people?size=10&circle=ranking")["rows"]
    u1, u2 = rows[0]["uid"], rows[1]["uid"]
    before_roles = {u: get(base, f"/api/person/{u}")["roles"] for u in (u1, u2)}
    before_dnc = {u: bool(get(base, f"/api/person/{u}")["web"]["dnc"]) for u in (u1, u2)}

    # Batch role set + undo restores exact prior state.
    status, _, r = call(base, "/api/people/batch", {"uids": [u1, u2], "action": "role", "value": "amigo"})
    assert status == 200 and r["count"] == 2 and len(r["undo"]) == 2
    assert all(any(x["tag"] == "amigo" and x["source"] == "owner" for x in get(base, f"/api/person/{u}")["roles"]) for u in (u1, u2))
    status, _, u = call(base, "/api/people/batch-undo", {"undo": r["undo"]})
    assert status == 200 and u["count"] == 2
    assert {u: get(base, f"/api/person/{u}")["roles"] for u in (u1, u2)} == before_roles

    # Batch DNC + undo.
    status, _, r = call(base, "/api/people/batch", {"uids": [u1, u2], "action": "dnc", "value": True})
    assert status == 200 and all(x["dnc"] is True for x in r["updated"])
    status, _, _ = call(base, "/api/people/batch-undo", {"undo": r["undo"]})
    assert status == 200
    assert {u: bool(get(base, f"/api/person/{u}")["web"]["dnc"]) for u in (u1, u2)} == before_dnc

    # Batch kind -> organizacao removes from people; undo restores.
    total_before = get(base, "/api/people?size=1")["total"]
    status, _, r = call(base, "/api/people/batch", {"uids": [u2], "action": "kind", "value": "organizacao"})
    assert status == 200 and get(base, "/api/people?size=1")["total"] == total_before - 1
    status, _, _ = call(base, "/api/people/batch-undo", {"undo": r["undo"]})
    assert status == 200 and get(base, "/api/people?size=1")["total"] == total_before

    # Circle member removal + undo restores core membership & circle size; detail carries member years.
    con = db.connect()
    circles.build(con, name_with_model=False)
    con.close()
    first_circle = get(base, "/api/circles")["circles"][0]["key"]
    detail = get(base, f"/api/circles/{first_circle}")
    assert detail["members"] and isinstance(detail["members"][0]["years"], list)
    victim = detail["members"][0]["uid"]
    size_before = detail["size"]
    status, _, r = call(base, "/api/people/batch", {"uids": [victim], "action": "circle_remove", "circle_key": first_circle})
    assert status == 200 and get(base, f"/api/circles/{first_circle}")["size"] == size_before - 1
    status, _, _ = call(base, "/api/people/batch-undo", {"undo": r["undo"]})
    assert status == 200
    restored = get(base, f"/api/circles/{first_circle}")
    assert restored["size"] == size_before and any(m["uid"] == victim for m in restored["members"])

    # Invalid inputs rejected with 400.
    for bad in ({"uids": [], "action": "dnc", "value": True}, {"uids": [u1], "action": "nope"},
                {"uids": [u1], "action": "role", "value": "invalido"}):
        assert call(base, "/api/people/batch", bad)[0] == 400
    assert call(base, "/api/people/batch-undo", {"undo": []})[0] == 400


def test_dossier_exposes_rich_context(base):
    uid = get(base, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
    d = get(base, f"/api/person/{uid}")
    ctx = d["web"]["context"]
    assert {"work", "linkedin", "domains", "profiles", "photo"} <= set(ctx)


def test_sources_panel_ages_staleness_jobs_and_gpu_confirmation(base, monkeypatch):
    from contacts.web import server, updates_api

    src = get(base, "/api/sources")
    gmail = next(s for s in src["sources"] if s["key"] == "gmail")
    assert isinstance(gmail["age_days"], int) and gmail["age_days"] >= 20
    assert gmail["age_label"].startswith("há ")
    steps = {s["key"]: s for s in src["steps"]}
    assert {"importar", "pessoas", "circulos", "lacos", "emails", "temas", "historias", "papeis", "empresas", "juiz"} <= set(steps)
    assert all(isinstance(s["online"], bool) for s in steps.values())
    assert steps["emails"]["online"] is False
    assert not steps["pessoas"]["requires_confirm"] and steps["pessoas"]["group"] == "rapido"
    for gpu_key in ("temas", "historias", "papeis", "empresas", "juiz"):
        assert steps[gpu_key]["requires_confirm"] is True
        assert steps[gpu_key]["group"] == "gpu"
        assert steps[gpu_key]["estimate_label"]
        assert steps[gpu_key]["model"]

    # Validation and confirmation gates (GPU steps and "Atualizar tudo")
    assert call(base, "/api/sources/run", {})[0] == 400
    assert call(base, "/api/sources/run", {"step": "nao_existe"})[0] == 400
    status, _, err = call(base, "/api/sources/run", {"step": "historias"})
    assert status == 400 and "confirme" in err["error"]
    status, _, err = call(base, "/api/sources/run", {"step": "tudo_rapido"})
    assert status == 400 and "confirme" in err["error"]

    from contacts import db

    ran = []
    backup_calls = []
    real_backup = updates_api.run_backup

    def spy_backup():
        backup_calls.append(len(ran))   # must happen before any step runs
        return real_backup()

    monkeypatch.setattr(updates_api, "run_step", lambda con, key: ran.append(key))
    monkeypatch.setattr(updates_api, "run_backup", spy_backup)

    # Fast chain runs backup next to db.DB first, then step-by-step
    status, _, started = call(base, "/api/sources/run", {"step": "tudo_rapido", "confirm": True})
    assert status == 200 and started["job"]
    finished = wait(base, started["job"])
    assert finished["status"] == "done" and finished["done"] == finished["total"] == len(updates_api.FAST_CHAIN)
    assert backup_calls == [0] and ran == list(updates_api.FAST_CHAIN)
    backups_dir = db.DB.parent / "backups"
    assert backups_dir.is_dir() and list(backups_dir.glob(f"{db.DB.stem}-decisoes-*.json"))

    # If backup fails, no step runs and the job reports the failure cleanly
    ran.clear()
    monkeypatch.setattr(updates_api, "run_backup", lambda: (_ for _ in ()).throw(SystemExit("disco cheio")))
    status, _, started = call(base, "/api/sources/run", {"step": "lacos"})
    assert status == 200
    failed = wait(base, started["job"])
    assert failed["status"] == "error" and "cópia de segurança falhou" in (failed["error"] or "").lower()
    assert ran == []
    monkeypatch.setattr(updates_api, "run_backup", lambda: None)

    # GPU step runs only with explicit confirmation
    ran.clear()
    status, _, started = call(base, "/api/sources/run", {"step": "historias", "confirm": True})
    assert status == 200
    assert wait(base, started["job"])["status"] == "done"
    assert ran == ["historias"]

    # Strictly one job at a time + /api/jobs/current reports the active job
    fake = {"id": "e" * 12, "label": "atualizar teste", "detail": "Etapa 1/2…", "status": "running",
            "done": 0, "total": 2, "started": time.time(), "finished": None, "error": None,
            "result": None, "poll": None, "meta": {}}
    server.JOBS.items[fake["id"]] = fake
    try:
        assert get(base, "/api/jobs/current")["job"]["id"] == fake["id"]
        assert get(base, "/api/sources")["running_job"]["id"] == fake["id"]
        status, _, r = call(base, "/api/sources/run", {"step": "lacos"})
        assert status == 400 and "trabalho rodando" in r["error"]
    finally:
        fake["status"] = "done"
    assert get(base, "/api/jobs/current")["job"] is None

    # No terminal commands on the Sources screen
    sources_js = (STATIC / "views" / "sources.js").read_text()
    for cmd in ("contacts extract", "contacts ingest", "contacts import", "contacts atualizar", "uv run"):
        assert cmd not in sources_js, cmd


def test_preferences_apply_runs_only_needed_steps(base, monkeypatch):
    from contacts.web import updates_api

    # Immediate setting (closeness band): empty apply_steps
    status, _, saved = call(base, "/api/preferences", {"values": {"closeness_close": 22}})
    assert status == 200 and saved["apply"] == [] and saved["apply_steps"] == []

    # Setting that needs recomputation: structured apply_steps in Portuguese, no terminal commands
    status, _, saved = call(base, "/api/preferences", {"values": {"circle_min_members": 10, "org_name_words": ["cooperativa"]}})
    assert status == 200
    assert [s["step"] for s in saved["apply_steps"]] == ["circulos", "orgs_regras"]
    for step in saved["apply_steps"]:
        assert "contacts " not in step["label"] and "uv run" not in step["label"]
        assert step["online"] is False

    # Turning an online provider on flags online=True (and GET /api/preferences exposes online too); turning off clears it
    prefs = {s["key"]: s for s in get(base, "/api/preferences")["settings"]}
    assert prefs["online.gravatar"]["online"] is True and prefs["circle_min_members"]["online"] is False
    status, _, on = call(base, "/api/preferences", {"values": {"online.gravatar": True, "online.dns": True}})
    assert status == 200
    assert {s["step"]: s["online"] for s in on["apply_steps"]} == {"enrich_gravatar": True, "emails_dns": True}
    assert next(s for s in get(base, "/api/sources")["steps"] if s["key"] == "emails")["online"] is True
    status, _, off = call(base, "/api/preferences", {"values": {"online.gravatar": False, "online.dns": False}})
    assert status == 200 and off["apply_steps"] == []

    # Applying runs only the requested steps via JOBS
    assert call(base, "/api/preferences/apply", {})[0] == 400
    assert call(base, "/api/preferences/apply", {"steps": ["invalida"]})[0] == 400
    ran = []
    monkeypatch.setattr(updates_api, "run_step", lambda con, key: ran.append(key))
    monkeypatch.setattr(updates_api, "run_backup", lambda: None)
    status, _, r = call(base, "/api/preferences/apply", {"steps": ["circulos", "orgs_regras"]})
    assert status == 200
    job = wait(base, r["job"])
    assert job["status"] == "done" and ran == ["circulos", "orgs_regras"]


def test_screen_updates_keep_the_days_first_database_copy(base, monkeypatch):
    """Two clicks on "Atualizar" the same day: the database copy from before the first one
    stays; the owner's decisions are exported again before each."""
    import sqlite3
    from datetime import date

    from contacts import db
    from contacts.web import updates_api

    monkeypatch.setattr(updates_api, "run_step", lambda con, key: None)
    where = db.DB.parent / "backups"
    copy = where / f"{db.DB.stem}-{date.today().isoformat()}.db"
    decisions = where / f"{db.DB.stem}-decisoes-{date.today().isoformat()}.json"
    copy.unlink(missing_ok=True)

    status, _, r = call(base, "/api/sources/run", {"step": "lacos"})
    assert status == 200 and wait(base, r["job"])["status"] == "done" and copy.exists()
    _, _, ids = _person(base, 3)
    con = db.connect()
    con.execute("INSERT INTO do_not_contact(identity_id, reason, uid, created_at) VALUES (?, 'entre os cliques', 'x', 1)",
                (ids[0],))
    con.commit()
    try:
        status, _, r = call(base, "/api/sources/run", {"step": "circulos"})
        assert status == 200 and wait(base, r["job"])["status"] == "done"
        kept = sqlite3.connect(copy)
        assert kept.execute("SELECT COUNT(*) FROM do_not_contact WHERE reason = 'entre os cliques'").fetchone()[0] == 0
        kept.close()
        assert "entre os cliques" in decisions.read_text()
    finally:
        con.execute("DELETE FROM do_not_contact WHERE reason = 'entre os cliques'")
        con.commit()
        con.close()


def test_with_dns_on_every_step_that_checks_emails_is_marked_online(base):
    """The "consulta a internet" mark follows what each step really runs: with online.dns on,
    the region change's "Atualizar fontes, pessoas e regras" and the E-mails step of
    "Atualizar tudo" ask the DNS, so both carry the mark; with it off, neither does."""
    status, _, on = call(base, "/api/preferences", {"values": {"online.dns": True, "default_region": "PT"}})
    assert status == 200
    assert {s["step"]: s["online"] for s in on["apply_steps"]} == {"emails_dns": True, "atualizar_rapido": True}
    assert {s["key"]: s for s in on["settings"]}["default_region"]["online"] is True
    src = get(base, "/api/sources")
    chain = {s["key"]: s["online"] for s in src["fast_chain"]}
    assert chain == {"importar": False, "pessoas": False, "matches": False, "emails": True, "circulos": False}
    assert get(base, "/api/sources/status")["fast_chain"] == src["fast_chain"]

    status, _, off = call(base, "/api/preferences", {"values": {"online.dns": False, "default_region": "BR"}})
    assert status == 200
    assert [(s["step"], s["online"]) for s in off["apply_steps"]] == [("atualizar_rapido", False)]
    assert {s["key"]: s for s in off["settings"]}["default_region"]["online"] is False
    assert not any(s["online"] for s in get(base, "/api/sources")["fast_chain"])


def test_the_quick_steps_bring_the_ask_index_in_line(monkeypatch):
    """A step that rebuilds the people or the messages ends by refreshing Ask's index (its words:
    no model here), so a question never searches the archive as it was before the step."""
    from contacts import circles, cli, memoria, text_index
    from contacts.web import updates_api

    seen = []
    monkeypatch.setattr(cli, "main", lambda argv: seen.append(argv[0]))
    monkeypatch.setattr(circles, "build", lambda *a, **k: None)
    monkeypatch.setattr(text_index, "sync", lambda *a, **k: seen.append("messages index"))
    monkeypatch.setattr(memoria, "refresh", lambda **k: seen.append(("ask index", k)))
    monkeypatch.setattr(updates_api, "_main_base", lambda: True)
    monkeypatch.setattr(updates_api, "_marking_imported", lambda con: contextlib.nullcontext())
    monkeypatch.setattr(updates_api, "_run_identify", lambda con: seen.append("identify"))
    monkeypatch.setattr(updates_api.data, "tables", lambda con: set())
    monkeypatch.setattr(updates_api.data, "optional", lambda name: object())
    con = object()
    for key in ("pessoas", "identify", "atualizar_rapido"):
        seen.clear()
        updates_api.run_step(con, key)
        assert seen[-2:] == ["messages index", ("ask index", {"con": con})], key
        assert "people" in seen[:-2]
    seen.clear()
    updates_api.run_step(con, "matches")            # people joined: the passages name who they are now
    assert seen == ["matches", "people", ("ask index", {"con": con})]
    monkeypatch.setattr("contacts.ties.build", lambda *a, **k: None)
    for key in ("emails", "lacos"):                 # steps that leave the messages and the people as they were
        seen.clear()
        updates_api.run_step(con, key)
        assert not any(isinstance(item, tuple) for item in seen), key


def test_online_mark_matches_what_each_step_runs(monkeypatch):
    """One rule: a step is marked online exactly when what it runs looks something up outside."""
    from contacts import circles, cli, closeness, orgs, settings, ties
    from contacts.web import updates_api

    argv_seen = []
    monkeypatch.setattr(cli, "main", lambda argv: argv_seen.append(list(argv)))
    for mod, name in ((circles, "build"), (ties, "build"), (orgs, "name_rules"),
                      (orgs, "person_name_guard"), (closeness, "build")):
        monkeypatch.setattr(mod, name, lambda *a, **k: None)
    monkeypatch.setattr(updates_api, "_main_base", lambda: True)
    monkeypatch.setattr(updates_api.data, "tables", lambda con: set())
    monkeypatch.setattr(updates_api.data, "optional", lambda name: object())

    def asks_outside(argv) -> bool:
        return "--dns" in argv or argv[:1] == ["enrich"]

    for dns in (False, True):
        settings.save({"online.dns": dns})
        for key in updates_api.STEP_INFO:
            argv_seen.clear()
            updates_api.run_step(None, key)
            ran_online = any(asks_outside(a) for a in argv_seen)
            # "Verificar e-mails (com DNS)" is offered only once DNS is on: always marked.
            expected = ran_online or key == "emails_dns"
            assert updates_api.is_online(key) is expected, (key, dns)


def test_applying_the_decisions_rebuilds_people_and_nothing_waits_after(base):
    # Last in this file: it rebuilds the people of the shared demo base.
    from contacts import db

    item = get(base, "/api/review/matches?limit=3")["items"][0]
    assert call(base, f"/api/review/matches/{item['id']}", {"same": True})[0] == 200
    assert get(base, "/api/decisions/pending")["waiting"] >= 1
    status, _, r = call(base, "/api/people/rebuild", {})
    assert status == 200
    job = wait(base, r["job"])
    assert job["status"] == "done" and job["result"]["uids"] == [], job
    assert job["meta"] == {"kind": "rebuild"} and job["result"]["circles_built"] is True
    assert "laços e círculos" in job["result"]["message"]
    assert get(base, "/api/decisions/pending")["waiting"] == 0
    # Confirmed emails from `this_is_me` had message_flags.from_me updated during rebuild,
    # and claimed non-email identities merged into is_me = 1.
    con = db.connect()
    try:
        stale = con.execute(
            "SELECT COUNT(*) FROM addresses ad JOIN me ON me.email = ad.email"
            " JOIN message_addresses ma ON ma.address_id = ad.id AND ma.role = 'from'"
            " JOIN message_flags f ON f.message_id = ma.message_id"
            " WHERE me.confirmed = 1 AND f.from_me = 0").fetchone()[0]
        assert stale == 0
        claimed = {i for (i,) in con.execute("SELECT identity_id FROM me_identities")}
        me_ids = {i for (i,) in con.execute(
            "SELECT pi.identity_id FROM people p JOIN person_identities pi ON pi.person_id = p.id WHERE p.is_me = 1")}
        assert claimed <= me_ids
    finally:
        con.close()


def test_a_rebuild_whose_circles_fail_says_the_circles_were_not_built(base, monkeypatch):
    # The empty Circles and Ties screens read this flag: "done" alone would bring them back empty
    # with a success message.
    from contacts import circles, cli

    def broken(*args, **kwargs):
        raise RuntimeError("falha inventada")

    monkeypatch.setattr(cli, "main", lambda argv=None: None)   # the people as they are: only the circles matter
    monkeypatch.setattr(circles, "build", broken)
    status, _, r = call(base, "/api/people/rebuild", {})
    assert status == 200
    job = wait(base, r["job"])
    assert job["status"] == "done", job
    assert job["result"]["circles_built"] is False
    assert "laços e círculos" not in job["result"]["message"]


def test_batch_role_adds_to_the_owner_roles_and_skips_who_cannot_take_it(base, monkeypatch):
    from contacts.web import actions

    rows = get(base, "/api/people?size=10&circle=ranking")["rows"]
    u1, u2 = rows[2]["uid"], rows[3]["uid"]
    assert call(base, f"/api/person/{u1}/roles", {"roles": {"familia": "atual", "colega": "passado"}})[0] == 200
    status, _, r = call(base, "/api/people/batch", {"uids": [u1], "action": "role", "value": "amigo"})
    assert status == 200
    owner = {x["tag"] for x in get(base, f"/api/person/{u1}")["roles"] if x["source"] == "owner"}
    assert {"familia", "colega", "amigo"} <= owner   # the role is added, the others stay
    call(base, "/api/people/batch-undo", {"undo": r["undo"]})

    # One person the action cannot apply to is skipped; the rest is saved and can be undone.
    real = actions.set_kind

    def picky(con, uid, kind):
        if uid == u1:
            raise actions.BadRequest("identidade compartilhada: separe antes")
        return real(con, uid, kind)

    monkeypatch.setattr(actions, "set_kind", picky)
    status, _, r = call(base, "/api/people/batch", {"uids": [u1, u2], "action": "kind", "value": "outro"})
    assert status == 200 and r["count"] == 1 and r["skipped"] == 1 and [x["uid"] for x in r["undo"]] == [u2]
    monkeypatch.setattr(actions, "set_kind", real)
    assert call(base, "/api/people/batch-undo", {"undo": r["undo"]})[0] == 200


def test_update_steps_never_import_real_sources_into_another_base():
    from contacts import db, i18n
    from contacts.web import actions, updates_api

    assert not updates_api._main_base()   # the tests run on a scratch base
    with pytest.raises(actions.BadRequest):
        updates_api.run_step(db.connect(), "importar")
    with i18n.using("en"):
        with pytest.raises(actions.BadRequest, match="main database"):
            updates_api.run_step(db.connect(), "importar")


def test_updates_and_data_endpoints_speak_english(base, monkeypatch):
    from contacts import db, i18n
    from contacts.web import data, updates_api

    # 1. data.age_label and data.shut_reasons in English
    with i18n.using("en"):
        assert data.age_label(0) == "today"
        assert data.age_label(1) == "1 day ago"
        assert data.age_label(33) == "33 days ago"
        assert data.age_label(95) == "3 months ago"
        assert data.age_label(400) == "1 year ago"
        assert data.age_label(800) == "2 years ago"

    pid, uid, ids = _person(base, 11, "NOT EXISTS (SELECT 1 FROM do_not_contact d JOIN person_identities pi"
                                      " ON pi.identity_id = d.identity_id WHERE pi.person_id = p.id)")
    con = db.connect()
    con.executemany("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                    " VALUES (?, ?, 1700000001, ?, 'out', 0)",
                    [("twitter", "block", ids[0]), ("whatsapp", "mute", ids[-1])])
    con.commit()
    try:
        with i18n.using("en"):
            assert data.shut_reasons(con, [pid])[pid] == "blocked or muted on Twitter and WhatsApp"
        status, _, people_en = call(base, "/api/people?size=500", lang="en")
        assert status == 200
        row = next(r for r in people_en["rows"] if r["uid"] == uid)
        assert row["shut_reason"] == "blocked or muted on Twitter and WhatsApp"
    finally:
        con.execute("DELETE FROM social_events WHERE ts = 1700000001 AND identity_id IN (?, ?)", (ids[0], ids[-1]))
        con.commit()
        con.close()

    # 2. /api/sources and /api/sources/run in English (including job progress/completion & backup error)
    status, _, src_en = call(base, "/api/sources", lang="en")
    assert status == 200
    gmail = next(s for s in src_en["sources"] if s["key"] == "gmail")
    assert gmail["age_label"].endswith("ago")
    steps_en = {s["key"]: s for s in src_en["steps"]}
    assert steps_en["importar"]["label"] == "Import sources"
    assert steps_en["pessoas"]["label"] == "People"
    assert steps_en["historias"]["label"] == "Stories"
    assert steps_en["juiz"]["label"] == "Duplicate judge"
    assert steps_en["importar"]["status_label"] in ("up to date", "out of date", "never run")
    assert [s["label"] for s in src_en["fast_chain"]] == [
        "Import sources", "People", "Duplicate candidates", "Emails", "Circles"]

    status, _, err = call(base, "/api/sources/run", {}, lang="en")
    assert status == 400 and err["error"] == "choose what to update"
    status, _, err = call(base, "/api/sources/run", {"step": "nao_existe"}, lang="en")
    assert status == 400 and err["error"] == "unknown step: nao_existe"
    status, _, err = call(base, "/api/sources/run", {"step": "historias"}, lang="en")
    assert status == 400 and "confirm" in err["error"]
    status, _, err = call(base, "/api/sources/run", {"step": "tudo_rapido"}, lang="en")
    assert status == 400 and err["error"] == "confirm before updating everything"

    monkeypatch.setattr(updates_api, "run_step", lambda con, key: None)
    monkeypatch.setattr(updates_api, "run_backup", lambda: None)
    status, _, started = call(base, "/api/sources/run", {"steps": ["circulos", "lacos"]}, lang="en")
    assert status == 200
    done = wait(base, started["job"])
    assert done["status"] == "done" and done["label"] == "update 2 steps" and done["detail"] == "Done."
    assert done["result"]["message"] == "Done: Circles, Ties."

    monkeypatch.setattr(updates_api, "run_backup", lambda: (_ for _ in ()).throw(SystemExit(2)))
    status, _, started = call(base, "/api/sources/run", {"step": "lacos"}, lang="en")
    assert status == 200
    failed = wait(base, started["job"])
    assert failed["status"] == "error" and failed["error"] == "The backup failed (code 2); nothing was changed."

    # 3. /api/preferences and /api/home in English
    status, _, prefs_en = call(base, "/api/preferences", lang="en")
    assert status == 200 and prefs_en["groups"][0]["label"] == "You"
    assert any(s["key"] == "me" and s["label"] == "Your email addresses" for s in prefs_en["settings"])
    status, _, home_en = call(base, "/api/home", lang="en")
    assert status == 200 and home_en["layers"][0]["label"] == "people you talked with"
    with i18n.using("en"):
        assert data.estimate_view({"socio": (0.85, "hoje", "", None)})[0]["label"] == "business partner"
        assert data.estimate_view({"desconhecido": (0.8, "hoje", "", None)})[0]["label"] == "none of these roles"


def test_hosts_the_owner_listed_are_let_in_and_only_them(base, monkeypatch):
    """`web_hosts`: his machine's name on a private network (Tailscale serve, HTTPS) works for
    pages and for POSTs from that page; any other name is still refused."""
    from contacts.web import server
    real = server.settings.get
    monkeypatch.setattr(server.settings, "get",
                        lambda key: ["maquina.exemplo.ts.net"] if key == "web_hosts" else real(key))
    assert call(base, "/api/home", host="maquina.exemplo.ts.net")[0] == 200
    assert call(base, "/api/home", host="evil.example")[0] == 403
    path = "/api/person/xx/note"
    assert call(base, path, {"note": "x"}, origin="https://evil.example")[0] == 403
    assert call(base, path, {"note": "x"}, origin="https://maquina.exemplo.ts.net")[0] != 403


def test_people_list_filters_by_language_and_by_words_said(base):
    meta = get(base, "/api/meta")
    assert isinstance(meta["person_langs"], list)
    if meta["person_langs"]:
        lang = meta["person_langs"][0]
        some = get(base, f"/api/people?lang={lang}&size=500")
        assert 0 < some["total"] <= get(base, "/api/people?size=1")["total"]
    assert get(base, "/api/people?lang=xx")["total"] == 0
    assert get(base, "/api/people?word=palavraquenaoexiste")["total"] == 0
    everyone = get(base, "/api/people?size=1")["total"]
    assert get(base, "/api/people?word=oi")["total"] <= everyone


def test_list_address_import_and_people_list_out_api(base):
    from contacts import db

    con = db.connect()
    sample = con.execute(
        "SELECT p.uid, i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
        " JOIN identities i ON i.id = pi.identity_id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND i.kind = 'email'"
        " GROUP BY p.id ORDER BY p.id LIMIT 3"
    ).fetchall()
    con.close()
    assert len(sample) == 3
    wanted_uids = {u for u, _ in sample}
    csv_text = "email,status\n" + "\n".join(f"{addr},active" for _, addr in sample) + "\nforadabase1@blog.example,active\nforadabase2@blog.example,free\n"

    status, _, made = call(base, "/api/lists", {"name": "Assinantes API"})
    assert status == 200
    lid = made["id"]
    try:
        assert call(base, f"/api/lists/{lid}/addresses", {"text": 123})[0] == 400
        assert call(base, f"/api/lists/{lid}/addresses", {"text": "", "mode": "bogus"})[0] == 400
        assert call(base, "/api/lists/999999/addresses", {"text": ""})[0] == 404

        st, _, counts = call(base, f"/api/lists/{lid}/addresses", {"text": csv_text, "mode": "add"})
        assert st == 200
        assert counts["read"] == 5 and counts["new"] == 5 and counts["already_there"] == 0
        assert counts["people_matched"] == 3 and counts["unmatched"] == 2
        assert "foradabase1@blog.example" not in json.dumps(counts)

        detail = get(base, f"/api/lists/{lid}")
        assert detail["n"] == 3 and detail["n_addresses"] == 5 and detail["n_matched"] == 3
        assert {r["uid"] for r in detail["rows"]} == wanted_uids

        everyone = get(base, "/api/people?size=500")
        in_res = get(base, f"/api/people?list={lid}&size=500")
        out_res = get(base, f"/api/people?list={lid}&list_out=1&size=500")
        in_uids = {r["uid"] for r in in_res["rows"]}
        out_uids = {r["uid"] for r in out_res["rows"]}
        assert in_res["total"] == 3 and in_uids == wanted_uids
        assert out_res["total"] == everyone["total"] - 3
        assert not (in_uids & out_uids) and (in_uids | out_uids) == {r["uid"] for r in everyone["rows"]}

        # Combined with another filter (circle=ranking), list and list_out partition the filtered people.
        ranked = get(base, "/api/people?circle=ranking&size=500")
        r_in = get(base, f"/api/people?circle=ranking&list={lid}&size=500")
        r_out = get(base, f"/api/people?circle=ranking&list={lid}&list_out=1&size=500")
        assert r_in["total"] + r_out["total"] == ranked["total"]
        assert ({r["uid"] for r in r_in["rows"]} | {r["uid"] for r in r_out["rows"]}) == {r["uid"] for r in ranked["rows"]}

        st2, _, replaced = call(base, f"/api/lists/{lid}/addresses", {"text": sample[0][1], "mode": "replace"})
        assert st2 == 200 and replaced["n_addresses"] == 1 and replaced["n"] == 1
    finally:
        call(base, f"/api/lists/{lid}/delete", {})


def test_list_addresses_without_a_person_are_listed_linked_and_set_aside_api(base):
    """The queue of imported addresses nobody has: listed with candidates (no person id), linked
    to a person (the address becomes theirs and they are in the list; undone by removing it),
    set aside and brought back; bad requests are 400 and unknown lists or people 404."""
    from contacts import db

    con = db.connect()
    uid, name = con.execute(
        "SELECT p.uid, p.name FROM people p WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.name LIKE '% %'"
        " ORDER BY p.id LIMIT 1").fetchone()
    con.close()
    lid = call(base, "/api/lists", {"name": "Sem pessoa API"})[2]["id"]
    try:
        text = f"Name,Email\n{name},Novo.Endereco@Assinantes.example\n,ninguem.aqui@assinantes.example\n"
        counts = call(base, f"/api/lists/{lid}/addresses", {"text": text})[2]
        assert counts["unmatched"] == 2 and counts["n_unmatched"] == 2 and counts["n_aside"] == 0
        assert "assinantes.example" not in json.dumps(counts)
        found = get(base, f"/api/lists/{lid}/unmatched")
        assert found["total"] == 2 and found["aside"] == 0
        assert [i["written"] for i in found["items"]] == ["ninguem.aqui@assinantes.example", "novo.endereco@assinantes.example"]
        named = found["items"][1]
        assert named["hint"] == name and uid in [c["uid"] for c in named["candidates"]]
        assert all(i["linkable"] for i in found["items"])
        assert all("pid" not in c and c["why"] == "file" and "main_role" in c for c in named["candidates"])
        assert len(get(base, f"/api/lists/{lid}/unmatched?limit=1")["items"]) == 1
        assert call(base, f"/api/lists/{lid}/unmatched?limit=muitos")[0] == 400
        assert call(base, "/api/lists/999999/unmatched")[0] == 404

        link = f"/api/lists/{lid}/link"
        assert call(base, link, {"address": "novo.endereco@assinantes.example"})[0] == 400
        assert call(base, link, {"address": "fora.da.lista@assinantes.example", "uid": uid})[0] == 400
        assert call(base, link, {"address": "novo.endereco@assinantes.example", "uid": "pnaoexiste"})[0] == 404
        assert call(base, "/api/lists/999999/link", {"address": "novo.endereco@assinantes.example", "uid": uid})[0] == 404
        org = db.connect().execute("SELECT uid FROM people WHERE kind != 'pessoa' AND is_me = 0 LIMIT 1").fetchone()
        if org:   # an address is linked to a person, never to a company's entry
            st, _, err = call(base, link, {"address": "novo.endereco@assinantes.example", "uid": org[0]})
            assert st == 400 and err["code"] == "not_a_person"
        st, _, linked = call(base, link, {"address": "novo.endereco@assinantes.example", "uid": uid})
        assert st == 200 and linked["email"] == "novo.endereco@assinantes.example" and linked["uid"] == uid
        assert linked["name"] == name and linked["in_list"] is True and linked["n"] == 1 and linked["n_unmatched"] == 1
        assert [r["uid"] for r in get(base, f"/api/lists/{lid}")["rows"]] == [uid]
        assert call(base, link, {"address": "novo.endereco@assinantes.example", "uid": uid})[0] == 400   # already theirs
        # "Desfazer": the address leaves the person and waits again.
        assert call(base, f"/api/person/{uid}/remove-email", {"email": linked["email"]})[0] == 200
        assert get(base, f"/api/lists/{lid}")["n"] == 0 and get(base, f"/api/lists/{lid}/unmatched")["total"] == 2

        aside = f"/api/lists/{lid}/aside"
        assert call(base, aside, {"address": "ninguem.aqui@assinantes.example"})[0] == 400
        assert call(base, aside, {"address": "fora.da.lista@assinantes.example", "aside": True})[0] == 400
        assert call(base, "/api/lists/999999/aside", {"address": "ninguem.aqui@assinantes.example", "aside": True})[0] == 404
        st, _, put = call(base, aside, {"address": "ninguem.aqui@assinantes.example", "aside": True})
        assert st == 200 and put["aside"] is True and put["before"] is False and put["n_unmatched"] == 1 and put["n_aside"] == 1
        assert [i["written"] for i in get(base, f"/api/lists/{lid}/unmatched")["items"]] == ["novo.endereco@assinantes.example"]
        assert [i["written"] for i in get(base, f"/api/lists/{lid}/unmatched?aside=1")["items"]] == ["ninguem.aqui@assinantes.example"]
        assert call(base, aside, {"address": "ninguem.aqui@assinantes.example", "aside": False})[2]["n_unmatched"] == 2
        # An address a person cannot have (two dots in a row) says so: the page offers no link for it.
        call(base, f"/api/lists/{lid}/addresses", {"text": "dois..pontos@assinantes.example"})
        odd = [i for i in get(base, f"/api/lists/{lid}/unmatched")["items"] if i["written"].startswith("dois")]
        assert [i["linkable"] for i in odd] == [False]
        assert call(base, link, {"address": "dois..pontos@assinantes.example", "uid": uid})[0] == 400
    finally:
        call(base, f"/api/lists/{lid}/delete", {})


def test_owner_add_and_remove_email_api(base):
    from contacts import db, deliverability

    con = db.connect()
    try:
        owner_row = con.execute("SELECT uid FROM people WHERE is_me = 1 LIMIT 1").fetchone()
        owner_email_row = con.execute("SELECT email FROM me WHERE confirmed IS NOT 0 LIMIT 1").fetchone()
        no_mail = con.execute(
            "SELECT p.uid, p.id FROM people p"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND COALESCE(p.n_emails, 0) = 0"
            " AND EXISTS (SELECT 1 FROM person_identities pi WHERE pi.person_id = p.id)"
            " ORDER BY p.id LIMIT 1"
        ).fetchone()
        with_mail = con.execute(
            "SELECT p.uid, p.name, i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND i.kind = 'email'"
            " ORDER BY p.id LIMIT 2"
        ).fetchall()
        con.execute("CREATE TABLE IF NOT EXISTS email_lists (address_id INTEGER PRIMARY KEY, email TEXT, why TEXT)")
        con.execute("INSERT OR REPLACE INTO email_lists VALUES (999999, 'turma@listas.example', 'nome de lista')")
        con.commit()
    finally:
        con.close()

    assert owner_row and owner_email_row and no_mail and len(with_mail) == 2
    uid_me, owner_email = owner_row[0], owner_email_row[0]
    uid_target, pid_target = no_mail
    uid_other, name_other, email_other = with_mail[0]
    uid_with_mail, _, existing_email = with_mail[1]
    added = "nova.manual@exemplo.example"

    try:
        # Validation failures, each with its own code.
        st, _, err = call(base, f"/api/person/{uid_target}/add-email", {"email": "nao-e-email"})
        assert st == 400 and err["code"] == "invalid_email"

        st, _, err = call(base, f"/api/person/{uid_target}/add-email", {"email": owner_email})
        assert st == 400 and err["code"] == "owner_email"

        st, _, err = call(base, f"/api/person/{uid_target}/add-email", {"email": "turma@listas.example"})
        assert st == 400 and err["code"] == "email_list"

        st, _, err = call(base, f"/api/person/{uid_target}/add-email", {"email": email_other})
        assert st == 400 and err["code"] == "email_on_other_person"
        assert err["other"] == {"uid": uid_other, "name": name_other or ""}

        st, _, err = call(base, f"/api/person/{uid_me}/add-email", {"email": added})
        assert st == 400 and err["code"] == "is_owner"

        st, _, err = call(base, f"/api/person/{uid_with_mail}/add-email", {"email": existing_email})
        assert st == 400 and err["code"] == "already_on_person"

        # English error message when X-Contatos-Lang: en is sent.
        st_en, _, err_en = call(base, f"/api/person/{uid_target}/add-email", {"email": "bad"}, lang="en")
        assert st_en == 400 and err_en["code"] == "invalid_email"
        assert "email" in err_en["error"].lower()

        # Add with uppercase, spaces and mailto: -> stored canonical and immediately visible.
        st, _, res = call(base, f"/api/person/{uid_target}/add-email", {"email": f"  MAILTO:{added.upper()}  "})
        assert st == 200 and res["ok"] is True and res["email"] == added and res["status"] == "unknown"

        # Duplicate add on the same person is refused without modifying state.
        st, _, err = call(base, f"/api/person/{uid_target}/add-email", {"email": added})
        assert st == 400 and err["code"] == "already_on_person"

        # Immediately in person_identities, dossier, deliverability, and People search.
        con = db.connect()
        try:
            assert con.execute(
                "SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                " WHERE pi.person_id = ? AND i.kind = 'email' AND i.value = ?",
                (pid_target, added),
            ).fetchone()
            assert deliverability.best_email(con, pid_target) == (added, "unknown")
        finally:
            con.close()

        dos = get(base, f"/api/person/{uid_target}")
        entry = next(i for i in dos["identities"] if i["kind"] == "email" and i["value"] == added)
        assert entry["added_by_owner"] is True
        assert entry["status"] == "unknown"
        assert entry["status_reason"] == "adicionado por você"
        assert entry["status_by_owner"] is False
        assert any(r["channel"] == "email" and r["value"] == added for r in dos["reach"])

        dos_en = call(base, f"/api/person/{uid_target}", lang="en")[2]
        entry_en = next(i for i in dos_en["identities"] if i["kind"] == "email" and i["value"] == added)
        assert entry_en["status_reason"] == "added by you"

        found = get(base, f"/api/people?q={added}")
        assert found["total"] == 1 and found["rows"][0]["uid"] == uid_target
        assert found["rows"][0]["email_status"] == "unknown"

        # Confirm / undo verdicts still work on owner-added emails.
        st, _, _ = call(base, f"/api/person/{uid_target}/email", {"email": added, "verdict": "ok"})
        assert st == 200
        entry_ok = next(i for i in get(base, f"/api/person/{uid_target}")["identities"] if i["value"] == added)
        assert entry_ok["status"] == "active" and entry_ok["status_by_owner"] is True and entry_ok["added_by_owner"] is True

        st, _, _ = call(base, f"/api/person/{uid_target}/email", {"email": added, "verdict": None})
        assert st == 200
        entry_back = next(i for i in get(base, f"/api/person/{uid_target}")["identities"] if i["value"] == added)
        assert entry_back["status"] == "unknown" and entry_back["status_reason"] == "adicionado por você"

        # Removing an email that was NOT added by the owner is refused.
        st, _, err = call(base, f"/api/person/{uid_with_mail}/remove-email", {"email": existing_email})
        assert st == 400 and err["code"] == "not_owner_added"

        # Removing the owner-added email deletes both durable and live rows.
        st, _, rem = call(base, f"/api/person/{uid_target}/remove-email", {"email": added})
        assert st == 200 and rem["ok"] is True and rem["email"] == added
        assert not any(i["value"] == added for i in get(base, f"/api/person/{uid_target}")["identities"])
        assert get(base, f"/api/people?q={added}")["total"] == 0
    finally:
        con = db.connect()
        try:
            con.execute("DELETE FROM email_lists WHERE address_id = 999999")
            con.execute("DELETE FROM owner_identities WHERE kind = 'email' AND value = ?", (added,))
            con.execute("DELETE FROM email_owner WHERE email = ?", (added,))
            con.commit()
        finally:
            con.close()



def test_sources_steps_status_reports_outdated_stories_without_calling_model(base, monkeypatch):
    from contacts import db, evaluate, settings, story, topics
    from contacts.web import updates_api

    # Block any model call to guarantee steps_status and `contacts status` never touch Ollama.
    monkeypatch.setattr(topics, "chat", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("model called")))
    monkeypatch.setattr(evaluate, "noul", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("model called")))

    settings.save({"story_reader_model": "leitor:1b", "story_writer_model": "escritor:2b"})
    src = get(base, "/api/sources")
    hist = next(s for s in src["steps"] if s["key"] == "historias")
    assert hist["status"] == "desatualizado"
    assert "atrasad" in hist["detail"]
    assert hist["model"] == "leitor:1b · escritor:2b"
    assert hist["pending"] > 0

    con = db.connect()
    try:
        st = story.story_status(con)
        assert st["outdated"] > 0
        steps_en = updates_api.steps_status(con)
    finally:
        con.close()
    assert any(s["key"] == "historias" for s in steps_en)


# ---------------------------------------------------------------- first-run intake API


def test_intake_demo_refuses_uploads_and_meta_reports_not_first_run(base):
    import http.client
    from urllib.parse import urlsplit

    meta = get(base, "/api/meta")
    assert meta["setup"] == {"first_run": False}

    # Demo base refuses PUT /api/intake/upload with a clear message
    u = urlsplit(base)
    port = u.port
    conn = http.client.HTTPConnection(u.hostname, port, timeout=10)
    try:
        body = b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Teste Demo\r\nEND:VCARD\r\n"
        conn.request(
            "PUT",
            "/api/intake/upload?name=contacts.vcf",
            body=body,
            headers={
                "Host": f"127.0.0.1:{port}",
                "Origin": base,
                "Cookie": f"contatos_{port}={KEYS[base]}",
                "Content-Length": str(len(body)),
            },
        )
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 400 and payload["code"] == "not_main_base"
    finally:
        conn.close()


def test_intake_chunked_upload_over_1mb_security_and_end_to_end_build(tmp_path, monkeypatch):
    import http.client
    import io
    import zipfile
    from urllib.parse import urlsplit

    from contacts import (
        db,
        ingest,
        paths,
        pipeline,
        settings,
        sources,
        sources_facebook as fb,
        sources_icq as icq,
        sources_twitter as tw,
    )
    from test_ingest import InlinePool
    from test_intake import make_gmail_mbox, make_vcard

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    mbox_file = takeout_dir / "all-mail.mbox"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", mbox_file)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    for mod in (sources, fb, icq, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)
    monkeypatch.setattr(ingest.mp, "Pool", InlinePool)

    # Orphan .part left by a previous crashed run must be cleaned up on server startup.
    intake_staging = data_dir / "intake"
    intake_staging.mkdir(parents=True)
    orphan = intake_staging / "orphan123.part"
    orphan.write_bytes(b"stale partial upload")

    settings.reset_cache()
    db.invalidate_init_cache()
    db.connect().close()

    srv, url = start_server()
    try:
        assert not orphan.exists()
        u = urlsplit(url)
        port = u.port
        cookie = f"contatos_{port}={KEYS[url]}"

        # Fresh main base reports first_run = True
        assert get(url, "/api/meta")["setup"] == {"first_run": True}
        assert get(url, "/api/intake")["first_run"] is True

        # Security gates on PUT /api/intake/upload: wrong key, Host, and Origin are refused
        def raw_put(path, chunks, *, headers=None, declared_len=None, half_close=False):
            import socket

            total = sum(len(c) for c in chunks) if declared_len is None else declared_len
            conn = http.client.HTTPConnection(u.hostname, port, timeout=15)
            try:
                conn.putrequest("PUT", path, skip_host=True)
                hdrs = {
                    "Host": f"127.0.0.1:{port}",
                    "Origin": url,
                    "Cookie": cookie,
                    "Content-Length": str(total),
                    **(headers or {}),
                }
                for hk, hv in hdrs.items():
                    if hv is not None:
                        conn.putheader(hk, hv)
                conn.endheaders()
                for chunk in chunks:
                    conn.send(chunk)
                if half_close and conn.sock is not None:
                    conn.sock.shutdown(socket.SHUT_WR)
                resp = conn.getresponse()
                raw = resp.read()
                return resp.status, json.loads(raw or b"{}")
            finally:
                conn.close()

        assert raw_put("/api/intake/upload?name=a.vcf", [b"x"], headers={"Cookie": None})[0] == 401
        assert raw_put("/api/intake/upload?name=a.vcf", [b"x"], headers={"Host": f"evil.example:{port}"})[0] == 403
        assert raw_put("/api/intake/upload?name=a.vcf", [b"x"], headers={"Origin": "http://evil.example"})[0] == 403

        # Mismatched Content-Length (fewer bytes than declared / dropped upload) deletes the .part file
        st_short, err_short = raw_put(
            "/api/intake/upload?name=cut.zip", [b"PK\x03\x04half"], declared_len=50_000, half_close=True
        )
        assert st_short == 400 and err_short["code"] == "size_mismatch"
        assert list(intake_staging.glob("*.part")) == []

        # Sending more bytes than Content-Length also refuses and deletes the .part file
        st_long, err_long = raw_put(
            "/api/intake/upload?name=extra.zip", [b"PK\x03\x04too-many-bytes"], declared_len=4, half_close=True
        )
        assert st_long == 400 and err_long["code"] == "size_mismatch"
        assert list(intake_staging.glob("*.part")) == []

        # Build a > 1.2 MB synthetic Takeout zip (exceeding the 1 MB JSON POST limit) and stream it in chunks
        big_zip_buf = io.BytesIO()
        # Use ZIP_STORED so the zip archive itself is well above 1 MB on the wire.
        base_msgs = make_gmail_mbox(4, owner="dono@mail.example")
        pad_msg = (
            b"From 1700000000000000999@xxx Thu Dec 02 15:01:35 +0000 2021\n"
            b"X-GM-THRID: 1700000000000000999\n"
            b"X-Gmail-Labels: Inbox\n"
            b"Date: Tue, 06 Mar 2018 11:00:00 +0000\n"
            b"Message-ID: <big-pad@mail.example>\n"
            b"From: Clara Inventada <clara@amigo.example>\n"
            b"To: dono@mail.example\n"
            b"Subject: arquivo grande\n\n"
            + (b"Linha inventada para testar envio maior que um megabyte.\n" * 24_000)
            + b"\n"
        )
        with zipfile.ZipFile(big_zip_buf, "w", compression=zipfile.ZIP_STORED) as z:
            z.writestr("Takeout/Mail/All mail.mbox", base_msgs + pad_msg)
        big_bytes = big_zip_buf.getvalue()
        assert len(big_bytes) > 1_200_000

        piece = 256 * 1024
        pieces = [big_bytes[i : i + piece] for i in range(0, len(big_bytes), piece)]
        st_up, up_gmail = raw_put("/api/intake/upload?name=takeout-2026.zip&hint=gmail", pieces)
        assert st_up == 200 and up_gmail["ok"] is True and up_gmail["kind"] == "gmail"
        assert up_gmail["size"] == len(big_bytes)
        assert list(intake_staging.glob("*.part")) == []

        # Accept the Gmail upload -> placed in data/takeout/
        st_acc, _, acc_gmail = call(url, "/api/intake/accept", {"id": up_gmail["id"], "kind": "gmail"})
        assert st_acc == 200 and acc_gmail["ok"] is True
        assert list(takeout_dir.glob("*.zip"))

        # Upload & accept a synthetic .vcf address book too
        vcf_path = make_vcard(tmp_path / "c.vcf", name="Clara Inventada", email="clara@amigo.example")
        vcf_bytes = vcf_path.read_bytes()
        st_vcf, up_vcf = raw_put("/api/intake/upload?name=contacts.vcf", [vcf_bytes])
        assert st_vcf == 200 and up_vcf["kind"] == "contacts"
        assert call(url, "/api/intake/accept", {"id": up_vcf["id"], "kind": "contacts"})[0] == 200

        # Without owner email seed, build asks for the owner's email address first
        st_no_me, _, err_no_me = call(url, "/api/intake/build", {})
        assert st_no_me == 400 and err_no_me["code"] == "needs_owner_email"

        # End-to-end build with owner email -> extracts, prunes internal zip copy, indexes, identifies, imports, builds people
        st_build, _, started = call(url, "/api/intake/build", {"email": "dono@mail.example"})
        assert st_build == 200 and started["job"]
        assert started["steps"][:3] == ["extrair", "indexar", "identificar"]
        finished = wait(url, started["job"])
        assert finished["status"] == "done", finished

        # Internal Takeout zip copy was pruned after extraction while all-mail.mbox remains
        assert mbox_file.is_file() and list(takeout_dir.glob("*.zip")) == []

        # People exist in the database and appear in /api/people and /api/intake summary
        final_intake = get(url, "/api/intake")
        assert final_intake["summary"]["people"] >= 2
        assert get(url, "/api/people")["total"] == final_intake["summary"]["people"]

        # Simulated local AI info endpoint via `ollama._open`
        class FakeOllama(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        from contacts import ollama

        monkeypatch.setattr(ollama, "_open", lambda _req, *a, **kw: FakeOllama(b'{"models": []}'))
        ai = get(url, "/api/intake/ai")
        assert ai["ollama_running"] is True and ai["ready"] is False and len(ai["missing_models"]) >= 1
    finally:
        srv.shutdown()
        srv.server_close()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_intake_whatsapp_routes_multiple_owner_emails_and_ai_states(tmp_path, monkeypatch):
    import http.client
    import io
    import urllib.error
    from urllib.parse import urlsplit

    from contacts import (
        db,
        ingest,
        intake,
        paths,
        pipeline,
        settings,
        sources,
        sources_facebook as fb,
        sources_icq as icq,
        sources_twitter as tw,
    )
    from contacts.web import desktop_api
    from test_ingest import InlinePool
    from test_intake import (
        make_gmail_zip,
        make_vcard,
        make_whatsapp_chats,
        make_whatsapp_contacts,
        make_whatsapp_export_zip,
    )

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    mbox_file = takeout_dir / "all-mail.mbox"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", mbox_file)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    for mod in (sources, fb, icq, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)
    monkeypatch.setattr(ingest.mp, "Pool", InlinePool)

    settings.reset_cache()
    db.invalidate_init_cache()
    db.connect().close()

    srv, url = start_server()
    try:
        u = urlsplit(url)
        port = u.port
        cookie = f"contatos_{port}={KEYS[url]}"

        def upload_bytes(name: str, raw: bytes) -> dict:
            conn = http.client.HTTPConnection(u.hostname, port, timeout=15)
            try:
                from urllib.parse import urlencode

                conn.request(
                    "PUT",
                    f"/api/intake/upload?{urlencode({'name': name})}",
                    body=raw,
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": url,
                        "Cookie": cookie,
                        "Content-Length": str(len(raw)),
                    },
                )
                resp = conn.getresponse()
                return json.loads(resp.read())
            finally:
                conn.close()

        incoming = tmp_path / "incoming"
        incoming.mkdir()

        # 1. Upload an untitled WhatsApp chat export -> problem whatsapp_who_is_me, resolved via /api/intake/whatsapp-me
        exp_path = make_whatsapp_export_zip(
            incoming / "chat_ambig.zip",
            "[12/04/2024, 10:00:00] Dono Exemplo: Oi Ana!\n[12/04/2024, 10:01:00] Ana Exemplo: Oi!\n",
        )
        up_wa = upload_bytes("_chat.zip", exp_path.read_bytes())
        assert up_wa["ok"] is True and up_wa["kind"] == "whatsapp" and up_wa["detail"]["role"] == "export"
        st_acc, _, acc_wa = call(url, "/api/intake/accept", {"id": up_wa["id"], "kind": "whatsapp"})
        assert st_acc == 200
        wa_card = next(s for s in acc_wa["state"]["sources"] if s["key"] == "whatsapp")
        assert wa_card["problem"] == "whatsapp_who_is_me"
        assert set(wa_card["whatsapp_candidates"]) == {"Dono Exemplo", "Ana Exemplo"}

        st_wme, _, resp_wme = call(url, "/api/intake/whatsapp-me", {"name": "Dono Exemplo"})
        assert st_wme == 200
        wa_card2 = next(s for s in resp_wme["state"]["sources"] if s["key"] == "whatsapp")
        assert wa_card2["status"] == "received" and wa_card2["problem"] is None

        # The screen can only give up an upload that is still waiting: nothing it sends makes the
        # server delete a source that was already placed.
        st_disc, _, _resp = call(url, "/api/intake/discard", {"kind": "whatsapp"})
        assert st_disc == 400
        placed = sources_dir / "whatsapp" / "exports"
        assert any(placed.iterdir())

        # A named WhatsApp export + vCard + Gmail Takeout
        named_exp = make_whatsapp_export_zip(
            incoming / "WhatsApp Chat - Ana Exemplo.zip",
            "[12/04/2024, 10:00:00] Dono Exemplo: Oi Ana!\n[12/04/2024, 10:01:00] Ana Exemplo: Tudo ótimo!\n",
        )
        up_wa2 = upload_bytes("WhatsApp Chat - Ana Exemplo.zip", named_exp.read_bytes())
        assert call(url, "/api/intake/accept", {"id": up_wa2["id"], "kind": "whatsapp"})[0] == 200

        vcf = make_vcard(incoming / "contacts.vcf", name="Ana Exemplo", email="ana@amigo.example")
        up_vcf = upload_bytes("contacts.vcf", vcf.read_bytes())
        assert call(url, "/api/intake/accept", {"id": up_vcf["id"], "kind": "contacts"})[0] == 200

        gm = make_gmail_zip(incoming / "takeout.zip", n_messages=2)
        up_gm = upload_bytes("takeout.zip", gm.read_bytes())
        assert call(url, "/api/intake/accept", {"id": up_gm["id"], "kind": "gmail"})[0] == 200

        # 2. Multiple owner emails in POST /api/intake/build: invalid ones refused with structured list
        st_bad, _, err_bad = call(
            url,
            "/api/intake/build",
            {"emails": ["dono@mail.example", "nao-e-email", "outro_ruim@"]},
        )
        assert st_bad == 400 and err_bad["code"] == "invalid_email"
        assert err_bad["invalid"] == ["nao-e-email", "outro_ruim@"]
        assert settings.get("me") == []

        # Valid list of multiple owner addresses saves all of them and builds end-to-end
        st_ok, _, started = call(
            url,
            "/api/intake/build",
            {"emails": ["dono@mail.example", "dono.antigo@outro.example"]},
        )
        assert st_ok == 200 and started["job"]
        finished = wait(url, started["job"])
        assert finished["status"] == "done", finished
        assert settings.get("me") == ["dono@mail.example", "dono.antigo@outro.example"]

        # Adding another owner address via POST /api/intake/me {"action": "add"}
        st_add, _, resp_add = call(url, "/api/intake/me", {"email": "terceiro@dominio.example", "action": "add"})
        assert st_add == 200
        assert "terceiro@dominio.example" in resp_add["state"]["owner_emails"]

        # 3. POST /api/intake/whatsapp-local: refused outside Mac app, runs background job inside Mac app
        monkeypatch.setattr(desktop_api, "SHELL", None)
        st_na, _, err_na = call(url, "/api/intake/whatsapp-local", {})
        assert st_na == 400 and err_na["code"] == "not_available"

        fake_mac_dir = tmp_path / "mac_wa"
        fake_mac_dir.mkdir()
        make_whatsapp_chats(fake_mac_dir / "ChatStorage.sqlite")
        make_whatsapp_contacts(fake_mac_dir / "ContactsV2.sqlite")
        monkeypatch.setattr(desktop_api, "SHELL", object())
        monkeypatch.setattr(intake.sys, "platform", "darwin")
        monkeypatch.setattr(intake, "whatsapp_desktop_dir", lambda: fake_mac_dir)

        st_loc, _, loc_job = call(url, "/api/intake/whatsapp-local", {})
        assert st_loc == 200 and loc_job["job"]
        loc_done = wait(url, loc_job["job"])
        assert loc_done["status"] == "done" and loc_done["result"]["threads"] == 1

        # 4. Three states of GET /api/intake/ai: offline (with error class), missing models, and all ready
        orig_fetch_tags = intake._fetch_ollama_tags
        monkeypatch.setattr(
            intake,
            "_fetch_ollama_tags",
            lambda *_a, **_kw: (_ for _ in ()).throw(TimeoutError("timed out")),
        )
        ai_1 = get(url, "/api/intake/ai")
        assert ai_1["ollama_running"] is False and ai_1["error"] == "TimeoutError"

        monkeypatch.setattr(
            intake,
            "_fetch_ollama_tags",
            lambda *_a, **_kw: [{"name": "modelo-qualquer:7b", "size": 4_000_000_000}],
        )
        ai_2 = get(url, "/api/intake/ai")
        assert ai_2["ollama_running"] is True and ai_2["ready"] is False
        assert ai_2["installed"] == [{"name": "modelo-qualquer:7b", "size": 4_000_000_000, "used": False}]

        all_req = [{"name": m, "size": 3_000_000_000} for m in pipeline.gpu_models()]
        monkeypatch.setattr(intake, "_fetch_ollama_tags", lambda *_a, **_kw: all_req)
        ai_3 = get(url, "/api/intake/ai")
        assert ai_3["ollama_running"] is True and ai_3["ready"] is True and ai_3["missing_models"] == []

        # 5. Remote Ollama host routes (`/api/intake/ai-host`) and model pull job (`/api/intake/ai-pull`)
        import socket

        from contacts import ollama

        ollama.reset_cache()
        monkeypatch.setenv("OLLAMA_HOST", "servidor-casa.ts.net:11434")

        real_getaddrinfo = socket.getaddrinfo

        def fake_dns(host, port, *a, **kw):
            if host in ("127.0.0.1", "localhost"):
                return real_getaddrinfo(host, port, *a, **kw)
            if host == "publico.exemplo":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
            if host == "inexistente.lan":
                raise socket.gaierror("not found")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.64.22.10", 0))]

        monkeypatch.setattr(socket, "getaddrinfo", fake_dns)
        remote_installed = [{"name": next(iter(pipeline.gpu_models())), "size": 2_500_000_000}]
        local_installed = []

        class FakeStream(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        pull_state = {"mode": "ok"}

        def fake_ollama_open(req, timeout=0):
            target = req if isinstance(req, str) else req.full_url
            if target == "http://127.0.0.1:11434/api/tags":
                return FakeStream(json.dumps({"models": local_installed}).encode())
            if target.endswith("/api/tags"):
                return FakeStream(json.dumps({"models": remote_installed}).encode())
            if target.endswith("/api/pull"):
                payload = json.loads(req.data)
                if pull_state["mode"] == "error":
                    return FakeStream(b'{"status":"pulling manifest"}\n{"error":"model not found"}\n')
                remote_installed.append({"name": payload["model"], "size": 1_800_000_000})
                return FakeStream(
                    b'{"status":"pulling manifest"}\n'
                    b'{"status":"downloading","completed":900000000,"total":1800000000}\n'
                    b'{"status":"success"}\n'
                )
            raise AssertionError(f"unexpected Ollama URL {target}")

        monkeypatch.setattr(intake, "_fetch_ollama_tags", orig_fetch_tags)
        monkeypatch.setattr(ollama, "_open", fake_ollama_open)

        # Environment hint appears before acceptance, while active host stays local.
        ai_env = get(url, "/api/intake/ai")
        assert ai_env["host"]["remote"] is False and ai_env["host"]["base"] == ollama.LOCAL
        assert ai_env["env_host"] == "http://servidor-casa.ts.net:11434"

        # Rejecting `env_host` remembers dismissal in meta and keeps local active.
        st_rej, _, resp_rej = call(url, "/api/intake/ai-host", {"host": ""})
        assert st_rej == 200 and resp_rej["ai"]["env_host"] is None and resp_rej["ai"]["host"]["remote"] is False
        assert get(url, "/api/intake/ai")["env_host"] is None

        # Public internet, https://, and unresolvable hosts are refused with structured codes.
        st_pub, _, err_pub = call(url, "/api/intake/ai-host", {"host": "http://publico.exemplo:11434"})
        assert st_pub == 400 and err_pub["code"] == "public_host"
        st_sch, _, err_sch = call(url, "/api/intake/ai-host", {"host": "https://servidor-casa.ts.net:11434"})
        assert st_sch == 400 and err_sch["code"] == "invalid_scheme"
        st_unr, _, err_unr = call(url, "/api/intake/ai-host", {"host": "http://inexistente.lan:11434"})
        assert st_unr == 400 and err_unr["code"] == "unresolvable_host"
        assert settings.get("ollama_host") == ""

        # Accepting private host switches active Ollama and reports both remote and local model lists.
        st_acc, _, resp_acc = call(url, "/api/intake/ai-host", {"host": "http://servidor-casa.ts.net:11434"})
        assert st_acc == 200
        assert resp_acc["ai"]["host"] == {
            "base": "http://servidor-casa.ts.net:11434",
            "address": "servidor-casa.ts.net:11434",
            "remote": True,
        }
        assert len(resp_acc["ai"]["installed"]) == 1 and resp_acc["ai"]["local"]["installed"] == []

        # `/api/intake/ai-pull`: rejects unknown and `:cloud` models, runs background pull for required models.
        st_unk, _, err_unk = call(url, "/api/intake/ai-pull", {"model": "outro:7b"})
        assert st_unk == 400 and err_unk["code"] == "unknown_model"
        st_cld, _, err_cld = call(url, "/api/intake/ai-pull", {"model": "gemma4:cloud"})
        assert st_cld == 400 and err_cld["code"] == "cloud_model"

        missing_one = resp_acc["ai"]["missing_models"][0]
        pull_state["mode"] = "error"
        st_pe, _, job_pe = call(url, "/api/intake/ai-pull", {"model": missing_one})
        assert st_pe == 200
        done_pe = wait(url, job_pe["job"])
        assert done_pe["status"] == "error" and done_pe["meta"]["error_code"] == "ollama_error"

        pull_state["mode"] = "ok"
        st_pok, _, job_pok = call(url, "/api/intake/ai-pull", {"model": missing_one})
        assert st_pok == 200
        done_pok = wait(url, job_pok["job"])
        assert done_pok["status"] == "done" and done_pok["result"]["host"] == "http://servidor-casa.ts.net:11434"
        assert missing_one not in get(url, "/api/intake/ai")["missing_models"]
    finally:
        srv.shutdown()
        srv.server_close()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_intake_instagram_card_pt_en_upload_accept_and_build(tmp_path, monkeypatch):
    import http.client
    from urllib.parse import urlencode, urlsplit

    from contacts import (
        db,
        paths,
        settings,
        sources,
        sources_facebook as fb,
        sources_icq as icq,
        sources_instagram as ig,
        sources_twitter as tw,
    )
    from test_instagram import layout_a_files, write_zip

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", data_dir / "takeout")
    monkeypatch.setattr(paths, "MBOX", data_dir / "takeout" / "all-mail.mbox")
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    for mod in (sources, fb, icq, ig, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)

    settings.reset_cache()
    db.invalidate_init_cache()
    db.connect().close()

    srv, url = start_server()
    try:
        # 1. Card in Portuguese and English
        st_pt = get(url, "/api/intake")
        ig_pt = next(s for s in st_pt["sources"] if s["key"] == "instagram")
        assert "Quem você segue e quem segue você, conversas diretas, amigos próximos." in ig_pt["brings"]
        assert any("JSON" in step for step in ig_pt["steps"])
        assert "vários arquivos .zip" in (ig_pt["note"] or "")

        u = urlsplit(url)
        port = u.port
        cookie = f"contatos_{port}={KEYS[url]}"
        conn = http.client.HTTPConnection(u.hostname, port, timeout=15)
        try:
            conn.request("GET", "/api/intake", headers={"Cookie": cookie, "X-Contatos-Lang": "en"})
            st_en = json.loads(conn.getresponse().read())
        finally:
            conn.close()
        ig_en = next(s for s in st_en["sources"] if s["key"] == "instagram")
        assert "Who you follow and who follows you, direct messages, and close friends." in ig_en["brings"]
        assert any("JSON" in step for step in ig_en["steps"])
        assert "multiple .zip files" in (ig_en["note"] or "")

        # 2. Upload, accept, and build map
        zpath = write_zip(tmp_path / "instagram-inventado.zip", layout_a_files())
        raw = zpath.read_bytes()
        conn = http.client.HTTPConnection(u.hostname, port, timeout=15)
        try:
            conn.request(
                "PUT",
                f"/api/intake/upload?{urlencode({'name': 'instagram-inventado.zip'})}",
                body=raw,
                headers={
                    "Host": f"127.0.0.1:{port}",
                    "Origin": url,
                    "Cookie": cookie,
                    "Content-Length": str(len(raw)),
                },
            )
            up = json.loads(conn.getresponse().read())
        finally:
            conn.close()
        assert up["ok"] is True and up["kind"] == "instagram"

        st_acc, _, acc = call(url, "/api/intake/accept", {"id": up["id"], "kind": "instagram"})
        assert st_acc == 200
        ig_rec = next(s for s in acc["state"]["sources"] if s["key"] == "instagram")
        assert ig_rec["status"] == "received"

        st_b, _, started = call(url, "/api/intake/build", {})
        assert st_b == 200 and started["job"]
        done = wait(url, started["job"])
        assert done["status"] == "done", done

        final_state = get(url, "/api/intake")
        ig_imp = next(s for s in final_state["sources"] if s["key"] == "instagram")
        assert ig_imp["status"] == "imported"
        assert ig_imp["imported"]["messages"] == 6
        assert ig_imp["imported"]["people"] >= 6
    finally:
        srv.shutdown()
        srv.server_close()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_people_gender_filter_counts_overrides_rebuild_and_preference(base):
    from contacts import db, people as people_mod, settings

    meta = get(base, "/api/meta")
    assert meta["gender_enabled"] is True

    listing = get(base, "/api/people?size=500")
    genders = listing["genders"]
    assert set(genders) == {"f", "m", "none"}
    assert genders["f"] > 0 and genders["m"] > 0
    assert genders["f"] + genders["m"] + genders["none"] == listing["total"]

    women = get(base, "/api/people?gender=f&size=500")
    men = get(base, "/api/people?gender=m&size=500")
    unk = get(base, "/api/people?gender=none&size=500")
    assert women["total"] == genders["f"] and men["total"] == genders["m"] and unk["total"] == genders["none"]
    assert not ({r["uid"] for r in women["rows"]} & {r["uid"] for r in men["rows"]})
    # Facet counts stay over the active non-gender filters even when a gender filter is selected
    assert women["genders"] == genders

    # Combined with another filter (circle=proximos), facet counts sum to that slice's total
    close_all = get(base, "/api/people?circle=proximos&size=500")
    close_f = get(base, "/api/people?circle=proximos&gender=f&size=500")
    assert sum(close_all["genders"].values()) == close_all["total"]
    assert close_f["total"] == close_all["genders"]["f"]
    assert close_f["genders"] == close_all["genders"]

    # Pick one identified woman and test override -> clear -> rebuild persistence -> preference off/on -> undo
    target_uid = women["rows"][0]["uid"]
    d0 = get(base, f"/api/person/{target_uid}")
    assert d0["web"]["gender"]["gender"] == "f" and d0["web"]["gender"]["owner_said"] is None
    assert d0["web"]["gender"]["has_auto"] is True      # no correction: the rules' answer is the one shown

    # Override to 'm'
    st, _, r1 = call(base, f"/api/person/{target_uid}/gender", {"gender": "m"})
    assert st == 200 and r1["previous"] is None
    assert r1["gender"]["gender"] == "m" and r1["gender"]["source"] == "owner" and r1["gender"]["owner_said"] == "m"
    assert r1["gender"]["has_auto"] is True             # under the correction the rules still answer
    assert target_uid in {r["uid"] for r in get(base, "/api/people?gender=m&size=500")["rows"]}
    assert target_uid not in {r["uid"] for r in get(base, "/api/people?gender=f&size=500")["rows"]}

    # Clear ('none') keeps person unidentified even across a full people rebuild
    st2, _, r2 = call(base, f"/api/person/{target_uid}/gender", {"gender": "none"})
    assert st2 == 200 and r2["previous"] == "m"
    assert r2["gender"]["gender"] is None and r2["gender"]["owner_said"] == "none"
    assert r2["gender"]["has_auto"] is True
    assert target_uid in {r["uid"] for r in get(base, "/api/people?gender=none&size=500")["rows"]}

    people_mod.build_people()
    d_rebuilt = get(base, f"/api/person/{target_uid}")
    assert d_rebuilt["web"]["gender"]["gender"] is None and d_rebuilt["web"]["gender"]["owner_said"] == "none"

    # Rejects invalid values, owner, and organisations
    assert call(base, f"/api/person/{target_uid}/gender", {"gender": "x"})[0] == 400
    assert call(base, f"/api/person/{target_uid}/gender", {})[0] == 400
    con = db.connect()
    try:
        org_uid = con.execute("SELECT uid FROM people WHERE kind = 'organizacao' AND is_me = 0 LIMIT 1").fetchone()[0]
        me_uid = con.execute("SELECT uid FROM people WHERE is_me = 1 LIMIT 1").fetchone()[0]
    finally:
        con.close()
    assert get(base, f"/api/person/{org_uid}")["web"]["gender"] is None
    assert call(base, f"/api/person/{org_uid}/gender", {"gender": "f"})[0] == 400
    assert call(base, f"/api/person/{me_uid}/gender", {"gender": "f"})[0] == 400

    # Turning off `estimate_gender` via POST /api/preferences hides filter & dossier gender while keeping override
    try:
        st_off, _, _ = call(base, "/api/preferences", {"values": {"estimate_gender": False}})
        assert st_off == 200
        assert get(base, "/api/meta")["gender_enabled"] is False
        assert "genders" not in get(base, "/api/people?size=10")
        assert get(base, "/api/people?gender=f&size=10")["total"] == 0
        assert get(base, f"/api/person/{target_uid}")["web"]["gender"] is None

        st_on, _, _ = call(base, "/api/preferences", {"values": {"estimate_gender": True}})
        assert st_on == 200
        assert get(base, "/api/meta")["gender_enabled"] is True
        assert get(base, f"/api/person/{target_uid}")["web"]["gender"]["owner_said"] == "none"
    finally:
        settings.save({"estimate_gender": True})
        call(base, f"/api/person/{target_uid}/gender", {"gender": None})
        assert get(base, f"/api/person/{target_uid}")["web"]["gender"]["gender"] == "f"


def test_people_list_page_and_route_known_vs_stored_scope(base):
    from urllib.parse import quote

    from contacts import db, kinds, settings
    from contacts.web import data

    con = db.connect()
    try:
        summary = kinds.layers(con)
        assert summary["conhecidas"] > 0 and summary["guardadas"] > 0
        assert summary["conhecidas"] + summary["guardadas"] == summary["pessoas"]

        # Pick a stored person (no direct messages and not yet marked by the owner) with an email.
        kept = kinds.owner_kept(con)
        stored_candidates = con.execute(
            f"SELECT p.id, p.uid, p.name, i.value, MIN(pi.identity_id)"
            f" FROM people p"
            f" JOIN person_identities pi ON pi.person_id = p.id"
            f" JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            f" WHERE p.is_me = 0 AND {kinds.PERSON_ONLY} AND NOT ({kinds.known_condition('p')})"
            f" GROUP BY p.id ORDER BY p.id"
        ).fetchall()
        stored_pid, stored_uid, stored_name, stored_email, stored_anchor = next(
            r for r in stored_candidates if r[0] not in kept
        )

        # 1. Default scope='known' in people_list_page and GET /api/people:
        tot_k, rows_k, genders_k, info_k = data.people_list_page(con, limit=500)
        assert tot_k == summary["conhecidas"]
        assert info_k == {
            "scope": "known",
            "stored_out": summary["guardadas"],
            "stored_in": 0,
            "everyone_pref": False,
        }
        assert stored_uid not in {r["uid"] for r in rows_k}
        assert sum(genders_k.values()) == tot_k

        api_k = get(base, "/api/people?size=500")
        assert api_k["total"] == summary["conhecidas"]
        assert api_k["scope"] == "known" and api_k["stored_out"] == summary["guardadas"] and api_k["stored_in"] == 0
        assert stored_uid not in {r["uid"] for r in api_k["rows"]}
        assert sum(api_k["genders"].values()) == api_k["total"]

        # 2. scope='all' includes everyone and reports stored_in:
        tot_a, rows_a, genders_a, info_a = data.people_list_page(con, limit=500, scope="all")
        assert tot_a == summary["pessoas"] == tot_k + info_k["stored_out"]
        assert info_a["scope"] == "all" and info_a["stored_out"] == 0 and info_a["stored_in"] == summary["guardadas"]
        assert stored_uid in {r["uid"] for r in rows_a}
        assert sum(genders_a.values()) == tot_a

        api_a = get(base, "/api/people?scope=all&size=500")
        assert api_a["total"] == summary["pessoas"]
        assert api_a["scope"] == "all" and api_a["stored_out"] == 0 and api_a["stored_in"] == summary["guardadas"]
        assert stored_uid in {r["uid"] for r in api_a["rows"]}

        # Combined with another filter (gender=f), total + stored_out under known equals total under scope=all.
        api_gf_k = get(base, "/api/people?gender=f&size=500")
        api_gf_a = get(base, "/api/people?gender=f&scope=all&size=500")
        assert api_gf_k["total"] + api_gf_k["stored_out"] == api_gf_a["total"]
        assert api_gf_a["stored_in"] == api_gf_k["stored_out"]

        # 3. Chosen layer bypasses known scope automatically:
        for lkey in ("so_grupos", "so_listas", "so_contatos"):
            api_l = get(base, f"/api/people?layer={lkey}&size=500")
            assert api_l["scope"] == "all" and api_l["total"] == summary[lkey] and api_l["stored_out"] == 0

        # 4. Search query `q` bypasses known scope and finds the stored person, reporting stored_in >= 1:
        api_q = get(base, f"/api/people?q={quote(stored_email)}&size=50")
        assert api_q["scope"] == "all" and api_q["stored_out"] == 0 and api_q["stored_in"] >= 1
        assert stored_uid in {r["uid"] for r in api_q["rows"]}

        # 5. Owner word (`note`) promotes that stored person into known scope immediately:
        st_note, _, _ = call(base, f"/api/person/{stored_uid}/note", {"note": "Contato importante guardado"})
        assert st_note == 200
        try:
            api_after_note = get(base, "/api/people?size=500")
            assert api_after_note["total"] == summary["conhecidas"] + 1
            assert api_after_note["stored_out"] == summary["guardadas"] - 1
            assert stored_uid in {r["uid"] for r in api_after_note["rows"]}
        finally:
            call(base, f"/api/person/{stored_uid}/note", {"note": ""})

        # 6. Preference `people_list_everyone=True` opens the default route on everyone:
        try:
            st_pref, _, _ = call(base, "/api/preferences", {"values": {"people_list_everyone": True}})
            assert st_pref == 200
            assert get(base, "/api/meta")["people_list_everyone"] is True
            api_pref = get(base, "/api/people?size=500")
            assert api_pref["everyone_pref"] is True and api_pref["scope"] == "all"
            assert api_pref["total"] == summary["pessoas"] and api_pref["stored_out"] == 0
            assert stored_uid in {r["uid"] for r in api_pref["rows"]}
            home_pref = get(base, "/api/home")["people"]
            assert home_pref["everyone_pref"] is True
        finally:
            settings.save({"people_list_everyone": False})
    finally:
        con.close()


_FORBIDDEN_SCREEN_PT = re.compile(r"`contacts |uv run |\bterminal\b|\brode\b", re.I)
_FORBIDDEN_SCREEN_EN = re.compile(r"`contacts |uv run |\bterminal\b|\brun `", re.I)


def _strings_in(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings_in(v)]
    if isinstance(value, (list, tuple)):
        return [s for item in value for s in _strings_in(item)]
    return []


def _wait_lang(url: str, job_id: str, lang: str) -> dict:
    for _ in range(300):
        st, _, job = call(url, f"/api/jobs/{job_id}", lang=lang)
        assert st == 200, job
        if job["status"] != "running":
            return job
        time.sleep(0.03)
    raise AssertionError(f"job {job_id} did not finish")


def test_api_sweep_never_returns_terminal_wording(tmp_path, monkeypatch):
    """Trigger reachable API errors, failed jobs, Ask answers, campaign notices, and dossier
    labels in both Portuguese and English; no returned string may point to the terminal."""
    import demo
    import numpy as np

    from contacts import campaigns, db, embed, identity, paths, settings
    from contacts.web import updates_api

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    mbox_file = takeout_dir / "all-mail.mbox"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"
    data_dir.mkdir(parents=True)
    sources_dir.mkdir(parents=True)
    takeout_dir.mkdir(parents=True)

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", mbox_file)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    monkeypatch.setattr(updates_api, "run_backup", lambda: None)

    settings.reset_cache()
    db.invalidate_init_cache()
    db.connect().close()

    srv, url = start_server()
    try:
        def check_clean(payload, lang: str, where: str) -> None:
            pat = _FORBIDDEN_SCREEN_EN if lang == "en" else _FORBIDDEN_SCREEN_PT
            for s in _strings_in(payload):
                assert not pat.search(s), f"{where} ({lang}) leaked terminal wording: {s!r}"

        def run_step_expect_error(step: str, lang: str) -> dict:
            st, _, started = call(url, "/api/sources/run", {"step": step}, lang=lang)
            assert st == 200 and started.get("job"), (step, lang, started)
            finished = _wait_lang(url, started["job"], lang)
            assert finished["status"] == "error" and finished["error"], (step, lang, finished)
            check_clean(finished, lang, f"sources/run:{step}")
            return finished

        # --- Phase 1: empty main base (no mbox, no people, no address_stats, no closeness, no config) ---
        for lang in ("pt", "en"):
            # Missing mbox -> ingest fails cleanly pointing at Extract email on Sources
            j_ing = run_step_expect_error("indexar", lang)
            assert ("Extrair e-mail" in j_ing["error"]) if lang == "pt" else ("Extract email" in j_ing["error"])

            # Missing people -> circles & orgs_regras fail cleanly pointing at People on Sources
            j_cir = run_step_expect_error("circulos", lang)
            assert ("etapa Pessoas" in j_cir["error"]) if lang == "pt" else ("People step" in j_cir["error"])

            st_org, _, started_org = call(url, "/api/preferences/apply", {"steps": ["orgs_regras"]}, lang=lang)
            assert st_org == 200
            j_org = _wait_lang(url, started_org["job"], lang)
            assert j_org["status"] == "error" and j_org["error"]
            check_clean(j_org, lang, "preferences/apply:orgs_regras")

            # Missing address_stats -> emails fails cleanly pointing at Identify your addresses
            j_em = run_step_expect_error("emails", lang)
            assert ("Identificar seus endereços" in j_em["error"]) if lang == "pt" else ("Identify your addresses" in j_em["error"])

            # Missing closeness -> enrich fails cleanly pointing at People
            st_enr, _, started_enr = call(url, "/api/preferences/apply", {"steps": ["enrich_gravatar"]}, lang=lang)
            assert st_enr == 200
            j_enr = _wait_lang(url, started_enr["job"], lang)
            assert j_enr["status"] == "error" and j_enr["error"]
            check_clean(j_enr, lang, "preferences/apply:enrich_gravatar")

        # Two Takeout zips -> extract fails cleanly without mentioning `--zip`
        (takeout_dir / "takeout-a.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (takeout_dir / "takeout-b.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        for lang in ("pt", "en"):
            j_ext = run_step_expect_error("extrair", lang)
            assert "--zip" not in j_ext["error"]
        for z in takeout_dir.glob("*.zip"):
            z.unlink()

        # Mail tables exist, but config.json missing -> identify asks for Preferences -> Your email addresses
        con = db.connect()
        db.ddl(con, db.RAW_SCHEMA)
        con.commit()
        con.close()
        for lang in ("pt", "en"):
            j_id_nocfg = run_step_expect_error("identificar", lang)
            assert "config.json" not in j_id_nocfg["error"]

        # Interrupted ingest (`ingest_state = 'running'`) -> identify points at Index email on Sources
        con = db.connect()
        db.set_meta(con, "ingest_state", "running")
        con.commit()
        con.close()
        for lang in ("pt", "en"):
            j_id_run = run_step_expect_error("identificar", lang)
            assert ("Indexar e-mail" in j_id_run["error"]) if lang == "pt" else ("Index email" in j_id_run["error"])

        # --- Phase 2: populated synthetic database for Ask, Dossier, Campaigns, Relations, Stale mail ---
        # In a file of its own: a job that has just reported its end may still be closing its
        # connection to the first base, and Windows does not let an open file be replaced.
        db_file = data_dir / "contacts-populated.db"
        monkeypatch.setattr(paths, "DB", db_file)
        monkeypatch.setattr(db, "DB", db_file)
        monkeypatch.setenv("CONTACTS_DB", str(db_file))
        db.invalidate_init_cache()
        demo.generate(db_file, n_people=20, quiet=True)
        settings.save({"me": ["alex.prado@pessoal.example"]})

        con = db.connect()
        # Drop circles & email_status so Ask reports missing circles and email labels are unchecked
        con.execute("DROP TABLE IF EXISTS circles")
        con.execute("DROP TABLE IF EXISTS circle_members")
        con.execute("DELETE FROM meta WHERE key = 'circles_built_at'")
        con.execute("DROP TABLE IF EXISTS email_status")
        uid_with_email = con.execute(
            "SELECT p.uid FROM people p JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' LIMIT 1"
        ).fetchone()[0]
        con.commit()
        con.close()

        for lang in ("pt", "en"):
            # Ask screen question needing circles -> screen wording
            q_text = (
                "Who from the Engineering Class circle talked to me?"
                if lang == "en"
                else "Quem do círculo da Turma de Engenharia falou comigo?"
            )
            st_ask, _, started_ask = call(url, "/api/memory/ask", {"question": q_text}, lang=lang)
            assert st_ask == 200
            j_ask = _wait_lang(url, started_ask["job"], lang)
            assert j_ask["status"] == "done" and j_ask["result"]
            check_clean(j_ask["result"], lang, "memory/ask(missing_circles)")
            assert ("etapa Círculos" in j_ask["result"]["answer"]) if lang == "pt" else ("Circles step" in j_ask["result"]["answer"])

            # Dossier with unchecked emails (and then with legacy stored unchecked reason)
            st_dos, _, dos = call(url, f"/api/person/{uid_with_email}", lang=lang)
            assert st_dos == 200
            check_clean(dos, lang, "person/dossier(unchecked)")

        # Campaign suggestion with stale topics (`METHOD_STALE`) and unchecked email reason on entries
        con = db.connect()
        con.executescript(embed.SCHEMA)
        mid = con.execute(
            "SELECT m.id FROM messages m JOIN message_flags f ON f.message_id = m.id"
            " WHERE f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0 LIMIT 1"
        ).fetchone()[0]
        v = np.ones(8, dtype=np.float32) / np.sqrt(8)
        con.execute(
            "INSERT OR REPLACE INTO units(kind, key, message_id, ts, from_me, n_chars, text_hash, vector)"
            " VALUES ('email', 'e:1', ?, 1700000000, 0, 120, 'h1', ?)",
            (mid, v.astype(np.float16).tobytes()),
        )
        monkeypatch.setattr(campaigns, "_content_vector", lambda _txt: v)
        db.set_meta(con, "embed_space", embed.SPACE)
        db.set_meta(con, "topics_fit_space", "modelo-antigo|x|512")
        # Also store a legacy CLI unchecked reason row to verify dossier/campaign read-time translation
        sample_email = con.execute(
            "SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " WHERE i.kind = 'email' AND pi.person_id = (SELECT id FROM people WHERE uid = ?) LIMIT 1",
            (uid_with_email,),
        ).fetchone()[0]
        from contacts import deliverability

        deliverability.ensure_schema(con)
        con.execute(
            "INSERT OR REPLACE INTO email_status(email, status, rule, reason, checked_at)"
            " VALUES (?, 'unknown', 'unverified', 'ainda não verificado (rode `contacts emails`)', 1700000000)",
            (sample_email,),
        )
        con.commit()
        con.close()

        for lang in ("pt", "en"):
            st_c, _, created = call(
                url,
                "/api/campaigns",
                {"title": f"Nota {lang}", "kind": "artigo", "body": "Texto inventado sobre projetos."},
                lang=lang,
            )
            assert st_c == 200
            j_camp = _wait_lang(url, created["job"], lang)
            assert j_camp["status"] == "done" and j_camp["result"]
            check_clean(j_camp["result"], lang, "campaigns/suggest(stale_topics)")

            st_cd, _, camp_detail = call(url, f"/api/campaigns/{created['id']}", lang=lang)
            assert st_cd == 200
            check_clean(camp_detail, lang, "campaigns/detail")

            st_dos2, _, dos2 = call(url, f"/api/person/{uid_with_email}", lang=lang)
            assert st_dos2 == 200
            check_clean(dos2, lang, "person/dossier(legacy_unchecked)")

        # Kinship error (`owner_unknown`) when no person row is marked `is_me = 1`
        con = db.connect()
        con.execute("UPDATE people SET is_me = 0 WHERE is_me = 1")
        con.commit()
        con.close()
        for lang in ("pt", "en"):
            st_kin, _, err_kin = call(url, f"/api/person/{uid_with_email}/parentesco", {"kind": "conjuge"}, lang=lang)
            assert st_kin == 400 and err_kin["code"] == "owner_unknown"
            check_clean(err_kin, lang, "person/parentesco(owner_unknown)")

        # Stale mail (`ingested_at != identified_at`) -> matches & rebuild fail cleanly pointing at Identify your addresses
        con = db.connect()
        db.ddl(con, identity._DERIVED_SCHEMA)
        db.set_meta(con, "ingested_at", "999")
        db.set_meta(con, "identified_at", "111")
        con.commit()
        con.close()
        for lang in ("pt", "en"):
            st_mat, _, started_mat = call(url, "/api/preferences/apply", {"steps": ["matches"]}, lang=lang)
            assert st_mat == 200
            j_mat = _wait_lang(url, started_mat["job"], lang)
            assert j_mat["status"] == "error" and j_mat["error"]
            check_clean(j_mat, lang, "preferences/apply:matches(stale_mail)")
            assert ("Identificar seus endereços" in j_mat["error"]) if lang == "pt" else ("Identify your addresses" in j_mat["error"])

            st_reb, _, started_reb = call(url, "/api/people/rebuild", {}, lang=lang)
            assert st_reb == 200
            j_reb = _wait_lang(url, started_reb["job"], lang)
            assert j_reb["status"] == "error" and j_reb["error"]
            check_clean(j_reb, lang, "people/rebuild(stale_mail)")
            assert ("Identificar seus endereços" in j_reb["error"]) if lang == "pt" else ("Identify your addresses" in j_reb["error"])
    finally:
        srv.shutdown()
        srv.server_close()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_intake_build_creates_search_index_and_continues_when_indexing_fails(tmp_path, monkeypatch):
    """At the end of `/api/intake/build`, the Ask word index is built without any model; if
    `memoria.index` raises, the map build still succeeds."""
    from contacts import (
        db,
        ingest,
        memoria,
        paths,
        settings,
        sources,
        sources_facebook as fb,
        sources_icq as icq,
        sources_twitter as tw,
    )
    from test_ingest import InlinePool
    from test_intake import make_vcard

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    mbox_file = takeout_dir / "all-mail.mbox"
    db_file = data_dir / "contacts.db"
    mem_file = data_dir / "memoria.db"
    cfg_file = data_dir / "config.json"
    data_dir.mkdir(parents=True)
    (sources_dir / "contacts").mkdir(parents=True)
    (sources_dir / "whatsapp" / "exports").mkdir(parents=True)
    takeout_dir.mkdir(parents=True)

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", mbox_file)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(mem_file))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    for mod in (sources, fb, icq, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)
    monkeypatch.setattr(ingest.mp, "Pool", InlinePool)

    make_vcard(sources_dir / "contacts" / "agenda.vcf", name="Ana Exemplo", email="ana@amigo.example")
    (sources_dir / "whatsapp" / "exports" / "WhatsApp Chat with Ana Exemplo.txt").write_text(
        "15/03/2024 10:15 - Dono Exemplo: Oi Ana, vamos combinar aquela viagem para a serra no próximo feriado?\n"
        "15/03/2024 10:17 - Ana Exemplo: Vamos sim! Eu levo as barracas e o mapa das trilhas que fizemos antes.\n",
        encoding="utf-8",
    )

    settings.reset_cache()
    db.invalidate_init_cache()
    settings.save({"whatsapp_my_names": ["Dono Exemplo"]})
    db.connect().close()

    srv, url = start_server()
    try:
        assert memoria.status()["indexed"] is False

        # 1. Normal build -> people ready AND Ask word search index built (0 vectors, no model)
        st, _, started = call(url, "/api/intake/build", {"email": "dono@mail.example"})
        assert st == 200 and started.get("job")
        finished = wait(url, started["job"])
        assert finished["status"] == "done", finished
        assert "Índice de busca" in finished["result"]["message"]

        mem_st = memoria.status()
        assert mem_st["indexed"] is True and mem_st["passages"] >= 1
        assert mem_st["vectors"] == {}
        api_mem = get(url, "/api/memory/status")
        assert api_mem["indexed"] is True and api_mem["passages"] == mem_st["passages"]

        # 2. If `memoria.index` fails, `/api/intake/build` logs and still finishes `"done"`
        monkeypatch.setattr(memoria, "index", lambda **_kw: (_ for _ in ()).throw(OSError("disco cheio")))
        st2, _, started2 = call(url, "/api/intake/build", {})
        assert st2 == 200 and started2.get("job")
        finished2 = wait(url, started2["job"])
        assert finished2["status"] == "done", finished2
        assert get(url, "/api/people")["total"] >= 1
    finally:
        srv.shutdown()
        srv.server_close()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_no_page_waits_for_a_job_that_is_writing(base, monkeypatch):
    """An import or an update may hold the base for minutes, just after new messages came in."""
    import sqlite3

    from contacts import db, interactions
    from contacts.web import memo, server

    uid = get(base, "/api/people")["rows"][0]["uid"]
    fixed = [p.pattern.strip("^$") for verb, p, _ in server.ROUTES if verb == "GET" and "(" not in p.pattern]
    pages = [p for p in fixed if p not in ("/api/messages/thread", "/api/ties/path")]
    pages += [f"/api/person/{uid}", f"/api/person/{uid}/preview", "/api/people?q=ana"]
    for page in pages:              # as they are on any day: everything made, the program in use
        call(base, page)
    monkeypatch.setattr(db, "WEB_WAIT", 12)      # a page that waits is told apart sooner
    job = sqlite3.connect(db.DB)
    old = job.execute("SELECT value FROM meta WHERE key = 'interactions_fingerprint'").fetchone()[0]
    job.execute("UPDATE meta SET value = ? WHERE key = 'interactions_fingerprint'", (old + "0",))
    job.commit()
    memo.clear()
    job.execute("BEGIN IMMEDIATE")
    slow = []
    try:
        for page in pages:
            started = time.monotonic()
            status = call(base, page)[0]
            if status not in (200, 400, 404) or time.monotonic() - started > 10:
                slow.append((page, status))
    finally:
        job.rollback()
        job.close()
    assert slow == []
    interactions.settle()
    with sqlite3.connect(db.DB) as con:
        assert interactions.is_fresh(con)
    con.close()
