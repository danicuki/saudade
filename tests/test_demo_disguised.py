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


def _generate_once_free(path: Path, **kw) -> None:
    """`demo.generate` starts by deleting the old file. On Windows a file in use cannot be
    deleted, and the test server may still be closing the connection of the request it has
    just answered: try again for a few seconds."""
    for _ in range(100):
        try:
            demo.generate(path, **kw)
            return
        except PermissionError:
            time.sleep(0.1)
    demo.generate(path, **kw)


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

    # The generated databases are compacted before the check: no freed pages, no pending
    # journal, so what the check reads value by value is all the files hold.
    import sqlite3

    for name in ("contacts.db", "memoria.db"):
        gen = sqlite3.connect(f"file:{demo_dir / 'data' / name}?mode=ro", uri=True)
        try:
            assert gen.execute("PRAGMA freelist_count").fetchone()[0] == 0, name
        finally:
            gen.close()
        wal = demo_dir / "data" / (name + "-wal")
        assert not wal.exists() or wal.stat().st_size == 0, name

    # The invented people get the same likely facts as real ones, worked out from their
    # invented names (nothing about the real people's gender crosses).
    gen = sqlite3.connect(f"file:{demo_dir / 'data' / 'contacts.db'}?mode=ro", uri=True)
    try:
        by_gender = dict(gen.execute("SELECT gender, COUNT(*) FROM person_gender GROUP BY gender"))
    finally:
        gen.close()
    assert by_gender.get("f", 0) > 0 and by_gender.get("m", 0) > 0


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
        _generate_once_free(real_root / "data" / "contacts.db", n_people=75, quiet=True)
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

        calls: list[int] = []

        def planted_verify(r_db: Path, r_cfg: Path | None, staging: Path) -> None:  # noqa: F811
            calls.append(1)
            (staging / "data" / "leaked.log").write_text(
                "oops segredo.unico.dono@prado.example here", encoding="utf-8"
            )
            orig_verify(r_db, r_cfg, staging)

        monkeypatch.setattr(demo_mode, "_verify_zero_leaks", planted_verify)
        with pytest.raises(shape.ShapeLeakError) as exc_lk:
            demo_mode.build_disguised(real_root, seed=13, in_subprocess=False)
        assert exc_lk.value.count >= 1
        assert len(calls) == demo_mode.DRAWS        # every draw was checked, and every one refused
        assert not (real_root / "demo.building").exists()
        assert demo_mode.read_info(real_root / "demo")["kind"] == "sample"

        # 4a'. A draw that fails the check is thrown away and the next one starts from nothing:
        # when only the first draw is bad, the job ends with a clean base.
        calls.clear()

        def first_draw_bad(r_db: Path, r_cfg: Path | None, staging: Path) -> None:
            calls.append(1)
            if len(calls) == 1:
                (staging / "data" / "leaked.log").write_text(
                    "oops segredo.unico.dono@prado.example here", encoding="utf-8"
                )
            orig_verify(r_db, r_cfg, staging)

        monkeypatch.setattr(demo_mode, "_verify_zero_leaks", first_draw_bad)
        meta_retry = demo_mode.build_disguised(real_root, seed=13, in_subprocess=False)
        assert len(calls) == 2 and meta_retry["kind"] == "disguised"
        assert not (real_root / "demo.building").exists()
        assert not (real_root / "demo" / "data" / "leaked.log").exists()
        ro_retry = db.read_only(real_root / "data" / "contacts.db")
        try:
            assert shape.leaks(ro_retry, real_root / "demo", config_path=real_root / "data" / "config.json") == 0
        finally:
            ro_retry.close()
        monkeypatch.setattr(demo_mode, "_verify_zero_leaks", orig_verify)
        relations._READY.clear()        # same process, same staging path as the build before
        demo_mode.build_sample(real_root, lang="pt", n_people=100, in_subprocess=False)
        assert demo_mode.read_info(real_root / "demo")["kind"] == "sample"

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

        # 3. Fill the source with invented people, then ask for a disguised demo cut down in size
        # (`max_people=55, max_messages=1200`).
        relations._READY.clear()
        _generate_once_free(real_root / "data" / "contacts.db", n_people=100, quiet=True)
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


