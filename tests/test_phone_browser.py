"""The iPhone card of Preferences in a real (headless) Chromium, and a phone that reads the code
it shows: the whole way from the switch to the first answer."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("cdp")
from test_phone import App  # noqa: E402
from test_web_browser import app, show  # noqa: E402,F401


def test_the_owner_opens_the_door_pairs_a_phone_and_removes_it(app, monkeypatch):  # noqa: F811
    from contacts import db, phone
    from contacts.web import phone_api

    browser, _, _ = app
    monkeypatch.setattr(phone, "PORT", 0)
    monkeypatch.setattr(phone, "_ALL", {})
    monkeypatch.setattr(phone, "addresses", lambda port: [f"127.0.0.1:{port}"])
    monkeypatch.setattr(phone_api, "DOOR", phone_api.Door())
    shutil.rmtree(phone.folder(db.DB), ignore_errors=True)
    phone_api.DOOR.start()
    out = os.environ.get("PHONE_SHOTS")
    try:
        for lang, width in (("pt", 1280), ("en", 390)):
            browser.call("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=width < 500)
            show(browser, "#/", "document.querySelector('#view .page')")
            browser.run(f"document.querySelector('.lang-switch [data-lang=\"{lang}\"]').click()")
            browser.wait(f"document.documentElement.lang === '{lang if lang == 'en' else 'pt-BR'}'")
            show(browser, "#/preferences", "document.querySelector('#phone-card')")
            assert not browser.run("document.querySelector('[data-phone-on]').checked || Boolean(document.querySelector('[data-phone-add]'))")
            browser.run("document.querySelector('[data-phone-on]').click()")
            assert browser.wait("document.querySelector('[data-phone-add]')", timeout=10)
            browser.run("document.querySelector('[data-phone-add]').click()")
            assert browser.wait("document.querySelector('#phone-code svg')", timeout=10)
            browser.run("document.querySelector('#phone-card').scrollIntoView()")
            if out:
                browser.screenshot(Path(out) / f"iphone-{lang}-{width}.png")
            assert browser.run("document.documentElement.scrollWidth <= innerWidth")
            browser.run("window.__copied = ''; navigator.clipboard.writeText = async (x) => { window.__copied = x; }; document.querySelector('[data-phone-copy]').click()")
            assert browser.wait("window.__copied.startsWith('saudade://')", timeout=5)
            who = App(browser.run("window.__copied"))
            assert who.pair("Telefone <b>da Ana</b>")[0] == 200
            # The card sees it come in by itself: the code goes, the phone is listed, its name is plain text.
            assert browser.wait("document.querySelector('.phone-row') && !document.querySelector('#phone-code')", timeout=10)
            assert browser.run("document.querySelector('.phone-row strong').textContent") == "Telefone <b>da Ana</b>"
            assert who.ask("/api/home")[0] == 200
            if out:
                browser.screenshot(Path(out) / f"iphone-lista-{lang}-{width}.png")
            browser.run("window.confirm = () => true; document.querySelector('[data-phone-remove]').click()")
            assert browser.wait("!document.querySelector('.phone-row')", timeout=10)
            assert who.ask("/api/home")[0] == 401
            browser.run("document.querySelector('[data-phone-on]').click()")
            assert browser.wait("!document.querySelector('[data-phone-on]').checked && !document.querySelector('[data-phone-add]')", timeout=10)
            assert phone_api.DOOR.server is None
    finally:
        phone_api.DOOR.stop()
        shutil.rmtree(phone.folder(db.DB), ignore_errors=True)
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
