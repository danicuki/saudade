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


@pytest.mark.parametrize("which", ["people", "circle", "list", "map", "ties", "person"])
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


def _a_list(browser, name):
    """A list with suggestions to answer: words that the demo's conversations use."""
    made = api(browser, "/api/lists", {"name": name, "words": "viagem, vôlei, projeto"})
    for _ in range(40):
        got = api(browser, f"/api/lists/{made['id']}/suggestions")
        if len(got["items"]) >= 4:
            return made["id"], [x["uid"] for x in got["items"]]
        time.sleep(0.25)
    raise AssertionError("the demo should suggest people for this list")


MEMBERS = "[...document.querySelectorAll('.members li')].map((li) => li.dataset.uid)"
SUGGESTED = "[...document.querySelectorAll('.suggest > li')].map((li) => li.dataset.uid)"


def test_two_quick_answers_on_a_list_both_stay_in_it(app):
    browser, _, _ = app
    lid, uids = _a_list(browser, "Turma do rio")
    show(browser, f"#/lists/{lid}", "document.querySelectorAll('.suggest > li').length >= 4")
    with holding(browser, f"/api/lists/{lid}", exactly=True):   # the list read again after the first yes
        click(browser, f"[data-yes={json.dumps(uids[0])}]")
        held(browser)
        click(browser, f"[data-yes={json.dumps(uids[1])}]")
        browser.wait(f"{MEMBERS}.length === 2")
        time.sleep(0.4)
        release(browser)
        assert set(browser.run(MEMBERS)) == set(uids[:2])


def test_an_answered_suggestion_does_not_come_back_with_a_late_answer(app):
    browser, _, _ = app
    lid, uids = _a_list(browser, "Turma da serra")
    show(browser, f"#/lists/{lid}", "document.querySelectorAll('.suggest > li').length >= 4")
    with holding(browser, f"/api/lists/{lid}/suggestions"):
        # Changing the words asks for the suggestions again; while they come, one is answered.
        click(browser, "#list-edit")
        browser.wait("document.querySelector('#list-form')")
        browser.run("document.querySelector('#list-form').requestSubmit()")
        held(browser)
        click(browser, f"[data-no={json.dumps(uids[0])}]")
        browser.wait("document.querySelector('#toast.show')?.textContent.includes('não está na lista')")
        release(browser)
        browser.wait(f"{SUGGESTED}.length >= 3")
        assert uids[0] not in browser.run(SUGGESTED)


def test_a_name_being_typed_to_add_survives_what_arrives_meanwhile(app):
    browser, _, _ = app
    lid, uids = _a_list(browser, "Turma do parque")
    show(browser, f"#/lists/{lid}", "document.querySelectorAll('.suggest > li').length >= 4")
    with holding(browser, f"/api/lists/{lid}", exactly=True):
        click(browser, f"[data-yes={json.dumps(uids[0])}]")
        held(browser)
        type_in(browser, "#add-q", "a")
        browser.run("window.__field = document.querySelector('#add-q')")
        release(browser)   # the list arrives while a name is being typed
        assert browser.run("document.querySelector('#add-q').value") == "a"
        assert browser.run("document.activeElement?.id") == "add-q"
        browser.wait("document.querySelector('#add-results [data-add]')")
        assert browser.run("document.querySelector('#add-q') === window.__field"), "the field itself was replaced"


