"""Tests for disguised demonstration mode (Part 2): child-process build lifecycle,
custom `OWN_BASE_NAMES` (`CONTACTS_DB` / `CONTACTS_CONFIG`), API error handling,
leak rollback preserving the previous demo base, privacy guarantees, and UI."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from contacts import circles, db, demo, demo_mode, paths, relations, settings, shape
from contacts.web import desktop_api, server


@pytest.fixture()
def isolated_paths(monkeypatch):
    orig_root, orig_real, orig_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
    snap_attrs = {k: getattr(paths, k) for k in (
        "ROOT", "REAL_ROOT", "DEMO_MODE", "DEMO_DIR", "DATA", "SOURCES", "TAKEOUT", "MBOX", "DB", "DEMO_DB", "CONFIG",
    )}
    snap_db = (db.DATA, db.DB, db.SOURCES)
    for var in (
        "CONTACTS_ROOT", "CONTACTS_REAL_ROOT", "CONTACTS_DEMO",
        "CONTACTS_DB", "CONTACTS_CONFIG", "CONTACTS_MEMORIA_DB",
        "CONTACTS_REAL_DB", "CONTACTS_REAL_CONFIG", "CONTACTS_REAL_MEMORIA_DB",
    ):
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


def _req(base: str, path: str, *, method: str = "GET", body: dict | None = None,
         cookie: str | None = None) -> tuple[int, dict, dict | bytes]:
    headers = {"Accept": "application/json", "Origin": base}
    if cookie:
        headers["Cookie"] = cookie
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, (json.loads(raw) if "json" in hdrs.get("content-type", "") else raw)
    except urllib.error.HTTPError as err:
        raw = err.read()
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        try:
            parsed = json.loads(raw or b"{}")
        except ValueError:
            parsed = raw
        return err.code, hdrs, parsed


def _wait_job(base: str, job_id: str, cookie: str, timeout_s: float = 120.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st, _, job = _req(base, f"/api/jobs/{job_id}", cookie=cookie)
        assert st == 200
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} did not finish within {timeout_s}s")


def test_build_disguised_subprocess_progress_stages_and_own_base_names(tmp_path, monkeypatch, isolated_paths):
    """Reading the shape uses the active database (`CONTACTS_DB` / `CONTACTS_CONFIG`), runs in a
    child process over `demo.building`, reports all progress stages, and leaves the source DB
    byte-identical."""
    real_root = tmp_path / "app-home"
    (real_root / "data").mkdir(parents=True)
    elsewhere = tmp_path / "custom-place"
    elsewhere.mkdir(parents=True)
    custom_db = elsewhere / "minha.db"
    custom_cfg = elsewhere / "minha.config.json"
    custom_mem = elsewhere / "minha.memoria.db"

    paths.activate_root(real_root, demo=False)
    monkeypatch.setenv("CONTACTS_DB", str(custom_db))
    monkeypatch.setenv("CONTACTS_CONFIG", str(custom_cfg))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(custom_mem))
    paths.DB = db.DB = custom_db
    paths.CONFIG = custom_cfg
    settings._PATH_CACHE.clear()
    relations._READY.clear()

    demo.generate(custom_db, n_people=75, quiet=True)
    con = db.connect()
    try:
        circles.build(con, name_with_model=False)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()

    # Default location `<real_root>/data/contacts.db` must NOT even exist!
    assert not (real_root / "data" / "contacts.db").exists()

    custom_cfg.write_text(json.dumps({
        "language": "pt",
        "interface_language": "es",
        "default_region": "BR",
        "me": ["dono.lugar.proprio@prado.example"],
        "ollama_host": "http://192.168.77.12:11434",
        "web_hosts": ["minha-caixa.ts.net"],
        "online": {"dns": True, "gravatar_api_key": "CHAVE-PROPRIA-8811"},
    }), encoding="utf-8")

    sha_before = hashlib.sha256(custom_db.read_bytes()).hexdigest()
    progress_seen: list[tuple[int, int, str]] = []

    meta = demo_mode.build_disguised(
        real_root,
        seed=17,
        on_progress=lambda d, tot, lbl: progress_seen.append((d, tot, lbl)),
        in_subprocess=True,
    )
    sha_after = hashlib.sha256(custom_db.read_bytes()).hexdigest()
    assert sha_before == sha_after

    assert meta["kind"] == "disguised"
    assert meta["lang"] == "pt"
    assert meta["people"] >= 50
    assert not (real_root / "demo.building").exists()

    # Progress reported reading shape, generating, computing, checking privacy, and done
    labels_joined = " | ".join(lbl for _, _, lbl in progress_seen)
    assert "formato numérico" in labels_joined
    assert "pessoas" in labels_joined
    assert "círculos" in labels_joined
    assert "privacidade" in labels_joined

    demo_dir = real_root / "demo"
    assert (demo_dir / "shape.json").is_file()
    shape.check(json.loads((demo_dir / "shape.json").read_text(encoding="utf-8")))
    assert (demo_dir / "data" / "memoria.db").is_file()

    # Decision D: disguised config is brand-new; personal preferences & interface_language='es' did not cross
    disg_cfg = json.loads((demo_dir / "data" / "config.json").read_text(encoding="utf-8"))
    assert disg_cfg["interface_language"] == "pt"
    assert "me" not in disg_cfg and "online" not in disg_cfg and "ollama_host" not in disg_cfg

    ro = db.read_only(custom_db)
    try:
        assert shape.leaks(ro, demo_dir, config_path=custom_cfg) == 0
    finally:
        ro.close()


def test_demo_api_disguised_errors_reveal_shape_and_leak_rollback(tmp_path, monkeypatch, isolated_paths):
    """Decision E: empty DB hides `has_real_data`; <30 people with contact refuses clearly;
    `leaks > 0` deletes `demo.building`, fails with count only, and preserves previous `demo/`."""
    real_root = tmp_path / "api-home"
    (real_root / "data").mkdir(parents=True)
    (real_root / "sources").mkdir(parents=True)
    paths.activate_root(real_root, demo=False)

    # Start on an empty DB, even with `intake_dismissed = 1`
    con = db.connect()
    db.set_meta(con, "intake_dismissed", "1")
    con.commit()
    con.close()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    cookie = f"contatos_{port}={srv.key}"
    try:
        # 1. Empty DB -> `has_real_data` is False and build refuses with `no_real_data`
        st, _, info0 = _req(base, "/api/demo", cookie=cookie)
        assert st == 200 and info0["has_real_data"] is False
        st_b0, _, err0 = _req(base, "/api/demo/build", method="POST", body={"kind": "disguised"}, cookie=cookie)
        assert st_b0 == 400 and err0["code"] == "no_real_data"

        # 2. Fewer than 30 people with contact -> refuses with `too_few_people` naming count & minimum
        con = db.connect()
        con.executescript(db.PEOPLE_SCHEMA)
        for idx in range(14):
            con.execute(
                "INSERT INTO people(id, uid, name, is_me, n_in_personal, n_out, kind) VALUES (?, ?, ?, 0, 2, 1, 'pessoa')",
                (idx + 1, f"u{idx}", f"{demo.FIRST['pt'][idx]} {demo.LAST['pt'][idx]}"),
            )
        con.commit()
        con.close()

        st, _, info_small = _req(base, "/api/demo", cookie=cookie)
        assert st == 200 and info_small["has_real_data"] is True and info_small["people_with_contact"] == 14
        st_bs, _, err_s = _req(base, "/api/demo/build", method="POST", body={"kind": "disguised"}, cookie=cookie)
        assert st_bs == 400 and err_s["code"] == "too_few_people"
        assert "14" in err_s["error"] and "30" in err_s["error"]

        # 3. Populate real DB (>= 30 people) and pre-build a `sample` demo in `<real_root>/demo/`
        relations._READY.clear()
        demo.generate(real_root / "data" / "contacts.db", n_people=75, quiet=True)
        (real_root / "data" / "config.json").write_text(json.dumps({
            "language": "pt",
            "me": ["segredo.unico.dono@prado.example"],
        }), encoding="utf-8")
        demo_mode.build_sample(real_root, lang="pt", n_people=100, in_subprocess=False)
        assert demo_mode.read_info(real_root / "demo")["kind"] == "sample"

        # 4a. Direct worker test: plant a real byte leak in `demo.building` right before `_verify_zero_leaks`
        orig_verify = demo_mode._verify_zero_leaks

        def planted_verify(r_db: Path, r_cfg: Path | None, staging: Path) -> None:
            (staging / "data" / "leaked.log").write_text(
                "oops segredo.unico.dono@prado.example here", encoding="utf-8"
            )
            orig_verify(r_db, r_cfg, staging)

        monkeypatch.setattr(demo_mode, "_verify_zero_leaks", planted_verify)
        with pytest.raises(shape.ShapeLeakError) as exc_lk:
            demo_mode.build_disguised(real_root, seed=13, in_subprocess=False)
        assert exc_lk.value.count >= 1
        assert not (real_root / "demo.building").exists()
        assert demo_mode.read_info(real_root / "demo")["kind"] == "sample"
        monkeypatch.setattr(demo_mode, "_verify_zero_leaks", orig_verify)

        # 4b. HTTP job test (`POST /api/demo/build`): `ShapeLeakError` fails job with count only, never secret!
        orig_build_disguised = demo_mode.build_disguised

        def build_raising_real_leak(root=None, **kw):
            staging = Path(root or real_root) / "demo.building"
            (staging / "data").mkdir(parents=True, exist_ok=True)
            (staging / "data" / "leaked.log").write_text(
                "oops segredo.unico.dono@prado.example here", encoding="utf-8"
            )
            demo_mode._verify_zero_leaks(
                real_root / "data" / "contacts.db",
                real_root / "data" / "config.json",
                staging,
            )

        monkeypatch.setattr(demo_mode, "build_disguised", build_raising_real_leak)
        st_lk, _, started_lk = _req(base, "/api/demo/build", method="POST", body={"kind": "disguised"}, cookie=cookie)
        assert st_lk == 200 and started_lk["kind"] == "disguised"
        failed_job = _wait_job(base, started_lk["job"], cookie)
        assert failed_job["status"] == "error"
        assert "1 ocorrência" in failed_job["error"]
        assert "segredo.unico.dono" not in failed_job["error"]
        assert not (real_root / "demo.building").exists()
        # Previous `sample` demo base remains completely intact!
        assert demo_mode.read_info(real_root / "demo")["kind"] == "sample"

        # 5. Restore real child-process `build_disguised` -> succeeds and `/api/demo/reveal-shape` works
        monkeypatch.setattr(demo_mode, "build_disguised", orig_build_disguised)
        st_ok, _, started_ok = _req(base, "/api/demo/build", method="POST", body={"kind": "disguised"}, cookie=cookie)
        assert st_ok == 200
        done_job = _wait_job(base, started_ok["job"], cookie)
        assert done_job["status"] == "done" and done_job["result"]["kind"] == "disguised"

        st_d, _, info_done = _req(base, "/api/demo", cookie=cookie)
        assert st_d == 200 and info_done["built"]["kind"] == "disguised" and info_done["has_shape"] is True

        # Terminal mode reveal-shape returns relative path
        monkeypatch.setattr(desktop_api, "SHELL", None)
        st_rev, _, rev_term = _req(base, "/api/demo/reveal-shape", method="POST", body={}, cookie=cookie)
        assert st_rev == 200 and rev_term == {"ok": True, "opened": False, "file": "demo/shape.json"}

        # Desktop app mode reveal-shape opens the demo folder in file manager
        launched: list[str] = []
        monkeypatch.setattr(desktop_api, "SHELL", object())
        monkeypatch.setattr(desktop_api, "_launch", lambda target: launched.append(target))
        st_rev2, _, rev_desk = _req(base, "/api/demo/reveal-shape", method="POST", body={}, cookie=cookie)
        assert st_rev2 == 200 and rev_desk == {"ok": True, "opened": True}
        assert launched == [str((real_root / "demo").resolve())]
    finally:
        srv.shutdown()
        srv.server_close()


def test_browser_disguised_demo_card_mark_scaled_and_reveal_shape(tmp_path, isolated_paths):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import cdp

    if not cdp.chromium():
        pytest.skip("sem Chromium nesta máquina")

    real_root = tmp_path / "browser-home"
    (real_root / "data").mkdir(parents=True)
    (real_root / "sources").mkdir(parents=True)
    paths.activate_root(real_root, demo=False)

    srv_real = server.make_server(0)
    threading.Thread(target=srv_real.serve_forever, daemon=True).start()
    base_real = f"http://127.0.0.1:{srv_real.server_address[1]}"
    browser = cdp.Browser(1280, 900)
    try:
        # 1. Empty real base -> disguised option is NOT offered
        browser.go(f"{base_real}/?t={srv_real.key}#/preferences")
        browser.wait("document.querySelector('#demo-card')")
        assert browser.run("!!document.querySelector('#demo-disguised-option')") is False

        # 2. Tiny real base (< 30 people with contact) -> card offers option with honest text; click refuses clearly
        con = db.connect()
        con.executescript(db.PEOPLE_SCHEMA)
        for idx in range(10):
            con.execute(
                "INSERT INTO people(id, uid, name, is_me, n_in_personal, n_out, kind) VALUES (?, ?, ?, 0, 2, 1, 'pessoa')",
                (idx + 1, f"t{idx}", f"{demo.FIRST['pt'][idx]} {demo.LAST['pt'][idx]}"),
            )
        con.commit()
        con.close()

        browser.run("window.dispatchEvent(new Event('reroute'))")
        browser.wait("document.querySelector('#demo-disguised-option')")
        opt_txt = browser.run("document.querySelector('#demo-disguised-option').textContent")
        assert "Meus dados disfarçados:" in opt_txt
        assert "Quem assistir vê quantas pessoas existem" in opt_txt
        assert "anônimo" not in opt_txt.lower() and "100%" not in opt_txt

        browser.run("document.querySelector('#demo-build-disguised').click()")
        browser.wait("document.querySelector('#demo-card-job .jobbar.bad')")
        err_txt = browser.run("document.querySelector('#demo-card-job').textContent")
        assert "poucas pessoas com conversa" in err_txt and "10" in err_txt and "30" in err_txt

        # 3. Populate real base & build a scaled disguised demo (`max_people=55, max_messages=1200`)
        relations._READY.clear()
        demo.generate(real_root / "data" / "contacts.db", n_people=100, quiet=True)
        con = db.connect()
        circles.build(con, name_with_model=False)
        con.close()
        built_meta = demo_mode.build_disguised(
            real_root, seed=21, max_people=55, max_messages=1200, in_subprocess=True
        )
        assert built_meta["scaled"] is not None

        browser.run("window.dispatchEvent(new Event('reroute'))")
        browser.wait("document.querySelector('#demo-open-disguised')")
        card_pt = browser.run("document.querySelector('#demo-card').textContent")
        assert "montada: meus dados disfarçados" in card_pt
        assert "Abrir" in card_pt and "Montar de novo" in card_pt
        assert "Ver o que foi lido dos meus dados" in card_pt
        assert "volumes reduzidos para a demonstração:" in card_pt

        browser.run("document.querySelector('[data-demo-reveal-shape]').click()")
        browser.wait("document.querySelector('#toast')?.textContent.includes('demo/shape.json')")

        # English translation on Preferences card
        browser.run("document.querySelector('.lang-switch [data-lang=\"en\"]').click()")
        browser.wait("document.documentElement.lang === 'en' && document.querySelector('#demo-open-disguised')")
        card_en = browser.run("document.querySelector('#demo-card').textContent")
        assert "built: my data disguised" in card_en
        assert "Anyone watching sees how many people exist" in card_en
        assert "See what was read from my data" in card_en
        assert "volumes scaled down for demonstration:" in card_en
    finally:
        srv_real.shutdown()
        srv_real.server_close()

    # 4. Serve the disguised demo base and inspect Home, Circles, and Preferences at 1280 px & 390 px (pt & en)
    paths.activate_root(real_root / "demo", demo=True, real_root=real_root)
    srv_disg = server.make_server(0)
    threading.Thread(target=srv_disg.serve_forever, daemon=True).start()
    base_disg = f"http://127.0.0.1:{srv_disg.server_address[1]}"
    try:
        browser.go(f"{base_disg}/?t={srv_disg.key}#/")
        browser.wait("document.querySelector('#view .page')")
        assert "seus dados disfarçados · nomes e textos inventados" in browser.run("document.title")
        foot_pt = browser.run("document.querySelector('#side-foot').textContent")
        assert "seus dados disfarçados · nomes e textos inventados" in foot_pt
        assert "volumes reduzidos para a demonstração:" in foot_pt
        assert "Voltar aos meus dados" in foot_pt

        for h in ("#/", "#/circles", "#/preferences"):
            browser.run(f"location.hash = {json.dumps(h)}")
            browser.wait("!document.querySelector('#view .loading') && document.querySelector('#view .page')")
            assert browser.run("document.documentElement.scrollWidth > window.innerWidth") is False, h

        disg_card = browser.run("document.querySelector('#demo-card').textContent")
        assert "seus dados disfarçados" in disg_card
        assert "Ver o que foi lido dos meus dados" in disg_card

        # Switch to English -> mark, scaled warning, and title translate immediately
        browser.run("document.querySelector('.lang-switch [data-lang=\"en\"]').click()")
        browser.wait("document.documentElement.lang === 'en'")
        assert "your data disguised · names and texts made up" in browser.run("document.title")
        foot_en = browser.run("document.querySelector('#side-foot').textContent")
        assert "your data disguised · names and texts made up" in foot_en
        assert "volumes scaled down for demonstration:" in foot_en
        assert "Back to my data" in foot_en

        # 390 px mobile viewport -> `#demo-bar` shows disguised mark, scaled volumes, and return button with no overflow
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        for h in ("#/", "#/circles", "#/preferences"):
            browser.run(f"location.hash = {json.dumps(h)}")
            browser.wait("!document.querySelector('#view .loading') && document.querySelector('#view .page')")
            mob = browser.run("""(() => {
                const bar = document.querySelector('#demo-bar');
                return { text: bar?.textContent || '', overflow: document.documentElement.scrollWidth > window.innerWidth };
            })()""")
            assert "your data disguised · names and texts made up" in mob["text"]
            assert "volumes scaled down for demonstration:" in mob["text"]
            assert "Back to my data" in mob["text"]
            assert mob["overflow"] is False, h
    finally:
        browser.close()
        srv_disg.shutdown()
        srv_disg.server_close()
