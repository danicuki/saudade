"""`contacts.surface`: tell whether work came from the command line or a web screen."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from contacts import db, i18n, paths, surface
from contacts.i18n import N_
from contacts.web import server


def test_default_surface_is_terminal_and_context_switches_cleanly():
    assert surface.current() == "terminal"
    assert surface.on_screen() is False

    with surface.screen():
        assert surface.current() == "screen"
        assert surface.on_screen() is True
        with surface.terminal():
            assert surface.current() == "terminal"
            assert surface.on_screen() is False
        assert surface.on_screen() is True

    assert surface.current() == "terminal"
    assert surface.on_screen() is False

    with pytest.raises(RuntimeError):
        with surface.screen():
            assert surface.on_screen() is True
            raise RuntimeError("boom")
    assert surface.on_screen() is False


def test_say_translates_for_both_surfaces_and_both_languages(monkeypatch):
    term_key = N_("Frase de terminal para {who}.")
    scr_key = N_("Frase de tela para {who}.")
    monkeypatch.setitem(
        i18n._catalogs,
        "en",
        {
            **i18n.catalog("en"),
            term_key: "Terminal sentence for {who}.",
            scr_key: "Screen sentence for {who}.",
        },
    )

    assert surface.say(terminal=term_key, screen=scr_key, who="Ana") == "Frase de terminal para Ana."
    with i18n.using("en"):
        assert surface.say(terminal=term_key, screen=scr_key, who="Ana") == "Terminal sentence for Ana."

    with surface.screen():
        assert surface.say(terminal=term_key, screen=scr_key, who="Ana") == "Frase de tela para Ana."
        with i18n.using("en"):
            assert surface.say(terminal=term_key, screen=scr_key, who="Ana") == "Screen sentence for Ana."


def test_i18n_scanner_extracts_both_msgids_from_surface_say_and_forbids_import_time():
    import test_i18n

    code = (
        'from contacts import surface\n'
        'from contacts.i18n import N_\n'
        'def f(x):\n'
        '    a = surface.say(terminal=N_("Chave T1"), screen=N_("Chave S1"))\n'
        '    b = surface.say(terminal="Chave T2", screen="Chave S2")\n'
        '    c = surface.say("Chave T3", "Chave S3")\n'
        '    return a, b, c\n'
    )
    found, bad = test_i18n.python_msgids_in(code, "sample.py")
    assert bad == []
    assert set(found) == {"Chave T1", "Chave S1", "Chave T2", "Chave S2", "Chave T3", "Chave S3"}

    bad_code = (
        'from contacts import surface\n'
        'def g(x):\n'
        '    a = surface.say(terminal=f"Colado {x}", screen="Fixo")\n'
        '    b = surface.say(terminal="Só um")\n'
        '    return a, b\n'
    )
    _, bad2 = test_i18n.python_msgids_in(bad_code, "bad.py")
    assert len(bad2) == 2

    top_level = 'from contacts import surface\nX = surface.say(terminal="A", screen="B")\n'
    assert test_i18n.python_runs_at_import(top_level, "top.py") == [2]


def _http_call(base: str, path: str, *, key: str, body: dict | None = None, lang: str | None = None) -> dict:
    headers = {"Accept": "application/json", "X-Contatos-Key": key}
    if lang:
        headers["X-Contatos-Lang"] = lang
    data = None
    method = "GET"
    if body is not None:
        method = "POST"
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
        headers["Origin"] = base
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())


def test_http_requests_jobs_and_concurrent_calls_do_not_mix(tmp_path):
    import demo

    keep = (db.DB, paths.DB)
    demo.generate(tmp_path / "demo.db", n_people=12, quiet=True)
    barrier = threading.Barrier(2, timeout=10)
    ready_evt = threading.Event()
    release_evt = threading.Event()

    def probe_route(con, query, body):
        mode = query.get("mode", "fast")
        if mode == "barrier":
            barrier.wait()
        elif mode == "job":
            def work(_job_con, _progress):
                ready_evt.set()
                release_evt.wait(timeout=10)
                return {
                    "on_screen": surface.on_screen(),
                    "surface": surface.current(),
                    "said": surface.say(terminal="T", screen="S"),
                    "lang": i18n.current(),
                }
            job = server.JOBS.start("probe-surface-job", work)
            return {"job": job["id"], "route_on_screen": surface.on_screen()}
        return {
            "on_screen": surface.on_screen(),
            "surface": surface.current(),
            "lang": i18n.current(),
            "said": surface.say(terminal="Pessoas", screen="Fontes"),
        }

    route_entry = ("GET", server.re.compile(r"^/api/_test_surface_probe$"), probe_route)
    server.ROUTES.append(route_entry)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert surface.on_screen() is False

        # 1. Plain HTTP request runs on screen, while caller thread stays terminal.
        got_pt = _http_call(base, "/api/_test_surface_probe", key=srv.key, lang="pt")
        assert got_pt == {"on_screen": True, "surface": "screen", "lang": "pt", "said": "Fontes"}
        assert surface.on_screen() is False

        # 2. Two concurrent HTTP requests (pt and en) + terminal thread at the exact same instant.
        results: dict[str, dict] = {}
        errors: list[BaseException] = []

        def worker(tag: str, lang_code: str):
            try:
                results[tag] = _http_call(
                    base, "/api/_test_surface_probe?mode=barrier", key=srv.key, lang=lang_code
                )
            except BaseException as exc:
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=("pt", "pt"))
        t2 = threading.Thread(target=worker, args=("en", "en"))
        t1.start()
        t2.start()
        assert surface.on_screen() is False
        t1.join(timeout=15)
        t2.join(timeout=15)
        assert not errors
        assert results["pt"] == {"on_screen": True, "surface": "screen", "lang": "pt", "said": "Fontes"}
        assert results["en"] == {"on_screen": True, "surface": "screen", "lang": "en", "said": "Sources"}

        # 3. Background JOBS worker inherits `"screen"` and request language, even while terminal
        #    work runs concurrently on the main thread.
        started = _http_call(base, "/api/_test_surface_probe?mode=job", key=srv.key, lang="en")
        assert started["route_on_screen"] is True
        assert ready_evt.wait(timeout=10)
        # While the job is running in the background, the terminal thread is still `"terminal"`.
        assert surface.on_screen() is False
        assert surface.say(terminal="Pessoas", screen="Fontes") == "Pessoas"
        release_evt.set()

        deadline = time.monotonic() + 10
        finished = None
        while time.monotonic() < deadline:
            cur = _http_call(base, f"/api/jobs/{started['job']}", key=srv.key)
            if cur["status"] != "running":
                finished = cur
                break
            time.sleep(0.03)
        assert finished is not None and finished["status"] == "done"
        assert finished["result"] == {
            "on_screen": True,
            "surface": "screen",
            "said": "S",
            "lang": "en",
        }
        assert surface.on_screen() is False
    finally:
        release_evt.set()
        if route_entry in server.ROUTES:
            server.ROUTES.remove(route_entry)
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep
