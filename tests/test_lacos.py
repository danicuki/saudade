"""Ties: the screen of the ties between people (contacts.ties read functions and the routes of
web/ties_api.py), on invented data: the graph, a person's strongest ties with the owner placed
among them, the chain between two people, and the comparison with the owner by position."""

import sqlite3

import pytest

from test_web import call, get, start_server


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    import demo
    from contacts import db, paths, ties

    keep = (db.DB, paths.DB)
    path = tmp_path_factory.mktemp("lacos") / "demo.db"
    demo.generate(path, n_people=160, quiet=True)
    con = db.connect()
    ties.build(con)
    con.close()
    srv, url = start_server()
    yield url
    srv.shutdown()
    srv.server_close()
    db.DB, paths.DB = keep


def test_the_graph_of_the_closest_people(base):
    out = get(base, "/api/lacos?n=40")
    assert out["built"] and out["n"] == 40 and out["focus"] is None
    assert 2 <= len(out["nodes"]) <= 40
    uids = {n["uid"] for n in out["nodes"]}
    assert out["edges"] and all(e["a"] in uids and e["b"] in uids and e["w"] > 0 for e in out["edges"])
    assert [e["w"] for e in out["edges"]] == sorted((e["w"] for e in out["edges"]), reverse=True)
    for n in out["nodes"]:
        assert n["rank"] >= 1 and n["more_tied"] == (n["rank"] > 1)
    assert get(base, "/api/lacos?n=40") == out   # the same answer every time: the layout's seed holds
    assert len(get(base, "/api/lacos?n=1")["nodes"]) <= 10   # at least 10


def test_the_graph_around_one_person(base):
    first = get(base, "/api/lacos?n=40")["nodes"][0]["uid"]
    out = get(base, f"/api/lacos?uid={first}")
    assert out["focus"]["uid"] == first
    assert first in {n["uid"] for n in out["nodes"]}
    assert call(base, "/api/lacos?uid=nobody-here")[0] == 404
    assert call(base, "/api/lacos?circle=a%20b")[0] == 400
    assert get(base, "/api/lacos?circle=no-such-circle")["nodes"] == []


def test_a_persons_ties_and_the_owner_among_them(base):
    nodes = get(base, "/api/lacos?n=60")["nodes"]
    for node in nodes[:12]:
        d = get(base, f"/api/lacos/pessoa/{node['uid']}?n=60")
        assert d["uid"] == node["uid"] and d["ties"]
        ws = [t["w"] for t in d["ties"]]
        assert ws == sorted(ws, reverse=True)
        assert all(0 <= t["share"] <= 1 and t["uid"] != d["uid"] for t in d["ties"])
        o = d["owner"]
        assert o["rank"] == o["above"] + 1 == node["rank"]
        assert sum(t["above_owner"] for t in d["ties"]) == min(o["above"], len(d["ties"]))
        # the ties before the owner are the strongest ones
        assert all(t["above_owner"] for t in d["ties"][:o["above"]])
        assert 0 <= o["near_share"] <= 1 and 0 <= o["tie_share"] <= 1
    assert call(base, "/api/lacos/pessoa/nobody-here")[0] == 404


def test_the_chain_between_two_people(base):
    out = get(base, "/api/lacos?n=60")
    a, b = out["edges"][0]["a"], out["edges"][0]["b"]
    direct = get(base, f"/api/lacos/caminho?a={a}&b={b}")
    assert direct["found"] and direct["direct"]["w"] == out["edges"][0]["w"]
    assert direct["chain"][0]["uid"] == a and direct["chain"][-1]["uid"] == b
    assert len(direct["links"]) == len(direct["chain"]) - 1
    assert all(link and link["w"] > 0 for link in direct["links"])
    tied = {(e["a"], e["b"]) for e in out["edges"]} | {(e["b"], e["a"]) for e in out["edges"]}
    far = next(((x["uid"], y["uid"]) for x in out["nodes"] for y in out["nodes"]
                if x["uid"] != y["uid"] and (x["uid"], y["uid"]) not in tied), None)
    if far:
        r = get(base, f"/api/lacos/caminho?a={far[0]}&b={far[1]}")
        if r["found"]:
            assert r["chain"][0]["uid"] == far[0] and r["chain"][-1]["uid"] == far[1]
            assert len(r["chain"]) >= 3 or r["direct"] is not None
    assert call(base, f"/api/lacos/caminho?a={a}&b={a}")[0] == 400
    assert call(base, f"/api/lacos/caminho?a={a}")[0] == 400
    assert call(base, f"/api/lacos/caminho?a={a}&b=nobody-here")[0] == 404


