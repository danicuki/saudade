"""Demonstration mode (Part 1): packaged sample generator, showcase profile, separate `<home>/demo/`
folder, cookie and key isolation, sandbox restrictions, process switching, and UI branding."""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from contacts import article, circles, db, deliverability, demo as pkg_demo, demo_mode, desktop, enrich, i18n, lists
from contacts import memoria, paths, relations, settings
from contacts.web import actions, data, desktop_api, orgs_api, server


@pytest.fixture()
def isolated_paths(monkeypatch):
    """Snapshot and restore `paths`, `db`, `settings`, and demo env vars around each test."""
    orig_root, orig_real, orig_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
    snap_attrs = {k: getattr(paths, k) for k in (
        "ROOT", "REAL_ROOT", "DEMO_MODE", "DEMO_DIR", "DATA", "SOURCES", "TAKEOUT", "MBOX", "DB", "DEMO_DB", "CONFIG",
    )}
    snap_db = (db.DATA, db.DB, db.SOURCES)
    for var in ("CONTACTS_ROOT", "CONTACTS_REAL_ROOT", "CONTACTS_DEMO", "CONTACTS_DB", "CONTACTS_CONFIG", "CONTACTS_MEMORIA_DB"):
        if var in os.environ:
            monkeypatch.setenv(var, os.environ[var])
        else:
            monkeypatch.delenv(var, raising=False)
    yield
    paths.activate_root(orig_root, demo=orig_demo, real_root=orig_real)
    for k, v in snap_attrs.items():
        setattr(paths, k, v)
    db.DATA, db.DB, db.SOURCES = snap_db
    settings._PATH_CACHE.clear()


