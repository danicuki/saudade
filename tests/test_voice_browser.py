"""Browser tests (headless Chromium via CDP) for voice transcription UI on Sources, Messages,
and Preferences, plus explicit-consent model download dialog and 390 px responsiveness.

Never accesses the internet, never uses a real Whisper engine, and never touches open DB files.
"""

from __future__ import annotations

import io
import json
import os
import socket
import threading
import time
import wave

import pytest

cdp = pytest.importorskip("cdp")
if not cdp.chromium():
    pytest.skip("sem Chromium nesta máquina", allow_module_level=True)


def _wav_bytes(tag: int = 1, duration_ms: int = 120, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    n_frames = max(1, int(rate * duration_ms / 1000))
    sample = int(20 + (tag % 30000)).to_bytes(2, "little", signed=True)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(sample * n_frames)
    return buf.getvalue()


@pytest.fixture(autouse=True)
def block_external_network(monkeypatch):
    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) and address else ""
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"forbidden external network connection to {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


@pytest.fixture()
def voice_app(tmp_path, monkeypatch):
    import demo
    from contacts import db, paths, settings
    from contacts.web import server, voice_api

    orig_root, orig_real, orig_demo = paths.ROOT, paths.REAL_ROOT, paths.DEMO_MODE
    snap_attrs = {k: getattr(paths, k) for k in (
        "ROOT", "REAL_ROOT", "DEMO_MODE", "DEMO_DIR", "DATA", "SOURCES", "TAKEOUT", "MBOX", "DB", "DEMO_DB", "CONFIG",
    )}
    snap_db = (db.DATA, db.DB, db.SOURCES)
    for var in (
        "CONTACTS_ROOT", "CONTACTS_REAL_ROOT", "CONTACTS_DEMO",
        "CONTACTS_DB", "CONTACTS_CONFIG", "CONTACTS_MEMORIA_DB",
        "HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE",
        "HF_HUB_OFFLINE", "HF_HUB_DISABLE_TELEMETRY", "HF_HUB_DISABLE_IMPLICIT_TOKEN",
    ):
        if var in os.environ:
            monkeypatch.setenv(var, os.environ[var])
        else:
            monkeypatch.setenv(var, "")
            monkeypatch.delenv(var)

    root = tmp_path / "home"
    hf_home = tmp_path / "hf_home"
    (root / "data").mkdir(parents=True)
    (root / "sources").mkdir(parents=True)
    hf_home.mkdir(parents=True)
    monkeypatch.setenv("HF_HOME", str(hf_home))
    paths.activate_root(root, demo=False)
    settings._PATH_CACHE.clear()
    settings.reset_cache()

    demo.generate(root / "data" / "contacts.db", n_people=24, quiet=True)
    voice_api._LAST_JOB_BY_DB.clear()
    voice_api._AUTO_JOBS_BY_DB.clear()
    voice_api.invalidate_status_cache(include_disk=True)

    srv = server.make_server(0)
    port = srv.server_address[1]
    assert port not in (8765, 8766, 8767)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    browser = cdp.Browser(1280, 900)
    browser.go(f"{base}/?t={srv.key}")
    browser.wait("document.querySelector('#view .page')")
    try:
        yield browser, root, hf_home, srv
    finally:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and (
            server.JOBS.running() is not None or server.VOICE_JOBS.running() is not None
        ):
            time.sleep(0.05)
        browser.close()
        srv.shutdown()
        srv.server_close()
        paths.activate_root(orig_root, demo=orig_demo, real_root=orig_real)
        for k, v in snap_attrs.items():
            setattr(paths, k, v)
        db.DATA, db.DB, db.SOURCES = snap_db
        settings._PATH_CACHE.clear()
        settings.reset_cache()


def _show(browser, hash_url: str, ready_js: str) -> None:
    browser.run(f"location.hash = {json.dumps(hash_url)}")
    browser.wait(f"!document.querySelector('#view .loading') && ({ready_js})")


def _click(browser, selector: str) -> None:
    browser.run(f"document.querySelector({json.dumps(selector)}).click()")


def _text(browser, selector: str) -> str:
    return browser.run(f"document.querySelector({json.dumps(selector)})?.textContent || ''")