def test_adding_by_name_shows_the_last_search_and_clears_it_after_the_choice(app):
    browser, _, _ = app
    made = api(browser, "/api/lists", {"name": "Grupo do violão"})
    names = [r["name"] for r in api(browser, "/api/people?size=40&circle=ranking")["rows"] if r["name"]]
    first, second = names[0], next(n for n in names if n.split()[0] != names[0].split()[0])
    show(browser, f"#/lists/{made['id']}", "document.querySelector('#add-q')")
    with holding(browser, "/api/people?q="):
        type_in(browser, "#add-q", first)
        held(browser)
        type_in(browser, "#add-q", second)
        browser.wait(f"document.querySelector('#add-results .name')?.textContent === {json.dumps(second)}")
        release(browser)
        assert text(browser, "#add-results .name") == second
    click(browser, "#add-results [data-add]")
    browser.wait(f"{MEMBERS}.length === 1 && !document.querySelector('#add-results li')")
    assert browser.run("document.querySelector('#add-q').value") == ""
    # A search that failed says so, and nothing breaks.
    errors(browser)
    with holding(browser, "/api/people?q=", status=500):
        type_in(browser, "#add-q", first)
        held(browser)
        release(browser)
        browser.wait("document.querySelector('#toast.show')?.textContent.includes('falhou de propósito')")
    assert errors(browser) == []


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


# ---------------------------------------------------------------- Review

def _press(browser, key, on="document.body"):
    browser.run(f"({on}).dispatchEvent(new KeyboardEvent('keydown', {{ key: {json.dumps(key)}, bubbles: true, cancelable: true }}))")


PAIR = "document.querySelector('#view [data-same]')"


def test_the_keys_decide_nothing_while_the_pairs_are_being_read_again(app):
    browser, _, _ = app
    show(browser, "#/review/duplicates?mode=namesakes", "document.querySelector('[data-hom-save]')")
    first = api(browser, "/api/review/homonyms?limit=1")["items"][0]
    click(browser, "[data-hom-split]")
    click(browser, "[data-hom-save]")   # the pairs read before no longer hold: they are asked again
    browser.wait("document.querySelector('#toast.show')?.textContent.includes('Pilhas gravadas')")
    with holding(browser, "/api/review/matches?"):
        click(browser, "[data-mode=pares]")
        held(browser)
        before = api(browser, "/api/review/counts")["matches"]
        _press(browser, "s")
        time.sleep(0.4)
        assert api(browser, "/api/review/counts")["matches"] == before, f"a pair nobody saw was decided ({first['name']})"
        release(browser)
        browser.wait(PAIR)


def test_two_quick_ways_of_reviewing_never_show_an_empty_list_of_the_second(app):
    browser, _, _ = app
    show(browser, "#/review/roles", "document.querySelector('.tabs')")
    show(browser, "#/review/duplicates", f"{PAIR} && document.querySelector('[data-mode=lote]')")
    with holding(browser, "/api/review/likely"), holding_other(browser, "/api/review/homonyms"):
        # The buttons go away while a list is read; the second click comes before that.
        browser.run("""(() => { const [a, b] = ['homonimos', 'lote'].map((m) => document.querySelector(`[data-mode=${m}]`));
            const body = a.closest('#body'); a.click(); body.append(b); b.click(); })()""")
        browser.wait("window.__held.length >= 1 && window.__otherHeld.length >= 1")
        browser.run("window.__otherHeld.splice(0).forEach((go) => go())")
        time.sleep(0.3)
        assert "Nenhum par em que o sistema" not in text(browser, "#body")
        release(browser)
        browser.wait("document.querySelector('.likely-list')")


@contextlib.contextmanager
def holding_other(browser, part):
    """`holding` for a second address, in its own queue."""
    browser.run(f"""(() => {{ const real = window.fetch; window.__beforeOther = real; window.__otherHeld = []; let left = 1;
        window.fetch = async (url, init) => {{
            if (!String(url).includes({json.dumps(part)}) || left-- <= 0) return real(url, init);
            const answer = await real(url, init);
            await new Promise((go) => window.__otherHeld.push(go));
            return answer;
        }}; }})()""")
    try:
        yield
    finally:
        browser.run("window.__otherHeld.splice(0).forEach((go) => go()); window.fetch = window.__beforeOther")


