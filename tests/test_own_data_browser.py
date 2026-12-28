"""Preferences, in the desktop app: where the data is kept, and "erase everything and start over".

The card is drawn only when the pages come from the app on a folder of its own. Erasing asks
for a typed word, tells the app to close, and erases nothing while the app is open. In a
browser on a terminal's server, or on a developer's checkout, there is no card at all.

Synthetic demo data only; the "folder" is a temporary one, never the checkout the tests run from.
"""

import json
import threading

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
    demo.generate(tmp_path_factory.mktemp("own-data") / "demo.db", n_people=40, quiet=True)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    browser = cdp.Browser(1280, 900)
    browser.go(f"{base}/?t={srv.key}")
    browser.wait("document.querySelector('#view .page')")
    try:
        yield browser, base, srv.key
    finally:
        browser.close()
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep


class Window:
    mode = "window"

    def __init__(self):
        self.left = 0

    def touch(self):
        pass

    def quit(self):
        self.left += 1


@pytest.fixture()
def inside(app, tmp_path, monkeypatch):
    """The same pages, served as the desktop app serves them, on a folder of the app's own."""
    from contacts import desktop, paths
    from contacts.web import desktop_api

    browser, base, key = app
    home = tmp_path / "casa"
    for part in ("data", "sources"):
        (home / part).mkdir(parents=True)
    (home / "data" / "contacts.db").write_bytes(b"x" * 3 * 1024 * 1024)
    opened = []
    window = Window()
    monkeypatch.setattr(paths, "ROOT", home)
    monkeypatch.setattr(desktop, "OWN_HOME", True)
    monkeypatch.setattr(desktop_api, "SHELL", window)
    monkeypatch.setattr(desktop_api, "_launch", opened.append)
    monkeypatch.setattr(desktop_api.threading, "Timer", lambda _delay, fn: threading.Thread(target=fn))

    def load(lang="pt"):
        browser.go(f"{base}/?t={key}")
        browser.wait("document.querySelector('#view .page')")
        if browser.run("document.documentElement.lang").split("-")[0] != lang:
            browser.run(f"document.querySelector('.lang-switch [data-lang=\"{lang}\"]').click()")
            browser.wait(f"document.documentElement.lang.split('-')[0] === '{lang}'")
        browser.run("window.__errors = []; location.hash = '#/preferences'")
        browser.wait("!document.querySelector('#view .loading') && document.querySelector('#set-save')")

    yield {"browser": browser, "home": home, "opened": opened, "window": window, "load": load}
    monkeypatch.setattr(desktop_api, "SHELL", None)
    load()   # back to a browser on a terminal's server, in Portuguese, for whoever comes next


def click(browser, selector):
    browser.run(f"document.querySelector({json.dumps(selector)}).click()")


def text(browser, selector):
    return browser.run(f"document.querySelector({json.dumps(selector)})?.textContent || ''")


def type_word(browser, word):
    browser.run("(() => { const i = document.querySelector('#own-data-word'); i.value = " + json.dumps(word)
                + "; i.dispatchEvent(new Event('input', { bubbles: true })); })()")


def test_preferences_show_where_the_data_is_and_erase_it_only_after_a_typed_word(inside):
    from contacts import desktop

    browser, home = inside["browser"], inside["home"]
    inside["load"]()
    browser.wait("document.querySelector('#own-data')")
    card = text(browser, "#own-data")
    assert text(browser, "#own-data-path") == str(home)
    assert "3 MB em disco" in text(browser, "#own-data-size")
    assert "Apagar o aplicativo não apaga esta pasta" in card
    assert "terminal" not in card.lower()

    click(browser, "[data-own-open]")                      # the folder opens in the file manager
    browser.wait("true")
    for _ in range(40):
        if inside["opened"]:
            break
        threading.Event().wait(0.05)
    assert inside["opened"] == [str(home)]

    # Erasing is two steps away, and the second one needs the word.
    assert not browser.run("!!document.querySelector('[data-own-erase]')")
    click(browser, "[data-own-ask]")
    browser.wait("document.querySelector('#own-data-confirm')")
    said = text(browser, "#own-data-confirm")
    assert "Não dá para desfazer" in said and "não são tocados" in said and "APAGAR" in said
    assert browser.run("document.querySelector('[data-own-erase]').disabled") is True
    type_word(browser, "apaga")
    assert browser.run("document.querySelector('[data-own-erase]').disabled") is True
    click(browser, "[data-own-cancel]")                    # changing one's mind costs nothing
    browser.wait("!document.querySelector('#own-data-confirm')")
    assert not (home / desktop.START_OVER).exists() and inside["window"].left == 0

    click(browser, "[data-own-ask]")
    browser.wait("document.querySelector('#own-data-word')")
    type_word(browser, " apagar ")                          # any case, spaces around
    assert browser.run("document.querySelector('[data-own-erase]').disabled") is False
    click(browser, "[data-own-erase]")
    browser.wait("document.querySelector('#own-data').textContent.includes('vai fechar agora')")
    assert "abra pelo ícone" in text(browser, "#own-data")
    assert not browser.run("!!document.querySelector('[data-own-erase]')")
    for _ in range(60):
        if inside["window"].left:
            break
        threading.Event().wait(0.05)
    assert inside["window"].left == 1                       # the app was told to close
    assert (home / desktop.START_OVER).is_file()            # with the request left for its way out
    assert (home / "data" / "contacts.db").is_file()        # and nothing erased while it is open
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []

    # 390 px: the path wraps, nothing scrolls sideways.
    (home / desktop.START_OVER).unlink()
    inside["load"]()
    browser.wait("document.querySelector('#own-data')")
    browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    browser.wait("window.innerWidth === 390")
    click(browser, "[data-own-ask]")
    browser.wait("document.querySelector('#own-data-confirm')")
    assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
    browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
    browser.wait("window.innerWidth === 1280")


def test_in_english_the_word_to_type_is_english(inside):
    browser = inside["browser"]
    inside["load"]("en")
    browser.wait("document.querySelector('#own-data')")
    assert "Your data on this computer" in text(browser, "#own-data")
    click(browser, "[data-own-ask]")
    browser.wait("document.querySelector('#own-data-word')")
    assert "ERASE" in text(browser, "#own-data-confirm") and "APAGAR" not in text(browser, "#own-data-confirm")
    type_word(browser, "apagar")
    assert browser.run("document.querySelector('[data-own-erase]').disabled") is True
    type_word(browser, "erase")
    assert browser.run("document.querySelector('[data-own-erase]').disabled") is False


def test_outside_the_apps_own_folder_there_is_no_such_card(inside, monkeypatch):
    from contacts import desktop
    from contacts.web import desktop_api

    browser = inside["browser"]
    monkeypatch.setattr(desktop, "OWN_HOME", False)          # the app on a developer's checkout
    inside["load"]()
    browser.wait("document.querySelector('.set-group')")
    assert not browser.run("!!document.querySelector('#own-data')")
    monkeypatch.setattr(desktop, "OWN_HOME", True)
    monkeypatch.setattr(desktop_api, "SHELL", None)          # a browser on a terminal's server
    inside["load"]()
    browser.wait("document.querySelector('.set-group')")
    assert not browser.run("!!document.querySelector('#own-data')")