def _req(base: str, path: str, *, method: str = "GET", body: dict | bytes | None = None,
         cookie: str | None = None, key_header: str | None = None) -> tuple[int, dict, dict | bytes]:
    headers = {"Accept": "application/json", "Origin": base}
    if cookie:
        headers["Cookie"] = cookie
    if key_header:
        headers["X-Contatos-Key"] = key_header
    payload = None
    if isinstance(body, dict):
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif isinstance(body, (bytes, bytearray)):
        payload = bytes(body)
        headers["Content-Type"] = "application/octet-stream"
    req = urllib.request.Request(base + path, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            parsed = json.loads(raw) if "json" in hdrs.get("content-type", "") else raw
            return resp.status, hdrs, parsed
    except urllib.error.HTTPError as err:
        raw = err.read()
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        try:
            parsed = json.loads(raw or b"{}")
        except ValueError:
            parsed = raw
        return err.code, hdrs, parsed


def test_demo_lives_in_package_and_tests_wrapper_reexports_everything():
    import demo as test_demo

    assert test_demo is pkg_demo
    for attr in ("generate", "main", "HOME", "OWNERS", "_write_demo_news", "_write_demo_community"):
        assert hasattr(pkg_demo, attr) and getattr(test_demo, attr) is getattr(pkg_demo, attr)


@pytest.mark.parametrize("lang", ["pt", "en"])
def test_showcase_profile_meets_presentation_targets(tmp_path, isolated_paths, lang):
    sub = tmp_path / f"showcase-{lang}"
    sub.mkdir()
    paths.activate_root(sub, demo=True, real_root=tmp_path)
    relations._READY.clear()

    stats = pkg_demo.generate(sub / "data" / "contacts.db", showcase=True, quiet=True, lang=lang)
    assert stats["people"] >= 250 and stats["ranked"] >= 200

    con = db.connect()
    try:
        with i18n.using(lang):
            # 1. Circles: 8-12 top-level, varied sizes 6-60, >=1 with sub-circles, human names, none >35%.
            circ = circles.listing(con, lang=lang)
            top_c = circ["circles"]
            assert 8 <= len(top_c) <= 12, [(c["name"], c["size"]) for c in top_c]
            assert circ["n_other_language"] == 0
            assert any(len(c.get("subs") or []) >= 2 for c in top_c)
            for c in top_c:
                assert 6 <= c["size"] <= 60, (c["name"], c["size"])
                assert c["size"] < stats["people"] * 0.35
                assert "@" not in c["name"] and ".example" not in c["name"], c["name"]

            # 2. Stories: all 40 most present people have multi-paragraph stories with 4-digit years, in `lang`.
            top40 = [
                r[0] for r in con.execute(
                    "SELECT p.uid FROM closeness c JOIN people p ON p.id = c.person_id"
                    " WHERE p.is_me = 0 AND p.kind = 'pessoa' ORDER BY c.today DESC LIMIT 40"
                )
            ]
            assert len(top40) == 40
            for uid in top40:
                row = con.execute("SELECT text, lang FROM person_story WHERE uid = ?", (uid,)).fetchone()
                assert row is not None, f"missing story for {uid}"
                text_s, sl = row
                assert sl == lang
                assert "\n\n" in text_s and re.search(r"\b(?:19|20)\d{2}\b", text_s)

            # 3. Roles: >= 70% of the 150 most present people have a role.
            top150 = [
                r[0] for r in con.execute(
                    "SELECT p.id FROM closeness c JOIN people p ON p.id = c.person_id"
                    " WHERE p.is_me = 0 AND p.kind = 'pessoa'"
                    " ORDER BY MAX(c.today, c.peak * 0.6) DESC LIMIT 150"
                )
            ]
            roles_map = data.roles_by_person(con, top150)
            with_role = sum(1 for pid in top150 if data.main_role(roles_map.get(pid)))
            assert with_role >= int(len(top150) * 0.70), (with_role, len(top150))

            # 4. Companies: >= 12, company names (none from human acquaintances), people linked.
            orgs = orgs_api.listing(con)
            assert orgs["total"] >= 12
            assert sum(1 for r in orgs["rows"] if r["n_people"] > 0) >= 8
            assert all(r["kind_by"] != "dono" for r in orgs["rows"])

            # 5. Review: small duplicate queue (1..25 pairs).
            n_matches = actions.match_count(con)
            assert 1 <= n_matches <= 25, n_matches

            # 6. Ask: FTS5 word index ready, no vectors, structural count/date/owed-reply questions answer.
            mem_st = memoria.status()
            assert mem_st["indexed"] is True and mem_st["passages"] > 500 and mem_st["vectors"] == {}
            q_most = ("Quem é a pessoa mais importante da minha vida hoje?"
                      if lang == "pt" else "Who is the most important person in my life today?")
            q_year = ("Com quem eu mais falei em 2015?"
                      if lang == "pt" else "Who did I talk to the most in 2015?")
            q_owed = ("A quem estou devendo resposta há mais de 30 dias?"
                      if lang == "pt" else "Who have I owed a reply to for over 30 days?")
            for q in (q_most, q_year, q_owed):
                ans = memoria.ask(q, con=con)
                assert ans["found"] is True and ans["route"] == "estrutural", (q, ans)

            # 7. Language: zero "topics in another language" warnings.
            mp = data.map_points(con)
            assert mp["topics_other_language"] == 0
    finally:
        con.close()


def test_cookie_and_key_isolation_and_demo_never_opens_real_db_or_key(tmp_path, monkeypatch, isolated_paths):
    real_root = tmp_path / "home"
    (real_root / "data").mkdir(parents=True)
    (real_root / "sources").mkdir(parents=True)

    # Populate a tiny real database + secret settings + real key.
    paths.activate_root(real_root, demo=False)
    real_db = real_root / "data" / "contacts.db"
    real_con = db.connect()
    real_con.execute("INSERT INTO meta(key, value) VALUES ('real_secret', 'only-in-real')")
    real_con.commit()
    real_con.close()
    (real_root / "data" / "config.json").write_text(json.dumps({
        "me": ["real.owner@private.example"],
        "web_hosts": ["mybox.private.ts.net"],
        "ollama_host": "http://192.168.1.50:11434",
        "online": {"dns": True, "gravatar": True, "gravatar_api_key": "SECRET-API-KEY-999"},
    }), encoding="utf-8")
    real_key_path = server.key_file(real_db)
    real_key = server.stored_key(real_key_path)

    # Build the sample demo base (fast small size for unit test) without reading real data.
    meta = demo_mode.build_sample(real_root, lang="pt", n_people=140, in_subprocess=False)
    assert meta["kind"] == "sample"
    demo_dir = real_root / "demo"
    demo_db = demo_dir / "data" / "contacts.db"
    assert demo_db.is_file()

    # Demo config must be fresh: zero secrets, zero web_hosts, zero ollama_host, zero real `me`.
    demo_cfg_raw = (demo_dir / "data" / "config.json").read_text(encoding="utf-8")
    for secret in ("real.owner@private.example", "mybox.private.ts.net", "192.168.1.50", "SECRET-API-KEY-999"):
        assert secret not in demo_cfg_raw

    demo_key = server.stored_key(server.key_file(demo_db))
    assert demo_key != real_key

    # 1. Start real server, verify trading key sets `contatos_<port>`, and demo cookie gets 401!
    paths.activate_root(real_root, demo=False)
    real_srv = server.make_server(0)
    real_srv.key = real_key
    port = real_srv.server_address[1]
    threading.Thread(target=real_srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        # Trading real key gives `contatos_<port>`
        opener = urllib.request.build_opener(type("_NoRedir", (urllib.request.HTTPRedirectHandler,), {
            "http_request": lambda self, req: req,
            "http_error_303": lambda self, req, fp, code, msg, hdrs: fp,
        }))
        r = opener.open(f"{base}/?t={real_key}", timeout=10)
        assert r.status == 303
        assert r.headers.get("Set-Cookie", "").startswith(f"contatos_{port}={real_key};")

        # Real server rejects demo cookie AND rejects demo key inside real cookie name!
        st1, _, _ = _req(base, "/api/meta", cookie=f"contatos_demo_{port}={demo_key}")
        st2, _, _ = _req(base, "/api/meta", cookie=f"contatos_{port}={demo_key}")
        assert st1 == 401 and st2 == 401

        # Real server accepts real cookie
        st_ok, _, m_real = _req(base, "/api/meta", cookie=f"contatos_{port}={real_key}")
        assert st_ok == 200 and m_real["demo"] is False
    finally:
        real_srv.shutdown()
        real_srv.server_close()

    # 2. Activate demo mode on a server and forbid any `db.connect` or read on the real DB / real key!
    paths.activate_root(demo_dir, demo=True, real_root=real_root)
    real_connect = db.connect

    def guarded_connect(*args, **kwargs):
        target_db = Path(db.DB).resolve()
        assert target_db != real_db.resolve(), "demo server attempted to open the real database!"
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(db, "connect", guarded_connect)
    demo_srv = server.make_server(0)
    demo_srv.key = demo_key
    demo_srv._can_exec_switch = True
    demo_srv._shutdown_on_switch = False
    dport = demo_srv.server_address[1]
    threading.Thread(target=demo_srv.serve_forever, daemon=True).start()
    dbase = f"http://127.0.0.1:{dport}"
    try:
        # Real cookie does NOT open demo server
        assert _req(dbase, "/api/meta", cookie=f"contatos_{dport}={real_key}")[0] == 401
        # Demo cookie opens demo server
        demo_cookie = f"contatos_demo_{dport}={demo_key}"
        st, _, m_demo = _req(dbase, "/api/meta", cookie=demo_cookie)
        assert st == 200 and m_demo["demo"]["active"] is True and m_demo["demo"]["kind"] == "sample"

        # A server that cannot restart itself (the one started in a terminal on Windows) says so,
        # changes nothing and hands out nothing
        with monkeypatch.context() as cannot:
            cannot.setattr(demo_mode, "can_switch_automatically", lambda in_desktop=False: False)
            st_no, no_hdrs, no_body = _req(dbase, "/api/demo/switch", method="POST", body={"target": "real"},
                                           cookie=demo_cookie)
        assert st_no == 400 and no_body["code"] == "manual_switch_required" and demo_srv.switch_to is None
        assert "set-cookie" not in no_hdrs and real_key not in json.dumps(no_body)

        # Switching back to real from demo mode NEVER touches real DB and NEVER emits real cookie/key
        st_sw, sw_hdrs, sw_body = _req(dbase, "/api/demo/switch", method="POST", body={"target": "real"}, cookie=demo_cookie)
        if os.name == "nt":   # no restart in place there: the same plain answer as above
            assert st_sw == 400 and sw_body["code"] == "manual_switch_required" and demo_srv.switch_to is None
        else:
            assert st_sw == 200 and sw_body["ok"] is True and demo_srv.switch_to == "real"
        assert "set-cookie" not in sw_hdrs
        assert real_key not in json.dumps(sw_body)
    finally:
        demo_srv.shutdown()
        demo_srv.server_close()


def test_demo_sandbox_blocks_outbound_campaign_sends_and_imports(tmp_path, monkeypatch, isolated_paths):
    real_root = tmp_path / "sandbox"
    demo_mode.build_sample(real_root, lang="pt", n_people=140, in_subprocess=False)
    demo_dir = real_root / "demo"
    paths.activate_root(demo_dir, demo=True, real_root=real_root)

    shell = type("_FakeShell", (), {"mode": "window", "touch": lambda self: None, "show": lambda self: None, "quit": lambda self: None})()
    monkeypatch.setattr(desktop_api, "SHELL", shell)

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    cookie = f"contatos_demo_{port}={srv.key}"
    try:
        # Viewing screens works:
        for get_path in ("/api/home", "/api/people?size=5", "/api/circles", "/api/companies",
                         "/api/campaigns", "/api/lists", "/api/intake", "/api/preferences", "/api/memory/status"):
            st, _, _ = _req(base, get_path, cookie=cookie)
            assert st == 200, get_path

        # 1. External lookups refused immediately at API & low-level functions
        for step in ("emails_dns", "enrich_gravatar", "enrich_github", "enrich_website"):
            st, _, err = _req(base, "/api/preferences/apply", method="POST", body={"steps": [step]}, cookie=cookie)
            assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]
            st2, _, err2 = _req(base, "/api/sources/run", method="POST", body={"step": step, "confirm": True}, cookie=cookie)
            assert st2 == 400 and err2["code"] == "demo_mode" and "Isto são dados de exemplo:" in err2["error"]
        for imp_step in ("extrair", "indexar", "importar"):
            st, _, err = _req(base, "/api/sources/run", method="POST", body={"step": imp_step, "confirm": True}, cookie=cookie)
            assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]

        st, _, err = _req(base, "/api/campaigns/read-link", method="POST", body={"url": "https://blog.demo.example/post"}, cookie=cookie)
        assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]

        st, _, err = _req(base, "/api/intake/ai-pull", method="POST", body={"model": "nomic-embed-text:latest"}, cookie=cookie)
        assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]

        with pytest.raises(PermissionError, match="Isto são dados de exemplo:"):
            enrich.http_fetch("https://example.com/", {}, 5.0, 1024)
        con = db.connect()
        try:
            with pytest.raises(RuntimeError, match="Isto são dados de exemplo:"):
                article.read(con, "https://example.com/")
            with pytest.raises(PermissionError, match="Isto são dados de exemplo:"):
                deliverability.check_domains(con, {"example.com"}, config={"online": {"dns": True}})
        finally:
            con.close()

        # 2. Campaign sends, newsletter exports, and opening external links in desktop shell refused
        camps = _req(base, "/api/campaigns", cookie=cookie)[2]["items"]
        cid = camps[0]["id"]
        camp_detail = _req(base, f"/api/campaigns/{cid}", cookie=cookie)[2]
        target_uid = next(p["uid"] for p in camp_detail["people"] if p["status"] == "sugerido")
        st, _, err = _req(base, f"/api/campaigns/{cid}/people/{target_uid}", method="POST",
                          body={"status": "enviado"}, cookie=cookie)
        assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]

        st, _, err = _req(base, "/api/campaigns/substack", cookie=cookie)
        assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]

        st, _, err = _req(base, "/api/desktop/open", method="POST", body={"url": "mailto:ana@mail.example"}, cookie=cookie)
        assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]

        # 3. File imports & list address imports refused
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            vcard = b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ana Exemplo\r\nEND:VCARD\r\n"
            conn.request("PUT", "/api/intake/upload?name=c.vcf", body=vcard, headers={
                "Host": f"127.0.0.1:{port}", "Origin": base, "Cookie": cookie, "Content-Length": str(len(vcard)),
            })
            resp = conn.getresponse()
            up_err = json.loads(resp.read())
            assert resp.status == 400 and up_err["code"] == "demo_mode" and "Isto são dados de exemplo:" in up_err["error"]
        finally:
            conn.close()

        lst_id = _req(base, "/api/lists", cookie=cookie)[2]["lists"][0]["id"]
        st, _, err = _req(base, f"/api/lists/{lst_id}/addresses", method="POST",
                          body={"text": "nova@mail.example"}, cookie=cookie)
        assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]

        # 4. Network settings refused, while local UI preference succeeds
        for bad_pref in ({"online.gravatar": True}, {"web_hosts": ["box.ts.net"]}, {"ollama_host": "http://10.0.0.5:11434"}):
            st, _, err = _req(base, "/api/preferences", method="POST", body={"values": bad_pref}, cookie=cookie)
            assert st == 400 and err["code"] == "demo_mode" and "Isto são dados de exemplo:" in err["error"]
        st, _, ok_pref = _req(base, "/api/preferences", method="POST", body={"values": {"show_photos": False}}, cookie=cookie)
        assert st == 200 and "show_photos" in ok_pref["changed"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_desktop_erase_includes_demo_and_switch_note_roundtrips(tmp_path, monkeypatch, isolated_paths):
    home = tmp_path / "app-home"
    for part, rel in (("data", "contacts.db"), ("sources", "a.vcf"), ("demo", "data/contacts.db")):
        f = home / part / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"123")
    (home / "keep.txt").write_text("mine", encoding="utf-8")

    assert "demo" in desktop.OWN_PARTS
    monkeypatch.setattr(desktop, "OWN_HOME", True)
    desktop.ask_start_over(home)
    assert desktop.erase(home) == []
    assert not (home / "demo").exists() and not (home / "data").exists()
    assert (home / "keep.txt").is_file()

    desktop.ask_switch(home, "demo")
    assert desktop.consume_switch(home) == "demo"
    assert desktop.consume_switch(home) is None