def test_guarantee_1_shape_check_rejects_free_text_and_generates_nothing(tmp_path, isolated_paths):
    """Guarantee 1 (2.4.1): `shape.check` refuses any free text, extra field, or unknown code,
    and `generate_from_shape` creates nothing on disk when validation fails."""
    src_root = tmp_path / "g1-src"
    src_root.mkdir(parents=True)
    paths.activate_root(src_root, demo=False)
    relations._READY.clear()
    src_db = src_root / "data" / "contacts.db"
    demo.generate(src_db, n_people=70, quiet=True)

    ro = db.read_only(src_db)
    try:
        valid = shape.extract(ro)
    finally:
        ro.close()

    import copy

    mutations = [
        # Name injected into a list
        lambda d: d["people"][0]["cards"].append("Beatriz Camargo"),
        # Email address in a new field
        lambda d: d["owner"].__setitem__("email", "beatriz@mail.example"),
        # Code-like string not in the closed vocabulary
        lambda d: d["people"][0]["roles"].append({"role": "mentor_secreto", "when": "hoje"}),
    ]
    for idx, mutate in enumerate(mutations):
        tampered = copy.deepcopy(valid)
        mutate(tampered)
        out_db = tmp_path / f"g1-never-{idx}" / "data" / "contacts.db"
        with pytest.raises(shape.ShapeError):
            demo.generate_from_shape(out_db, tampered, quiet=True)
        assert not out_db.parent.exists()


