"""The "Comentar" button, and where a comment goes: nowhere but this computer.

The form says so in plain words and names no terminal command. The person's comments are
listed on Review, on the Quality tab, where they are read again, copied, marked as resolved,
erased, and put back by Undo.

Synthetic demo data only.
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
    demo.generate(tmp_path_factory.mktemp("comments") / "demo.db", n_people=40, quiet=True)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    browser = cdp.Browser(1280, 900)
    browser.go(f"{base}/?t={srv.key}")
    browser.wait("document.querySelector('#view .page')")
    browser.wait("!document.querySelector('#home-reconnect-slot')")
    try:
        yield browser
    finally:
        browser.close()
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep


def click(browser, selector):
    browser.run(f"document.querySelector({json.dumps(selector)}).click()")


def show(browser, hash_, ready):
    browser.run(f"location.hash = {json.dumps(hash_)}")
    browser.wait(f"!document.querySelector('#view .loading') && ({ready})")


def write(browser, text, kind="ideia"):
    click(browser, "#comment-open")
    browser.wait("document.querySelector('#comment[open] #comment-text')")
    browser.run(f"document.querySelector('#comment-kind').value = {json.dumps(kind)};"
                f"document.querySelector('#comment-text').value = {json.dumps(text)}")
    click(browser, "#comment-send")
    browser.wait("document.querySelector('#toast.show')?.textContent.includes('Comentário gravado neste computador.')")


TEXTS = "[...document.querySelectorAll('#own-comments .own-comment-text')].map(p => p.textContent)"


def test_a_comment_stays_here_and_is_read_marked_erased_and_put_back_on_the_screen(app):
    browser = app
    # Nothing written yet: one quiet line that says what the button does and that nothing is sent.
    show(browser, "#/review/quality", "document.querySelector('#own-comments .card-head')")
    assert "Nenhum comentário ainda." in browser.run("document.querySelector('#own-comments').textContent")
    assert "não é enviada a ninguém" in browser.run("document.querySelector('#own-comments').textContent")
    assert not browser.run("!!document.querySelector('#own-comments-copy')")

    # The form: where the comment stays, in plain words, with no command and no "send".
    show(browser, "#/people", "document.querySelector('#view .page')")
    click(browser, "#comment-open")
    browser.wait("document.querySelector('#comment[open] #comment-where')")
    form = browser.run("document.querySelector('#comment').textContent")
    assert "Fica guardado só neste computador e não é enviado a ninguém." in form
    assert "Revisar, na aba Qualidade" in form and "ninguém recebe" in form
    assert "contacts feedback" not in form and "assistente" not in form
    assert not browser.run("!!document.querySelector('#comment code')")
    assert browser.run("document.querySelector('#comment-send').textContent") == "Gravar"
    assert "Tela: Pessoas" in form
    browser.run("document.querySelector('#comment').close('cancel')")

    # Saved: the notice says where, and its button leads to the list. The form was cancelled a
    # moment ago: its close must not make this comment be saved twice.
    write(browser, "Uma busca por cidade.")
    assert browser.run("document.querySelector('#toast button').textContent") == "Ver comentários"
    click(browser, "#toast button")
    browser.wait(f"location.hash === '#/review/quality' && {TEXTS}.length === 1")
    assert browser.run(TEXTS) == ["Uma busca por cidade."]
    row = browser.run("document.querySelector('#own-comments .own-comment').textContent")
    assert "Pessoas" in row and "ideia" in row
    assert "Ninguém recebe estes comentários." in browser.run("document.querySelector('#own-comments').textContent")

    # A comment written while the list is on screen shows up at once, newest first.
    write(browser, "A foto não abriu.", kind="erro")
    browser.wait(f"{TEXTS}.length === 2")
    assert browser.run(TEXTS) == ["A foto não abriu.", "Uma busca por cidade."]
    assert "Revisar" in browser.run("document.querySelector('#own-comments .own-comment').textContent")

    # Marked as resolved, and opened again, in place.
    click(browser, "#own-comments .own-comment [data-comment-status]")
    browser.wait("document.querySelector('#own-comments .own-comment.done')")
    first = "document.querySelector('#own-comments .own-comment')"
    assert browser.run(f"{first}.querySelector('[data-comment-status]').textContent") == "Reabrir"
    assert "resolvido" in browser.run(f"{first}.textContent")
    assert browser.run("document.querySelectorAll('#own-comments .own-comment.done').length") == 1
    click(browser, "#own-comments .own-comment [data-comment-status]")
    browser.wait("!document.querySelector('#own-comments .own-comment.done')")

    # Erased: the row leaves in place, and Undo brings the same comment back.
    click(browser, "#own-comments .own-comment [data-comment-erase]")
    browser.wait(f"{TEXTS}.length === 1")
    assert browser.run(TEXTS) == ["Uma busca por cidade."]
    assert "Comentário apagado" in browser.run("document.querySelector('#toast').textContent")
    assert browser.run("document.querySelector('#toast button').textContent") == "Desfazer"
    click(browser, "#toast button")
    browser.wait(f"{TEXTS}.length === 2")
    assert browser.run(TEXTS) == ["A foto não abriu.", "Uma busca por cidade."]

    # Copy all: the person takes the text wherever they want; the program sends it nowhere.
    browser.run("""window.__copied = null;
        navigator.clipboard.writeText = (text) => { window.__copied = text; return Promise.resolve(); }""")
    click(browser, "#own-comments-copy")
    browser.wait("window.__copied !== null")
    copied = browser.run("window.__copied")
    assert "A foto não abriu." in copied and "Uma busca por cidade." in copied and "Pessoas · ideia" in copied
    assert browser.run("window.__errors") == []


def test_two_close_events_save_one_comment(app):
    """The close of an earlier opening can arrive when the form was already sent: one save only."""
    browser = app
    count = "fetch('/api/feedback/comments').then(r => r.json()).then(j => j.items.filter(c => c.text === 'Só uma vez.').length)"
    click(browser, "#comment-open")
    browser.wait("document.querySelector('#comment[open] #comment-text')")
    browser.run("""(() => {
        const dialog = document.querySelector('#comment');
        document.querySelector('#comment-text').value = 'Só uma vez.';
        dialog.close('send');                       // the real close event is now on its way
        dialog.dispatchEvent(new Event('close'));   // and another one lands first
    })()""")
    browser.wait(f"{count}.then(n => n >= 1)")
    browser.run("new Promise(r => setTimeout(r, 400))")
    assert browser.run(count) == 1


def test_the_comment_form_and_list_in_english_and_on_a_narrow_screen(app):
    browser = app
    click(browser, '.lang-switch [data-lang="en"]')
    browser.wait("document.documentElement.lang === 'en'")
    try:
        show(browser, "#/review/quality", "document.querySelector('#own-comments .card-head')")
        click(browser, "#comment-open")
        browser.wait("document.querySelector('#comment[open] #comment-where')")
        form = browser.run("document.querySelector('#comment').textContent")
        assert "It is kept on this computer only and is not sent to anyone." in form
        assert "in Review, on the Quality tab" in form and "nobody receives it" in form
        assert "contacts feedback" not in form and "Fica guardado" not in form
        assert browser.run("document.querySelector('#comment-send').textContent") == "Save"
        browser.run("document.querySelector('#comment').close('cancel')")

        card = browser.run("document.querySelector('#own-comments').textContent")
        assert "Your comments" in card and "they stay on this computer" in card
        assert "Seus comentários" not in card and "ficam só" not in card
        if browser.run("!!document.querySelector('#own-comments .own-comment')"):
            assert "Mark as resolved" in card and "Delete" in card and "Copy all" in card

        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 390")
        assert browser.run("document.documentElement.scrollWidth <= window.innerWidth")
        inside = browser.run("""(() => {
            const card = document.querySelector('#own-comments').getBoundingClientRect();
            return [...document.querySelectorAll('#own-comments .btn, #own-comments .own-comment-text')].every((el) => {
                const r = el.getBoundingClientRect();
                return r.left >= card.left - 0.5 && r.right <= card.right + 0.5;
            });
        })()""")
        assert inside is True
        assert browser.run("window.__errors") == []
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 1280")
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")