def test_a_decision_saved_after_changing_tab_counts_on_its_own_tab_and_the_menu_keeps_the_roles(app):
    browser, _, _ = app
    show(browser, "#/review/roles", "document.querySelector('.role-card')")
    shown = text(browser, ".tabs a.active .count")
    show(browser, "#/review/duplicates", PAIR)
    counts = api(browser, "/api/review/counts")
    assert counts["roles"] > 0
    # What the menu is told (it writes "99+" from a hundred on).
    browser.run("window.__menu = null; window.addEventListener('badge', (e) => { window.__menu = e.detail.n; })")
    with holding(browser, "/api/review/matches/"):
        click(browser, "#view [data-same='0']")
        held(browser)
        show(browser, "#/review/roles", "document.querySelector('.role-card')")
        browser.run("window.__menu = null")
        release(browser)
        assert text(browser, ".tabs a.active .count") == shown
    left = api(browser, "/api/review/counts")
    assert left["matches"] < counts["matches"]
    assert browser.run("window.__menu") == left["matches"] + left["roles"]


def test_the_keys_of_a_screen_rest_while_the_comment_form_is_open(app):
    browser, _, _ = app
    show(browser, "#/review/duplicates", PAIR)
    before = api(browser, "/api/review/counts")["matches"]
    click(browser, "#comment-open")
    browser.wait("document.querySelector('#comment[open]')")
    _press(browser, "d", "document.querySelector('#comment button[value=cancel]')")
    time.sleep(0.4)
    click(browser, "#comment button[value=cancel]")
    assert api(browser, "/api/review/counts")["matches"] == before


def test_review_asks_for_its_counts_together_and_for_the_relations_once(app):
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("performance.clearResourceTimings()")
    with holding(browser, "/api/review/counts"):
        browser.run("location.hash = '#/review/relations'")
        held(browser)
        # Asked while the counts are still on their way, not after them.
        browser.run("window.__relations = performance.getEntriesByType('resource').filter((r) => r.name.includes('/api/review/relations')).length")
        time.sleep(0.3)
        release(browser)
        browser.wait("document.querySelector('#deduce')")
    asked = browser.run("performance.getEntriesByType('resource').filter((r) => r.name.includes('/api/review/relations')).map((r) => r.name)")
    assert browser.run("window.__relations") == 1
    assert len(asked) == 1, asked


# ---------------------------------------------------------------- work going on after leaving

@contextlib.contextmanager
def long_job():
    """A job that never ends, known to the server."""
    from contacts.web import server

    job = {"id": "e" * 12, "label": "trabalho longo teste", "detail": "Etapa 1/2…", "status": "running", "done": 0,
           "total": 2, "started": time.time(), "finished": None, "error": None, "result": None, "poll": None, "meta": {}}
    server.JOBS.items[job["id"]] = job
    try:
        yield job["id"]
    finally:
        server.JOBS.items.pop(job["id"], None)


def _asked_about(browser, job):
    return browser.run(f"performance.getEntriesByType('resource').filter((r) => r.name.includes('/api/jobs/{job}')).length")


def test_a_campaign_left_while_a_job_runs_stops_asking_about_it(app):
    browser, _, _ = app
    cid = api(browser, "/api/campaigns")["items"][0]["id"]
    with long_job() as job:
        browser.run("performance.clearResourceTimings()")
        show(browser, f"#/outreach/{cid}?job={job}", "document.querySelector('#job .jobbar')")
        show(browser, "#/people", "document.querySelector('#q')")
        time.sleep(1.8)   # one question may already be on its way
        before = _asked_about(browser, job)
        assert before >= 1
        time.sleep(2)
        assert _asked_about(browser, job) == before