@pytest.mark.skipif(os.name == "nt", reason="terminal server automatic execv switch is Unix/macOS only")
@pytest.mark.parametrize("elsewhere", [False, True])
def test_terminal_server_switches_to_demo_and_back_on_same_port(tmp_path, isolated_paths, elsewhere):
    """`elsewhere`: the person keeps their base in a place of their choice (CONTACTS_DB); the way
    back from the examples returns there, not to the default place (each base has its own key,
    so the old cookie only opens the base it came from)."""
    real_root = tmp_path / "term-home"
    (real_root / "data").mkdir(parents=True)
    (real_root / "sources").mkdir(parents=True)

    # Pre-build a small sample demo inside `<real_root>/demo` so the switch test runs in ~2 s.
    demo_mode.build_sample(real_root, lang="pt", n_people=120, in_subprocess=False)

    # Pick a free port (never 8765!).
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert port != 8765

    own_db = (tmp_path / "outro-lugar" / "minha.db") if elsewhere else (real_root / "data" / "contacts.db")
    own_db.parent.mkdir(parents=True, exist_ok=True)
    real_key = server.stored_key(server.key_file(own_db))
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith("CONTACTS_")
    }
    env["CONTACTS_ROOT"] = str(real_root)
    env["CONTACTS_NO_REAL_OLLAMA"] = "1"
    env["PYTHONUTF8"] = "1"
    if elsewhere:
        env["CONTACTS_DB"] = str(own_db)
        env["CONTACTS_CONFIG"] = str(own_db.parent / "minha.config.json")
        env["CONTACTS_MEMORIA_DB"] = str(own_db.parent / "minha.memoria.db")

    proc = subprocess.Popen(
        [sys.executable, "-m", "contacts.cli", "web", "--port", str(port)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    base = f"http://127.0.0.1:{port}"
    real_cookie = f"contatos_{port}={real_key}"
    try:
        # Wait for real server to start
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                st, _, meta = _req(base, "/api/meta", cookie=real_cookie)
                if st == 200:
                    break
            except Exception:
                pass
            time.sleep(0.15)
        assert st == 200 and meta["demo"] is False

        # Switch to demo -> response sets `contatos_demo_<port>` and execs into `--demo` on same port!
        st_sw, sw_hdrs, sw_body = _req(base, "/api/demo/switch", method="POST", body={"target": "demo"}, cookie=real_cookie)
        assert st_sw == 200 and sw_body["ok"] is True
        demo_cookie = sw_hdrs["set-cookie"].split(";", 1)[0]
        assert demo_cookie.startswith(f"contatos_demo_{port}=")

        time.sleep(0.35)
        demo_ready = False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                st, _, meta = _req(base, "/api/meta", cookie=demo_cookie)
                if st == 200 and meta.get("demo") and meta["demo"].get("active") is True:
                    demo_ready = True
                    break
            except Exception:
                pass
            time.sleep(0.2)
        assert demo_ready, "server did not come back on same port in demo mode"
        # Real cookie is rejected while in demo mode!
        assert _req(base, "/api/meta", cookie=real_cookie)[0] == 401

        # Switch back to real -> browser's preserved `real_cookie` immediately authenticates again!
        st_back, back_hdrs, _ = _req(base, "/api/demo/switch", method="POST", body={"target": "real"}, cookie=demo_cookie)
        assert st_back == 200 and "set-cookie" not in back_hdrs

        time.sleep(0.35)
        real_ready = False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                st, _, meta = _req(base, "/api/meta", cookie=real_cookie)
                if st == 200 and meta.get("demo") is False:
                    real_ready = True
                    break
            except Exception:
                pass
            time.sleep(0.2)
        assert real_ready, "server did not return to real base on same port"
        # Demo cookie is rejected by real base!
        assert _req(base, "/api/meta", cookie=demo_cookie)[0] == 401
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_browser_demo_branding_title_390px_and_entry_cards(tmp_path, isolated_paths):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import cdp

    if not cdp.chromium():
        pytest.skip("sem Chromium nesta máquina")

    # 1. Empty real base -> Welcome step 1 has "Ver primeiro com dados de exemplo", Preferences has #demo-card
    real_root = tmp_path / "ui-home"
    (real_root / "data").mkdir(parents=True)
    (real_root / "sources").mkdir(parents=True)
    paths.activate_root(real_root, demo=False)
    srv_real = server.make_server(0)
    threading.Thread(target=srv_real.serve_forever, daemon=True).start()
    base_real = f"http://127.0.0.1:{srv_real.server_address[1]}"

    # 2. Demo base -> check 1280px & 390px mark, "Voltar aos meus dados", document.title, and language switch
    demo_mode.build_sample(real_root, lang="pt", n_people=120, in_subprocess=False)
    browser = cdp.Browser(1280, 900)
    try:
        browser.go(f"{base_real}/?t={srv_real.key}")
        browser.wait("document.querySelector('.welcome-page')")
        assert browser.run("!!document.querySelector('#welcome-try-demo')") is True
        assert "dados de exemplo" in browser.run("document.querySelector('#welcome-try-demo').textContent")

        browser.run("location.hash = '#/preferences'")
        browser.wait("document.querySelector('#demo-card')")
        card_txt = browser.run("document.querySelector('#demo-card').textContent")
        assert "Demonstração" in card_txt and "Abrir com dados de exemplo" in card_txt
    finally:
        srv_real.shutdown()
        srv_real.server_close()

    paths.activate_root(real_root / "demo", demo=True, real_root=real_root)
    srv_demo = server.make_server(0)
    threading.Thread(target=srv_demo.serve_forever, daemon=True).start()
    base_demo = f"http://127.0.0.1:{srv_demo.server_address[1]}"
    try:
        browser.go(f"{base_demo}/?t={srv_demo.key}")
        browser.wait("document.querySelector('#view .page')")
        assert "dados de exemplo" in browser.run("document.title")
        foot_info = browser.run("""(() => {
            const foot = document.querySelector('#side-foot');
            const btn = foot.querySelector('[data-demo-return]');
            return { text: foot.textContent, visible: !!btn && btn.offsetParent !== null,
                     overflow: document.documentElement.scrollWidth > window.innerWidth };
        })()""")
        assert "dados de exemplo" in foot_info["text"] and "Voltar aos meus dados" in foot_info["text"]
        assert foot_info["visible"] is True and foot_info["overflow"] is False

        # An example story is invented text: the screen says so, and names no model as its writer.
        con = db.connect()
        (story_uid,) = con.execute("SELECT uid FROM person_story ORDER BY uid LIMIT 1").fetchone()
        con.close()
        browser.run(f"location.hash = '#/p/{story_uid}'")
        browser.wait("document.querySelector('#story-card .card-head .hint')")
        story_head = browser.run("document.querySelector('#story-card .card-head').textContent")
        assert "texto de exemplo, inventado" in story_head
        assert "escrita por" not in story_head and "gemma" not in story_head
        # A page that names itself in the window title keeps the mark there too.
        browser.wait("document.title.includes('dados de exemplo')")
        assert browser.run("document.title").endswith("· Saudade — dados de exemplo")

        # Switch to English -> mark, button, and title all translate immediately
        browser.run("document.querySelector('.lang-switch [data-lang=\"en\"]').click()")
        browser.wait("document.documentElement.lang === 'en'")
        assert "sample data" in browser.run("document.title")
        en_foot = browser.run("document.querySelector('#side-foot').textContent")
        assert "sample data" in en_foot and "Back to my data" in en_foot

        # 390 px mobile viewport -> #demo-bar is visible with mark & return button, zero horizontal overflow!
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        mob_info = browser.run("""(() => {
            const bar = document.querySelector('#demo-bar');
            const btn = bar?.querySelector('[data-demo-return]');
            return { text: bar?.textContent || '', visible: !!btn && btn.offsetParent !== null,
                     overflow: document.documentElement.scrollWidth > window.innerWidth };
        })()""")
        assert "sample data" in mob_info["text"] and "Back to my data" in mob_info["text"]
        assert mob_info["visible"] is True and mob_info["overflow"] is False
    finally:
        browser.close()
        srv_demo.shutdown()
        srv_demo.server_close()


def test_showcase_conversations_are_varied_whole_and_the_same_on_every_run():
    """A search in Messages must not show one line many times over: the showcase draws its chats
    from a few hundred different lines, every changing word filled in, in both languages."""
    from contacts import demo_showcase

    for lang in ("pt", "en"):
        for openings, answers, follow_ups, closings in demo_showcase.TALK[lang]["subjects"]:
            assert len(openings) == len(answers) >= 4          # each opening has its own answer
            assert len(follow_ups) >= 4 and len(closings) >= 4
        dialogues = demo_showcase.DIALOGUES[lang]
        lines = {line for dialogue in dialogues for line in dialogue}
        assert len(dialogues) > 300 and len(lines) > 350, (lang, len(dialogues), len(lines))
        assert all(len(dialogue) == 4 for dialogue in dialogues)
        assert not any("{" in line or "}" in line for line in lines)
        assert demo_showcase._talks(lang) == demo_showcase._talks(lang)
    assert demo_showcase.TALK["pt"]["slots"].keys() == demo_showcase.TALK["en"]["slots"].keys()


def test_after_a_switch_of_folder_the_instagram_importer_follows_the_active_one(tmp_path, monkeypatch, isolated_paths):
    """The importer keeps a copy of the sources folder and a default to tell a test's own
    folder apart: a switch moves both, or the importer would stay on the folder of the
    switch whatever `paths.SOURCES` says later."""
    from contacts import sources_instagram as ig

    paths.activate_root(tmp_path / "another", demo=False)
    assert ig._sources_dir() == paths.SOURCES == (tmp_path / "another").resolve() / "sources"
    monkeypatch.setattr(paths, "SOURCES", tmp_path / "elsewhere")
    assert ig._sources_dir() == tmp_path / "elsewhere"


def test_sample_demo_populates_coherent_genders_matching_invented_names(tmp_path, isolated_paths):
    from contacts import gender, identity

    real_root = tmp_path / "gender_demo_home"
    demo_mode.build_sample(real_root, lang="pt", n_people=120, in_subprocess=False)
    demo_dir = real_root / "demo"
    paths.activate_root(demo_dir, demo=True, real_root=real_root)
    con = db.connect()
    try:
        # Organisations and owner never receive a person_gender row
        bad = con.execute(
            "SELECT COUNT(*) FROM person_gender pg JOIN people p ON p.id = pg.person_id"
            " WHERE p.is_me = 1 OR p.kind != 'pessoa'"
        ).fetchone()[0]
        assert bad == 0

        rows = con.execute(
            "SELECT p.name, pg.gender, pg.sure, pg.source"
            " FROM people p LEFT JOIN person_gender pg ON pg.person_id = p.id"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa'"
        ).fetchall()
        assert len(rows) >= 80
        f_count = sum(1 for _, g, *_ in rows if g == "f")
        m_count = sum(1 for _, g, *_ in rows if g == "m")
        assert f_count >= 30 and m_count >= 30

        # Every named person's gender in the showcase agrees with the embedded Brazilian name table
        for name, g, _sure, _src in rows:
            first = (identity.norm_name(name or "").split() or [""])[0]
            if not first:
                continue
            _, nev = gender.lookup_name(first, (("BR",),))
            if nev is not None:
                assert g == nev.gender, (name, g, nev)
    finally:
        con.close()



def test_leaving_the_program_does_not_wait_for_a_demo_being_built(tmp_path):
    """The window says that leaving interrupts the work: the process building the examples
    ends with the program, which does not stay behind, unseen, until they are ready."""
    script = tmp_path / "leave.py"
    script.write_text(
        "import threading, time\n"
        "from contacts import demo_mode\n"
        "def slow(queue):\n"
        "    queue.put(('progress', 1, 6, 'people'))\n"
        "    time.sleep(90)\n"
        "if __name__ == '__main__':\n"
        "    started = threading.Event()\n"
        "    threading.Thread(target=demo_mode._run_child, args=(slow, (), lambda *a: started.set()), daemon=True).start()\n"
        "    assert started.wait(60)\n", encoding="utf-8")
    began = time.monotonic()
    done = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - began < 60
