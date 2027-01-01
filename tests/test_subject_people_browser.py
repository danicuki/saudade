"""Ask's list of people by subject in a real (headless) Chromium, on an invented database and with no model."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("cdp")
from test_web_browser import app, click, show  # noqa: E402,F401


def test_each_person_of_a_subject_shows_its_words_and_leads_to_the_message(app, monkeypatch):  # noqa: F811
    from contacts import db, memoria

    browser, _, _ = app
    con = db.connect()
    mem = memoria.connect()
    memoria.index(con, mem, quiet=True)
    mem.close()
    con.close()
    real = memoria.ask
    seen: dict[str, bool] = {}

    def check(_question, name, _passages, _model):
        return 0.9 if seen.setdefault(name, len(seen) % 2 == 0) else 0.1

    monkeypatch.setattr(memoria, "ask", lambda *a, **kw: real(*a, **{**kw, "chat": lambda *_a, **_k: {}, "who_check": check}))
    for lang, width, question in (("pt", 1280, "Quem já me falou de disquete?"), ("en", 390, "Who has told me about disquete?")):
        browser.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=width < 500)
        show(browser, "#/", "document.querySelector('#view .page')")
        browser.run(f"document.querySelector('.lang-switch [data-lang=\"{lang}\"]').click()")
        browser.wait(f"document.documentElement.lang === '{lang if lang == 'en' else 'pt-BR'}'")
        show(browser, "#/ask", "document.querySelector('#ask-q')")
        browser.run(f"(() => {{ const q = document.querySelector('#ask-q'); q.value = {json.dumps(question)};"
                    " q.dispatchEvent(new Event('input', { bubbles: true })); document.querySelector('#ask-go').click(); })()")
        assert browser.wait("document.querySelector('#ask-proved li')", timeout=40)
        people = browser.run("[...document.querySelectorAll('#ask-proved li')].map(li => [li.querySelector('a').textContent, li.querySelector('q').textContent, li.querySelector('[data-cite]').dataset.cite])")
        assert people and all(seen[name] and "disquete" in words.lower() for name, words, _n in people)
        cites = browser.run("[...document.querySelectorAll('article.cite')].map(a => [a.id, a.textContent])")
        for name, _words, n in people:
            assert any(id_ == f"cite-{n}" and name in text for id_, text in cites), name
        others = browser.run("[...document.querySelectorAll('#ask-mentioned a')].map(a => a.textContent)")
        assert others and not any(seen.get(name) for name in others)
        assert browser.run("document.querySelector('#ask-mentioned').open") is False
        browser.run("window.scrollTo(0, 0); document.querySelector('#ask-proved li:last-child [data-cite]').click()")
        assert browser.run("location.hash").startswith("#/ask")
        last = people[-1][2]
        assert browser.wait(f"(() => {{ const r = document.querySelector('#cite-{last}').getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; }})()", timeout=5)
        assert browser.run("document.documentElement.scrollWidth <= innerWidth")
        if out := os.environ.get("SUBJECT_SHOTS"):
            browser.run("window.scrollTo(0, 0)")
            browser.screenshot(Path(out) / f"assunto-{lang}-{width}.png")
    browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