def test_a_person_found_late_does_not_replace_the_last_search_of_a_campaign(app):
    browser, _, _ = app
    cid = api(browser, "/api/campaigns")["items"][0]["id"]
    a, b = [p["name"] for p in api(browser, "/api/people?size=2&circle=ranking")["rows"]]
    show(browser, f"#/outreach/{cid}", "document.querySelector('#include-q')")
    with holding(browser, "/api/people?"):
        type_in(browser, "#include-q", a)
        held(browser)
        type_in(browser, "#include-q", b)
        browser.wait(f"document.querySelector('#include-found').textContent.includes({json.dumps(b)})")
        release(browser)
        assert b in text(browser, "#include-found")


def test_a_campaign_says_when_an_answer_failed(app):
    browser, _, _ = app
    cid = api(browser, "/api/campaigns")["items"][0]["id"]
    inside = {p["uid"] for p in api(browser, f"/api/campaigns/{cid}")["people"]}
    other = next(p for p in api(browser, "/api/people?size=100&circle=ranking")["rows"] if p["uid"] not in inside and not p.get("dnc"))
    show(browser, f"#/outreach/{cid}", "document.querySelector('#include-q')")
    type_in(browser, "#include-q", other["name"])
    browser.wait(f"document.querySelector('[data-include=\"{other['uid']}\"]')")
    errors(browser)
    with holding(browser, f"/api/campaigns/{cid}", status=500, exactly=True):
        click(browser, f"[data-include=\"{other['uid']}\"]")
        held(browser)
        release(browser)
        browser.wait("document.querySelector('#toast.bad')?.textContent.includes('falhou de propósito')")
    assert errors(browser) == []


def test_the_menu_of_lists_opens_once_and_never_on_another_screen(app):
    browser, _, _ = app
    menus = "document.querySelectorAll('.role-popover').length"
    api(browser, "/api/lists", {"name": "Banda do coreto"})
    for leave in (False, True):
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, "#/people", "document.querySelector('input.row-check')")
        click(browser, "input.row-check")
        browser.wait("document.querySelector('[data-batch-list]')")
        with holding(browser, "/api/lists", exactly=True):
            click(browser, "[data-batch-list]")
            held(browser)
            if leave:
                show(browser, "#/outreach", "document.querySelector('.camp-list, .empty')")
            else:
                click(browser, "[data-batch-list]")
                browser.wait(f"{menus} === 1")
            release(browser)
            assert browser.run(menus) == (0 if leave else 1)
        browser.run("document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        assert browser.run(menus) == 0


# ---------------------------------------------------------------- Messages

def _messages(browser, query=""):
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, f"#/messages{query}", "document.querySelector('.msg-thr-item') && document.querySelector('#msg-stream [data-msg-id]')")


def test_a_conversation_that_opens_late_does_not_come_back_over_an_empty_search(app):
    browser, _, _ = app
    _messages(browser)
    other = browser.run("[...document.querySelectorAll('.msg-thr-item:not(.active)')][0].dataset.openThread")
    with holding(browser, "/api/messages/thread?"):
        click(browser, f"[data-open-thread={json.dumps(other)}]")
        held(browser)
        type_in(browser, "#msg-q", "zzqqxxw")
        browser.wait("!document.querySelector('.msg-thr-item')")
        release(browser)
        assert browser.run("document.querySelectorAll('#msg-reader-pane [data-msg-id]').length") == 0


@pytest.mark.parametrize("field", ["#msg-q", "#msg-person-q", "#msg-de"])
def test_what_is_being_typed_in_messages_survives_the_answer_that_arrives(app, field):
    browser, _, _ = app
    _messages(browser)
    with holding(browser, "/api/messages/threads?"):
        click(browser, "[data-dir]:not(.on)")
        held(browser)
        # The space at the end is the one before the next word.
        browser.run(f"""(() => {{ const i = document.querySelector({json.dumps(field)}); i.focus(); i.value = '20 '; i.setSelectionRange(2, 2); }})()""")
        release(browser)
        now = browser.run(f"(() => {{ const i = document.querySelector({json.dumps(field)}); return [document.activeElement === i, i.value, i.selectionStart]; }})()")
        assert now == [True, "20 ", 2]