def _add_voice_messages(n_with_audio: int = 3, n_without_audio: int = 1, *, tag_base: int = 500) -> tuple[int, list[str]]:
    from contacts import db, voice

    con = db.connect()
    shas: list[str] = []
    try:
        row = con.execute("SELECT id FROM chat_threads WHERE is_group = 0 ORDER BY id LIMIT 1").fetchone()
        if row is not None:
            tid = int(row[0])
            row_m = con.execute("SELECT identity_id FROM chat_members WHERE thread_id = ? LIMIT 1", (tid,)).fetchone()
            iid = int(row_m[0]) if row_m else None
        else:
            iid = db.identity_id(con, "phone", "+5511944445555")
            tid = int(
                con.execute(
                    "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('whatsapp', 'wa-v', 'Voz Exemplo', 0)"
                ).lastrowid
            )
            con.execute("INSERT INTO chat_members VALUES (?, ?)", (tid, iid))

        rows: list[tuple] = []
        base_ts = 1750000000
        for i in range(1, n_with_audio + 1):
            raw = _wav_bytes(tag_base + i)
            sha, size = voice.store(raw, "wav")
            shas.append(sha)
            rows.append((tid, base_ts + i * 60, iid, 0, "voice", None, 1, 0, (sha, "wav", "audio/wav", size, 35)))
        for k in range(n_without_audio):
            rows.append((tid, base_ts + (n_with_audio + k + 1) * 60, None, 1, "voice", None, 1, 0, (None, None, None, None, 15)))
        voice.insert_chat_messages_with_media(con, rows)
        con.commit()
        return tid, shas
    finally:
        con.close()