def test_guarantee_2_nothing_crosses_all_unique_markers_and_all_demo_files(tmp_path, isolated_paths):
    """Guarantee 2 (2.4.2 + Decisions B & D): plant unique markers across every text column and
    preference secret of a synthetic 'real' archive, build the disguised archive, and scan the
    raw bytes of every file in `<root>/demo/`."""
    from contacts import campaigns, classify, deliverability, enrich, feedback, lists, story, topics

    real_root = tmp_path / "g2-home"
    (real_root / "data").mkdir(parents=True)
    paths.activate_root(real_root, demo=False)
    relations._READY.clear()
    real_db = real_root / "data" / "contacts.db"
    real_cfg = real_root / "data" / "config.json"

    demo.generate(real_db, n_people=85, showcase=True, quiet=True, lang="pt")

    markers = [
        "MK_PERSON_NAME_701",
        "MK_NICKNAME_702",
        "mk.addr.703@secret-dom.example",
        "+5511970470470",
        "11970470470",
        "mk_handle_705",
        "MK_SUBJECT_706",
        "MK_BODY_707",
        "MK_CHAT_708",
        "MK_GROUP_TITLE_709",
        "MK_OWNER_NOTE_710",
        "MK_CARD_NOTE_711",
        "MK_COMPANY_712",
        "MK_JOB_TITLE_713",
        "MK_CITY_714",
        "MK_STORY_715",
        "MK_STORY_NOTES_716",
        "MK_TOPIC_717",
        "MK_LIST_718",
        "mk_listword_719",
        "mk.listaddr.720@secret-list.example",
        "MK_CIRCLE_721",
        "MK_CIRCLE_OVR_722",
        "MK_CAMPAIGN_723",
        "mk-camp-724.secret.example",
        "MK_CAMP_BODY_725",
        "MK_DRAFT_726",
        "MK_CONTACT_LOG_727",
        "MK_DNC_728",
        "MK_FEEDBACK_729",
        "MK_META_VAL_730",
        "mk_insta_owner_731",
        "MK_ATTACH_732",
        "MK_ENRICH_BIO_733",
        "MK_API_KEY_734",
        "10.73.50.99",
        "mk-box-736.private.ts.net",
        "mk.owner.737@secret.example",
        "MK_WA_738",
    ]

    con = db.connect()
    try:
        p_id, p_uid = con.execute(
            "SELECT id, uid FROM people WHERE is_me = 0 AND kind = 'pessoa' ORDER BY id LIMIT 1"
        ).fetchone()
        anc = con.execute("SELECT MIN(identity_id) FROM person_identities WHERE person_id = ?", (p_id,)).fetchone()[0]

        # 1. Names, nicknames, emails, phones, handles, companies, job titles, cities, card notes
        con.execute("UPDATE people SET name = 'Carlos MK_PERSON_NAME_701' WHERE id = ?", (p_id,))
        db.add_card(
            con, "agenda", "secret.vcf",
            [("email", "mk.addr.703@secret-dom.example", "", "mk.addr.703@secret-dom.example"),
             ("phone", "+5511970470470", "cell", "+55 11 97047-0470")],
            name="Carlos MK_PERSON_NAME_701",
            given="Carlos",
            family="MK_PERSON_NAME_701",
            nickname="MK_NICKNAME_702",
            org="Empresa MK_COMPANY_712",
            title="Cargo MK_JOB_TITLE_713",
            city="Cidade MK_CITY_714",
            note="Aniversario e nota longa MK_CARD_NOTE_711 guardada na agenda.",
        )
        con.execute("INSERT INTO identities(kind, value) VALUES ('twitter', 'mk_handle_705')")
        con.execute("INSERT INTO addresses(email, domain) VALUES ('mk.addr.703@secret-dom.example', 'secret-dom.example')")
        con.execute("INSERT INTO me(email, source, n_sent, confirmed) VALUES ('mk.owner.737@secret.example', 'owner', 5, 1)")

        # 2. Messages, subjects, bodies, attachments, chat messages, group titles
        cur_m = con.execute(
            "INSERT INTO messages(gm_msgid, gm_thrid, message_id, ts, subject, body, body_new, body_kind, n_att)"
            " VALUES ('gm-mk', 'th-mk', '<mk@secret.example>', 1710000000,"
            " 'Assunto exclusivo MK_SUBJECT_706 com texto longo',"
            " 'Corpo exclusivo MK_BODY_707 com mais de vinte e cinco caracteres aqui.',"
            " 'Corpo exclusivo MK_BODY_707 com mais de vinte e cinco caracteres aqui.', 'plain', 1)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS attachments (id INTEGER PRIMARY KEY, message_id INTEGER, filename TEXT, content_type TEXT, size INTEGER)"
        )
        con.execute(
            "INSERT INTO attachments(message_id, filename, content_type, size) VALUES (?, 'contrato_MK_ATTACH_732.pdf', 'application/pdf', 1200)",
            (cur_m.lastrowid,),
        )
        cur_g = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 'grp-mk', 'Grupo MK_GROUP_TITLE_709', 1)"
        )
        con.execute(
            "INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
            " VALUES (?, 1710000100, NULL, 1, 'text', 'Mensagem longa de chat MK_CHAT_708 com mais de vinte e cinco letras.', 0, 0)",
            (cur_g.lastrowid,),
        )

        # 3. Owner notes, company row, stories, story_notes, topics
        classify.ensure_schema(con)
        con.execute(
            "INSERT OR REPLACE INTO profile_overrides(anchor, relation, roles, note) VALUES (?, 'amigo', '{}', ?)",
            (anc, "Nota privada MK_OWNER_NOTE_710 escrita pelo dono sobre esta pessoa."),
        )
        con.execute(
            "INSERT INTO people(uid, name, is_me, n_in_personal, n_out, kind) VALUES ('org-mk', 'Empresa MK_COMPANY_712', 0, 3, 0, 'organizacao')"
        )
        con.executescript(story.SCHEMA)
        s_cols = [r[1] for r in con.execute("PRAGMA table_info(person_story)")]
        s_vals = {
            "uid": p_uid,
            "text": "Historia longa MK_STORY_715 com varios detalhes que nunca podem atravessar.",
            "model": "demo", "input_hash": "mk", "updated_at": 1710000000, "created_at": 1710000000,
            "language": "pt", "lang": "pt", "flags": "[]",
        }
        con.execute(
            f"INSERT OR REPLACE INTO person_story VALUES ({', '.join('?' * len(s_cols))})",
            tuple(s_vals.get(c) for c in s_cols),
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS story_notes (block_hash TEXT PRIMARY KEY, notes TEXT, model TEXT, created_at INTEGER)"
        )
        con.execute(
            "INSERT OR REPLACE INTO story_notes VALUES ('bh-mk', 'Resumo intermediario MK_STORY_NOTES_716 com mais de vinte e cinco letras.', 'demo', 1710000000)"
        )
        topics.ensure_schema(con)
        con.execute("UPDATE topic_clusters SET label = 'Tema MK_TOPIC_717' WHERE id = 1")
        con.execute("UPDATE topic_labels SET label = 'Tema MK_TOPIC_717' WHERE rowid = 1")

        # 4. Lists, circles, circle overrides, campaigns, drafts, contact_log, do_not_contact, feedback, enrichment, meta
        mk_list = lists.create(con, "Lista MK_LIST_718", ["mk_listword_719"])
        lists.import_addresses(con, mk_list["id"], "Name,Email\nCarlos MK_PERSON_NAME_701,mk.listaddr.720@secret-list.example")
        con.execute("UPDATE circles SET name = 'Circulo MK_CIRCLE_721', auto_name = 'Circulo MK_CIRCLE_721' WHERE rowid = 1")
        ckey = con.execute("SELECT key FROM circles LIMIT 1").fetchone()[0]
        con.execute(
            "CREATE TABLE IF NOT EXISTS circle_overrides (key TEXT PRIMARY KEY, name TEXT, hidden INTEGER DEFAULT 0)"
        )
        con.execute("INSERT OR REPLACE INTO circle_overrides(key, name, hidden) VALUES (?, 'Circulo MK_CIRCLE_OVR_722', 0)", (ckey,))

        camp_id = campaigns.create(
            con,
            "Campanha MK_CAMPAIGN_723",
            "artigo",
            url="https://mk-camp-724.secret.example/post",
            body="Texto completo da campanha MK_CAMP_BODY_725 com mais de vinte e cinco letras.",
            language="pt",
        )
        con.execute(
            "INSERT OR REPLACE INTO campaign_people(campaign_id, uid, tier, score, reasons, channel, address, draft, status, updated_at, subject, language)"
            " VALUES (?, ?, 'proximos', 0.95, '[]', 'email', 'mk.addr.703@secret-dom.example',"
            " 'Rascunho exclusivo MK_DRAFT_726 preparado para envio com mais de vinte e cinco letras.', 'sugerido', 1710000000, 'Assunto MK_SUBJECT_706 exclusivo longo', 'pt')",
            (camp_id, p_uid),
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS contact_log (id INTEGER PRIMARY KEY, uid TEXT, ts INTEGER, channel TEXT, campaign_id INTEGER, note TEXT)"
        )
        con.execute("INSERT INTO contact_log(uid, ts, channel, campaign_id, note) VALUES (?, 1710000000, 'email', ?, 'Anotacao MK_CONTACT_LOG_727')", (p_uid, camp_id))
        con.execute(
            "INSERT OR REPLACE INTO do_not_contact(identity_id, reason, uid) VALUES (?, 'Motivo MK_DNC_728 privado', ?)",
            (anc, p_uid),
        )
        con.executescript(feedback.SCHEMA)
        con.execute(
            "INSERT INTO system_feedback(ts, screen, uid, kind, text) VALUES (1710000000, 'home', ?, 'ideia', 'Comentario longo MK_FEEDBACK_729 deixado pelo dono na tela.')",
            (p_uid,),
        )
        con.executescript(enrich.SCHEMA)
        con.execute(
            "INSERT INTO person_enrichment(uid, provider, field, value, url, fetched_at) VALUES (?, 'github', 'bio', 'Biografia longa MK_ENRICH_BIO_733 trazida de servico externo.', 'https://mk-camp-724.secret.example/u', 1710000000)",
            (p_uid,),
        )
        deliverability.SCHEMA and con.executescript(deliverability.SCHEMA)
        db.set_meta(con, "custom_owner_marker", "MK_META_VAL_730")
        db.set_meta(con, "instagram_owner_username", "mk_insta_owner_731")
        con.commit()

        src_full_names = [
            r[0] for r in con.execute("SELECT DISTINCT name FROM people WHERE name LIKE '% %'")
        ]
        src_emails = [r[0] for r in con.execute("SELECT DISTINCT email FROM addresses")]
        src_phones = [r[0] for r in con.execute("SELECT DISTINCT value FROM identities WHERE kind = 'phone'")]
    finally:
        con.close()

    real_cfg.write_text(json.dumps({
        "language": "pt",
        "interface_language": "en",
        "default_region": "BR",
        "me": ["mk.owner.737@secret.example"],
        "whatsapp_my_names": ["Dono MK_WA_738"],
        "ollama_host": "http://10.73.50.99:11434",
        "web_hosts": ["mk-box-736.private.ts.net"],
        "online": {"dns": True, "gravatar": True, "gravatar_api_key": "MK_API_KEY_734"},
    }), encoding="utf-8")

    meta = demo_mode.build_disguised(real_root, seed=31, in_subprocess=True)
    assert meta["kind"] == "disguised"

    demo_dir = real_root / "demo"
    # Touch web key too (as opening the demo server does) so it is included in the byte scan
    _ = server.stored_key(server.key_file(demo_dir / "data" / "contacts.db"))

    demo_files = [p for p in sorted(demo_dir.rglob("*")) if p.is_file()]
    rel_names = {p.relative_to(demo_dir).as_posix() for p in demo_files}
    for expected in ("shape.json", "demo.json", "data/contacts.db", "data/memoria.db", "data/config.json", "data/contacts.db.web.key"):
        assert expected in rel_names, rel_names
    assert any(r.startswith("data/fotos/") for r in rel_names)

    # Package leak scanner must report 0
    ro = db.read_only(real_db)
    try:
        assert shape.leaks(ro, demo_dir, config_path=real_cfg) == 0
    finally:
        ro.close()

    # Independent check over every file in `<real_root>/demo/`, written apart from the package's.
    # The planted markers are unique, so they are looked for anywhere in the raw bytes. A source
    # address, phone or full name counts where it stands whole: both bases draw from the same
    # example names here, and an invented "Joana Ramos" is not the source's "Ana Ramos". Inside
    # a database the columns of a row sit side by side in the raw bytes, so those are read
    # value by value.
    import re
    import sqlite3

    def whole(kind: str, needle: bytes):
        core = re.escape(needle)
        if kind == "email":
            return re.compile(rb"(?<![a-z0-9._%+\-])" + core + rb"(?![a-z0-9\-]|\.[a-z0-9])")
        if kind == "phone":
            return re.compile(rb"(?<![0-9])" + core + rb"(?![0-9])")
        return re.compile(rb"(?<![a-z0-9\x80-\xff])" + core + rb"(?![a-z0-9\x80-\xff])")

    unique_markers = [m.lower().encode("utf-8") for m in markers]
    source_values: list[tuple[bytes, object]] = []
    for em in src_emails:
        needle = em.lower().encode("utf-8")
        source_values.append((needle, whole("email", needle)))
    for ph in src_phones:
        digits = "".join(c for c in ph if c.isdigit())
        if len(digits) >= 8:
            source_values.append((digits.encode("ascii"), whole("phone", digits.encode("ascii"))))
    for nm in src_full_names:
        if len(nm.strip()) >= 5:
            needle = shape._fold_utf8_lower(nm.strip().encode("utf-8"))
            source_values.append((needle, whole("name", needle)))
    assert len(source_values) > 100

    def stored_values(db_file: Path):
        gen = sqlite3.connect(db_file.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            tables = [r[0] for r in gen.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            for table in tables:
                for row in gen.execute(f'SELECT * FROM "{table}"'):
                    for value in row:
                        if isinstance(value, str):
                            yield table, value.encode("utf-8")
                        elif isinstance(value, bytes):
                            yield table, value
        finally:
            gen.close()

    def findings(fpath: Path, rel: str) -> list[str]:
        raw = fpath.read_bytes()
        blob = shape._fold_utf8_lower(raw)
        out = [f"marker {needle!r} in {rel}" for needle in unique_markers if needle in blob]
        if raw.startswith(b"SQLite format 3\x00"):
            text = shape._fold_utf8_lower(b"\x00".join(value for _table, value in stored_values(fpath)))
        else:
            text = blob
        out += [
            f"source value {needle!r} stands whole in {rel}"
            for needle, pattern in source_values
            if needle in text and pattern.search(text)
        ]
        return out

    for fpath in demo_files:
        rel = fpath.relative_to(demo_dir).as_posix()
        assert findings(fpath, rel) == [], rel

    # The check above is not blind: the same source values, written into a copy of the
    # generated base next to another text column, are found.
    import shutil

    one_email = next(e for e in src_emails if not e.startswith("mk."))
    one_name = next(n for n in src_full_names if "MK_" not in n and len(n.strip()) >= 5)
    one_phone = next(d for d in ("".join(c for c in ph if c.isdigit()) for ph in src_phones) if len(d) >= 8)
    planted_db = tmp_path / "planted-copy.db"
    shutil.copyfile(demo_dir / "data" / "contacts.db", planted_db)
    pc = sqlite3.connect(planted_db)
    try:
        pc.execute("CREATE TABLE planted (kind TEXT, v TEXT)")
        pc.executemany("INSERT INTO planted VALUES ('email', ?)", [(one_email,), (one_name,), (one_phone,)])
        pc.commit()
    finally:
        pc.close()
    found = "\n".join(findings(planted_db, "planted-copy.db"))
    for value in (one_email, one_name, one_phone):
        assert repr(shape._fold_utf8_lower(value.strip().encode("utf-8"))) in found, value


def test_guarantees_3_4_5_readonly_hash_never_opens_real_db_and_cookie_key_isolation(tmp_path, monkeypatch, isolated_paths):
    """Guarantees 3, 4, and 5 on a disguised database:
    3. Real database SHA-256 is byte-for-byte unchanged (even with a concurrent WAL connection open).
    4. Disguised demo server never calls `db.connect` or `db.read_only` on the real database path.
    5. Cookie and key isolation holds in both directions, and switching back never leaks the real key."""
    real_root = tmp_path / "g345-home"
    (real_root / "data").mkdir(parents=True)
    (real_root / "sources").mkdir(parents=True)
    paths.activate_root(real_root, demo=False)
    relations._READY.clear()

    real_db = real_root / "data" / "contacts.db"
    real_cfg = real_root / "data" / "config.json"
    demo.generate(real_db, n_people=75, quiet=True)
    con_ckpt = db.connect()
    circles.build(con_ckpt, name_with_model=False)
    con_ckpt.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con_ckpt.close()
    real_cfg.write_text(json.dumps({
        "language": "pt",
        "me": ["dono.g345@prado.example"],
        "online": {"gravatar_api_key": "G345-REAL-SECRET"},
    }), encoding="utf-8")
    real_key = server.stored_key(server.key_file(real_db))

    db_sha_before = hashlib.sha256(real_db.read_bytes()).hexdigest()
    cfg_sha_before = hashlib.sha256(real_cfg.read_bytes()).hexdigest()

    # Keep a live web reader open on the real DB while `build_disguised` runs read-only
    live_con = db.connect(web=True)
    try:
        meta = demo_mode.build_disguised(real_root, seed=29, in_subprocess=True)
        assert meta["kind"] == "disguised"
    finally:
        live_con.close()

    # Guarantee 3: byte-for-byte identical real DB and real config
    assert hashlib.sha256(real_db.read_bytes()).hexdigest() == db_sha_before
    assert hashlib.sha256(real_cfg.read_bytes()).hexdigest() == cfg_sha_before

    demo_dir = real_root / "demo"
    demo_db = demo_dir / "data" / "contacts.db"
    demo_key = server.stored_key(server.key_file(demo_db))
    assert demo_key != real_key

    # Guarantee 5a: Real server rejects disguised demo cookie and disguised key
    real_srv = server.make_server(0)
    real_srv.key = real_key
    rport = real_srv.server_address[1]
    threading.Thread(target=real_srv.serve_forever, daemon=True).start()
    rbase = f"http://127.0.0.1:{rport}"
    try:
        assert _req(rbase, "/api/meta", cookie=f"contatos_demo_{rport}={demo_key}")[0] == 401
        assert _req(rbase, "/api/meta", cookie=f"contatos_{rport}={demo_key}")[0] == 401
        st_r, _, m_r = _req(rbase, "/api/meta", cookie=f"contatos_{rport}={real_key}")
        assert st_r == 200 and m_r["demo"] is False
    finally:
        real_srv.shutdown()
        real_srv.server_close()

    # Guarantee 4 & 5b: Activate disguised demo server and forbid ANY open of `real_db`!
    paths.activate_root(demo_dir, demo=True, real_root=real_root)
    orig_connect = db.connect
    orig_readonly = db.read_only
    real_data_dir = (real_root / "data").resolve()

    def guarded_connect(*args, **kwargs):
        target = Path(db.DB).resolve()
        assert not target.is_relative_to(real_data_dir), f"disguised server opened real DB: {target}"
        return orig_connect(*args, **kwargs)

    def guarded_readonly(path_arg, *args, **kwargs):
        target = Path(path_arg).resolve()
        assert not target.is_relative_to(real_data_dir), f"disguised server read real DB: {target}"
        return orig_readonly(path_arg, *args, **kwargs)

    monkeypatch.setattr(db, "connect", guarded_connect)
    monkeypatch.setattr(db, "read_only", guarded_readonly)

    disg_srv = server.make_server(0)
    disg_srv.key = demo_key
    disg_srv._can_exec_switch = True
    disg_srv._shutdown_on_switch = False
    dport = disg_srv.server_address[1]
    threading.Thread(target=disg_srv.serve_forever, daemon=True).start()
    dbase = f"http://127.0.0.1:{dport}"
    dcookie = f"contatos_demo_{dport}={demo_key}"
    try:
        # Real cookie/key rejected by disguised demo server
        assert _req(dbase, "/api/meta", cookie=f"contatos_{dport}={real_key}")[0] == 401
        assert _req(dbase, "/api/meta", cookie=f"contatos_demo_{dport}={real_key}")[0] == 401

        # Disguised demo cookie works across views without ever touching real_db
        st_m, _, m_d = _req(dbase, "/api/meta", cookie=dcookie)
        assert st_m == 200 and m_d["demo"]["active"] is True and m_d["demo"]["kind"] == "disguised"
        for ep in ("/api/home", "/api/people?size=5", "/api/circles", "/api/companies", "/api/demo", "/api/preferences"):
            assert _req(dbase, ep, cookie=dcookie)[0] == 200, ep

        # Disguised sandbox message specifically says "Estes são seus dados disfarçados:"
        st_sb, _, err_sb = _req(
            dbase, "/api/sources/run", method="POST", body={"step": "importar", "confirm": True}, cookie=dcookie
        )
        assert st_sb == 400 and "Estes são seus dados disfarçados:" in err_sb["error"]

        # Switching back to real never opens real_db and never sends real_key or Set-Cookie
        st_sw, sw_hdrs, sw_body = _req(dbase, "/api/demo/switch", method="POST", body={"target": "real"}, cookie=dcookie)
        if os.name != "nt":
            assert st_sw == 200 and sw_body["ok"] is True
        assert "set-cookie" not in sw_hdrs
        assert real_key not in json.dumps(sw_body)
    finally:
        disg_srv.shutdown()
        disg_srv.server_close()


def test_remove_tree_waits_for_a_file_still_in_use(tmp_path, monkeypatch):
    """On Windows a file some part of the program is still closing cannot be deleted: the
    folder is tried again a few times, and the error is shown only if it never frees."""
    import shutil

    folder = tmp_path / "building"
    (folder / "data").mkdir(parents=True)
    (folder / "data" / "x.db").write_bytes(b"x")
    real_rmtree = shutil.rmtree
    calls: list[int] = []

    def busy_twice(path, **kw):
        calls.append(1)
        if len(calls) <= 2:
            raise PermissionError(13, "in use")
        real_rmtree(path, **kw)

    monkeypatch.setattr(demo_mode, "REMOVE_WAIT", 0.01)
    monkeypatch.setattr(demo_mode.shutil, "rmtree", busy_twice)
    demo_mode.remove_tree(folder)
    assert len(calls) == 3 and not folder.exists()

    (folder / "data").mkdir(parents=True)
    calls.clear()
    monkeypatch.setattr(demo_mode, "REMOVE_TRIES", 3)
    monkeypatch.setattr(demo_mode.shutil, "rmtree", lambda path, **kw: (calls.append(1), (_ for _ in ()).throw(PermissionError(13, "in use")))[1])
    with pytest.raises(PermissionError):
        demo_mode.remove_tree(folder)
    assert len(calls) == 3


def test_disguised_demo_never_copies_or_leaks_ask_verdict_texts(tmp_path, isolated_paths):
    """Planted distinctive strings in `ask_verdict` (question, answer, expected correction)
    are never copied to the disguised archive and never appear in the raw bytes of any file in `demo/`."""
    import sqlite3

    from contacts import memoria

    real_root = tmp_path / "verdict-home"
    (real_root / "data").mkdir(parents=True)
    paths.activate_root(real_root, demo=False)
    relations._READY.clear()

    real_db = real_root / "data" / "contacts.db"
    demo.generate(real_db, n_people=65, quiet=True)
    con = db.connect()
    try:
        memoria.save_verdict(
            con,
            question="Onde escondemos o astrolábio de XilofoneBrastomil77?",
            uid=None,
            groups=True,
            route="busca",
            answer="Ficou guardado na câmara de ZumbidoAstral99 desde outubro [1].",
            citations=["e:9991:1"],
            verdict="errado",
            expected="Estava no armário náutico de QuimeraVentosa88.",
        )
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()

    meta = demo_mode.build_disguised(real_root, seed=23, in_subprocess=False)
    assert meta["kind"] == "disguised"
    demo_dir = real_root / "demo"

    # 1. Disguised database has 0 rows in ask_verdict.
    gen_con = sqlite3.connect(f"file:{demo_dir / 'data' / 'contacts.db'}?mode=ro", uri=True)
    try:
        has_tbl = gen_con.execute("SELECT 1 FROM sqlite_master WHERE name = 'ask_verdict'").fetchone()
        if has_tbl:
            assert gen_con.execute("SELECT COUNT(*) FROM ask_verdict").fetchone()[0] == 0
    finally:
        gen_con.close()

    # 2. Raw bytes of every file in demo/ contain none of the planted distinctive strings.
    planted_bytes = (
        b"xilofonebrastomil77",
        b"zumbidoastral99",
        b"quimeraventosa88",
        b"astrol\xc3\xa1bio",
        b"astrolabio",
    )
    demo_files = [p for p in demo_dir.rglob("*") if p.is_file()]
    assert demo_files
    for fpath in demo_files:
        raw_low = fpath.read_bytes().lower()
        for needle in planted_bytes:
            assert needle not in raw_low, (fpath.name, needle)

    # 3. shape.leaks returns 0 on the clean demo, and >0 if any ask_verdict string is planted into demo/.
    ro_src = db.read_only(real_db)
    try:
        assert shape.leaks(ro_src, demo_dir) == 0
        probe = demo_dir / "data" / "probe.txt"
        probe.write_text("vazou QuimeraVentosa88 aqui", encoding="utf-8")
        try:
            assert shape.leaks(ro_src, demo_dir) > 0
        finally:
            probe.unlink(missing_ok=True)
    finally:
        ro_src.close()