def test_people_found_by_name_stay_when_the_conversations_arrive(app):
    browser, _, _ = app
    name = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["name"].split()[0]
    _messages(browser)
    with holding(browser, "/api/messages/threads?"):
        click(browser, "[data-dir]:not(.on)")
        held(browser)
        type_in(browser, "#msg-person-q", name)
        browser.wait("document.querySelector('[data-pick-person]')")
        release(browser)
        assert browser.run("!!document.querySelector('[data-pick-person]')")


def test_opening_a_conversation_with_the_keyboard_keeps_the_place_in_the_list(app):
    browser, _, _ = app
    _messages(browser)
    row = "[...document.querySelectorAll('.msg-thr-item:not(.active)')][0]"
    tid = browser.run(f"(() => {{ const r = {row}; r.focus(); return r.dataset.openThread; }})()")
    _press(browser, "Enter", on="document.activeElement")
    browser.wait(f"document.querySelector('.msg-thr-item.active')?.dataset.openThread === {json.dumps(tid)} && document.querySelector('#msg-stream [data-msg-id]')")
    assert browser.run("document.activeElement.dataset.openThread") == tid


def test_show_everything_in_an_email_does_not_move_the_conversation(app):
    browser, _, _ = app
    long = """(a) => ({ ...a, messages: a.messages.map((m) => ({ ...m, text: 'Uma linha inventada.\\n'.repeat(1000) })) })"""
    show(browser, "#/", "document.querySelector('#view .page')")
    with answering(browser, "/api/messages/thread", long):
        _messages(browser, "?source=email")
        browser.wait("document.querySelectorAll('[data-expand-msg]').length")
        where = browser.run("""(() => { const s = document.querySelector('#msg-stream');
            const b = [...s.querySelectorAll('[data-expand-msg]')].at(-1); b.scrollIntoView({ block: 'center' });
            const at = s.scrollTop; b.click(); return [at, document.querySelector('#msg-stream').scrollTop]; })()""")
        assert where[0] > 50 and abs(where[1] - where[0]) <= 2, where


@pytest.mark.parametrize("hash_, control, now", [
    ("#/people", "#saved-views button:not(.on)", "document.activeElement.classList.contains('on')"),
    ("#/people", "#circle-chips button:not(.on)", "document.activeElement.classList.contains('on')"),
    ("#/people?circle=ranking", "th [data-sort=name]", "document.activeElement.dataset.sort === 'name'"),
    ("#/people?circle=ranking", "#pager #next", "document.activeElement.id === 'next'"),
    ("#/companies", "th [data-sort=name]", "document.activeElement.dataset.sort === 'name'"),
    ("#/places", "#places-circle-chips button:not(.on)", "document.activeElement.classList.contains('on')"),
])
def test_a_button_pressed_with_the_keyboard_keeps_the_focus_when_its_list_is_drawn_again(app, hash_, control, now):
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, hash_, f"document.querySelector({json.dumps(control)}) && document.querySelector('#table table, .places-ul')")
    time.sleep(0.2)   # the screen has the focus once it is all there
    browser.run(f"(() => {{ const b = document.querySelector({json.dumps(control)}); b.focus(); window.__pressed = b; b.click(); }})()")
    browser.wait("!window.__pressed.isConnected")
    time.sleep(0.3)
    assert browser.run(now), browser.run("document.activeElement.outerHTML.slice(0, 200)")


@pytest.mark.parametrize("hash_, part, field", [
    ("#/people", "/api/people?", "#q"), ("#/companies", "/api/companies?", "#q"), ("#/messages", "/api/messages/threads?", "#msg-q")])
