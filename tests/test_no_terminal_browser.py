"""The screens never send the person to a terminal: what a command did, a button does.

- "Perguntar" without a search index offers "Montar o índice de busca", builds it as a job with
  its progress on the page, and then says what was indexed. Search by meaning asks first (it
  uses the local model), and says in plain words when the model is not there.
- Inside the desktop app the screen of the missing key does not talk about an address shown by a
  terminal: it says to start the app again.

Synthetic demo data only; no model runs here.
"""

import json
import threading
import urllib.error

import pytest

cdp = pytest.importorskip("cdp")
if not cdp.chromium():
    pytest.skip("sem Chromium nesta máquina", allow_module_level=True)


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    import demo
    from contacts import db, paths
    from contacts.web import server

    keep = (db.DB, paths.DB)
    demo.generate(tmp_path_factory.mktemp("no-terminal") / "demo.db", n_people=40, quiet=True)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    browser = cdp.Browser(1280, 900)
    browser.go(f"{base}/?t={srv.key}")
    browser.wait("document.querySelector('#view .page')")
    browser.wait("!document.querySelector('#home-reconnect-slot')")
    try:
        yield browser, base, srv.key
    finally:
        browser.close()
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep


def show(browser, hash_, ready):
    browser.run(f"location.hash = {json.dumps(hash_)}")
    browser.wait(f"!document.querySelector('#view .loading') && ({ready})")


def click(browser, selector):
    browser.run(f"document.querySelector({json.dumps(selector)}).click()")


def text(browser, selector):
    return browser.run(f"document.querySelector({json.dumps(selector)})?.textContent || ''")


def test_the_ask_screen_builds_its_search_index_with_a_button(app, monkeypatch):
    from contacts import memoria

    browser, _, _ = app
    browser.run("window.__errors = []")
    show(browser, "#/ask", "document.querySelector('#ask-q')")
    before = text(browser, "#view")
    assert "O índice de busca ainda não foi montado" in before and "Montar o índice de busca" in before
    assert "terminal" not in before and "contacts memoria" not in before

    click(browser, "#ask-status [data-index]")
    browser.wait("document.querySelector('#ask-status').textContent.includes('indexado')", timeout=60)
    after = text(browser, "#ask-status")
    assert "busca por palavras" in after and "Atualizar o índice" in after
    assert "Acrescentar busca por significado" in after
    assert "Índice de busca pronto" in text(browser, "#toast")
    assert browser.run("fetch('/api/memory/status').then(r => r.json()).then(s => s.indexed && s.passages > 0)")

    # Search by meaning uses the local model: it asks first, and "not now" changes nothing.
    click(browser, "#ask-status [data-index-vectors]")
    browser.wait("document.querySelector('#ask-status [data-index-vectors-go]')")
    assert "modelo local" in text(browser, "#ask-status")
    click(browser, "#ask-status [data-index-vectors-no]")
    browser.wait("!document.querySelector('#ask-status [data-index-vectors-go]')")
    assert browser.run("fetch('/api/memory/status').then(r => r.json()).then(s => Object.keys(s.vectors).length)") == 0

    # Without the model, the page says what is missing, in words a person can act on.
    def no_model(texts, model, dim):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(memoria, "ollama_embed", no_model)
    browser.run("document.querySelector('#toast').textContent = ''")
    click(browser, "#ask-status [data-index-vectors]")
    browser.wait("document.querySelector('#ask-status [data-index-vectors-go]')")
    click(browser, "#ask-status [data-index-vectors-go]")
    browser.wait("document.querySelector('#toast').textContent.includes('Ollama')", timeout=60)
    said = text(browser, "#toast")
    assert "O índice não ficou pronto" in said and "terminal" not in said
    browser.wait("document.querySelector('#ask-status [data-index]')")           # the words index is still there
    assert "indexado" in text(browser, "#ask-status")

    # 390 px: the buttons wrap, nothing scrolls sideways.
    browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    browser.wait("window.innerWidth === 390")
    assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
    browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
    browser.wait("window.innerWidth === 1280")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_inside_the_app_the_missing_key_screen_names_no_terminal(app, monkeypatch):
    from contacts.web import desktop_api

    class Window:
        mode = "window"

        def touch(self):
            pass

    browser, base, key = app
    try:
        monkeypatch.setattr(desktop_api, "SHELL", Window())      # the server of the desktop app
        browser.go(f"{base}/?t={key}")
        browser.wait("document.querySelector('#view .page h1') && localStorage.getItem('saudade.desktop') === '1'")
        browser.call("Network.enable")
        browser.call("Network.clearBrowserCookies")
        browser.go(f"{base}/")
        browser.wait("document.querySelector('#view') && document.querySelector('#view').textContent.includes('perdeu a chave')")
        said = text(browser, "#view")
        assert "abra de novo pelo ícone" in said and "Tentar de novo" in said
        assert "terminal" not in said and "contacts web" not in said
        assert key not in browser.run("document.documentElement.outerHTML")
    finally:
        monkeypatch.setattr(desktop_api, "SHELL", None)
        browser.go(f"{base}/?t={key}")
        browser.wait("document.querySelector('#view .page h1')")
    # A server that is not the app's (no `desktop` in its answer) puts the browser's wording back.
    assert browser.run("localStorage.getItem('saudade.desktop')") is None