def test_voice_screen_states_consent_download_live_progress_stop_retry_messages_and_390px(
    voice_app, monkeypatch
):
    from contacts import db, intake, settings, voice, voice_models
    from contacts.web import desktop_api, voice_api

    browser, _root, _hf_home, _srv = voice_app
    browser.run("window.__errors = []")

    # Fixed hardware figures for deterministic recommendation sentence on any CI machine
    monkeypatch.setattr(intake, "system_ram_bytes", lambda: 16 * 1024**3)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)

    # --- 1. `no_audio` state (0 voice messages in demo archive) ---
    class NoModelStub:
        def status(self, req=None):
            return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_model"}

        def installed_models(self):
            return []

    monkeypatch.setattr(voice_api, "_ENGINE", NoModelStub())
    _show(browser, "#/sources", "document.querySelector('#src-voice-card[data-voice-state=\"no_audio\"]')")
    assert "Nenhuma mensagem de voz importada ainda." in _text(browser, "#src-voice-card")
    assert "uv sync" not in _text(browser, "#src-voice-card")

    # Now add 3 voice messages with audio + 1 without audio (4 total)
    tid, shas = _add_voice_messages(3, 1)

    # --- 2. `no_engine` state: shows `uv sync --extra voice` ONLY on source installs (`!inDesktop()`) ---
    class NoEngineStub:
        def status(self, req=None):
            return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_engine"}

        def installed_models(self):
            return []

    monkeypatch.setattr(voice_api, "_ENGINE", NoEngineStub())
    _show(browser, "#/", "document.querySelector('#view .page')")
    _show(browser, "#/sources", "document.querySelector('#src-voice-card[data-voice-state=\"no_engine\"]')")
    no_eng_txt = _text(browser, "#src-voice-card")
    assert "4 mensagens de voz, 0 transcritas" in no_eng_txt
    assert "uv sync --extra voice" in no_eng_txt

    # Inside the desktop app (`SHELL` set), `uv sync --extra voice` is NEVER shown
    class FakeWindow:
        mode = "window"

        def touch(self):
            pass

    monkeypatch.setattr(desktop_api, "SHELL", FakeWindow())
    browser.run("fetch('/api/meta').then(r => r.json()).then(m => import('/static/lib.js').then(l => l.setDesktop(m.desktop)))")
    browser.wait("localStorage.getItem('saudade.desktop') === '1'")
    _show(browser, "#/", "document.querySelector('#view .page')")
    _show(browser, "#/sources", "document.querySelector('#src-voice-card[data-voice-state=\"no_engine\"]')")
    assert "uv sync" not in _text(browser, "#src-voice-card")
    monkeypatch.setattr(desktop_api, "SHELL", None)
    browser.run("import('/static/lib.js').then(l => l.setDesktop(null))")
    browser.wait("localStorage.getItem('saudade.desktop') === null")

    # --- 3. `no_model` state -> explicit consent modal -> cancel sends nothing -> confirm logs & downloads ---
    installed_set: list[str] = []

    class MutableEngine:
        name = "fake-fw"

        def __init__(self):
            self.fail_sha: str | None = shas[0]
            self.crash_all = False
            self.gate_first = threading.Event()
            self.release_second = threading.Event()
            self.use_gate = True
            self.seen_count = 0

        def installed_models(self):
            return list(installed_set)

        def status(self, req=None):
            if not installed_set:
                return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_model"}
            chosen = req if (req and req in installed_set) else (None if req else installed_set[0])
            if chosen is None:
                return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_model"}
            return {"engine": "faster-whisper", "model": chosen, "ok": True, "why": "ok"}

        def open(self, req=None):
            st = self.status(req)
            if not st["ok"]:
                raise RuntimeError(st["why"])
            parent = self

            class _Opened:
                name = "faster-whisper"
                model = st["model"]

                def transcribe(self, path):
                    if parent.crash_all:
                        raise RuntimeError("engine dead")
                    p_str = str(path)
                    parent.seen_count += 1
                    if parent.use_gate:
                        if parent.seen_count == 1:
                            return {"text": "Primeira fala gravada na tela.", "language": "pt", "seconds": 35}
                        parent.gate_first.set()
                        parent.release_second.wait(timeout=10)
                    if parent.fail_sha and parent.fail_sha in p_str:
                        raise RuntimeError("damaged clip")
                    return {"text": f"Mensagem falada {parent.seen_count}.", "language": "pt", "seconds": 35}

                def close(self):
                    pass

            return _Opened()

    eng = MutableEngine()
    monkeypatch.setattr(voice_api, "_ENGINE", eng)

    download_calls: list[dict] = []

    def fake_downloader(model_name, *, repo, cache_dir, token, on_progress, should_stop):
        assert token is False
        download_calls.append({"model": model_name, "repo": repo, "cache_dir": str(cache_dir)})
        if on_progress:
            on_progress(240_000_000, 480_000_000)
        if should_stop and should_stop():
            return {"model": model_name, "cancelled": True, "partial_bytes": 240_000_000}
        if model_name not in installed_set:
            installed_set.append(model_name)
        if on_progress:
            on_progress(480_000_000, 480_000_000)
        return {"model": model_name, "repo": repo, "bytes": 480_000_000}

    monkeypatch.setattr(voice_models, "_DOWNLOADER", fake_downloader)

    _show(browser, "#/", "document.querySelector('#view .page')")
    _show(browser, "#/sources", "document.querySelector('#src-voice-card[data-voice-state=\"no_model\"]')")
    nm_txt = _text(browser, "#src-voice-card")
    assert "4 mensagens de voz, 0 transcritas" in nm_txt
    assert "Escolher e baixar modelo" in nm_txt

    # Open modal: inspect disclosure BEFORE clicking confirm; cancel sends nothing and logs nothing!
    _click(browser, "#src-voice-card [data-voice-open-models]")
    browser.wait("document.querySelector('#src-voice-card [data-voice-models-dialog]').open")
    dlg_txt = _text(browser, "#src-voice-card [data-voice-models-dialog]")
    assert "Hugging Face" in dlg_txt
    assert "huggingface.co/" in dlg_txt
    assert "Nada seu é enviado" in dlg_txt
    assert "tiny" in dlg_txt and "75 MB" in dlg_txt
    assert "base" in dlg_txt and "145 MB" in dlg_txt
    assert "small" in dlg_txt and "480 MB" in dlg_txt
    assert "large-v3-turbo" in dlg_txt and ("1,6 GB" in dlg_txt or "1.6 GB" in dlg_txt)
    assert "16 GB" in dlg_txt and "8 núcleos" in dlg_txt  # hardware recommendation with 1-sentence reason

    # Check 390 px viewport while the download modal is open: zero horizontal scroll!
    browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    browser.wait("window.innerWidth === 390")
    assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
    browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
    browser.wait("window.innerWidth === 1280")

    # Cancel dialog -> nothing downloaded, nothing in `outbound_log`!
    _click(browser, "#src-voice-card [data-voice-dl-cancel]")
    browser.wait("!document.querySelector('#src-voice-card [data-voice-models-dialog]').open")
    assert download_calls == []
    con = db.connect()
    try:
        has_ob = con.execute("SELECT 1 FROM sqlite_master WHERE name = 'outbound_log'").fetchone()
        if has_ob:
            assert con.execute("SELECT COUNT(*) FROM outbound_log").fetchone()[0] == 0
    finally:
        con.close()

    # Re-open dialog, select `small`, and click explicit download confirmation!
    _click(browser, "#src-voice-card [data-voice-open-models]")
    browser.wait("document.querySelector('#src-voice-card [data-voice-models-dialog]').open")
    browser.run("""(() => {
      const r = document.querySelector('#src-voice-card input[name="voice-whisper-model"][value="small"]');
      r.checked = true;
      r.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    browser.wait("document.querySelector('#voice-dl-confirm').textContent.includes('small')")
    _click(browser, "#voice-dl-confirm")
    browser.wait("document.querySelector('#src-voice-card[data-voice-state=\"ready\"]')", timeout=20)
    assert len(download_calls) == 1 and download_calls[0]["model"] == "small"
    con = db.connect()
    try:
        ob = con.execute("SELECT provider, person_uid, status FROM outbound_log").fetchall()
        assert ob == [("whisper_model", None, "200")]
    finally:
        con.close()

    # --- 4. Live progress (`feitas / faltam`), Stop, and Resume / Retry failed ---
    _click(browser, "#src-voice-card [data-voice-start]")
    assert eng.gate_first.wait(timeout=10)
    browser.wait(
        "document.querySelector('#src-voice-card[data-voice-state=\"running\"]')?.textContent.includes('1 feitas')",
        timeout=15,
    )
    run_txt = _text(browser, "#src-voice-card")
    assert "1 feitas" in run_txt and "2 faltam" in run_txt and "Parar" in run_txt

    _click(browser, "#src-voice-card [data-voice-stop]")
    browser.wait(
        "document.querySelector('#src-voice-card')?.textContent.includes('Parando')",
        timeout=10,
    )
    eng.release_second.set()
    browser.wait("document.querySelector('#src-voice-card')?.dataset.voiceState !== 'running'", timeout=15)
    stopped_txt = _text(browser, "#src-voice-card")
    assert "4 mensagens de voz, 2 transcritas" in stopped_txt or "interrompida" in stopped_txt

    # Continue remaining clip (which fails once -> surfaces failed count + retry_failed button!)
    eng.use_gate = False
    if browser.run("Boolean(document.querySelector('#src-voice-card [data-voice-start]'))"):
        _click(browser, "#src-voice-card [data-voice-start]")
        browser.wait("Boolean(document.querySelector('#src-voice-card [data-voice-retry]'))", timeout=15)
    fail_txt = _text(browser, "#src-voice-card")
    assert "falhou" in fail_txt
    assert "Tentar de novo as que falharam" in fail_txt

    # Retry failed (`retry_failed: true`) on Messages screen via the voice filter shortcut!
    eng.fail_sha = None
    _show(
        browser,
        f"#/messages?voice=audio&thread=chat:{tid}",
        "document.querySelector('[data-voice-card]') && document.querySelector('#msg-stream .msg-voice')",
    )
    strip_txt = _text(browser, "[data-voice-card]")
    assert "4 mensagens de voz" in strip_txt and "Tentar de novo as que falharam" in strip_txt
    _click(browser, "[data-voice-card] [data-voice-retry]")
    browser.wait(
        "document.querySelector('[data-voice-card]')?.textContent.includes('4 mensagens de voz, 3 transcritas')",
        timeout=20,
    )
    # Open conversation refreshed in place and now displays all 3 transcripts!
    browser.wait("document.querySelectorAll('#msg-stream .msg-voice-tr-text').length >= 3", timeout=15)

    # --- 5. `engine_failing` state ---
    _add_voice_messages(voice.FAIL_STREAK + 1, 0, tag_base=1000)
    eng.crash_all = True
    _show(browser, "#/sources", "document.querySelector('#src-voice-card [data-voice-start]')")
    _click(browser, "#src-voice-card [data-voice-start]")
    browser.wait("document.querySelector('#src-voice-card[data-voice-state=\"engine_failing\"]')", timeout=20)
    assert "parou de funcionar" in _text(browser, "#src-voice-card")

    # --- 6. Preferences (`#/preferences` -> `grupo-voz`) + English UI + 390 px responsive check ---
    installed_set.append("tiny")
    _show(browser, "#/preferences", "document.querySelector('#grupo-voz')")
    _click(browser, '[data-jump="voz"]')
    assert browser.run("document.querySelector('#grupo-voz').open") is True
    opts = browser.run("[...document.querySelectorAll('select[data-key=\"voice_model\"] option')].map(o => o.value)")
    assert opts == ["auto", "small", "tiny"]
    assert browser.run("document.querySelector('input[data-key=\"voice_auto\"]').checked") is False

    # Switch interface to English and verify Sources, Messages, and Preferences at 390 px
    settings.save({"interface_language": "en"})
    browser.run("window.dispatchEvent(new CustomEvent('set-locale'))")
    browser.wait("document.documentElement.lang === 'en'")

    browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    browser.wait("window.innerWidth === 390")
    for route_hash, ready in (
        ("#/sources", "document.querySelector('#src-voice-card')"),
        ("#/messages?voice=audio", "document.querySelector('[data-voice-card]')"),
        ("#/preferences", "document.querySelector('#grupo-voz')"),
    ):
        _show(browser, route_hash, ready)
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth"), route_hash
    en_voice = _text(browser, "#view")
    assert "Local voice transcription model" in en_voice

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_other_screens_do_not_mistake_foreign_or_voice_jobs_for_their_own(voice_app, monkeypatch):
    from contacts import settings
    from contacts.web import server

    browser, _root, _hf_home, _srv = voice_app
    browser.run("window.__errors = []")
    settings.save({"interface_language": "pt"})
    browser.run("window.dispatchEvent(new CustomEvent('set-locale'))")

    # Put a foreign non-intake/non-settings job (e.g. a story job) in `server.JOBS` and a voice job in `VOICE_JOBS`.
    release_story = threading.Event()
    story_started = threading.Event()
    release_voice = threading.Event()
    voice_started = threading.Event()

    story_job = server.JOBS.start(
        "reescrever história",
        lambda _con, _p: (story_started.set(), release_story.wait(timeout=10), {"stories": 1})[2],
        meta={"kind": "story", "uid": "u-1"},
    )
    v_job = server.VOICE_JOBS.start(
        "transcrever mensagens de voz",
        lambda _con, _p: (voice_started.set(), release_voice.wait(timeout=10), {"done": 1})[2],
        meta={"kind": "voice_transcribe", "model": "small"},
    )
    try:
        assert story_started.wait(timeout=5) and voice_started.wait(timeout=5)

        # 1. `#/sources/add` (welcome.js) must open on step 2 ("Seus dados"), NEVER jumping to step 3!
        _show(browser, "#/sources/add", "document.querySelector('.welcome-page')")
        assert browser.run("document.querySelector('.welcome-page')?.dataset.welcomeStep") == "2"

        # 2. `#/preferences` (settings.js): when the foreign `story` job finishes while Preferences is open,
        #    it must NOT display "Mudanças aplicadas."!
        _show(browser, "#/preferences", "document.querySelector('#set-status .jobbar')")
        release_story.set()
        browser.wait("!document.querySelector('#set-status .jobbar')", timeout=10)
        assert "Mudanças aplicadas" not in _text(browser, "#view")
        assert "Mudanças aplicadas" not in _text(browser, "#toast")
    finally:
        release_story.set()
        release_voice.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (story_job["status"] == "running" or v_job["status"] == "running"):
            time.sleep(0.02)

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_voice_card_surfaces_transcription_error_state_and_actions(voice_app, monkeypatch):
    from contacts.web import voice_api

    browser, _root, _hf_home, _srv = voice_app
    browser.run("window.__errors = []")
    _add_voice_messages(2, 0, tag_base=2200)

    class BrokenLoadEngine:
        name = "faster-whisper"

        def installed_models(self):
            return ["small"]

        def status(self, req=None):
            return {"engine": "faster-whisper", "model": req or "small", "ok": True, "why": "ok"}

        def open(self, req=None):
            raise RuntimeError("cannot mmap model.bin")

    monkeypatch.setattr(voice_api, "_ENGINE", BrokenLoadEngine())
    _show(browser, "#/sources", "document.querySelector('#src-voice-card [data-voice-start]')")
    _click(browser, "#src-voice-card [data-voice-start]")
    browser.wait("document.querySelector('#src-voice-card[data-voice-state=\"error\"]')", timeout=15)

    card_txt = _text(browser, "#src-voice-card")
    assert "Não foi possível carregar o modelo Whisper small" in card_txt
    assert "Tentar de novo" in card_txt
    assert "Escolher outro modelo" in card_txt
    assert browser.run("document.querySelector('#src-voice-card').classList.contains('is-bad')") is True

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_voice_card_reschedules_poll_with_backoff_after_failed_status_checks(voice_app, monkeypatch):
    from contacts.web import voice_api

    browser, _root, _hf_home, _srv = voice_app
    browser.run("window.__errors = []")
    _add_voice_messages(1, 0, tag_base=2400)

    in_flight = threading.Event()
    release = threading.Event()

    class GatedEngine:
        name = "fake-fw"
        model = "small"
        models = ["small"]

        def transcribe(self, _path):
            in_flight.set()
            release.wait(timeout=10)
            return {"text": "voltou depois de dormir", "language": "pt", "seconds": 20}

    monkeypatch.setattr(voice_api, "_ENGINE", GatedEngine())
    _show(browser, "#/sources", "document.querySelector('#src-voice-card [data-voice-start]')")
    _click(browser, "#src-voice-card [data-voice-start]")
    assert in_flight.wait(timeout=10)
    browser.wait("document.querySelector('#src-voice-card[data-voice-state=\"running\"]')", timeout=10)

    # Simulate laptop sleep (network TypeError) followed by a transient HTTP 500 on `/api/voice/status`,
    # while recording timestamps of each status poll attempt!
    browser.run("""(() => {
      window.__origFetchVoice = window.fetch.bind(window);
      window.__voicePollTimes = [];
      let failuresLeft = 2;
      window.fetch = async (input, init) => {
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        if (url.includes('/api/voice/status')) {
          window.__voicePollTimes.push(performance.now());
          if (failuresLeft === 2) {
            failuresLeft -= 1;
            throw new TypeError('Failed to fetch');
          }
          if (failuresLeft === 1) {
            failuresLeft -= 1;
            return new Response(JSON.stringify({ error: 'InternalError' }), {
              status: 500,
              headers: { 'Content-Type': 'application/json' },
            });
          }
        }
        return window.__origFetchVoice(input, init);
      };
    })()""")
    try:
        release.set()
        # Without user action, exponential backoff retries and unfreezes the card to `"done"`!
        browser.wait("document.querySelector('#src-voice-card[data-voice-state=\"done\"]')", timeout=30)
        times = browser.run("window.__voicePollTimes")
        assert len(times) >= 3
        first_gap = times[1] - times[0]
        second_gap = times[2] - times[1]
        # Backoff doubles the retry interval after consecutive failures!
        assert second_gap > first_gap * 1.4, (first_gap, second_gap)
    finally:
        browser.run("if (window.__origFetchVoice) { window.fetch = window.__origFetchVoice; delete window.__origFetchVoice; }")

    # Verify default `VOICE_POLL_MS >= 1500` and that redrawing filters on `#/messages?voice=audio`
    # does NOT fire redundant `/api/voice/status` fetches!
    poll_const = browser.run("import('/static/views/voice_card.js').then(m => m.VOICE_POLL_MS)")
    assert poll_const >= 1500

    _show(browser, "#/messages?voice=audio", "document.querySelector('[data-voice-card]')")
    browser.run("""(() => {
      window.__origFetchMsg = window.fetch.bind(window);
      window.__voiceStatusHits = 0;
      window.fetch = (input, init) => {
        const url = typeof input === 'string' ? input : (input && input.url) || '';
        if (url.includes('/api/voice/status')) window.__voiceStatusHits += 1;
        return window.__origFetchMsg(input, init);
      };
    })()""")
    try:
        _click(browser, '[data-dir="recebidas"]')
        browser.wait("document.querySelector('[data-dir=\"recebidas\"]').classList.contains('on')")
        _click(browser, '[data-grupos="excluir"]')
        browser.wait("document.querySelector('[data-grupos=\"excluir\"]').classList.contains('on')")
        time.sleep(0.25)
        assert browser.run("window.__voiceStatusHits") == 0
    finally:
        browser.run("if (window.__origFetchMsg) { window.fetch = window.__origFetchMsg; delete window.__origFetchMsg; }")

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_voice_download_no_space_displays_missing_bytes_and_allows_smaller_model(
    voice_app, monkeypatch
):
    from contacts import voice_models
    from contacts.web import voice_api

    browser, _root, _hf_home, _srv = voice_app
    _add_voice_messages(3, 1)

    installed_set: list[str] = []

    class NoModelEngine:
        def status(self, req=None):
            if installed_set:
                return {"engine": "faster-whisper", "model": installed_set[0], "ok": True, "why": "ok"}
            return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_model"}

        def installed_models(self):
            return list(installed_set)

    monkeypatch.setattr(voice_api, "_ENGINE", NoModelEngine())
    # 900 MB free: `large-v3-turbo` (1.6 GB + 100 MB headroom = 1.7 GB) is 800 MB short,
    # whereas `small` (480 MB + 100 MB headroom = 580 MB) fits!
    monkeypatch.setattr(voice_models, "cache_free_bytes", lambda cache_dir=None: 900_000_000)

    downloaded: list[str] = []

    def fake_downloader(model_name, *, repo, cache_dir, token, on_progress, should_stop):
        downloaded.append(model_name)
        installed_set.append(model_name)
        if on_progress:
            on_progress(480_000_000, 480_000_000)
        return {"model": model_name, "repo": repo, "bytes": 480_000_000}

    monkeypatch.setattr(voice_models, "_DOWNLOADER", fake_downloader)

    _show(browser, "#/sources", "document.querySelector('#src-voice-card [data-voice-open-models]')")
    _click(browser, "#src-voice-card [data-voice-open-models]")
    browser.wait("document.querySelector('#src-voice-card [data-voice-models-dialog]').open")

    # Select `large-v3-turbo` and attempt download -> refuses with `no_space` and displays `800 MB` missing!
    browser.run("""(() => {
      const r = document.querySelector('#src-voice-card input[name="voice-whisper-model"][value="large-v3-turbo"]');
      r.checked = true;
      r.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    browser.wait("document.querySelector('#voice-dl-confirm').textContent.includes('large-v3-turbo')")
    _click(browser, "#voice-dl-confirm")
    browser.wait("document.querySelector('[data-voice-dl-error]')", timeout=10)

    dlg_err = _text(browser, "[data-voice-dl-error]")
    assert "large-v3-turbo" in dlg_err
    assert "800" in dlg_err and "MB" in dlg_err
    assert downloaded == []

    # Card note underneath ALSO reflects the missing space (`is-bad`), and dialog stayed open so user can pick `small`!
    card_note = _text(browser, "#src-voice-card .voice-note")
    assert "large-v3-turbo" in card_note and "800" in card_note and "MB" in card_note
    assert browser.run("document.querySelector('#src-voice-card').classList.contains('is-bad')")

    # Pick `small` (fits in 900 MB!) -> error banner clears and download succeeds!
    browser.run("""(() => {
      const r = document.querySelector('#src-voice-card input[name="voice-whisper-model"][value="small"]');
      r.checked = true;
      r.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    browser.wait("!document.querySelector('[data-voice-dl-error]')")
    _click(browser, "#voice-dl-confirm")
    browser.wait("document.querySelector('#src-voice-card[data-voice-state=\"ready\"]')", timeout=20)
    assert downloaded == ["small"]
    assert not browser.run("document.querySelector('#src-voice-card').classList.contains('is-bad')")

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_download_dialog_keeps_state_across_redraws_and_sources_tracks_voice_job_start(
    voice_app, monkeypatch
):
    from contacts.web import updates_api, voice_api

    browser, _root, _hf_home, _srv = voice_app
    _add_voice_messages(2, 0)

    installed_set: list[str] = []
    hold_transcribe = threading.Event()
    entered_transcribe = threading.Event()

    class SwitchableEngine:
        name = "faster-whisper"

        def status(self, req=None):
            if installed_set:
                return {"engine": "faster-whisper", "model": installed_set[0], "ok": True, "why": "ok"}
            return {"engine": "faster-whisper", "model": req, "ok": False, "why": "no_model"}

        def installed_models(self):
            return list(installed_set)

        def open(self, model=None):
            class _Opened:
                def transcribe(self, _p):
                    entered_transcribe.set()
                    hold_transcribe.wait(timeout=10)
                    return {"text": "conserto quinze", "language": "pt", "seconds": 10}

                def close(self):
                    pass

            return _Opened()

    monkeypatch.setattr(voice_api, "_ENGINE", SwitchableEngine())
    monkeypatch.setattr(updates_api, "run_backup", lambda: None)
    monkeypatch.setattr(updates_api, "run_step", lambda con, key, **kw: None)

    # --- 1. `#/sources`: open download dialog, pick non-default `tiny`, trigger real `sources.js` redraws ---
    _show(browser, "#/sources", "document.querySelector('#src-voice-card [data-voice-open-models]')")
    _click(browser, "#src-voice-card [data-voice-open-models]")
    browser.wait("document.querySelector('#src-voice-card [data-voice-models-dialog]').open")
    browser.run("""(() => {
      window.__srcDlg = document.querySelector('#src-voice-card [data-voice-models-dialog]');
      const r = document.querySelector('#src-voice-card input[name="voice-whisper-model"][value="tiny"]');
      r.checked = true;
      r.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    browser.wait("document.querySelector('#voice-dl-confirm').textContent.includes('tiny')")

    # Trigger a fast step run on `#/sources` -> `sources.js` calls `draw()` when starting AND when finishing,
    # AND then dismiss the finished notice (`[data-notice-off]`) which calls `draw()` yet again!
    _click(browser, 'button[data-run="circulos"]')
    browser.wait("document.querySelector('#src-job [data-notice-off]')", timeout=15)
    _click(browser, "#src-job [data-notice-off]")
    browser.wait("!document.querySelector('#src-job [data-notice-off]')")

    assert browser.run("document.querySelector('#src-voice-card [data-voice-models-dialog]') === window.__srcDlg")
    assert browser.run("document.querySelector('#src-voice-card [data-voice-models-dialog]').open") is True
    assert browser.run(
        "document.querySelector('#src-voice-card input[name=\"voice-whisper-model\"][value=\"tiny\"]').checked"
    ) is True
    _click(browser, "#src-voice-card [data-voice-dl-cancel]")
    browser.wait("!document.querySelector('#src-voice-card [data-voice-models-dialog]').open")

    # --- 2. `#/messages?voice=audio`: open download dialog, pick `base`, trigger `messages.js` filter redraws ---
    _show(browser, "#/messages?voice=audio", "document.querySelector('[data-voice-card] [data-voice-open-models]')")
    _click(browser, "[data-voice-card] [data-voice-open-models]")
    browser.wait("document.querySelector('[data-voice-card] [data-voice-models-dialog]').open")
    browser.run("""(() => {
      window.__msgDlg = document.querySelector('[data-voice-card] [data-voice-models-dialog]');
      const r = document.querySelector('[data-voice-card] input[name="voice-whisper-model"][value="base"]');
      r.checked = true;
      r.dispatchEvent(new Event('change', { bubbles: true }));
    })()""")
    browser.wait("document.querySelector('#voice-dl-confirm').textContent.includes('base')")

    _click(browser, '[data-dir="recebidas"]')
    browser.wait("document.querySelector('[data-dir=\"recebidas\"]').classList.contains('on')")
    _click(browser, '[data-grupos="excluir"]')
    browser.wait("document.querySelector('[data-grupos=\"excluir\"]').classList.contains('on')")

    assert browser.run("document.querySelector('[data-voice-card] [data-voice-models-dialog]') === window.__msgDlg")
    assert browser.run("document.querySelector('[data-voice-card] [data-voice-models-dialog]').open") is True
    assert browser.run(
        "document.querySelector('[data-voice-card] input[name=\"voice-whisper-model\"][value=\"base\"]').checked"
    ) is True
    _click(browser, "[data-voice-card] [data-voice-dl-cancel]")
    browser.wait("!document.querySelector('[data-voice-card] [data-voice-models-dialog]').open")

    # --- 3. `#/sources` is notified immediately when a voice job starts (`onStart`) and when it ends (`onDone`) ---
    installed_set.append("small")
    _show(browser, "#/sources", "document.querySelector('#src-voice-card [data-voice-start]')")
    assert browser.run("document.querySelector('#src-page').dataset.voiceJob || ''") == ""
    assert "transcrição de voz em andamento" not in _text(browser, "#src-page .page-head .sub")

    _click(browser, "#src-voice-card [data-voice-start]")
    assert entered_transcribe.wait(timeout=10)
    browser.wait("document.querySelector('#src-page').dataset.voiceJob === 'voice_transcribe'", timeout=10)
    assert "transcrição de voz em andamento" in _text(browser, "#src-page .page-head .sub")

    hold_transcribe.set()
    browser.wait("!document.querySelector('#src-page').dataset.voiceJob", timeout=15)
    assert "transcrição de voz em andamento" not in _text(browser, "#src-page .page-head .sub")

    # --- 4. `#/preferences`: `voice_model` help text and option both use `"Melhor instalado"` ---
    _show(browser, "#/preferences", "document.querySelector('[data-key=\"voice_model\"]')")
    vm_row_txt = _text(browser, '[data-key="voice_model"]')
    assert "Melhor instalado" in vm_row_txt
    assert "Automática" not in vm_row_txt

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


