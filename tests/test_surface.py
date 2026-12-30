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


_BAD_PT = server.re.compile(r"`contacts |uv run |\bterminal\b|\brode\b|ollama pull", server.re.I)
_BAD_EN = server.re.compile(r"`contacts |uv run |\bterminal\b|\brun `|ollama pull", server.re.I)


def _assert_screen_clean(pt_text: str, en_text: str, label: str) -> None:
    assert not _BAD_PT.search(pt_text), f"{label} PT leaked terminal phrasing: {pt_text!r}"
    assert not _BAD_EN.search(en_text), f"{label} EN leaked terminal phrasing: {en_text!r}"


def test_every_swapped_message_keeps_terminal_wording_and_uses_screen_wording(tmp_path, monkeypatch, capsys):
    import argparse
    import io
    from pathlib import Path

    import numpy as np

    from contacts import (
        campaigns,
        circles,
        cli,
        deliverability,
        dossier,
        enrich,
        extract,
        identity,
        ingest,
        ollama,
        people,
        people_query,
        pipeline,
        resolve,
    )
    from contacts.web import actions

    def both_langs(fn):
        pt = fn()
        with i18n.using("en"):
            en = fn()
        return pt, en

    def exit_text(fn) -> str:
        with pytest.raises(SystemExit) as exc:
            fn()
        return str(exc.value)

    # 1. pipeline.missing_models() when Ollama is down
    monkeypatch.setattr(ollama, "_open", lambda *_a, **_kw: (_ for _ in ()).throw(ConnectionRefusedError()))
    t_pt, t_en = both_langs(lambda: exit_text(pipeline.missing_models))
    assert "uv run contacts atualizar --sem-gpu" in t_pt
    assert "uv run contacts update --no-gpu" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(pipeline.missing_models))
    assert "Atualizar tudo na tela Fontes" in s_pt and "Update all on the Sources screen" in s_en
    _assert_screen_clean(s_pt, s_en, "pipeline.missing_models")

    # 2. pipeline.run_all(gpu=True) when Ollama lacks models
    listed = {"models": [{"name": "nomic-embed-text:latest", "model": "nomic-embed-text:latest"}]}
    monkeypatch.setattr(ollama, "_open", lambda *_a, **_kw: io.BytesIO(json.dumps(listed).encode()))
    monkeypatch.setattr(cli, "main", lambda _argv: None)
    t_pt, t_en = both_langs(lambda: exit_text(lambda: pipeline.run_all(gpu=True)))
    assert "ollama pull" in t_pt and "--sem-gpu" in t_pt and "--no-gpu" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(lambda: pipeline.run_all(gpu=True)))
    assert "Inteligência local" in s_pt and "Local AI" in s_en
    _assert_screen_clean(s_pt, s_en, "pipeline.run_all(missing_models)")

    # 3. pipeline.run_all backup failure
    def fail_backup(argv):
        if argv[0] == "backup":
            raise SystemExit("sem espaço")

    monkeypatch.setattr(cli, "main", fail_backup)
    t_pt, t_en = both_langs(lambda: exit_text(lambda: pipeline.run_all(gpu=False)))
    assert "uv run contacts atualizar --sem-backup" in t_pt
    assert "uv run contacts update --no-backup" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(lambda: pipeline.run_all(gpu=False)))
    assert "tela Fontes" in s_pt and "Sources screen" in s_en
    _assert_screen_clean(s_pt, s_en, "pipeline.run_all(backup)")

    # 4. pipeline.run_all step failure (--desde N)
    def fail_people(argv):
        if argv[0] == "people":
            raise SystemExit("falha sintética")

    monkeypatch.setattr(cli, "main", fail_people)
    t_pt, t_en = both_langs(lambda: exit_text(lambda: pipeline.run_all(gpu=False, backup=False)))
    assert "--desde 2" in t_pt and "--from 2" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(lambda: pipeline.run_all(gpu=False, backup=False)))
    assert "tela Fontes" in s_pt and "Sources screen" in s_en
    _assert_screen_clean(s_pt, s_en, "pipeline.run_all(step_fail)")

    # 5. pipeline.run_all import warning at end
    def fail_import(argv):
        if argv[0] == "import":
            raise SystemExit("zip truncado")

    monkeypatch.setattr(cli, "main", fail_import)
    t_pt, t_en = both_langs(lambda: exit_text(lambda: pipeline.run_all(gpu=False, backup=False)))
    assert "Troque o arquivo e rode de novo." in t_pt
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(lambda: pipeline.run_all(gpu=False, backup=False)))
    assert "Fontes → Adicionar dados" in s_pt and "Sources → Add data" in s_en
    _assert_screen_clean(s_pt, s_en, "pipeline.run_all(import_failed)")

    # 6. people.py & resolve.py STALE_MAIL
    stale_db = tmp_path / "stale.db"
    monkeypatch.setattr(db, "DB", stale_db)
    monkeypatch.setattr(paths, "DB", stale_db)
    con_s = db.connect()
    db.ddl(con_s, db.RAW_SCHEMA + identity._DERIVED_SCHEMA)
    db.set_meta(con_s, "ingested_at", "200")
    db.set_meta(con_s, "identified_at", "100")
    con_s.commit()
    con_s.close()

    t_pt, t_en = both_langs(lambda: exit_text(people.build_people))
    assert "contacts identify" in t_pt and "contacts identify" in t_en
    t_res_pt, t_res_en = both_langs(lambda: exit_text(lambda: resolve.run(argparse.Namespace(cmd="matches"))))
    assert t_res_pt == t_pt and t_res_en == t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(people.build_people))
        s_res_pt, s_res_en = both_langs(lambda: exit_text(lambda: resolve.run(argparse.Namespace(cmd="matches"))))
    assert s_pt == s_res_pt and s_en == s_res_en
    assert "Identificar seus endereços" in s_pt and "Identify your addresses" in s_en
    _assert_screen_clean(s_pt, s_en, "people/resolve.STALE_MAIL")

    # 7. identity.py: load_seeds (missing config & empty me), interrupted ingest, pending me
    missing_cfg = tmp_path / "missing_config.json"
    monkeypatch.setattr(paths, "CONFIG", missing_cfg)
    t_pt, t_en = both_langs(lambda: exit_text(identity.load_seeds))
    assert "voce@exemplo.com" in t_pt and "you@example.com" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(identity.load_seeds))
    assert "Preferências → Seus endereços de e-mail" in s_pt
    assert "Preferences → Your email addresses" in s_en
    _assert_screen_clean(s_pt, s_en, "identity.load_seeds(missing)")

    missing_cfg.write_text('{"me": []}', encoding="utf-8")
    t_pt, t_en = both_langs(lambda: exit_text(identity.load_seeds))
    assert 'pelo menos um endereço em "me"' in t_pt
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(identity.load_seeds))
    assert "Preferências → Seus endereços de e-mail" in s_pt
    _assert_screen_clean(s_pt, s_en, "identity.load_seeds(empty)")

    con_i = db.connect()
    db.set_meta(con_i, "ingest_state", "running")
    con_i.commit()
    con_i.close()
    t_pt, t_en = both_langs(lambda: exit_text(identity.identify))
    assert "contacts ingest" in t_pt and "contacts identify" in t_pt
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(identity.identify))
    assert "Indexar e-mail" in s_pt and "Index email" in s_en
    _assert_screen_clean(s_pt, s_en, "identity.identify(ingest_running)")

    missing_cfg.write_text('{"me": ["dono@mail.example"]}', encoding="utf-8")
    con_i = db.connect()
    db.set_meta(con_i, "ingest_state", "done")
    con_i.execute("INSERT INTO me(email, source, n_sent, confirmed) VALUES ('outro@mail.example', 'name', 4, NULL)")
    con_i.commit()
    con_i.close()
    capsys.readouterr()
    identity.identify()
    out_term = capsys.readouterr().out
    assert "contacts me --review" in out_term
    with surface.screen():
        identity.identify()
        out_scr_pt = capsys.readouterr().out
        with i18n.using("en"):
            identity.identify()
            out_scr_en = capsys.readouterr().out
    assert "Preferências → Seus endereços de e-mail" in out_scr_pt
    assert "Preferences → Your email addresses" in out_scr_en
    _assert_screen_clean(out_scr_pt, out_scr_en, "identity.identify(pending)")

    # 8. circles.py: missing people
    empty_db = tmp_path / "empty.db"
    monkeypatch.setattr(db, "DB", empty_db)
    monkeypatch.setattr(paths, "DB", empty_db)
    db.connect().close()
    c_args = argparse.Namespace(sem_nomear=True, min=None, fios=0.0, juntar=circles.JOIN, teto=circles.CAP)
    t_pt, t_en = both_langs(lambda: exit_text(lambda: circles.run(c_args)))
    assert "contacts people" in t_pt and "contacts people" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(lambda: circles.run(c_args)))
    assert "etapa Pessoas" in s_pt and "People step" in s_en
    _assert_screen_clean(s_pt, s_en, "circles.no_people")

    # 9. deliverability.py & dossier.py
    con_e = db.connect()
    t_pt, t_en = both_langs(lambda: exit_text(lambda: deliverability.refresh(con_e)))
    assert "contacts identify" in t_pt and "contacts identify" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(lambda: deliverability.refresh(con_e)))
    assert "Identificar seus endereços" in s_pt and "Identify your addresses" in s_en
    _assert_screen_clean(s_pt, s_en, "deliverability.refresh")

    t_pt, t_en = both_langs(lambda: deliverability.status_of(con_e, "ana@amigo.example")[1])
    assert "contacts emails" in t_pt and "contacts emails" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: deliverability.status_of(con_e, "ana@amigo.example")[1])
    assert "etapa E-mails da tela Fontes" in s_pt and "Emails step on the Sources screen" in s_en
    _assert_screen_clean(s_pt, s_en, "deliverability.status_of")

    legacy_reason = "ainda não verificado (rode `contacts emails`)"
    assert dossier.translate_email_reason(legacy_reason) == legacy_reason
    with surface.screen():
        s_pt, s_en = both_langs(lambda: dossier.translate_email_reason(legacy_reason))
    assert s_pt == "ainda não verificado (a etapa E-mails da tela Fontes verifica)"
    assert s_en == "not checked yet (the Emails step on the Sources screen checks it)"
    _assert_screen_clean(s_pt, s_en, "dossier.translate_email_reason")

    # 10. enrich.py: missing closeness
    t_pt, t_en = both_langs(lambda: exit_text(lambda: enrich.targets(con_e, 100)))
    assert "contacts people" in t_pt and "contacts people" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(lambda: enrich.targets(con_e, 100)))
    assert "etapa Pessoas" in s_pt and "People step" in s_en
    _assert_screen_clean(s_pt, s_en, "enrich.targets")
    con_e.close()

    # 11. ingest.py (missing mbox) & extract.py (two Takeout zips)
    no_mbox = tmp_path / "takeout_empty"
    monkeypatch.setattr(paths, "TAKEOUT", no_mbox)
    monkeypatch.setattr(paths, "MBOX", no_mbox / "all-mail.mbox")
    monkeypatch.setattr(paths, "SOURCES", tmp_path / "sources_empty")
    monkeypatch.setattr(paths, "ROOT", tmp_path / "root_empty")
    (tmp_path / "root_empty").mkdir()
    t_pt, t_en = both_langs(lambda: exit_text(ingest.ingest))
    assert "contacts extract" in t_pt and "contacts extract" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(ingest.ingest))
    assert "Extrair e-mail" in s_pt and "Extract email" in s_en
    _assert_screen_clean(s_pt, s_en, "ingest.missing_mbox")

    no_mbox.mkdir()
    (no_mbox / "takeout-1.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    (no_mbox / "takeout-2.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    t_pt, t_en = both_langs(lambda: exit_text(extract.find_zip))
    assert "--zip" in t_pt and "--zip" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: exit_text(extract.find_zip))
    assert "Fontes → Adicionar dados" in s_pt and "Sources → Add data" in s_en
    assert "data/" not in s_pt and "data/" not in s_en   # a screen names a screen, never a folder
    _assert_screen_clean(s_pt, s_en, "extract.multiple_zips")

    # 12. people_query.py / memoria.ask: missing circles
    import demo
    from contacts import embed, memoria

    camp_db = tmp_path / "camp.db"
    demo.generate(camp_db, n_people=16, quiet=True)
    con_c = db.connect()
    con_c.execute("DROP TABLE IF EXISTS circles")
    con_c.execute("DROP TABLE IF EXISTS circle_members")
    con_c.commit()

    q_pt = "Quem do círculo da Turma de Engenharia falou comigo?"
    q_en = "Who from the Engineering Class circle talked to me?"
    t_pt = memoria.ask(q_pt, con=con_c)["answer"]
    with i18n.using("en"):
        t_en = memoria.ask(q_en, con=con_c)["answer"]
    assert "contacts circulos" in t_pt and "contacts circles" in t_en
    with surface.screen():
        s_pt = memoria.ask(q_pt, con=con_c)["answer"]
        with i18n.using("en"):
            s_en = memoria.ask(q_en, con=con_c)["answer"]
    assert "etapa Círculos" in s_pt and "Circles step" in s_en
    _assert_screen_clean(s_pt, s_en, "people_query.missing_circles")

    # 13. campaigns.py: METHOD_STALE and foreign embed_space warning
    con_c.executescript(embed.SCHEMA)
    mid = con_c.execute(
        "SELECT m.id FROM messages m JOIN message_flags f ON f.message_id = m.id"
        " WHERE f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0 LIMIT 1"
    ).fetchone()[0]
    v = np.ones(8, dtype=np.float32) / np.sqrt(8)
    con_c.execute(
        "INSERT INTO units(kind, key, message_id, ts, from_me, n_chars, text_hash, vector)"
        " VALUES ('email', 'e:1', ?, 1700000000, 0, 100, 'h1', ?)",
        (mid, v.astype(np.float16).tobytes()),
    )
    db.set_meta(con_c, "embed_space", embed.SPACE)
    db.set_meta(con_c, "topics_fit_space", "outro-modelo|x|512")
    con_c.commit()
    monkeypatch.setattr(campaigns, "_content_vector", lambda _txt: v)
    cid = campaigns.create(con_c, "Artigo inventado", "artigo", body="Texto inventado sobre música.")
    t_pt, t_en = both_langs(lambda: campaigns.suggest(con_c, cid)["method"])
    assert "contacts topics" in t_pt and "contacts topics" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(lambda: campaigns.suggest(con_c, cid)["method"])
    assert "etapa Temas na tela Fontes" in s_pt and "Topics step on the Sources screen" in s_en
    _assert_screen_clean(s_pt, s_en, "campaigns.METHOD_STALE")

    db.set_meta(con_c, "embed_space", "modelo-antigo|x|512")
    con_c.commit()
    capsys.readouterr()
    campaigns.suggest(con_c, cid)
    assert "contacts embed" in capsys.readouterr().out
    with surface.screen():
        campaigns.suggest(con_c, cid)
        w_pt = capsys.readouterr().out
        with i18n.using("en"):
            campaigns.suggest(con_c, cid)
            w_en = capsys.readouterr().out
    assert "etapa Temas na tela Fontes" in w_pt and "Topics step on the Sources screen" in w_en
    _assert_screen_clean(w_pt, w_en, "campaigns.foreign_vectors")

    # 14. web/actions.py: set_kin when owner is unknown
    other_uid = con_c.execute("SELECT uid FROM people WHERE is_me = 0 LIMIT 1").fetchone()[0]
    con_c.execute("UPDATE people SET is_me = 0 WHERE is_me = 1")
    con_c.commit()

    def kin_err() -> str:
        with pytest.raises(actions.BadRequest) as exc:
            actions.set_kin(con_c, other_uid, "conjuge")
        return str(exc.value)

    t_pt, t_en = both_langs(kin_err)
    assert "contacts identify" in t_pt and "contacts identify" in t_en
    with surface.screen():
        s_pt, s_en = both_langs(kin_err)
    assert "Identificar seus endereços" in s_pt and "Identify your addresses" in s_en
    _assert_screen_clean(s_pt, s_en, "actions.set_kin(owner_unknown)")
    con_c.close()

    # 15. JS views (orgs.js and share.js) carry no terminal commands in their notices
    root = Path(__file__).resolve().parents[1]
    orgs_js = (root / "src/contacts/web/static/views/orgs.js").read_text(encoding="utf-8")
    share_js = (root / "src/contacts/web/static/views/share.js").read_text(encoding="utf-8")
    assert "contacts orgs" not in orgs_js and "contacts atualizar" not in orgs_js
    assert "contacts embed" not in share_js and "contacts topics" not in share_js

