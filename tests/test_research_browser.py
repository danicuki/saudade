"""Ask's research in depth in a real (headless) Chromium, on an invented database and with no model."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

pytest.importorskip("cdp")
from test_web_browser import app, show  # noqa: E402,F401


def test_research_starts_from_an_answer_shows_its_path_and_can_be_stopped(app, monkeypatch):  # noqa: F811
    from contacts import db, memoria, research

    browser, _, _ = app
    con, mem = db.connect(), memoria.connect()
    memoria.index(con, mem, quiet=True)
    mem.close()
    con.close()
    real, hold, reads = memoria.ask, threading.Event(), []

    def model(_m, _messages, schema):
        if schema is research.PLAN_SCHEMA:
            return {"buscas": [{"texto": t, "ano_de": 0, "ano_ate": 0} for t in ("disquete na sala", "gravando um CD", "conexão discada")]}
        if schema is research.READ_SCHEMA:
            reads.append(1)
            if len(reads) == 2:
                hold.wait(20)
            return {"achados": [{"texto": f"Achado inventado número {len(reads)}", "citacoes": ["P1"]}], "buscas": []}
        if schema is research.WRITE_SCHEMA:
            return {"frases": [{"texto": "Você levava disquetes para o laboratório.", "achados": [1, 2]}], "falta": ""}
        if schema is memoria.STEP_SCHEMA:
            return {"acao": "responder", "consulta": "", "resposta": "Você usava disquete.", "citacoes": ["P1"]}
        return {}

    monkeypatch.setattr(memoria, "ask", lambda *a, **kw: real(*a, **{**kw, "chat": model}))
    for lang, width in (("pt", 1280), ("en", 390)):
        reads.clear()
        hold.clear()
        browser.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=width < 500)
        show(browser, "#/", "document.querySelector('#view .page')")
        browser.run(f"document.querySelector('.lang-switch [data-lang=\"{lang}\"]').click()")
        browser.wait(f"document.documentElement.lang === '{lang if lang == 'en' else 'pt-BR'}'")
        show(browser, "#/ask", "document.querySelector('#ask-q')")
        question = "Como eu levava disquete e relatório para o laboratório?"
        browser.run(f"(() => {{ const q = document.querySelector('#ask-q'); q.value = {json.dumps(question)};"
                    " q.dispatchEvent(new Event('input', { bubbles: true })); document.querySelector('#ask-go').click(); })()")
        assert browser.wait("document.querySelector('[data-deep]')", timeout=40)
        browser.run("document.querySelector('#ask-q').value = ''; document.querySelector('[data-deep]').click()")
        assert browser.wait("document.querySelector('[data-stop-deep]')", timeout=10)
        assert browser.wait("/\\u201c.+\\u201d/.test(document.querySelector('#ask-progress').textContent)", timeout=10)
        # Another page, or the other language, and back: the research is still there, and can be stopped.
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, "#/ask", "document.querySelector('[data-stop-deep]')")
        assert browser.run("document.querySelector('#ask-q').value") == question
        other = "en" if lang == "pt" else "pt"
        for code in (other, lang):
            browser.run(f"document.querySelector('.lang-switch [data-lang=\"{code}\"]').click()")
            browser.wait(f"document.documentElement.lang === '{'en' if code == 'en' else 'pt-BR'}' && document.querySelector('[data-stop-deep]')", timeout=10)
        browser.run("document.querySelector('[data-stop-deep]').click()")
        browser.wait("document.querySelector('[data-stop-deep]').disabled", timeout=5)
        import time

        time.sleep(0.5)                     # the request to stop arrives before the model goes on
        hold.set()
        assert browser.wait("document.querySelector('#ask-path')", timeout=20)
        assert browser.run("document.querySelector('#ask-q').value") == question
        assert browser.run("!document.querySelector('[data-deep]')")
        text = browser.run("document.querySelector('#ask-out').textContent")
        assert ("parou antes do fim" if lang == "pt" else "stopped before the end") in text
        assert browser.run("document.querySelectorAll('#ask-path li').length") >= 1
        browser.run("document.querySelector('#ask-path').open = true")
        assert browser.run("document.documentElement.scrollWidth <= innerWidth")
        if out := os.environ.get("RESEARCH_SHOTS"):
            browser.run("window.scrollTo(0, 0)")
            browser.screenshot(Path(out) / f"fundo-{lang}-{width}.png")
    browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
