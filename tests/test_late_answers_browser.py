"""Answers that arrive late, in the browser: two quick clicks, or a screen left while it was
still asking. Only the last question asked may draw, nothing comes back to a screen that was
left, and nothing typed meanwhile is lost.

`holding` keeps the first answer of an address until the test lets it go, so the order is the
test's and not the machine's. Synthetic demo data only.
"""

from __future__ import annotations

import contextlib
import json
import time

import pytest

pytest.importorskip("cdp")
from test_web_browser import answering, api, app, click, show  # noqa: E402,F401


@contextlib.contextmanager
def holding(browser, part, n=1, status=None, exactly=False):
    """Inside, the first `n` requests whose address contains `part` (or is `exactly` it) are asked
    at once but answered only after `release` (with this error `status`, if given); the ones after
    them go straight."""
    asked = f"String(url) === {json.dumps(part)}" if exactly else f"String(url).includes({json.dumps(part)})"
    browser.run(f"""(() => {{
        const real = window.fetch;
        window.__beforeHolding = real; window.__held = []; window.__asked = [];
        let left = {n};
        window.fetch = async (url, init) => {{
            const mine = {asked};
            if (mine) window.__asked.push(String(url));
            if (!mine || left <= 0) return real(url, init);
            left -= 1;
            const answer = await real(url, {{ ...init, signal: undefined }});
            await new Promise((go) => window.__held.push(go));
            if (init?.signal?.aborted) throw new DOMException('aborted', 'AbortError');
            return {json.dumps(status)} ? new Response(JSON.stringify({{ error: 'falhou de propósito' }}),
                {{ status: {json.dumps(status)}, headers: {{ 'Content-Type': 'application/json' }} }}) : answer;
        }};
    }})()""")
    try:
        yield
    finally:
        release(browser)
        browser.run("window.fetch = window.__beforeHolding; delete window.__beforeHolding")


def held(browser, n=1):
    browser.wait(f"window.__held.length >= {n}")


def release(browser):
    """Let the held answers go, and give the page time to do whatever it does with them."""
    browser.run("(window.__held.splice(0).forEach((go) => go()), new Promise((r) => setTimeout(r, 150)))")


def type_in(browser, selector, text):
    browser.run(f"""(() => {{ const i = document.querySelector({json.dumps(selector)}); i.focus(); i.value = {json.dumps(text)};
        i.dispatchEvent(new Event('input', {{ bubbles: true }})); }})()""")


def text(browser, selector):
    return browser.run(f"document.querySelector({json.dumps(selector)})?.textContent ?? null")


def errors(browser):
    """What broke in the page since the last look."""
    return [e for e in browser.run("window.__errors.splice(0)") if "ResizeObserver" not in e]


# ---------------------------------------------------------------- a screen left behind

@pytest.mark.parametrize("hash_, field, ready", [
    ("#/people", "#q", "document.querySelector('#table tr[data-uid]')"),
    ("#/companies", "#q", "document.querySelector('#count')?.textContent.trim()"),
])
def test_a_search_typed_just_before_leaving_does_not_change_the_next_screens_address(app, hash_, field, ready):
    browser, _, _ = app
    show(browser, hash_, ready)
    type_in(browser, field, "an")
    show(browser, "#/outreach", "document.querySelector('.camp-list, .empty')")
    time.sleep(0.6)
    assert browser.run("location.hash") == "#/outreach"


def _circle(browser):
    got = api(browser, "/api/circles")
    if not got.get("circles"):
        from contacts import circles, db

        con = db.connect()
        circles.build(con, name_with_model=False)
        con.close()
        got = api(browser, "/api/circles")
    return got["circles"][0]["key"]


@pytest.mark.parametrize("which", ["people", "circle", "map", "ties", "person"])
def test_a_screen_left_while_loading_does_not_close_the_side_panel_of_the_next_one(app, which):
    browser, _, _ = app
    uid = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
    if which == "circle":
        key = _circle(browser)
        hash_, part = f"#/circles/{key}", f"/api/circles/{key}"
    elif which == "list":
        made = api(browser, "/api/lists", {"name": "Coral da praça"})
        hash_, part = f"#/lists/{made['id']}", f"/api/lists/{made['id']}"
    elif which == "person":
        someone = api(browser, "/api/people?size=2&circle=ranking")["rows"][1]["uid"]
        hash_, part = f"#/p/{someone}", f"/api/person/{someone}"
    else:
        hash_, part = f"#/{which}", {"people": "/api/people?", "map": "/api/map", "ties": "/api/ties"}[which]
    other = "#/map" if which != "map" else "#/people"
    show(browser, "#/", "document.querySelector('#view .page')")
    with holding(browser, part):
        browser.run(f"location.hash = {json.dumps(hash_)}")
        held(browser)
        show(browser, f"{other}?p={uid}", f"document.querySelector('#drawer')?.dataset.loaded === {json.dumps(uid)}")
        title = browser.run("document.title")
        release(browser)
        assert not browser.run("document.querySelector('#drawer').hidden")
        assert browser.run("document.title") == title
    # The panel still belongs to the screen on show: closing it cleans this screen's address.
    click(browser, "[data-drawer-close]")
    browser.wait(f"location.hash === {json.dumps(other)}")
    assert errors(browser) == []