def test_typing_before_the_screen_has_finished_loading_keeps_the_cursor_there(app, hash_, part, field):
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    with holding(browser, part):
        browser.run(f"location.hash = {json.dumps(hash_)}")
        held(browser)
        browser.wait(f"document.querySelector({json.dumps(field)})")
        browser.run(f"""(() => {{ const i = document.querySelector({json.dumps(field)}); i.focus();
            i.dispatchEvent(new PointerEvent('pointerdown', {{ bubbles: true }})); }})()""")
        release(browser)
        time.sleep(0.3)
        assert browser.run("document.activeElement.id") == field[1:]


# ---------------------------------------------------------------- picking rows (People and a circle share it)

@pytest.mark.parametrize("where", ["people", "circle"])
def test_rows_are_picked_the_same_way_on_people_and_in_a_circle(app, where):
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    if where == "people":
        show(browser, "#/people?circle=ranking", "document.querySelectorAll('input.row-check').length > 5")
        every, bar = "#check-all", "#batch-wrap"
    else:
        show(browser, f"#/circles/{_circle(browser)}", "document.querySelectorAll('input.row-check').length > 3")
        every, bar = "#circle-check-all", "#circle-batch-wrap"
    uids = browser.run("[...document.querySelectorAll('input.row-check')].map((b) => b.dataset.check)")
    picked = "[...document.querySelectorAll('input.row-check:checked')].map((b) => b.dataset.check)"

    def shift_row(uid):
        browser.run(f"document.querySelector('tr[data-uid=\"{uid}\"]').dispatchEvent(new MouseEvent('click', {{ bubbles: true, cancelable: true, shiftKey: true }}))")

    click(browser, every)
    assert browser.run(picked) == uids
    click(browser, every)
    assert browser.run(picked) == [] and not text(browser, f"{bar} .batch-bar")
    click(browser, f"input.row-check[data-check='{uids[2]}']")
    shift_row(uids[0])
    assert browser.run(picked) == uids[:3] and browser.run(f"document.querySelector('{every}').indeterminate")
    click(browser, f"{bar} [data-batch-clear]")
    assert browser.run(picked) == []
    # A cell of the checkbox counts as the checkbox; Escape lets go of everything.
    click(browser, f"tr[data-uid='{uids[1]}'] td.col-check")
    assert browser.run(picked) == [uids[1]]
    _press(browser, "Escape")
    assert browser.run(picked) == []
    # The bar does one action for the ones picked, and "Desfazer" takes it back.
    role = api(browser, f"/api/person/{uids[3]}")["roles"]
    click(browser, f"input.row-check[data-check='{uids[3]}']")
    click(browser, f"{bar} [data-batch-role]")
    click(browser, ".role-popover [data-pick-role=vizinho]" if browser.run("!!document.querySelector('.role-popover [data-pick-role=vizinho]')")
          else ".role-popover [data-pick-role]")
    browser.wait("document.querySelector('#toast.show button')")
    assert browser.run(picked) == []
    click(browser, "#toast button")
    browser.wait("document.querySelector('#toast').textContent.includes('Desfeito')")
    assert [r["tag"] for r in api(browser, f"/api/person/{uids[3]}")["roles"]] == [r["tag"] for r in role]


def test_a_range_starts_at_the_person_clicked_even_after_someone_left_the_list(app):
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/people?circle=ranking", "document.querySelectorAll('input.row-check').length > 8")
    uids = browser.run("[...document.querySelectorAll('input.row-check')].map((b) => b.dataset.check)")
    click(browser, f"input.row-check[data-check='{uids[5]}']")
    # Someone above leaves the list (said in the side panel: not a person).
    browser.run(f"window.dispatchEvent(new CustomEvent('person-changed', {{ detail: {{ uid: '{uids[1]}', kind: 'organizacao' }} }}))")
    browser.run(f"document.querySelector('input.row-check[data-check=\"{uids[3]}\"]').dispatchEvent(new MouseEvent('click', {{ bubbles: true, shiftKey: true }}))")
    assert browser.run("[...document.querySelectorAll('input.row-check:checked')].map((b) => b.dataset.check)") == uids[3:6]