def test_the_screen_is_served_and_in_the_navigation(base):
    status, _, page = call(base, "/static/views/ties.js")
    assert status == 200 and b"export async function render" in page
    assert b'"#/lacos"' in call(base, "/static/app.js")[2]
    assert b"#/lacos?p=" in call(base, "/static/views/person.js")[2]
    assert b"#/lacos?c=" in call(base, "/static/views/circles.js")[2]


def test_before_the_ties_are_built_the_screen_says_so(tmp_path):
    from contacts import db, paths

    keep = (db.DB, paths.DB)
    import demo

    demo.generate(tmp_path / "demo.db", n_people=30, quiet=True)
    srv, url = start_server()
    try:
        assert get(url, "/api/lacos") == {"built": False, "nodes": [], "edges": [], "circle": None, "focus": None,
                                          "n": 150, "built_at": None}
        uid = get(url, "/api/people?size=1")["rows"][0]["uid"]
        assert get(url, f"/api/lacos/pessoa/{uid}")["ties"] == []
        assert get(url, f"/api/lacos/caminho?a={uid}&b={get(url, '/api/people?size=2')['rows'][1]['uid']}")["built"] is False
    finally:
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep


# --- the comparison with the owner, by position ------------------------------------------------


def _tiny():
    """Six invented people: the first close to the owner and strongly tied to the second (far
    from him), the others weakly tied."""
    from contacts import ties

    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE people (id INTEGER PRIMARY KEY, uid TEXT, name TEXT, is_me INTEGER DEFAULT 0);
        CREATE TABLE closeness (person_id INTEGER PRIMARY KEY, today REAL, peak REAL);
    """)
    con.executescript(ties.SCHEMA)
    names = ["Pessoa Um", "Pessoa Dois", "Pessoa Tres", "Pessoa Quatro", "Pessoa Cinco", "Pessoa Seis"]
    con.executemany("INSERT INTO people (id, uid, name) VALUES (?, ?, ?)",
                    [(i + 1, f"u{i + 1}", n) for i, n in enumerate(names)])
    con.executemany("INSERT INTO closeness VALUES (?, ?, ?)",
                    [(1, 80, 90), (2, 1, 2), (3, 30, 40), (4, 20, 25), (5, 10, 12), (6, 5, 6)])
    con.executemany("INSERT INTO ties VALUES (?, ?, ?, ?, ?, ?)", [
        (1, 2, 3.0, 12, 40, "conjuge"),
        (3, 4, 0.4, 1, 0, None), (4, 5, 0.3, 1, 1, None), (5, 6, 0.2, 0, 2, None), (3, 6, 0.08, 1, 0, None)])
    con.execute("INSERT INTO meta VALUES ('ties_built_at', '1')")
    return con


def test_someone_far_from_the_owner_with_a_strong_tie_is_more_tied_to_that_person():
    from contacts import ties

    con = _tiny()
    second = ties.neighbours(con, "u2")
    assert second["owner"]["more_tied"] and second["owner"]["rank"] == 2
    assert second["ties"][0]["uid"] == "u1" and second["ties"][0]["above_owner"]
    assert second["ties"][0]["places"] == 12 and second["ties"][0]["threads"] == 40 and second["ties"][0]["relation"] == "conjuge"
    first = ties.neighbours(con, "u1")   # the closest to the owner: he comes first for her
    assert not first["owner"]["more_tied"] and first["owner"]["rank"] == 1
    graph = {n["uid"]: n for n in ties.graph(con)["nodes"]}
    assert graph["u2"]["more_tied"] and not graph["u1"]["more_tied"]
    assert ties.graph(con)["nodes"][0]["uid"] == "u1"   # the closest first


def test_the_comparison_follows_a_new_build():
    from contacts import ties

    con = _tiny()
    assert ties.neighbours(con, "u2")["owner"]["more_tied"]
    con.execute("UPDATE ties SET w = 0.05 WHERE a = 1 AND b = 2")   # as a rebuild would change it
    con.execute("UPDATE closeness SET today = 95, peak = 95 WHERE person_id = 2")
    assert not ties.neighbours(con, "u2")["owner"]["more_tied"]


def test_the_strongest_chain_and_its_words():
    from contacts import ties

    con = _tiny()
    r = ties.path(con, "u3", "u6")
    assert r["found"] and r["direct"]["w"] == 0.08
    assert [p["uid"] for p in r["chain"]] == ["u3", "u4", "u5", "u6"]   # three strong steps beat one weak tie
    assert [link["w"] for link in r["links"]] == [0.4, 0.3, 0.2]
    assert ties.path(con, "u1", "u3") == {"found": False, "direct": None, "chain": [], "links": []}
    assert ties.path(con, "u1", "nobody") is None
