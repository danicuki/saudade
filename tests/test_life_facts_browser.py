"""The "Life line" card of Profile in a real (headless) Chromium, on an invented database and with no model."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("cdp")
from test_web_browser import app, show  # noqa: E402,F401


def test_a_life_line_shows_its_messages_and_takes_the_owners_word(app):  # noqa: F811
    from contacts import db, life_facts, memoria

    browser, _, _ = app
    con, mem = db.connect(), memoria.connect()
    memoria.index(con, mem, quiet=True)
    life_facts.ensure_schema(con)
    uid, name = con.execute(
        "SELECT p.uid, p.name FROM people p WHERE p.is_me = 0 AND p.kind = 'pessoa' AND EXISTS (SELECT 1 FROM interactions i WHERE i.person_id = p.id) ORDER BY p.id LIMIT 1").fetchone()
    first = name.split(" ")[0]
    keys = [k for (k,) in mem.execute("SELECT p.key FROM passages p JOIN passage_people pp ON pp.passage_id = p.id WHERE pp.uid = ? ORDER BY p.ts LIMIT 2", (uid,))]
    for key, kind, what, place, start, end in (("k1", "work", "gerente na Padaria Sol", "", "2012-03", "2015-06"), ("k2", "home", "", "Recife", "2015-07", None),
                                               ("k3", "trip", "", "Roma", "2016-02-03", None)):
        con.execute("INSERT INTO life_facts VALUES (?, ?, 'them', ?, ?, ?, ?, ?, '2012-03-04', '2016-02-03', ?, 0.9)", (uid, key, kind, what, place, start, end, json.dumps(keys)))
    con.commit()
    mem.close()
    con.close()
    try:
        for lang, width in (("pt", 1280), ("en", 390)):
            browser.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=width < 500)
            show(browser, "#/", "document.querySelector('#view .page')")
            browser.run(f"document.querySelector('.lang-switch [data-lang=\"{lang}\"]').click()")
            browser.wait(f"document.documentElement.lang === '{lang if lang == 'en' else 'pt-BR'}'")
            show(browser, f"#/p/{uid}", "document.querySelector('.life-list')")
            rows = browser.run("[...document.querySelectorAll('.life-list > li')].map((li) => li.querySelector('.life-when').textContent + '|' + li.querySelector('.life-what').textContent.trim())")
            assert rows[0] == ("2012–2015|Trabalho de " + first + ": gerente na Padaria Sol" if lang == "pt" else "2012–2015|" + first + "'s work: gerente na Padaria Sol")
            assert rows[1].startswith("desde 2015|" if lang == "pt" else "since 2015|") and len(rows) == 3
            browser.run("document.querySelector('#toast')?.remove()")
            browser.run("document.querySelector('[data-life=k1] [data-life-proof]').click()")
            assert browser.wait("document.querySelector('[data-life=k1] .life-proof .cite-text')", timeout=10)
            if out := os.environ.get("LIFE_SHOTS"):
                browser.run("document.querySelector('#person-life-card').scrollIntoView()")
                browser.screenshot(Path(out) / f"vida-{lang}-{width}.png")
            # Wrong: it leaves the list, and can come back.
            browser.run("document.querySelector('[data-life=k3] [data-life-verdict=wrong]').click()")
            assert browser.wait("document.querySelectorAll('.life-list > li').length === 2", timeout=10)
            assert not browser.run("document.querySelector('#toast')?.textContent || ''")       # no other handler took the click
            browser.run("document.querySelector('#person-life-card .wrong-facts').open = true; document.querySelector('.wrong-facts [data-life=k3] [data-life-back]').click()")
            assert browser.wait("document.querySelectorAll('.life-list > li').length === 3", timeout=10)
            # Corrected: a date that makes no sense says so and keeps what was typed.
            browser.run("document.querySelector('[data-life=k2] [data-life-edit]').click()")
            browser.run("(() => { const f = document.querySelector('[data-life-form]'); f.elements.place.value = 'Lisboa'; f.elements.start.value = 'maio'; f.requestSubmit(); })()")
            assert browser.wait("document.querySelector('[data-life-form] [role=alert]')", timeout=10)
            assert browser.run("document.querySelector('[data-life-form]').elements.place.value") == "Lisboa"
            if out:
                browser.screenshot(Path(out) / f"vida-form-{lang}-{width}.png")
            # Another line can be opened and marked meanwhile: the form and what was typed stay, and so does the focus.
            browser.run("(() => { const f = document.querySelector('[data-life-form]'); f.elements.start.value = '2013'; document.querySelector('[data-life=k1] [data-life-proof]').focus(); document.querySelector('[data-life=k1] [data-life-proof]').click(); })()")
            browser.run("document.querySelector('[data-life=k3] [data-life-verdict=right]').focus(); document.querySelector('[data-life=k3] [data-life-verdict=right]').click()")
            assert browser.wait("document.querySelector('[data-life=k3] [data-life-verdict=right].on')", timeout=10)
            assert browser.run("document.querySelector('[data-life-form]').elements.place.value + '|' + document.querySelector('[data-life-form]').elements.start.value") == "Lisboa|2013"
            assert browser.run("document.activeElement.dataset.lifeVerdict + document.activeElement.closest('[data-life]').dataset.life") == "rightk3"
            browser.run("document.querySelector('[data-life=k3] [data-life-verdict=right]').click()")
            assert browser.wait("!document.querySelector('[data-life=k3] [data-life-verdict=right].on')", timeout=10)
            browser.run("(() => { const f = document.querySelector('[data-life-form]'); f.elements.start.value = '2014'; f.requestSubmit(); })()")
            assert browser.wait("document.querySelector('[data-life=k2] .life-what')?.textContent.includes('Lisboa')", timeout=10)
            assert browser.run("document.activeElement.matches('[data-life=k2] [data-life-edit]')")
            browser.run("document.querySelector('[data-life=k2] [data-life-back]').click()")
            assert browser.wait("document.querySelector('[data-life=k2] .life-what').textContent.includes('Recife')", timeout=10)
            # A fact of the owner's own: the kind decides what is asked.
            browser.run("document.querySelector('[data-life-add]').click()")
            assert browser.run("Boolean(document.querySelector('[data-life-form] [name=what]'))")
            browser.run("(() => { const k = document.querySelector('[data-life-form] [name=kind]'); k.value = 'trip'; k.dispatchEvent(new Event('change', { bubbles: true })); })()")
            assert browser.run("!document.querySelector('[data-life-form] [name=what]')")
            browser.run("(() => { const f = document.querySelector('[data-life-form]'); f.elements.place.value = 'Oslo'; f.elements.start.value = '2010'; f.requestSubmit(); })()")
            assert browser.wait("document.querySelector('.life-list > li .life-what').textContent.includes('Oslo')", timeout=10)
            browser.run("document.querySelector('.life-list > li [data-life-back]').click()")
            assert browser.wait("document.querySelectorAll('.life-list > li').length === 3", timeout=10)
            assert browser.run("document.documentElement.scrollWidth <= innerWidth")
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        con = db.connect()
        con.execute("DELETE FROM life_facts")
        con.execute("DELETE FROM owner_life_fact")
        con.commit()
        con.close()