# ---------------------------------------------------------------- two quick clicks

def test_people_says_when_a_filter_could_not_be_read_and_ignores_a_late_failure(app):
    browser, _, _ = app
    show(browser, "#/people", "document.querySelector('#table tr[data-uid]')")
    errors(browser)
    # An old question that fails late is nobody's business: a newer one already answered.
    with holding(browser, "/api/people?", status=500):
        click(browser, "[data-circle=proximos]")
        held(browser)
        click(browser, "[data-circle=passado]")
        browser.wait("document.querySelector('[data-circle=passado].on') && window.__asked.length === 2")
        release(browser)
        assert errors(browser) == []
        assert not browser.run("document.querySelector('#toast')?.textContent.includes('falhou de propósito')")
    # The one still wanted failed: say so instead of leaving the old rows as if they answered it.
    with holding(browser, "/api/people?", status=500):
        click(browser, "[data-circle=distantes]")
        held(browser)
        release(browser)
        browser.wait("document.querySelector('#toast.show')?.textContent.includes('falhou de propósito')")
    assert errors(browser) == []
    click(browser, "#clear")


def test_people_city_filter_follows_the_last_scope_chosen(app):
    browser, _, _ = app
    show(browser, "#/people?scope=all", "document.querySelector('#scope-note [data-set-scope]')")
    options = "document.querySelector('#country').innerHTML"
    known = api(browser, "/api/places/filters?scope=known")
    everyone = api(browser, "/api/places/filters?scope=all")
    assert known != everyone, "the demo should have stored people with a place"
    with holding(browser, "/api/places/filters"):
        show(browser, "#/people?scope=", "true")
        held(browser)
        show(browser, "#/people?scope=all", "document.querySelector('#table').dataset.loadedScope === 'all'")
        browser.wait("window.__asked.length === 2")
        browser.wait(f"{options}.includes('(')")
        shown = browser.run(options)
        release(browser)
        assert browser.run(options) == shown


def test_news_more_rows_of_one_period_never_join_another(app):
    browser, _, _ = app
    rows = "[...document.querySelectorAll('.news-row')].map((r) => r.dataset.newsPerson || r.dataset.newsConv)"

    def period(code):
        show(browser, f"#/news?period={code}", f"document.querySelector('[data-period={json.dumps(code)}].on')")
        return browser.run(rows)

    show(browser, "#/news?period=7d", "document.querySelector('.news-page')")
    # The demo fits in one page: say that there is more after the first row.
    first_row = """(a, url) => url.includes('_offset=') ? a
        : { ...a, conversations: { ...a.conversations, items: a.conversations.items.slice(0, 1), has_more: true } }"""
    with answering(browser, "/api/news", first_row):
        codes = [c for c in browser.run("[...document.querySelectorAll('[data-period]')].map((b) => b.dataset.period)")
                 if period(c) and browser.run("!!document.querySelector('#news-more-conv')")]
        more, other = codes[-1], codes[0]
        assert more != other
        right = period(other)
        period(more)
        with holding(browser, "_offset="):
            click(browser, "#news-more-conv")
            held(browser)
            click(browser, f"[data-period={json.dumps(other)}]")
            browser.wait(f"document.querySelector('[data-period={json.dumps(other)}].on')")
            release(browser)
            assert browser.run(rows) == right


def test_ties_show_the_last_choice_when_an_older_one_answers_late(app):
    browser, _, _ = app
    key = _circle(browser)
    show(browser, "#/ties", "document.querySelector('#ties-canvas')")
    with holding(browser, f"/api/ties?circle={key}"):
        browser.run(f"location.hash = '#/ties?c={key}'")
        held(browser)
        show(browser, "#/ties", "document.querySelector('#ties-n')")
        release(browser)
        assert browser.run("!!document.querySelector('#ties-n')"), "the circle asked for before took the screen"
        assert browser.run("document.querySelector('#ties-what').value") == ""
