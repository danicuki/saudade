"""The web interface in a real (headless) Chromium, on an invented database: what only the
page itself can get wrong. Skipped where there is no Chromium.

- the owner's unsaved note survives role clicks, saving roles and the toggles;
- a match decision is one decision: a second key press while saving does nothing, and the
  next pair is not skipped; "S" and "D" work with Shift or Caps Lock;
- each side of a pair shows its groups and latest messages once loaded, takes no focus,
  and the next pair's are asked ahead, once;
- confirming a role card with a model role left at "não" removes that role;
- a weak merge can be split from the dossier;
- without the key the page says how to get in; every screen renders without errors;
- the language switch in the footer changes the navigation and the footer at once, with no
  reload, and the choice holds after a reload and on the page without its key; the screen drawn
  again keeps the answer on Ask and whatever the owner typed and has not saved;
- on a campaign, a draft typed and then a filter pressed at once keeps the typed text (on
  screen, in the send link and on the server); someone who may no longer be contacted has
  nothing to send;
- Circles and Ties still empty: "Calcular agora" picks up a rebuild already running (coming
  back to the screen, or started elsewhere), waits for another job, redraws when it ends and
  says when the circles were not computed; a module that does not load asks for a restart;
- Ties: the graph draws, a person found by name opens their ties with the owner placed among
  them, a second person shows how the two are tied, and another address reloads the screen.
- Ask: a list question shows the table; "who is the most..." shows the person, bold and
  linked, with no table; what nobody could use ("Não usei") is said apart, as a warning.
- Rewind: the cover (the date in earlier years with a line of words, who writes around this
  date, the people of each era) and one year (numbers, people, arrivals, reunions, missed, the
  day grid); travelling by the strip, the keyboard, the arrows and the select never remounts;
  a row opens Messages at its moment; What's new ends with a quiet "on this day" card.
"""

import contextlib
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
    demo.generate(tmp_path_factory.mktemp("browser") / "demo.db", n_people=160, quiet=True)
    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    browser = cdp.Browser(1280, 900)
    browser.go(f"{base}/?t={srv.key}")   # the address the terminal shows: the key becomes a cookie
    browser.wait("document.querySelector('#view .page')")
    # Home's "who to reconnect with" arrives after the page; its first run fills the dossier's
    # interaction cache, so let it land before a test writes to the database directly.
    browser.wait("!document.querySelector('#home-reconnect-slot')")
    try:
        yield browser, base, srv.key
    finally:
        browser.close()
        srv.shutdown()
        srv.server_close()
        db.DB, paths.DB = keep


def api(browser, path, body=None):
    """A request from inside the page (with its cookie), as the views make them."""
    init = "{}" if body is None else json.dumps({"method": "POST", "headers": {"Content-Type": "application/json"},
                                                 "body": json.dumps(body)})
    return browser.run(f"fetch({json.dumps(path)}, {init}).then(r => r.json())")


def show(browser, hash_, ready):
    browser.run(f"location.hash = {json.dumps(hash_)}")
    browser.wait(f"!document.querySelector('#view .loading') && ({ready})")


def click(browser, selector):
    browser.run(f"document.querySelector({json.dumps(selector)}).click()")


# Rewind is one view for the cover and for every year: its body says which one it shows.
REWIND_READY = {
    "#/rewind": "document.querySelector('#rewind-body')?.dataset.year === ''",
    "#/rewind?year=2015": "document.querySelector('#rewind-body')?.dataset.year === '2015' && document.querySelector('#rewind-grid svg')",
}


def test_addresses_are_in_english_and_the_old_ones_still_open(app):
    browser, _, _ = app
    uid = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
    show(browser, "#/people?circle=close&dir=asc", "document.querySelector('[data-circle=\"proximos\"].on')")
    old_and_new = {
        "#/revisar/qualidade": "#/review/quality",
        "#/revisar/duplicatas?modo=lote": "#/review/duplicates?mode=batch",
        "#/pessoas?circle=proximos&role=sem_papel": "#/people?circle=close&role=none",
        f"#/pessoa/{uid}": f"#/p/{uid}",
        f"#/mensagens?fonte=icq&pessoa={uid}&de=2003&ate=2004&dir=enviadas&grupos=so&conversa=chat:1":
            f"#/messages?source=icq&person={uid}&from=2003&to=2004&dir=sent&groups=only&thread=chat%3A1",
        "#/novidades?periodo=7d": "#/news?period=7d",
        "#/divulgar/nova?tipo=reconectar": "#/outreach/new?kind=reconnect",
        "#/preferencias": "#/preferences",
    }
    module = "import('/static/links.js')"
    for old, new in old_and_new.items():
        assert browser.run(f"{module}.then(m => m.currentLink({json.dumps(old)}))") == new
        assert browser.run(f"{module}.then(m => m.currentLink({json.dumps(new)}))") == new   # today's address is left alone
    # Followed for real: the address changes in place, and the screen reads the filter it carried.
    for old, new, ready in (
        ("#/revisar/qualidade", "#/review/quality", "document.querySelector('.tabs a.active[href=\"#/review/quality\"]')"),
        ("#/pessoas?circle=passado", "#/people?circle=past", "document.querySelector('[data-circle=\"passado\"].on')"),
        ("#/divulgar/nova?tipo=reconectar", "#/outreach/new?kind=reconnect", "document.querySelector('select[name=kind]')?.value === 'reconectar'"),
    ):
        steps = browser.run("history.length")
        show(browser, old, ready)
        assert browser.run("location.hash") == new
        assert browser.run("history.length") <= steps + 1


def test_every_screen_renders(app):
    browser, _, _ = app
    uid = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
    for hash_ in ("#/", "#/news", "#/people", f"#/p/{uid}", "#/messages", "#/map", "#/places", "#/review/duplicates", "#/review/roles",
                  "#/review/merged", "#/outreach", "#/sources", "#/preferences", "#/people?q=%2B55", "#/ties", "#/lists",
                  "#/rewind", "#/rewind?year=2015"):
        show(browser, hash_, REWIND_READY.get(hash_, "document.querySelector('#view .page, #view .empty')"))
        assert not browser.run("!!document.querySelector('.error-box')"), hash_
    assert browser.run("window.__errors") == []


def test_unsaved_note_survives_role_clicks_saves_and_toggles(app):
    browser, _, _ = app
    rows = api(browser, "/api/people?size=60&circle=ranking")["rows"]
    uid = next(r["uid"] for r in rows if not r["not_person"] and all(x["source"] == "model" for x in r["roles"]))
    saved = (api(browser, f"/api/person/{uid}")["web"]["owner_said"] or {}).get("note") or ""
    show(browser, f"#/p/{uid}", "document.querySelector('#note')")
    typed = "NOTA AINDA NÃO SALVA"
    browser.run(f"(() => {{ const n = document.querySelector('#note'); n.value = {json.dumps(typed)};"
                " n.dispatchEvent(new Event('input', { bubbles: true })); })()")

    if not browser.run('!!document.querySelector(\'.seg[data-role="amigo"]\')'):
        click(browser, "#other-role-toggle")
        browser.wait('!document.querySelector("#other-role-palette").hidden')
        click(browser, '[data-add-role="amigo"]')
    else:
        click(browser, '.seg[data-role="amigo"] button[data-v="atual"]')   # redraws the card
    assert browser.run("document.querySelector('#note').value") == typed
    click(browser, '.seg[data-role="amigo"] button[data-v="passado"]')   # toggle also keeps unsaved note
    assert browser.run("document.querySelector('#note').value") == typed
    click(browser, '.seg[data-role="amigo"] button[data-v="atual"]')
    assert browser.run("document.querySelector('#note').value") == typed
    assert browser.run("!document.querySelector('#save-roles').disabled")

    click(browser, "#save-roles")   # saves the roles and re-renders the whole page
    browser.wait("document.querySelector('#reset-roles')")
    assert browser.run("document.querySelector('#note').value") == typed
    assert any(r["tag"] == "amigo" and r["source"] == "owner" for r in api(browser, f"/api/person/{uid}")["roles"])

    dnc = api(browser, f"/api/person/{uid}")["web"]["dnc"]
    click(browser, "#dnc")
    browser.wait(f"document.querySelector('#dnc') && document.querySelector('#dnc').classList.contains('on') === {json.dumps(not dnc)}")
    assert browser.run("document.querySelector('#note').value") == typed
    click(browser, "#dnc")   # back as it was
    browser.wait(f"document.querySelector('#dnc') && document.querySelector('#dnc').classList.contains('on') === {json.dumps(dnc)}")

    other, person = ".owner-actions [data-kind='outro']", ".owner-actions [data-kind='pessoa']"
    click(browser, other)
    browser.wait(f"document.querySelector(\"{other}\") && document.querySelector(\"{other}\").classList.contains('on')")
    assert browser.run("document.querySelector('#note').value") == typed
    click(browser, person)
    browser.wait(f"document.querySelector(\"{person}\") && document.querySelector(\"{person}\").classList.contains('on')")

    assert (api(browser, f"/api/person/{uid}")["web"]["owner_said"] or {}).get("note", "") == saved  # nothing saved by itself
    click(browser, "#save-note")
    browser.wait(f"fetch('/api/person/{uid}').then(r => r.json()).then(d => d.web.owner_said.note === {json.dumps(typed)})")
    show(browser, "#/people", "document.querySelector('#q')")
    show(browser, f"#/p/{uid}", "document.querySelector('#note')")
    assert browser.run("document.querySelector('#note').value") == typed


def test_match_review_takes_one_decision_at_a_time(app):
    from contacts import db

    browser, _, _ = app
    queue = api(browser, "/api/review/matches?limit=40")["items"]
    assert len(queue) >= 3
    show(browser, "#/review/duplicates", "document.querySelector('[data-same]')")
    assert browser.run("document.querySelector('#body p.muted').textContent").startswith("Par 1 ")
    # Two keys before the first decision is saved: only the first counts, and pair 2 is shown, not skipped.
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', {key: 's'}));"
                "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'd'}));")
    browser.wait("document.querySelector('#body p.muted') && document.querySelector('#body p.muted').textContent.startsWith('Par 2 ')")
    con = db.connect()
    status = lambda cid: con.execute("SELECT status FROM match_candidates WHERE id = ?", (cid,)).fetchone()[0]  # noqa: E731
    assert status(queue[0]["id"]) == "confirmed" and status(queue[1]["id"]) == "pending"
    # Shift or Caps Lock: "D" works as "d".
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'D', shiftKey: true}))")
    browser.wait("document.querySelector('#body p.muted') && document.querySelector('#body p.muted').textContent.startsWith('Par 3 ')")
    assert status(queue[1]["id"]) == "rejected" and status(queue[2]["id"]) == "pending"
    con.close()


def test_each_side_of_a_pair_shows_its_groups_and_messages_once_loaded(app):
    browser, _, _ = app
    queue = api(browser, "/api/review/matches?limit=40")["items"]
    show(browser, "#/", "document.querySelector('#view .page')")   # the screen afresh, from pair 1
    show(browser, "#/review/duplicates", "document.querySelector('[data-same]')")
    sides = "document.querySelectorAll('.side-card .glance')"
    browser.wait(f"{sides}.length === 2 && [...{sides}].every((g) => !g.textContent.includes('carregando'))")
    for n in range(2):
        assert browser.run(f"{sides}[{n}].querySelectorAll('.glance-groups li').length") <= 8
        assert browser.run(f"{sides}[{n}].querySelectorAll('.msgs li').length") <= 5
    # Context shows email subjects / Gmail links where emails exist, and never steals keyboard focus.
    assert browser.run("document.querySelector('.session-progress').textContent.includes('decididos hoje')")
    assert browser.run("document.querySelector('.shortcut-legend').textContent.includes('Atalhos:')")
    assert browser.run(f"[...{sides}].every((g) => !g.querySelector('button, input, a:not(.gmail-link)'))")
    assert browser.run(f"[...document.querySelectorAll('.side-card .glance a.gmail-link')].every((a) => a.tabIndex === -1 && a.href.startsWith('https://mail.google.com/mail/'))")
    assert browser.run("document.querySelector('#apply-decisions').textContent").startswith("Aplicar minhas decisões agora")
    # The next pair is asked ahead, and once only: skipping shows it without asking again.
    nxt = queue[1]
    asked = ("performance.getEntriesByType('resource').filter((e) => e.name.includes('/api/person/{uid}/preview')).length")
    browser.wait(" && ".join(asked.format(uid=u) + " === 1" for u in {nxt["a"]["uid"], nxt["b"]["uid"]}))
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight'}))")
    browser.wait(f"document.querySelector('#body p.muted').textContent.startsWith('Par 2 ') && {sides}.length === 2"
                 f" && [...{sides}].every((g) => !g.textContent.includes('carregando'))")
    assert all(browser.run(asked.format(uid=u)) == 1 for u in (nxt["a"]["uid"], nxt["b"]["uid"]))
    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_homonym_piles_mode_sorts_and_saves_with_undo(app):
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/review/duplicates", "document.querySelector('[data-mode=\"homonimos\"]')")
    click(browser, '[data-mode="homonimos"]')
    browser.wait("document.querySelectorAll('.hom-card').length >= 3")
    before_text = browser.run("document.querySelector('#body h2').textContent")
    assert "perfis chamados" in before_text
    # Click "Todos são a mesma pessoa" and check button summary reflects "1 pessoa", then save & undo.
    click(browser, "[data-hom-all]")
    browser.wait("document.querySelector('[data-hom-save]').textContent.includes('1 pessoa')")
    click(browser, "[data-hom-save]")
    browser.wait(f"(document.querySelector('#body h2')?.textContent || '') !== {json.dumps(before_text)}"
                 " && document.querySelector('#toast.show button') !== null")
    click(browser, "#toast button")  # Undo brings the group right back
    browser.wait(f"document.querySelector('#body h2') && document.querySelector('#body h2').textContent === {json.dumps(before_text)}")
    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_sure_pairs_are_decided_in_bulk_with_exceptions_and_undo(app):
    from contacts import db

    browser, _, _ = app
    likely = api(browser, "/api/review/likely?limit=30")
    rows = likely["items"]
    assert likely["total"] >= 3
    assert [abs(it["p"] - 0.5) for it in rows] == sorted((abs(it["p"] - 0.5) for it in rows), reverse=True)
    show(browser, "#/", "document.querySelector('#view .page')")
    # The URL opens the mode; every row starts with the system's answer.
    show(browser, "#/review/duplicates?mode=batch", "document.querySelector('.likely-row')")
    assert browser.run("document.querySelectorAll('.likely-row').length") == len(rows)
    assert browser.run("document.querySelector('[data-mode=\"lote\"]').getAttribute('aria-pressed')") == "true"
    for it in rows:
        on = browser.run(f"document.querySelector('[data-likely-id=\"{it['id']}\"][aria-pressed=\"true\"]').dataset.likely")
        assert on == it["start"]
    first, second = rows[0], rows[1]
    flipped = "diff" if first["start"] == "same" else "same"
    # The owner flips one, skips another, and saves the page.
    click(browser, f'[data-likely-id="{first["id"]}"][data-likely="{flipped}"]')
    browser.wait(f"document.querySelector('[data-likely-id=\"{first['id']}\"][data-likely=\"{flipped}\"]').getAttribute('aria-pressed') === 'true'")
    click(browser, f'[data-likely-id="{second["id"]}"][data-likely="skip"]')
    browser.wait("document.querySelector('.likely-row.is-skip')")
    want = {it["id"]: it["start"] for it in rows[2:]}
    want[first["id"]] = flipped
    n_same = sum(1 for v in want.values() if v == "same")
    label = browser.run("document.querySelector('[data-likely-save]').textContent")
    assert f"({n_same} mesma pessoa, {len(want) - n_same} diferentes)" in label
    click(browser, "[data-likely-save]")
    gone = f"!document.querySelector('[data-likely-id=\"{first['id']}\"]')"
    browser.wait(f"document.querySelector('#toast.show button') !== null && document.querySelector('.likely-row, #body .empty') && {gone}")
    con = db.connect()
    status = lambda cid: con.execute("SELECT status FROM match_candidates WHERE id = ?", (cid,)).fetchone()[0]  # noqa: E731
    assert status(second["id"]) == "pending"
    assert all(status(cid) == ("confirmed" if v == "same" else "rejected") for cid, v in want.items())
    # Undo gives every pair of the page its earlier state back.
    click(browser, "#toast button")
    browser.wait(f"document.querySelector('[data-likely-id=\"{first['id']}\"]') && document.querySelectorAll('.likely-row').length === {len(rows)}")
    assert all(status(cid) == "pending" for cid in want)
    con.close()
    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_confirming_a_role_card_drops_the_roles_left_at_no(app):
    browser, _, _ = app
    show(browser, "#/review/roles", "document.querySelector('.role-card')")
    card = browser.run("""(() => {
        const t = document.querySelector('.role-card .rtoggle.st-atual, .role-card .rtoggle.st-passado');
        return t && {uid: t.dataset.uid, role: t.dataset.role, v: t.className.includes('st-atual') ? 'atual' : 'passado'};
    })()""")
    assert card, "a card with a role the model was sure about"
    uid, role = card["uid"], card["role"]
    assert any(r["tag"] == role for r in api(browser, f"/api/person/{uid}")["roles"])
    for _ in range(2 if card["v"] == "atual" else 1):   # now -> past -> no
        click(browser, f'.rtoggle[data-uid="{uid}"][data-role="{role}"]')
    assert browser.run(f"document.querySelector('.rtoggle[data-uid=\"{uid}\"][data-role=\"{role}\"]').classList.contains('st-')")
    click(browser, f'[data-confirm="{uid}"]')
    browser.wait(f"document.querySelector('[data-card=\"{uid}\"].done')")
    d = api(browser, f"/api/person/{uid}")
    assert all(r["tag"] != role for r in d["roles"]) and all(r["source"] == "owner" for r in d["roles"])
    assert uid not in {p["uid"] for p in api(browser, f"/api/people?role={role}&size=500")["rows"]}


def test_a_weak_merge_is_split_from_the_dossier(app, monkeypatch):
    from contacts import db, resolve

    browser, _, _ = app
    con = db.connect()
    uid, ids = None, {}
    for pid, puid in con.execute("SELECT id, uid FROM people WHERE merged_by IN ('name', 'approx') AND is_me = 0"):
        rows = con.execute("SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                           " WHERE pi.person_id = ?", (pid,)).fetchall()
        if len(rows) >= 2:
            uid, ids = puid, {(k, v): i for i, k, v in rows}
            break
    con.close()
    assert uid, "the demo has people joined by name"
    calls = []
    monkeypatch.setattr(resolve, "split", lambda con, person_uid, identity_ids: calls.append((person_uid, list(identity_ids))) or {},
                        raising=False)
    from contacts import cli, story, tags   # the split applies at once: no rebuild, no model here
    rebuilt = []
    monkeypatch.setattr(cli, "main", lambda argv=None: rebuilt.append(argv))
    monkeypatch.setattr(story, "write_stories", lambda **kw: rebuilt.append(("story", kw.get("uids"))))
    monkeypatch.setattr(tags, "tag_people", lambda **kw: rebuilt.append(("tags", kw.get("uids"))))
    show(browser, f"#/p/{uid}", "document.querySelector('[data-split-open]')")
    click(browser, "[data-split-open]")
    browser.wait("document.querySelector('input.pick')")
    assert browser.run("document.querySelector('#split-go').disabled")
    picked = browser.run("""(() => {
        const box = document.querySelector('input.pick');
        box.checked = true;
        box.dispatchEvent(new Event('change', { bubbles: true }));
        return {kind: box.dataset.kind, value: box.dataset.value};
    })()""")
    browser.wait("!document.querySelector('#split-go').disabled")
    click(browser, "#split-go")
    browser.wait("document.querySelector('#split-open')")   # the page came back, out of the picking mode
    assert calls == [(uid, [ids[(picked["kind"], picked["value"])]])]
    browser.wait(f"window.__rebuilt = true")  # let the job finish
    import time; time.sleep(1.0)
    assert ["people"] in rebuilt and ("story", [uid]) in rebuilt


def test_without_the_key_the_page_says_how_to_get_in(app):
    browser, base, key = app
    browser.call("Network.enable")
    browser.call("Network.clearBrowserCookies")
    browser.go(f"{base}/")
    browser.wait("document.querySelector('#view') && document.querySelector('#view').textContent.includes('precisa da chave')")
    assert key not in browser.run("document.documentElement.outerHTML")
    browser.go(f"{base}/?t={key}")
    browser.wait("document.querySelector('#view .page h1')")
    assert browser.run("location.search") == ""   # the key left the address bar


def test_the_language_switch_in_the_footer_changes_the_page_at_once_and_stays(app):
    """English from the footer: the navigation and the footer change at once, with no reload,
    <html lang> follows, the preference keeps it after a reload (the page without its key too);
    then back to Portuguese."""
    browser, base, key = app
    labels = "[...document.querySelectorAll('#nav .label')].map(e => e.textContent)"
    show(browser, "#/people", "document.querySelector('#q')")
    assert browser.run("document.documentElement.lang") == "pt-BR"
    assert browser.run(labels)[:6] == ["Início", "Novidades", "Pessoas", "Mensagens", "Mapa", "Lugares"]
    browser.run("window.__samePage = true")
    click(browser, '.lang-switch [data-lang="en"]')
    browser.wait("document.documentElement.lang === 'en'")
    assert browser.run("window.__samePage") is True   # no reload
    assert browser.run(labels) == ["Home", "What's new", "People", "Messages", "Map", "Places", "Rewind", "Circles", "Lists", "Ties", "Companies", "Review",
                                   "Outreach", "Ask", "Sources", "Preferences"]
    foot = browser.run("document.querySelector('#side-foot').textContent")
    assert "Comment" in foot and "nothing leaves this machine" in foot and "Comentar" not in foot
    assert browser.run("document.querySelector('.lang-switch [data-lang=\"en\"]').getAttribute('aria-pressed')") == "true"
    assert browser.run("document.querySelector('.brand strong').textContent") == "Saudade"
    assert browser.run("document.title") == "People · Saudade" and browser.run("location.hash") == "#/people"
    browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'en')")   # the preference was saved

    browser.run("window.__beforeReload = true; location.reload()")
    browser.wait("!window.__beforeReload && document.querySelector('#view .page') && document.documentElement.lang === 'en'")
    assert browser.run(labels)[0] == "Home"
    # Without the key, the page still says how to get in, in the language chosen last.
    browser.call("Network.enable")
    browser.call("Network.clearBrowserCookies")
    browser.go(f"{base}/")
    browser.wait("document.querySelector('#view').textContent.includes('needs its key')")
    browser.go(f"{base}/?t={key}")
    browser.wait("document.querySelector('#view .page') && document.documentElement.lang === 'en'")

    click(browser, '.lang-switch [data-lang="pt"]')
    browser.wait("document.documentElement.lang === 'pt-BR'")
    assert browser.run(labels)[:5] == ["Início", "Novidades", "Pessoas", "Mensagens", "Mapa"] and browser.run("document.title") == "Saudade"
    assert browser.run("document.querySelector('.brand strong').textContent") == "Saudade"
    assert "Comentar" in browser.run("document.querySelector('#side-foot').textContent")
    browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
    assert browser.run("window.__errors") == []


def test_a_change_of_language_keeps_what_is_typed_and_the_answer_on_screen(app):
    """The screen is drawn again in the new language, and nothing the owner had there is lost:
    the answer on Ask (not asked again, its buttons still working), a question being
    written, a box unticked, and preferences not yet saved (still counted as unsaved)."""
    browser, _, _ = app
    lang = lambda code, tag: (click(browser, f'.lang-switch [data-lang="{code}"]'),  # noqa: E731
                              browser.wait(f"document.documentElement.lang === '{tag}'"))
    q = "lista os emails das 100 pessoas que eu mandei e recebi mais de 1 mensagem. Um email por linha"
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/ask?q=" + q.replace(" ", "%20") + "&go=1", "document.querySelector('#ask-q')")
    browser.wait("document.querySelector('#ask-out .answer')", timeout=60)
    rows = browser.run("document.querySelectorAll('#ask-people tbody tr').length")
    typed = "UMA PERGUNTA AINDA NÃO FEITA"
    browser.run(f"(() => {{ const q = document.querySelector('#ask-q'); q.value = {json.dumps(typed)};"
                " q.dispatchEvent(new Event('input', { bubbles: true })); document.querySelector('#ask-groups').click(); })()")
    browser.run("""window.__asked = 0; window.__fetch = window.fetch;
        window.fetch = (u, o) => { if (String(u).includes('/api/memory/ask')) window.__asked++; return window.__fetch(u, o); }""")
    try:
        lang("en", "en")
        browser.wait(f"document.querySelector('#ask-q') && document.querySelector('#ask-q').value === {json.dumps(typed)}")
        assert browser.run("document.querySelectorAll('#ask-people tbody tr').length") == rows > 0
        assert browser.run("document.querySelector('#ask-groups').checked") is False
        browser.run("window.__csv = null; URL.createObjectURL = (b) => { b.text().then((t) => { window.__csv = t; }); return 'blob:x'; };"
                    " document.querySelector('#ask-people [data-csv]').click()")
        browser.wait("window.__csv !== null", timeout=5)
        assert browser.run("window.__asked") == 0   # the answer came back; the question was not asked again
    finally:
        browser.run("window.fetch = window.__fetch")

    show(browser, "#/preferences", "document.querySelector('#set-default_region')")
    box = browser.run("document.querySelector('.set-switch input[type=checkbox]').id")
    was = browser.run(f"document.getElementById({json.dumps(box)}).checked")
    browser.run("(() => { const i = document.querySelector('#set-default_region'); i.value = 'EDITADO';"
                " i.dispatchEvent(new Event('input', { bubbles: true })); })()")
    browser.run(f"document.getElementById({json.dumps(box)}).click()")
    assert "(2)" in browser.run("document.querySelector('#set-save').textContent")
    lang("pt", "pt-BR")
    browser.wait("document.querySelector('#set-default_region') && document.querySelector('#set-default_region').value === 'EDITADO'")
    assert browser.run(f"document.getElementById({json.dumps(box)}).checked") is (not was)
    assert "(2)" in browser.run("document.querySelector('#set-save').textContent")   # still unsaved, still counted
    saved = {s["key"]: s["value"] for s in api(browser, "/api/preferences")["settings"]}
    assert saved["default_region"] != "EDITADO"
    show(browser, "#/", "document.querySelector('#view .page')")   # leaving drops the unsaved edits
    assert browser.run("window.__errors") == []


def test_an_x_account_is_shown_by_its_handle_when_known(app):
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    assert browser.run("""import('/static/views/person.js').then((m) => [
      m.shownValue({ kind: 'twitter', value: '900', handle: 'liamontenegro' }), m.shownValue({ kind: 'twitter', value: '900' })])""") == [
        "@liamontenegro", "conta no Twitter/X"]


def test_formats_say_in_portuguese_what_they_always_said_and_follow_english(app):
    """lib.js through i18n.js: the same Portuguese as before the catalogs (numbers, dates,
    "há 3 sem.", plurals, labels), English after setLocale, and markup kept to the allowed tags."""
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    got = browser.run("""import('/static/lib.js').then(async (L) => {
      const day = (n) => new Date(Date.now() - n * 86400000).toISOString().slice(0, 10);
      const sample = () => [L.num(1234567), L.compact(15300), L.pct(0.426), L.score(4.56), L.score(42.4),
        L.date('2015-03-03'), L.date('2015-03'), L.monthYear('2015-11'), L.ago(day(2)), L.ago(day(20)), L.ago(day(40)),
        L.ago(day(800)), L.plural(1, 'pessoa', 'pessoas'), L.plural(0, 'pessoa', 'pessoas'),
        L.tn(1, '{n} mensagem', '{n} mensagens'), L.tn(1234, '{n} mensagem', '{n} mensagens'), L.join(['a', 'b', 'c']),
        L.ROLE_LABEL.familia, L.CIRCLE_LABEL.presentes, L.STATUS.stale.label, L.label('role', 'codigo_novo'),
        String(L.tHtml('Tela: <b>{screen}</b>', { screen: '<i>x</i>' })), L.languageName('it')];
      const pt = sample();
      await L.setLocale('en', { remember: false });
      const en = sample();
      await L.setLocale('pt', { remember: false });
      return { pt, en, back: L.num(1234) };
    })""")
    assert got["pt"] == ["1.234.567", "15,3\u00a0mil", "43%", "4,6", "42", "3 mar 2015", "mar 2015", "nov 2015", "esta semana",
                         "há 2 sem.", "há 1 mês", "há 2 anos", "1 pessoa", "0 pessoas", "1 mensagem", "1.234 mensagens",
                         "a, b e c", "família", "presentes", "velho", "codigo_novo", "Tela: <b>&lt;i&gt;x&lt;/i&gt;</b>",
                         "italiano"]
    assert got["en"] == ["1,234,567", "15.3K", "43%", "4.6", "42", "Mar 3, 2015", "Mar 2015", "Nov 2015", "this week",
                         "2 weeks ago", "1 month ago", "2 years ago", "1 pessoa", "0 pessoas", "1 message", "1,234 messages",
                         "a, b and c", "family", "present", "stale", "codigo_novo", "Screen: <b>&lt;i&gt;x&lt;/i&gt;</b>",
                         "Italian"]
    assert got["back"] == "1.234"


def test_tn_and_t_keep_plain_strings_plain_and_embed_raw_elements_safely(app):
    """Plain parameters in t() and tn() return plain strings without HTML-escaping, while a Raw
    element parameter (html``) produces safe Raw markup with surrounding text and sibling plain
    parameters escaped, in both Portuguese and English."""
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    got = browser.run("""import('/static/lib.js').then(async (L) => {
      const btn = (label) => L.html`<button type="button" class="link-btn">${label}</button>`;
      const check = () => {
        const plainT = L.t('Gravado: {label}', { label: 'A & <B>' });
        const plainTn = L.tn(2, '{n} mensagem', '{n} mensagens');
        const oneRaw = L.tn(
          1,
          '{n} mensagem desta conversa é com outras pessoas: {action}',
          '{n} mensagens desta conversa são com outras pessoas: {action}',
          { action: btn(L.t('mostrar')) },
        );
        const manyRaw = L.tn(
          2,
          '{n} mensagem desta conversa é com outras pessoas: {action}',
          '{n} mensagens desta conversa são com outras pessoas: {action}',
          { action: btn('<x>') },
        );
        return {
          plainTypes: [typeof plainT, typeof plainTn],
          plainVals: [plainT, plainTn],
          oneHtml: String(L.html`<p>${oneRaw}</p>`),
          manyHtml: String(L.html`<p>${manyRaw}</p>`),
        };
      };
      const pt = check();
      await L.setLocale('en', { remember: false });
      const en = check();
      await L.setLocale('pt', { remember: false });
      return { pt, en };
    })""")
    assert got["pt"]["plainTypes"] == ["string", "string"]
    assert got["pt"]["plainVals"] == ["Gravado: A & <B>", "2 mensagens"]
    assert got["pt"]["oneHtml"] == '<p>1 mensagem desta conversa é com outras pessoas: <button type="button" class="link-btn">mostrar</button></p>'
    assert got["pt"]["manyHtml"] == '<p>2 mensagens desta conversa são com outras pessoas: <button type="button" class="link-btn">&lt;x&gt;</button></p>'
    assert got["en"]["plainTypes"] == ["string", "string"]
    assert got["en"]["plainVals"] == ["Saved: A & <B>", "2 messages"]
    assert got["en"]["oneHtml"] == '<p>1 message in this conversation is with other people: <button type="button" class="link-btn">show</button></p>'
    assert got["en"]["manyHtml"] == '<p>2 messages in this conversation are with other people: <button type="button" class="link-btn">&lt;x&gt;</button></p>'


def _campaign_row(browser, **want):
    cid = next(c["id"] for c in api(browser, "/api/campaigns")["items"] if c["kind"] == "artigo")
    people = api(browser, f"/api/campaigns/{cid}")["people"]
    return cid, [e for e in people if all(e.get(k) == v for k, v in want.items())]


def test_a_draft_typed_before_a_quick_redraw_is_the_one_sent(app):
    """The draft is saved when the field loses focus. A filter pressed and released at once
    (a trackpad tap) redraws before the save is back: the text on screen must stay the typed
    one, and Gmail must open with it, not write the old text back as the owner's."""
    browser, _, _ = app
    cid, rows = _campaign_row(browser, channel="email", status="sugerido", excluded=None)
    uid = next(e["uid"] for e in rows if e.get("gmail") and not e.get("recent"))
    card = f'[data-uid="{uid}"]'
    show(browser, f"#/outreach/{cid}", f"document.querySelector({json.dumps(card + ' .draft')})")
    browser.run("""(() => { const real = window.fetch;   // a slower server: the save takes 400 ms
        window.__realFetch = real;
        window.fetch = (...a) => (a[1] && a[1].method === 'POST') ? new Promise(r => setTimeout(() => r(real(...a)), 400)) : real(...a);
        window.__opened = []; window.open = (u) => { window.__opened.push(u); return null; }; })()""")
    typed = "TEXTO NOVO, DIGITADO AGORA"
    browser.run(f"(() => {{ const t = document.querySelector({json.dumps(card + ' .draft')}); t.focus(); t.select(); }})()")
    browser.call("Input.insertText", text=typed)   # typed, as the owner would: leaving the field saves it
    spot = browser.run("""(() => { const b = document.querySelector('[data-filter="todos"]'); b.scrollIntoView({block: 'center'});
        const r = b.getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()""")
    for kind in ("mousePressed", "mouseReleased"):   # no gap between the two: the click lands before the save is back
        browser.call("Input.dispatchMouseEvent", type=kind, x=spot["x"], y=spot["y"], button="left", clickCount=1)
    browser.wait("document.querySelector('[data-filter=\"todos\"]').classList.contains('on')")
    assert browser.run(f"document.querySelector({json.dumps(card + ' .draft')}).value") == typed
    click(browser, card + ' [data-send="gmail"]')
    browser.wait("window.__opened.length === 1")
    assert "TEXTO%20NOVO" in browser.run("window.__opened[0]")
    browser.wait(f"document.querySelector({json.dumps(card + ' [data-sent-yes]')})")   # "Enviou?" on that card
    browser.run("window.fetch = window.__realFetch")
    saved = next(e for e in api(browser, f"/api/campaigns/{cid}")["people"] if e["uid"] == uid)
    assert saved["draft"] == typed and saved["edited"] == 1 and saved["status"] == "sugerido"
    click(browser, card + " [data-sent-yes]")
    browser.wait(f"fetch('/api/campaigns/{cid}').then(r => r.json()).then(d => d.people.find(e => e.uid === {json.dumps(uid)}).status === 'enviado')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_someone_marked_do_not_contact_has_nothing_to_send(app):
    browser, _, _ = app
    cid, rows = _campaign_row(browser, status="sugerido", excluded=None)
    uid = rows[0]["uid"]
    card = f'[data-uid="{uid}"]'
    assert api(browser, f"/api/person/{uid}/dnc", {"value": True})["dnc"] is True
    try:
        show(browser, "#/outreach", "document.querySelector('.camp-list')")
        show(browser, f"#/outreach/{cid}", "document.querySelector('[data-filter]')")
        click(browser, '[data-filter="todos"]')
        browser.wait(f"document.querySelector({json.dumps(card + ' .flag.bad')})")
        for control in ("[data-send]", '[data-status="sugerido"]', '[data-status="enviado"]', "[data-draft]", "[data-copy]"):
            assert not browser.run(f"!!document.querySelector({json.dumps(card + ' ' + control)})"), control
        entry = next(e for e in api(browser, f"/api/campaigns/{cid}")["people"] if e["uid"] == uid)
        assert entry["excluded"] == "não contatar" and entry["status"] == "pulado"
        r = api(browser, f"/api/campaigns/{cid}/people/{uid}", {"status": "sugerido"})
        assert "não pode mais ser contatada" in r["error"]
    finally:
        api(browser, f"/api/person/{uid}/dnc", {"value": False})


def test_a_group_marked_sent_covers_its_members_and_undo_brings_them_back(app):
    """The "Grupos" section sits at the top of the campaign; a member's own card says they are
    also in the group; "Já mandei" on the group skips their waiting cards ("recebeu pelo
    grupo X") and "Desfazer" brings them back."""
    browser, _, _ = app
    cid, _ = _campaign_row(browser)
    detail = api(browser, f"/api/campaigns/{cid}")
    group = next(g for g in detail["groups"] if g["status"] == "sugerido" and not g["excluded"])
    key = group["key"]
    waiting = [e["uid"] for e in detail["people"] if e["status"] == "sugerido" and not e["edited"]
               and any(g["key"] == key for g in e.get("groups", []))]
    assert waiting
    card = f"document.querySelector('[data-group=\"' + CSS.escape({json.dumps(key)}) + '\"]')"
    show(browser, "#/outreach", "document.querySelector('.camp-list')")   # a fresh render of the campaign
    show(browser, f"#/outreach/{cid}", card)
    assert browser.run(f"!!({card}.compareDocumentPosition(document.querySelector('[data-filter]')) & Node.DOCUMENT_POSITION_FOLLOWING)")
    member = f'[data-uid="{waiting[0]}"]'
    assert "também no grupo" in browser.run(f"document.querySelector({json.dumps(member)}).textContent")
    assert browser.run(f"!!{card}.querySelector('[data-group-copy]')") and "cole" in browser.run(f"{card}.textContent")
    browser.run(f"{card}.querySelector('[data-group-status=\"enviado\"]').click()")
    done = f"fetch('/api/campaigns/{cid}').then(r => r.json())"
    browser.wait(f"{done}.then(d => d.people.filter(e => {json.dumps(waiting)}.includes(e.uid)).every(e => e.status === 'pulado' && e.note.startsWith('recebeu pelo grupo')))")
    browser.wait(f"{card} && {card}.querySelector('[data-group-status=\"sugerido\"]')")
    browser.run(f"{card}.querySelector('[data-group-status=\"sugerido\"]').click()")
    browser.wait(f"{done}.then(d => d.people.filter(e => {json.dumps(waiting)}.includes(e.uid)).every(e => e.status === 'sugerido'))")
    assert api(browser, f"/api/campaigns/{cid}")["groups"][0]["status"] == "sugerido"
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_ties_screen_finds_a_person_and_measures_the_distance(app):
    from contacts import db, ties

    browser, _, _ = app
    con = db.connect()
    ties.build(con)
    con.close()
    graph = api(browser, "/api/ties")
    names = [n["name"] for n in graph["nodes"]]
    a = next(n for n in graph["nodes"] if n["name"] and sum(n["name"].lower() in m.lower() for m in names) == 1
             and api(browser, f"/api/ties/person/{n['uid']}")["ties"])
    in_graph = {n["uid"] for n in graph["nodes"]}
    b = next(t for t in api(browser, f"/api/ties/person/{a['uid']}")["ties"] if t["uid"] in in_graph)

    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    show(browser, "#/ties", "document.querySelector('#ties-canvas')")
    assert browser.run("document.querySelector('#ties-canvas').width") > 0
    # Canvas actually painted pixels (not blank) and "Como ler" starts collapsed.
    browser.wait("""(() => {
        const c = document.querySelector('#ties-canvas');
        if (!c || !c.width || !c.height) return false;
        const data = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        for (let i = 3; i < data.length; i += 4) if (data[i] > 0) return true;
        return false;
    })()""")
    assert browser.run("document.querySelector('#ties-how').open") is False
    assert browser.run("document.querySelector('#ties-how > summary').textContent.trim()") == "Como ler"
    click(browser, "#ties-how > summary")
    assert browser.run("document.querySelector('#ties-how').open") is True
    browser.run(f"(() => {{ const f = document.querySelector('#ties-find'); f.value = {json.dumps(a['name'])};"
                " f.dispatchEvent(new Event('input')); })()")
    browser.wait("!document.querySelector('#ties-found').hidden")
    browser.run("document.querySelector('#ties-find').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }))")
    browser.wait("document.querySelector('#ties-panel .ties-list')")
    assert a["name"] in browser.run("document.querySelector('#ties-panel h2').textContent")
    assert browser.run("!!document.querySelector('#ties-panel .ties-you')")   # the owner, placed among the ties
    assert browser.run(f"document.querySelector('#ties-panel a[href=\"#/p/{a['uid']}\"]') !== null")

    click(browser, "#ties-panel [data-measure]")
    click(browser, f"#ties-panel [data-pick='{b['uid']}']")
    browser.wait("document.querySelector('#ties-path-body').textContent.includes('Laço direto')")
    assert b["name"] in browser.run("document.querySelector('#ties-path-body').textContent")

    browser.run(f"location.hash = '#/ties?p={b['uid']}'")   # another address: the screen reloads itself
    browser.wait(f"document.querySelector('#ties-panel h2') && document.querySelector('#ties-panel h2').textContent.includes({json.dumps(b['name'])})"
                 " && document.querySelector('#ties-panel .ties-list')")
    assert browser.run("document.querySelector('#ties-what').value") == f"p:{b['uid']}"

    show(browser, f"#/p/{a['uid']}", f"document.querySelector('a[href=\"#/ties?p={a['uid']}\"]')")
    assert browser.run("window.__errors") == []


def test_a_people_question_shows_the_list(app):
    """"Perguntar" with a list question: the people come as a table, e-mails included."""
    browser, _, _ = app
    q = "lista os emails das 100 pessoas que eu mandei e recebi mais de 1 mensagem. Um email por linha"
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/ask?q=" + q.replace(" ", "%20") + "&go=1", "document.querySelector('#ask-q')")
    browser.wait("document.querySelector('#ask-out .answer') || document.querySelector('#ask-out .flag-note')", timeout=60)
    assert browser.run("document.querySelector('#ask-out .answer') !== null")
    browser.wait("document.querySelectorAll('#ask-people tbody tr').length > 0", timeout=10)
    assert browser.run("document.querySelector('#ask-people details.ask-emails').open")   # asked one per line
    # "baixar CSV": name and e-mail of the same people the copy takes, read here from the Blob.
    browser.run("window.__csv = null; URL.createObjectURL = (b) => { b.text().then((t) => { window.__csv = t; }); return 'blob:x'; };"
                " document.querySelector('#ask-people [data-csv]').click()")
    browser.wait("window.__csv !== null", timeout=5)
    lines = browser.run("window.__csv").lstrip("﻿").strip().split("\r\n")
    copied = browser.run("document.querySelector('#ask-people details.ask-emails pre').textContent").split("\n")
    assert lines[0] == "nome,email" and len(lines) == len(copied) + 1
    assert [line.rsplit(",", 1)[1] for line in lines[1:]] == copied


def test_who_is_the_most_and_what_was_not_used_show_on_the_ask_page(app, monkeypatch):
    """"Perguntar": "who is the most..." comes as the person (bold, linked to the dossier), why
    and the next few, with no table; a part of the question nobody could use is said apart,
    as a warning, and not repeated in the answer's text. The planner is made to fail here:
    no model runs in the tests."""
    from contacts import memoria

    def down(*args, **kwargs):
        raise OSError("modelo desligado")

    monkeypatch.setattr(memoria, "_plan_chat", down)
    browser, _, _ = app

    def ask(q):
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, "#/ask?q=" + q.replace(" ", "%20") + "&go=1", "document.querySelector('#ask-q')")
        browser.wait("document.querySelector('#ask-out .answer') || document.querySelector('#ask-out .flag-note')",
                     timeout=60)

    ask("qual a pessoa mais importante da minha vida hoje")
    text = browser.run("document.querySelector('#ask-out .answer').textContent")
    assert text.startswith("Entendi: a pessoa mais próxima de você hoje.") and "Depois vêm" in text
    lead = browser.run("document.querySelector('#ask-list li:first-child a strong')?.textContent || ''")
    assert lead and f"É {lead}" in text
    assert browser.run("document.querySelector('#ask-list li:first-child a').getAttribute('href').startsWith('#/p/')")
    assert browser.run("document.querySelector('#ask-people') === null")         # one person: no table
    ask("e-mails dos amigos que gostam de jazz")
    note = browser.run("document.querySelector('#ask-out [data-note=\"unused\"]')?.textContent || ''")
    assert "Não usei: “gostam”, “jazz”" in note
    assert "Não usei" not in browser.run("document.querySelector('#ask-out .answer').textContent")
    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_side_panel_drawer_opens_navigates_with_jk_syncs_url_and_opens_fullscreen(app):
    browser, _, _ = app
    drawer_ready = lambda uid: (  # noqa: E731
        f"document.querySelector('#drawer:not([hidden])')"
        f" && document.querySelector('#drawer').dataset.loaded === {json.dumps(uid)}"
        f" && !document.querySelector('#drawer .loading')"
        f" && document.querySelector('#drawer .drawer-page h1')"
        f" && document.querySelector('#drawer [data-drawer-full]').getAttribute('href') === '#/p/{uid}'"
    )

    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/people", "document.querySelectorAll('table.data tbody tr').length >= 3")
    uids = browser.run("[...document.querySelectorAll('table.data tbody tr')].slice(0, 3).map(r => r.dataset.uid)")

    # Click first row -> opens right-hand drawer without leaving People, syncing ?p=<uid>.
    browser.run("document.querySelector('table.data tbody tr td:nth-child(2)').click()")
    browser.wait(f"location.hash === '#/people?p={uids[0]}' && {drawer_ready(uids[0])}")
    assert browser.run("document.querySelectorAll('#view table.data tbody tr').length") >= 3

    # J moves to next person, K moves back; wait for full load before sending next key.
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'j' }))")
    browser.wait(f"location.hash === '#/people?p={uids[1]}' && {drawer_ready(uids[1])}")
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k' }))")
    browser.wait(f"location.hash === '#/people?p={uids[0]}' && {drawer_ready(uids[0])}")

    # Esc inside a form field (#note) blurs the field WITHOUT closing the drawer; second Esc closes it.
    browser.wait("document.querySelector('#drawer #note')")
    browser.run("""(() => {
        const n = document.querySelector('#drawer #note');
        n.focus();
        n.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    })()""")
    assert browser.run("document.activeElement !== document.querySelector('#drawer #note')")
    assert browser.run("!document.querySelector('#drawer').hidden")
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))")
    browser.wait("document.querySelector('#drawer').hidden && location.hash === '#/people'")

    # Closing a pushed drawer leaves NO extra history entry: a single browser Back returns to #/.
    browser.run("history.back()")
    browser.wait("location.hash === '#/' && document.querySelector('#view .page')")

    # Re-enter People, open drawer, reload -> reloads deterministically and reopens the exact drawer.
    show(browser, "#/people", "document.querySelectorAll('table.data tbody tr').length >= 3")
    browser.run("document.querySelector('table.data tbody tr td:nth-child(2)').click()")
    browser.wait(f"location.hash === '#/people?p={uids[0]}' && {drawer_ready(uids[0])}")
    browser.run("window.__beforeReload = true; location.reload()")
    browser.wait(f"!window.__beforeReload && location.hash === '#/people?p={uids[0]}' && {drawer_ready(uids[0])}")

    # Escape after a direct/reloaded open closes in place (replaceState) without kicking out of the app.
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))")
    browser.wait("document.querySelector('#drawer').hidden && location.hash === '#/people'")

    # Reopen and click "Abrir em tela cheia" -> navigates to #/p/<uid>.
    browser.run("document.querySelector('table.data tbody tr td:nth-child(2)').click()")
    browser.wait(f"location.hash === '#/people?p={uids[0]}' && {drawer_ready(uids[0])}")
    click(browser, "#drawer [data-drawer-full]")
    browser.wait(f"location.hash === '#/p/{uids[0]}' && document.querySelector('#view .dossier-head h1') && document.querySelector('#drawer').hidden")

    # Map supports URL-synced drawer (?p=<uid>) and Ties uses ?d=<uid> without dropping graph focus.
    show(browser, f"#/map?p={uids[0]}", f"document.querySelector('#canvas') && {drawer_ready(uids[0])}")
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))")
    browser.wait("document.querySelector('#drawer').hidden && location.hash === '#/map'")

    from contacts import db, ties
    con = db.connect()
    ties.build(con)
    con.close()
    graph = api(browser, "/api/ties")
    focus_uid = graph["nodes"][0]["uid"]
    show(browser, f"#/ties?p={focus_uid}", "document.querySelector('#ties-panel a[href^=\"#/p/\"]')")
    click(browser, '#ties-panel a[href^="#/p/"]')
    browser.wait(f"{drawer_ready(focus_uid)} && location.hash === '#/ties?p={focus_uid}&d={focus_uid}'")
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))")
    browser.wait(f"document.querySelector('#drawer').hidden && location.hash === '#/ties?p={focus_uid}'")

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_quick_row_actions_batch_shift_click_and_undo(app):
    browser, _, _ = app
    show(browser, "#/people", "document.querySelectorAll('table.data tbody tr').length >= 5")
    uids = browser.run("[...document.querySelectorAll('table.data tbody tr')].slice(0, 4).map(r => r.dataset.uid)")
    count_before = browser.run("document.querySelector('#count').textContent")

    # Quick "Empresa" action removes the row immediately and shows Desfazer toast.
    click(browser, f'tr[data-uid="{uids[3]}"] [data-quick-kind="organizacao"]')
    browser.wait(f"!document.querySelector('tr[data-uid=\"{uids[3]}\"]') && document.querySelector('#toast button')")
    assert browser.run("document.querySelector('#count').textContent") != count_before
    click(browser, "#toast button")
    browser.wait(f"document.querySelector('tr[data-uid=\"{uids[3]}\"]') && document.querySelector('#count').textContent === {json.dumps(count_before)}")

    # Multi-select with Shift+click selects contiguous range and opens batch bar.
    browser.run(f"document.querySelector('input.row-check[data-check=\"{uids[0]}\"]').click()")
    browser.wait("document.querySelector('.batch-bar')")
    browser.run(f"""(() => {{
        const box = document.querySelector('input.row-check[data-check="{uids[2]}"]');
        box.dispatchEvent(new MouseEvent('click', {{ bubbles: true, shiftKey: true }}));
    }})()""")
    browser.wait("document.querySelectorAll('input.row-check:checked').length === 3")
    assert "3 selecionadas" in browser.run("document.querySelector('.batch-count').textContent")

    # Batch DNC updates all 3 rows in place, clears selection, and Undo restores them.
    click(browser, '[data-batch-dnc="1"]')
    browser.wait(f"document.querySelector('tr[data-uid=\"{uids[0]}\"] .flag.bad') && document.querySelector('tr[data-uid=\"{uids[2]}\"] .flag.bad') && !document.querySelector('.batch-bar')")
    click(browser, "#toast button")
    browser.wait(f"!document.querySelector('tr[data-uid=\"{uids[0]}\"] .flag.bad') && !document.querySelector('tr[data-uid=\"{uids[2]}\"] .flag.bad')")

    # Someone marked DNC solely because of an app block explains why clicking the row action does not turn it off.
    from contacts import db

    con = db.connect()
    blocked_uid = uids[1]
    blocked_ident = con.execute(
        "SELECT pi.identity_id FROM people p JOIN person_identities pi ON pi.person_id = p.id WHERE p.uid = ? LIMIT 1",
        (blocked_uid,),
    ).fetchone()[0]
    con.execute("INSERT INTO social_events(source, kind, ts, identity_id, direction, automated)"
                " VALUES ('twitter', 'block', 1700000000, ?, 'out', 0)", (blocked_ident,))
    con.commit()
    try:
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, "#/people", f"document.querySelector('tr[data-uid=\"{blocked_uid}\"] [data-quick-dnc]')")
        btn_title = browser.run(f"document.querySelector('tr[data-uid=\"{blocked_uid}\"] [data-quick-dnc]').title")
        assert "bloqueado no Twitter" in btn_title and "Preferências" in btn_title
        click(browser, f'tr[data-uid="{blocked_uid}"] [data-quick-dnc]')
        browser.wait("document.querySelector('#toast.show') && document.querySelector('#toast').textContent.includes('Preferências')")
        toast_text = browser.run("document.querySelector('#toast').textContent")
        assert "Bloqueado no Twitter" in toast_text and "contacts " not in toast_text
        assert browser.run(f"!!document.querySelector('tr[data-uid=\"{blocked_uid}\"] .flag.bad')")
    finally:
        con.execute("DELETE FROM social_events WHERE kind = 'block' AND identity_id = ? AND ts = 1700000000", (blocked_ident,))
        con.commit()
        con.close()

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_pessoas_chips_saved_views_and_remembers_state_and_scroll(app):
    browser, _, _ = app
    show(browser, "#/people", "document.querySelectorAll('table.data tbody tr').length > 0")

    # Saved views chips work and duplicates badge opens exact pair in Review.
    for view, word in (("esfriaram", "cooled_off"), ("sem_papel", "no_role"), ("sem_email_ok", "no_email"), ("duplicatas", "duplicates")):
        click(browser, f'[data-view="{view}"]')
        browser.wait(f"location.hash.includes('view={word}') && document.querySelector('[data-view=\"{view}\"].on')")
    browser.wait("document.querySelector('.dup-badge')")
    href = browser.run("document.querySelector('.dup-badge').getAttribute('href')")
    assert href.startswith("#/review/duplicates?pair=")
    click(browser, ".dup-badge")
    browser.wait("document.querySelector('#body [data-same]')")
    assert browser.run("location.hash") == href

    # "Mais filtros" toggle opens secondary selects and active filter chips remove them cleanly.
    show(browser, "#/people", "document.querySelector('#more-filters') && document.querySelector('th button[data-sort=\"today\"]')")
    assert browser.run("document.querySelector('#more-filters-panel').hidden")
    click(browser, "#more-filters")
    assert not browser.run("document.querySelector('#more-filters-panel').hidden")
    browser.run("(() => { const s = document.querySelector('#email'); s.value = 'active'; s.dispatchEvent(new Event('change')); })()")
    browser.wait("document.querySelector('[data-drop-filter=\"email\"]') && location.hash.includes('email=active')")
    click(browser, '[data-drop-filter="email"]')
    browser.wait("!document.querySelector('[data-drop-filter=\"email\"]') && !location.hash.includes('email=active') && document.querySelector('th button[data-sort=\"today\"]')")

    # Filter, sort, and scroll position survive full-screen dossier + Voltar and reload.
    click(browser, 'th button[data-sort="today"]')
    browser.wait("location.hash.includes('sort=today') && document.querySelectorAll('table.data tbody tr').length > 0")
    browser.run("window.scrollTo(0, 420); window.dispatchEvent(new Event('scroll'));")
    import time; time.sleep(0.2)
    uid = browser.run("document.querySelector('table.data tbody tr').dataset.uid")
    browser.run("document.querySelector('table.data tbody tr td:nth-child(2)').click()")
    browser.wait("document.querySelector('#drawer:not([hidden]) [data-drawer-full]')")
    click(browser, "#drawer [data-drawer-full]")
    browser.wait(f"location.hash === '#/p/{uid}' && document.querySelector('#view a.back')")
    click(browser, "#view a.back")
    browser.wait("location.hash.includes('sort=today') && document.querySelectorAll('table.data tbody tr').length > 0 && window.scrollY >= 350")

    browser.run("window.__beforeReload = true; location.reload()")
    browser.wait("!window.__beforeReload && location.hash.includes('sort=today') && document.querySelectorAll('table.data tbody tr').length > 0 && window.scrollY >= 350")
    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_dossier_shows_recent_conversations_gmail_link_and_no_cli_commands(app):
    browser, _, _ = app
    uid = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
    show(browser, f"#/p/{uid}", "document.querySelector('.dossier-head h1')")
    browser.wait("document.querySelector('.ctx-recent-card .ctx-msgs li')")
    assert browser.run("document.querySelector('.ctx-recent-card a.gmail-link[target=\"_blank\"]') !== null")
    assert browser.run("document.querySelector('.ctx-recent-card a.gmail-link').href.startsWith('https://mail.google.com/')")
    text = browser.run("document.querySelector('#view').textContent")
    for cmd in ("contacts story", "contacts people", "contacts atualizar"):
        assert cmd not in text, cmd
    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_circle_detail_collapses_quiet_members_and_filters_by_year_chart(app):
    from contacts import circles, db

    browser, _, _ = app
    con = db.connect()
    circles.build(con, name_with_model=False)
    con.close()
    listing = api(browser, "/api/circles")["circles"]
    assert listing
    # Pick a circle that has both active years and zero-conversation members if available.
    chosen = next(
        (c["key"] for c in listing
         if any(m["today"] is None and m["peak"] is None and not m["last"] for m in api(browser, f"/api/circles/{c['key']}")["members"])),
        listing[0]["key"],
    )
    detail = api(browser, f"/api/circles/{chosen}")
    show(browser, f"#/circles/{chosen}", "document.querySelector('#circle-years svg .year-hit')")

    # Zero-conversation members start collapsed behind "mais N sem conversa".
    n_quiet = sum(1 for m in detail["members"] if m["today"] is None and m["peak"] is None and not m["last"])
    if n_quiet:
        assert f"mais {n_quiet} sem conversa" in browser.run("document.querySelector('#circle-toggle-quiet').textContent")
        rows_collapsed = browser.run("document.querySelectorAll('table.data tbody tr').length")
        click(browser, "#circle-toggle-quiet")
        browser.wait(f"document.querySelectorAll('table.data tbody tr').length === {rows_collapsed + n_quiet}")
        click(browser, "#circle-toggle-quiet")
        browser.wait(f"document.querySelectorAll('table.data tbody tr').length === {rows_collapsed}")

    # Clicking a year bar filters the member list and shows the removable "Ano: YYYY" chip.
    active_year = next((y for m in detail["members"] for y in (m.get("years") or [])), None)
    assert active_year is not None
    browser.run(f"document.querySelector('#circle-years .year-hit[data-year=\"{active_year}\"]').dispatchEvent(new MouseEvent('click', {{ bubbles: true }}))")
    browser.wait(f"document.querySelector('#circle-clear-year') && document.querySelector('#circle-clear-year').textContent.includes('{active_year}')")
    expected_active = sum(1 for m in detail["members"] if active_year in (m.get("years") or []) and (m["today"] is not None or m["peak"] is not None or m["last"]))
    assert browser.run("document.querySelectorAll('table.data tbody tr').length") == expected_active
    click(browser, "#circle-clear-year")
    browser.wait("!document.querySelector('#circle-clear-year')")

    # Clicking a member row opens the side-panel drawer without leaving the circle.
    uid = browser.run("document.querySelector('table.data tbody tr').dataset.uid")
    browser.run("document.querySelector('table.data tbody tr td:nth-child(2)').click()")
    browser.wait(f"document.querySelector('#drawer:not([hidden]) .drawer-page h1') && location.hash === '#/circles/{chosen}?p={uid}'")
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))")
    browser.wait("document.querySelector('#drawer').hidden")

    errors = [e for e in browser.run("window.__errors") if "ResizeObserver" not in e]
    assert errors == []


def test_sources_panel_runs_fast_steps_and_confirms_gpu_work(app, monkeypatch):
    from contacts.web import updates_api

    browser, _, _ = app
    ran = []
    monkeypatch.setattr(updates_api, "run_step", lambda con, key: ran.append(key))

    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/sources", "document.querySelector('#src-run-all')")
    text = browser.run("document.querySelector('#view').textContent")
    assert "Atualizar tudo" in text and "há " in text
    assert "contacts " not in text and "uv run" not in text
    assert browser.run("document.querySelectorAll('[data-gpu]').length") >= 2
    assert browser.run("document.querySelector('[data-step=\"historias\"] .src-est').textContent").startswith("~")

    # GPU step asks for confirmation before starting; cancel does not run it
    click(browser, '[data-gpu="historias"]')
    browser.wait("document.querySelector('#src-gpu-dialog').open")
    dialog_text = browser.run("document.querySelector('#src-gpu-dialog').textContent")
    assert "Tempo estimado" in dialog_text and "Modelo local" in dialog_text
    assert ran == []
    click(browser, '#src-gpu-dialog button[value="cancel"]')
    browser.wait("!document.querySelector('#src-gpu-dialog').open")
    assert ran == []

    # Confirming runs the GPU step and shows completion
    click(browser, '[data-gpu="historias"]')
    browser.wait("document.querySelector('#src-gpu-dialog').open")
    click(browser, "#src-gpu-go")
    browser.wait("document.querySelector('#src-job .jobbar.good')")
    assert ran == ["historias"]

    # Primary "Atualizar tudo" asks for confirmation (listing fast steps + backup) before running
    ran.clear()
    click(browser, "[data-notice-off]")
    browser.wait("!document.querySelector('#src-job .jobbar')")
    click(browser, "#src-run-all")
    browser.wait("document.querySelector('#src-gpu-dialog').open")
    all_text = browser.run("document.querySelector('#src-gpu-dialog').textContent")
    assert "cópia de segurança" in all_text.lower() and "Pessoas" in all_text
    assert ran == []
    click(browser, '#src-gpu-dialog button[value="cancel"]')
    browser.wait("!document.querySelector('#src-gpu-dialog').open")
    assert ran == []
    click(browser, "#src-run-all")
    browser.wait("document.querySelector('#src-gpu-dialog').open")
    click(browser, "#src-all-go")
    browser.wait("document.querySelector('#src-job .jobbar.good')")
    assert ran == list(updates_api.FAST_CHAIN)

    # With DNS on, the confirmation marks the E-mails step as consulting the internet, and only it
    assert "consulta a internet" not in all_text
    api(browser, "/api/preferences", {"values": {"online.dns": True}})
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/sources", "document.querySelector('#src-run-all')")
    click(browser, "#src-run-all")
    browser.wait("document.querySelector('#src-gpu-dialog').open")
    marked = browser.run("[...document.querySelectorAll('#src-gpu-dialog li')]"
                         ".filter(li => li.querySelector('[data-online-badge]')).map(li => li.textContent.trim())")
    assert len(marked) == 1 and marked[0].startswith("E-mails")
    assert "as outras rodam só aqui" in browser.run("document.querySelector('#src-gpu-dialog').textContent")
    click(browser, '#src-gpu-dialog button[value="cancel"]')
    browser.wait("!document.querySelector('#src-gpu-dialog').open")
    assert ran == list(updates_api.FAST_CHAIN)
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_preferences_compact_search_changed_filter_and_apply_button(app, monkeypatch):
    from contacts import settings
    from contacts.web import updates_api

    browser, _, _ = app
    ran = []
    monkeypatch.setattr(updates_api, "run_step", lambda con, key: ran.append(key))

    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/preferences", "document.querySelector('#set-search')")
    text = browser.run("document.querySelector('#view').textContent")
    assert "contacts " not in text and "uv run" not in text and "reinicie" not in text.lower()

    # Compact by default: only the first section ("voce") is open when everything is at default
    assert browser.run("[...document.querySelectorAll('details.set-group[open]')].map(d => d.dataset.group)") == ["voce"]
    assert browser.run("document.querySelector('#set-empty').hidden") is True

    # Sticky section index opens and jumps to a collapsed group
    click(browser, '[data-jump="circulos"]')
    assert browser.run("document.querySelector('#grupo-circulos').open") is True
    assert browser.run("""({
        out: document.querySelector('[data-key="closeness_one_way_out_pct"]')?.value,
        inn: document.querySelector('[data-key="closeness_one_way_in_pct"]')?.value,
        days: document.querySelector('[data-key="closeness_reply_days"]')?.value,
        cap: document.querySelector('[data-key="closeness_message_cap_words"]')?.value,
    })""") == {"out": "70", "inn": "25", "days": "7", "cap": "100"}

    # Live search filters across sections and hides non-matching groups
    browser.run("""(() => { const s = document.querySelector('#set-search'); s.value = 'circulo';
        s.dispatchEvent(new Event('input', { bubbles: true })); })()""")
    visible_groups = browser.run("[...document.querySelectorAll('details.set-group')].filter(d => !d.hidden).map(d => d.dataset.group)")
    assert visible_groups == ["circulos"]
    browser.run("""(() => { const s = document.querySelector('#set-search'); s.value = '';
        s.dispatchEvent(new Event('input', { bubbles: true })); })()""")
    assert browser.run("[...document.querySelectorAll('details.set-group')].filter(d => !d.hidden).length") == len(settings.GROUPS)

    # Immediate setting (closeness_close): shows "mudado" badge, saves live with no restart or apply step
    browser.run("""(() => { const i = document.querySelector('[data-key="closeness_close"]'); i.value = '24';
        i.dispatchEvent(new Event('input', { bubbles: true })); })()""")
    assert browser.run("!document.querySelector('[data-changed-badge=\"closeness_close\"]').hidden") is True
    assert "Salvar (1)" in browser.run("document.querySelector('#set-save').textContent")
    click(browser, "#set-save")
    browser.wait("document.querySelector('#set-status .jobbar.good')")
    assert "já estão valendo" in browser.run("document.querySelector('#set-status').textContent")
    assert api(browser, "/api/meta")["circles"]["close"] == 24

    # "Só o que eu mudei" filter shows only changed items and groups
    click(browser, "#set-changed-only")
    assert browser.run("document.querySelector('#set-changed-only').classList.contains('on')") is True
    shown_items = browser.run("[...document.querySelectorAll('.set-item')].filter(i => !i.hidden).map(i => i.dataset.item)")
    assert shown_items == ["closeness_close"]
    click(browser, "#set-changed-only")
    assert browser.run("[...document.querySelectorAll('.set-item')].filter(i => !i.hidden).length") > 10

    # Setting that needs recomputation shows "Aplicar as mudanças" button (no terminal commands) and runs only needed step
    click(browser, '[data-jump="circulos"]')
    browser.run("""(() => { const i = document.querySelector('[data-key="circle_min_members"]'); i.value = '12';
        i.dispatchEvent(new Event('input', { bubbles: true })); })()""")
    click(browser, "#set-save")
    browser.wait("document.querySelector('#set-apply')")
    apply_text = browser.run("document.querySelector('#set-status').textContent")
    assert "Recalcular círculos" in apply_text and "contacts " not in apply_text
    click(browser, "#set-apply")
    browser.wait("document.querySelector('#set-status .jobbar.good')")
    assert ran == ["circulos"]

    # Online setting shows clear "consulta a internet" badge in "Aplicar as mudanças"
    click(browser, '[data-jump="online"]')
    browser.run("""(() => { const c = document.querySelector('[data-key="online.gravatar"]'); c.checked = true;
        c.dispatchEvent(new Event('change', { bubbles: true })); })()""")
    click(browser, "#set-save")
    browser.wait("document.querySelector('#set-status [data-online-badge]')")
    online_text = browser.run("document.querySelector('#set-status').textContent")
    assert "consulta a internet" in online_text and "sai desta máquina" in online_text
    assert "as outras rodam só aqui" not in online_text   # there are no others
    click(browser, '[data-default="online.gravatar"]')
    browser.wait("document.querySelector('[data-changed-badge=\"online.gravatar\"]').hidden")

    # "voltar ao padrão" restores defaults cleanly
    click(browser, '[data-default="closeness_close"]')
    browser.wait("document.querySelector('[data-changed-badge=\"closeness_close\"]').hidden")
    click(browser, '[data-default="circle_min_members"]')
    browser.wait("document.querySelector('[data-changed-badge=\"circle_min_members\"]').hidden")
    assert browser.run("document.querySelector('#set-changed-only .set-count').textContent") == "0"
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_dossier_lean_roles_hides_low_signal_and_adds_via_other_role(app):
    browser, _, _ = app
    rows = api(browser, "/api/people?size=80&circle=ranking")["rows"]
    # Pick someone with a model run (high + low probabilities) and no owner word yet.
    chosen = None
    for r in rows:
        d = api(browser, f"/api/person/{r['uid']}")
        said = d["web"].get("owner_said")
        if said and (said.get("roles") or said.get("none")):
            continue
        model = d["web"].get("model") or []
        high = [m["tag"] for m in model if m["p"] > 0.05]
        low = [m["tag"] for m in model if m["p"] <= 0.05]
        if high and low:
            chosen = (r["uid"], high, low)
            break
    assert chosen, "the demo has someone with both >5% and <=5% model role probabilities"
    uid, high, low = chosen
    show(browser, f"#/p/{uid}", "document.querySelector('#said')")
    shown = browser.run("[...document.querySelectorAll('#said .seg')].map(s => s.dataset.role)")
    for tag in high:
        assert tag in shown
    for tag in low:
        assert tag not in shown
    assert len(shown) < 11

    # Opening "Outro papel…" lists hidden roles and adding one brings it into the editor as "hoje".
    target = next((t for t in low if t not in ("familia", "nao_pessoa")), low[0])
    assert browser.run("document.querySelector('#other-role-palette').hidden") is True
    click(browser, "#other-role-toggle")
    browser.wait("!document.querySelector('#other-role-palette').hidden")
    assert browser.run(f"!!document.querySelector('[data-add-role=\"{target}\"]')")
    click(browser, f'[data-add-role="{target}"]')
    browser.wait(f"document.querySelector('.seg[data-role=\"{target}\"] button[data-v=\"atual\"].on')")
    assert browser.run("document.querySelector('#other-role-palette').hidden") is True

    # Can switch to "antes" right away and save; reset brings model guesses back cleanly.
    click(browser, f'.seg[data-role="{target}"] button[data-v="passado"]')
    browser.wait(f"document.querySelector('.seg[data-role=\"{target}\"] button[data-v=\"passado\"].on')")
    click(browser, "#save-roles")
    browser.wait("document.querySelector('#reset-roles')")
    saved = api(browser, f"/api/person/{uid}")["roles"]
    expected_when = "sempre" if target == "familia" else "passado"
    assert any(r["tag"] == target and r["when"] == expected_when and r["source"] == "owner" for r in saved)
    click(browser, "#reset-roles")
    browser.wait("!document.querySelector('#reset-roles')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_dossier_save_without_any_role_on_screen_is_not_the_main_action(app):
    browser, _, _ = app
    rows = api(browser, "/api/people?size=160&circle=ranking")["rows"]
    uid = None
    for r in rows:
        d = api(browser, f"/api/person/{r['uid']}")
        if (not d["is_org"] and not d["roles"] and not d["web"].get("owner_said")
                and all(m["p"] <= 0.05 for m in d["web"].get("model") or [])):
            uid = r["uid"]
            break
    assert uid, "the demo has someone with no role signal"
    show(browser, f"#/p/{uid}", "document.querySelector('#save-roles')")
    assert not browser.run("!!document.querySelector('#said .seg')")
    save = browser.run("(() => { const b = document.querySelector('#save-roles');"
                       " return {text: b.textContent.trim(), cls: b.className}; })()")
    assert save["text"] == "Salvar: nenhum papel"
    assert "ghost" in save["cls"] and "primary" not in save["cls"]
    # Picking a role brings it on screen and the save button back as the main action.
    click(browser, "#other-role-toggle")
    browser.wait("!document.querySelector('#other-role-palette').hidden")
    click(browser, '[data-add-role="amigo"]')
    browser.wait("document.querySelector('.seg[data-role=\"amigo\"]')")
    save = browser.run("(() => { const b = document.querySelector('#save-roles');"
                       " return {text: b.textContent.trim(), cls: b.className}; })()")
    assert save["text"] == "Salvar papéis" and "primary" in save["cls"]
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_dossier_hides_empty_cards_and_headers_fit_without_overflow(app):
    browser, _, _ = app
    rows = api(browser, "/api/people?size=160&circle=ranking")["rows"]
    sparse = rich = None
    for r in rows:
        d = api(browser, f"/api/person/{r['uid']}")
        if not sparse and not d["groups"] and not d["mutual"] and not d["social"]:
            sparse = r["uid"]
        if not rich and d["groups"] and d["mutual"] and d["social"]:
            rich = r["uid"]
        if sparse and rich:
            break
    assert sparse and rich

    # Empty sections disappear and single cards never sit inside a half-empty 2-column grid.
    show(browser, f"#/p/{sparse}", "document.querySelector('.dossier-head h1')")
    headings = browser.run("[...document.querySelectorAll('#view .card-head h2')].map(h => h.textContent.trim())")
    for missing in ("Grupos em comum", "Pessoas em comum", "Sinais nas redes"):
        assert missing not in headings
    assert browser.run("[...document.querySelectorAll('#view .grid.cols-2')].every(g => g.children.length === 2)")

    # "Como esta pessoa foi montada" only when identities were joined: one identity says nothing new.
    merges = {r["uid"]: api(browser, f"/api/person/{r['uid']}")["merge"] for r in rows[:60]}
    single = next(u for u, m in merges.items() if m["n_identities"] <= 1)
    joined = next(u for u, m in merges.items() if m["n_identities"] > 1 and m["evidence"])
    for uid, expected in ((single, False), (joined, True)):
        show(browser, f"#/p/{uid}", "document.querySelector('.dossier-head h1')")
        headings = browser.run("[...document.querySelectorAll('#view .card-head h2')].map(h => h.textContent.trim())")
        assert ("Como esta pessoa foi montada" in headings) is expected

    # Rich dossier (mutual + social + identities): headers wrap cleanly with zero overflow at 1280, drawer, and 390.
    check_js = """((root) => {
        const bad = [];
        for (const c of root.querySelectorAll('.card')) {
            const cr = c.getBoundingClientRect();
            const h = c.querySelector('.card-head');
            if (!h) continue;
            for (const el of h.querySelectorAll('h2, .hint, button')) {
                const r = el.getBoundingClientRect();
                if (r.width === 0) continue;
                if (r.right > cr.right + 1 || r.left < cr.left - 1) bad.push({text: el.textContent.trim(), over: Math.round(r.right - cr.right)});
            }
            const h2 = h.querySelector('h2');
            if (h2 && h2.textContent.trim() === 'Sinais nas redes' && h2.getBoundingClientRect().height > 32) {
                bad.push({text: 'Sinais nas redes squeezed', h: Math.round(h2.getBoundingClientRect().height)});
            }
        }
        return {bad, overflow: document.documentElement.scrollWidth > window.innerWidth};
    })"""
    show(browser, f"#/p/{rich}", "document.querySelector('#deduce')")
    res1280 = browser.run(f"{check_js}(document.querySelector('#view'))")
    assert res1280 == {"bad": [], "overflow": False}

    # Side-panel drawer (~560px)
    show(browser, f"#/people?p={rich}", "document.querySelector('#drawer:not([hidden]) #deduce')")
    res_drawer = browser.run(f"{check_js}(document.querySelector('#drawer'))")
    assert res_drawer["bad"] == []
    browser.run("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))")
    browser.wait("document.querySelector('#drawer').hidden")

    # Mobile 390 px
    try:
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=900, deviceScaleFactor=1, mobile=False)
        show(browser, f"#/p/{rich}", "document.querySelector('#deduce')")
        res390 = browser.run(f"{check_js}(document.querySelector('#view'))")
        assert res390 == {"bad": [], "overflow": False}
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_dossier_rhythm_curve_tooltip_and_metrics(app):
    browser, _, _ = app
    uid = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
    d = api(browser, f"/api/person/{uid}")
    assert d["rhythm"]["curve"] and d["rhythm"]["initiations"] and d["rhythm"]["reply_time"]

    show(browser, f"#/p/{uid}", "document.querySelector('#years svg .curve-line')")
    assert browser.run("document.querySelectorAll('#years svg .curve-dot').length") == len(d["rhythm"]["curve"])
    legend = browser.run("document.querySelector('#years + .legend [data-legend=\"curve\"]')"
                         " && document.querySelector('#years + .legend [data-legend=\"curve\"]').textContent")
    assert legend == "Proximidade no fim de cada ano"
    init_text = browser.run("document.querySelector('[data-rhythm=\"initiations\"]').textContent")
    reply_text = browser.run("document.querySelector('[data-rhythm=\"reply\"]').textContent")
    assert "Quem puxa conversa (2 anos)" in init_text and "%" in init_text and "conversa" in init_text
    assert "Tempo típico de resposta (" in reply_text and "Você" in reply_text and "Pessoa" in reply_text

    # Hovering a year bar shows the closeness score in the tooltip.
    browser.run("""(() => {
        const hit = document.querySelector('#years .hit');
        const r = hit.getBoundingClientRect();
        hit.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: r.left + r.width / 2, clientY: r.top + 20 }));
    })()""")
    browser.wait("document.querySelector('.tooltip') && document.querySelector('.tooltip').style.display === 'block'")
    assert "Proximidade no fim do ano" in browser.run("document.querySelector('.tooltip').textContent")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_dossier_curve_reaches_today_and_reply_time_is_dated_for_an_old_relationship(app):
    """A relationship that ended years ago: the chart runs on to this year and its last point is
    the "hoje" of the header; the reply time from old years says which years."""
    browser, _, _ = app
    rows = api(browser, "/api/people?size=160&circle=ranking")["rows"]
    old = over = plain = None
    for r in rows:
        d = api(browser, f"/api/person/{r['uid']}")
        c, curve = d["closeness"], d["rhythm"]["curve"]
        if not curve:
            continue
        rt = d["rhythm"]["reply_time"]
        if not old and c["last_day"] < "2020" and rt and not rt["window_years"]:
            old = d
        if max(p["score"] for p in curve) > c["peak"] + 2:
            over = over or d
        else:
            plain = plain or d
        if old and over and plain:
            break
    assert old and over and plain

    curve = old["rhythm"]["curve"]
    assert curve[-1]["score"] == old["closeness"]["today"] and curve[-1]["year"] > int(old["closeness"]["last_day"][:4])
    show(browser, f"#/p/{old['uid']}", "document.querySelector('#years svg .curve-line')")
    years = browser.run("[...document.querySelectorAll('#years svg > text')].map(t => t.textContent)")
    assert str(curve[-1]["year"]) in years
    hits = browser.run("document.querySelectorAll('#years .hit').length")
    assert hits == curve[-1]["year"] - min(t["year"] for t in old["timeline"]) + 1
    browser.run("""(() => {
        const all = document.querySelectorAll('#years .hit'), hit = all[all.length - 1];
        const r = hit.getBoundingClientRect();
        hit.dispatchEvent(new MouseEvent('mousemove', { bubbles: true, clientX: r.left + r.width / 2, clientY: r.top + 20 }));
    })()""")
    browser.wait("document.querySelector('.tooltip') && document.querySelector('.tooltip').style.display === 'block'")
    tip = browser.run("document.querySelector('.tooltip').textContent")
    assert "nenhum contato" in tip and "Proximidade hoje" in tip
    rt = old["rhythm"]["reply_time"]
    when = str(rt["from_year"]) if rt["from_year"] == rt["to_year"] else f"{rt['from_year']}–{rt['to_year']}"
    reply_text = browser.run("document.querySelector('[data-rhythm=\"reply\"]').textContent")
    assert f"Tempo típico de resposta ({when})" in reply_text

    # Where the line passes the auge, the card says the two count differently; elsewhere it says nothing.
    show(browser, f"#/p/{over['uid']}", "document.querySelector('#years svg .curve-line')")
    assert "2 anos com mais contato" in browser.run("document.querySelector('#curve-note').textContent")
    show(browser, f"#/p/{plain['uid']}", "document.querySelector('#years svg .curve-line')")
    assert not browser.run("!!document.querySelector('#curve-note')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_dossier_write_story_button_rebuilds_and_renders_story(app, monkeypatch):
    from contacts import circles, cli, db, resolve, story, tags

    browser, _, _ = app
    rows = api(browser, "/api/people?size=40&circle=ranking")["rows"]
    uid = next(r["uid"] for r in rows if not r["not_person"] and not api(browser, f"/api/person/{r['uid']}")["story"])

    # Organisations never get the "Escrever história" card.
    con = db.connect()
    org_uid = con.execute("SELECT uid FROM people WHERE kind = 'organizacao' AND is_me = 0 LIMIT 1").fetchone()[0]
    con.close()
    show(browser, f"#/p/{org_uid}", "document.querySelector('.dossier-head h1')")
    assert not browser.run("!!document.querySelector('#write-story')")

    # A person without a story gets the button (and no terminal commands).
    calls = []
    monkeypatch.setattr(cli, "main", lambda argv=None: calls.append(("cli", argv)))
    monkeypatch.setattr(resolve, "apply_calibration", lambda _con: None)
    monkeypatch.setattr(circles, "build", lambda *_a, **_kw: None)
    monkeypatch.setattr(tags, "tag_people", lambda uids=None, **_kw: calls.append(("tags", uids)))

    def fake_write_stories(uids=None, **_kw):
        calls.append(("story", uids))
        c = db.connect()
        story.ensure_schema(c)
        for u in uids or ():
            c.execute(
                "INSERT OR REPLACE INTO person_story(uid, text, model, input_hash, created_at, flags)"
                " VALUES (?, ?, 'teste-local', 'h', 1795000000, '[]')",
                (u, "Vocês trocaram mensagens ao longo dos anos sobre projetos em comum."),
            )
        c.commit()
        c.close()
        return {"written": len(uids or ()), "current": 0, "failed": 0}

    monkeypatch.setattr(story, "write_stories", fake_write_stories)

    show(browser, f"#/p/{uid}", "document.querySelector('#write-story')")
    card_text = browser.run("document.querySelector('#story-card').textContent")
    assert "Escrever história" in card_text and "contacts " not in card_text

    click(browser, "#write-story")
    browser.wait("document.querySelector('.story') && !document.querySelector('#write-story')")
    assert "projetos em comum" in browser.run("document.querySelector('.story').textContent")
    assert ("story", [uid]) in calls and ("tags", [uid]) in calls
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_dossier_write_story_says_so_when_the_local_model_does_not_answer(app, monkeypatch):
    from contacts import circles, cli, resolve, story, tags

    browser, _, _ = app
    rows = api(browser, "/api/people?size=40&circle=ranking")["rows"]
    uid = next(r["uid"] for r in rows if not r["not_person"] and not api(browser, f"/api/person/{r['uid']}")["story"])
    monkeypatch.setattr(cli, "main", lambda argv=None: None)
    monkeypatch.setattr(resolve, "apply_calibration", lambda _con: None)
    monkeypatch.setattr(circles, "build", lambda *_a, **_kw: None)
    monkeypatch.setattr(tags, "tag_people", lambda uids=None, **_kw: None)

    def model_off(*_a, **_kw):   # what the local model does when it is not running
        raise ConnectionError("modelo local desligado (simulado)")

    monkeypatch.setattr(story, "write", model_off)   # the real write_stories runs and skips the failure
    show(browser, f"#/p/{uid}", "document.querySelector('#write-story')")
    browser.run("document.querySelector('#toast') && document.querySelector('#toast').replaceChildren()")
    click(browser, "#write-story")
    browser.wait("document.querySelector('#story-status .jobbar.bad')", timeout=120)
    status = browser.run("document.querySelector('#story-status').textContent")
    assert "não foi escrita" in status and "modelo local" in status
    assert "História escrita" not in browser.run("document.querySelector('#toast').textContent")
    assert browser.run("!document.querySelector('#write-story').disabled")   # try again later
    assert api(browser, f"/api/person/{uid}")["story"] is None
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_map_hides_untagged_redistributes_and_places_topic_in_roles_card(app):
    browser, _, _ = app
    map_data = api(browser, "/api/map")
    total = len(map_data["points"])
    untagged = sum(1 for p in map_data["points"] if not p[5])
    tagged = total - untagged
    assert untagged > 0 and tagged > 0

    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    show(browser, "#/map", "document.querySelector('#canvas') && document.querySelector('#toggle-untagged')")

    # Topic selector lives inside the Roles card (when topics exist) — no standalone Topic card.
    assert browser.run("document.querySelectorAll('.map-layout aside.stack > section.card').length") == 2
    if map_data.get("topics"):
        assert browser.run("!!document.querySelector('#map-roles-card #topic')") is True
    else:
        assert browser.run("!!document.querySelector('#topic')") is False

    assert browser.run("document.querySelector('#toggle-untagged').getAttribute('aria-pressed')") == "false"
    assert "Esconder sem papel" in browser.run("document.querySelector('#toggle-untagged').textContent")
    before_png = browser.run("document.querySelector('#canvas').toDataURL()")

    # Toggle on: hides untagged dots, redistributes sectors, updates subtitle & dims "sem papel" in legend.
    click(browser, "#toggle-untagged")
    assert browser.run("document.querySelector('#toggle-untagged').getAttribute('aria-pressed')") == "true"
    assert browser.run("document.querySelector('#toggle-untagged').classList.contains('on')") is True
    assert "Mostrando só com papel" in browser.run("document.querySelector('#toggle-untagged').textContent")
    sub = browser.run("document.querySelector('#map-sub').textContent")
    assert f"{tagged} pessoa" in sub and f"({untagged} sem papel escondida" in sub
    assert browser.run("document.querySelector('#legend [data-role=\"none\"]').classList.contains('is-hidden')") is True
    assert browser.run("document.querySelector('#canvas').toDataURL()") != before_png

    # Clicking "sem papel" in legend while hidden automatically unhides and highlights it.
    click(browser, '#legend [data-role="none"]')
    assert browser.run("document.querySelector('#toggle-untagged').getAttribute('aria-pressed')") == "false"
    assert browser.run("document.querySelector('#legend [data-role=\"none\"]').classList.contains('on')") is True

    # Toggling hide on while "sem papel" is highlighted clears the stale role selection.
    click(browser, "#toggle-untagged")
    assert browser.run("document.querySelector('#toggle-untagged').getAttribute('aria-pressed')") == "true"
    assert browser.run("document.querySelector('#legend [data-role=\"none\"]').classList.contains('on')") is False
    assert browser.run("document.querySelector('#legend [data-role=\"none\"]').classList.contains('is-hidden')") is True

    assert browser.run("window.__errors") == []


def test_circles_list_how_it_works_collapsed_and_no_cli_commands(app):
    from contacts import circles, db

    browser, _, _ = app
    con = db.connect()
    circles.build(con, name_with_model=False)
    con.close()

    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    show(browser, "#/circles", "document.querySelector('.circle-card')")

    assert browser.run("document.querySelector('#circles-how').open") is False
    assert browser.run("document.querySelector('#circles-how > summary').textContent.trim()") == "Como funciona"
    click(browser, "#circles-how > summary")
    assert browser.run("document.querySelector('#circles-how').open") is True
    text = browser.run("document.querySelector('#view').textContent")
    assert "contacts " not in text and "uv run" not in text
    assert browser.run("window.__errors") == []


def test_circles_and_ties_empty_states_calculate_now(app, monkeypatch):
    from contacts import cli, db

    browser, _, _ = app
    # Skip full people rebuild so POST /api/people/rebuild runs real circles.build + ties.build quickly.
    monkeypatch.setattr(cli, "main", lambda argv=None: None)

    con = db.connect()
    con.execute("DROP TABLE IF EXISTS circles")
    con.execute("DROP TABLE IF EXISTS circle_members")
    con.execute("DROP TABLE IF EXISTS ties")
    con.commit()
    con.close()

    # Circles empty state: no CLI commands, "Calcular agora" posts to /api/people/rebuild and redraws list.
    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    show(browser, "#/circles", "document.querySelector('#calc-circles')")
    text = browser.run("document.querySelector('#view').textContent")
    assert "Calcular agora" in text and "contacts " not in text and "uv run" not in text
    assert browser.run("document.querySelectorAll('.circle-card').length") == 0
    click(browser, "#calc-circles")
    browser.wait("document.querySelectorAll('.circle-card').length > 0", timeout=20)
    assert browser.run("!!document.querySelector('#calc-circles')") is False

    # Ties empty state: drop ties table, click "Calcular agora", wait for rebuild job and painted graph.
    con = db.connect()
    con.execute("DROP TABLE IF EXISTS ties")
    con.commit()
    con.close()

    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/ties", "document.querySelector('#calc-ties')")
    text = browser.run("document.querySelector('#view').textContent")
    assert "Calcular agora" in text and "contacts " not in text and "uv run" not in text
    assert browser.run("!!document.querySelector('#ties-canvas')") is False
    click(browser, "#calc-ties")
    browser.wait("document.querySelector('#ties-canvas') && document.querySelector('#ties-canvas').width > 0", timeout=20)
    browser.wait("""(() => {
        const c = document.querySelector('#ties-canvas');
        if (!c || !c.width || !c.height) return false;
        const data = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
        for (let i = 3; i < data.length; i += 4) if (data[i] > 0) return true;
        return false;
    })()""")
    assert browser.run("window.__errors") == []


# ---------------------------------------------------------------- "Calcular agora" (Circles, Ties)

def _drop_circles_and_ties():
    from contacts import db

    con = db.connect()
    for table in ("circles", "circle_members", "ties"):
        con.execute(f"DROP TABLE IF EXISTS {table}")
    con.commit()
    con.close()


def _build_circles():
    from contacts import circles, db

    con = db.connect()
    circles.build(con, name_with_model=False)
    con.close()


def _held_rebuild(monkeypatch):
    """The rebuild keeps running until the test opens the gate (and leaves the people as they are),
    like a real base where it takes a minute or more."""
    from contacts import cli

    gate = threading.Event()

    def held(argv=None):
        gate.wait(20)

    monkeypatch.setattr(cli, "main", held)
    return gate


def _no_job_left(browser):
    browser.wait("fetch('/api/jobs/current').then(r => r.json()).then(j => !j.job)", timeout=20)


def test_calculate_now_comes_back_to_a_rebuild_still_running_and_redraws_when_it_ends(app, monkeypatch):
    browser, _, _ = app
    _drop_circles_and_ties()
    gate = _held_rebuild(monkeypatch)
    try:
        show(browser, "#/", "document.querySelector('#view .page')")
        browser.run("window.__errors = []")
        show(browser, "#/circles", "document.querySelector('#calc-circles')")
        # The button's icon is a button icon (size and color of its text), not the empty state's big grey one.
        assert browser.run("(() => { const s = getComputedStyle(document.querySelector('#calc-circles .icon'));"
                           " return [s.width, s.color]; })()") == [
            "15px", browser.run("getComputedStyle(document.querySelector('#calc-circles')).color")]
        click(browser, "#calc-circles")
        browser.wait("document.querySelector('#circles-job .jobbar:not(.bad)')")
        assert browser.run("document.querySelector('#calc-circles').disabled") is True

        # The owner leaves while it runs and comes back: the screen shows that job, and offers no second one.
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, "#/circles", "document.querySelector('#calc-circles')")
        assert browser.run("document.querySelector('#calc-circles').disabled") is True
        assert browser.run("!!document.querySelector('#circles-job .jobbar:not(.bad) .spin')") is True
        # The job's own label arrives with the page's first question about it.
        browser.wait("document.querySelector('#circles-job').textContent.includes('reconstruindo as pessoas')")

        gate.set()   # the job ends: the list draws itself, nobody has to leave and come back
        browser.wait("document.querySelectorAll('.circle-card').length > 0", timeout=20)
        assert "laços e círculos" in browser.run("document.querySelector('#toast').textContent")
        assert browser.run("window.__errors") == []
    finally:
        gate.set()
        _no_job_left(browser)


def test_calculate_now_waits_for_another_job_and_follows_a_rebuild_started_meanwhile(app, monkeypatch):
    from contacts.web import server

    browser, _, _ = app
    _drop_circles_and_ties()
    other = threading.Event()
    gate = _held_rebuild(monkeypatch)
    try:
        # Another kind of job is running when Ties opens: the button waits for it, saying which.
        server.JOBS.start("atualizar as fontes", lambda con, progress: other.wait(20), meta={"kind": "teste"})
        show(browser, "#/", "document.querySelector('#view .page')")
        browser.run("window.__errors = []")
        show(browser, "#/ties", "document.querySelector('#calc-ties')")
        assert browser.run("document.querySelector('#calc-ties').disabled") is True
        assert ("Esperando outro trabalho terminar: atualizar as fontes"
                in browser.run("document.querySelector('#ties-job').textContent"))
        other.set()   # it ends: the screen looks again, and the button is free
        browser.wait("document.querySelector('#calc-ties') && !document.querySelector('#calc-ties').disabled"
                     " && !document.querySelector('#ties-job .jobbar')")

        # A rebuild started elsewhere after the screen was drawn: the click is refused by the
        # server, and the screen follows that rebuild instead of showing an error.
        assert "job" in api(browser, "/api/people/rebuild", {})
        click(browser, "#calc-ties")
        browser.wait("document.querySelector('#ties-job .jobbar:not(.bad)')")
        assert browser.run("document.querySelector('#calc-ties').disabled") is True
        gate.set()
        browser.wait("document.querySelector('#ties-canvas') && document.querySelector('#ties-canvas').width > 0",
                     timeout=20)
        assert browser.run("window.__errors") == []
    finally:
        other.set()
        gate.set()
        _no_job_left(browser)


def test_calculate_now_says_when_the_circles_were_not_built_or_the_job_was_refused(app, monkeypatch):
    from contacts import circles, cli
    from contacts.web import actions, server

    browser, _, _ = app
    _drop_circles_and_ties()
    monkeypatch.setattr(cli, "main", lambda argv=None: None)

    def broken(*args, **kwargs):
        raise RuntimeError("falha inventada")

    monkeypatch.setattr(circles, "build", broken)
    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    for page, button, box, what in (("#/circles", "#calc-circles", "#circles-job", "os círculos"),
                                    ("#/ties", "#calc-ties", "#ties-job", "os laços")):
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, page, f"document.querySelector('{button}')")
        click(browser, button)
        # The rebuild itself ends well, but without the circles: no "Pronto", the screen says so.
        browser.wait(f"document.querySelector('{box} .jobbar.bad')", timeout=20)
        said = browser.run(f"document.querySelector('{box}').textContent")
        assert f"Não consegui calcular {what}" in said, said
        assert "Pronto" not in browser.run("document.querySelector('#toast').textContent")
        assert browser.run(f"document.querySelector('{button}').disabled") is False
    _no_job_left(browser)

    # The server refuses the job and none is running to follow: the reason shows, the button is free again.
    def refuse(*args, **kwargs):
        raise actions.BadRequest("já há um trabalho rodando: teste")

    monkeypatch.setattr(server.JOBS, "start", refuse)
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/circles", "document.querySelector('#calc-circles')")
    click(browser, "#calc-circles")
    browser.wait("document.querySelector('#circles-job .jobbar.bad')")
    assert "já há um trabalho rodando" in browser.run("document.querySelector('#circles-job').textContent")
    assert browser.run("document.querySelector('#calc-circles').disabled") is False
    assert browser.run("window.__errors") == []


def test_circles_all_hidden_and_circles_or_ties_built_but_empty(app):
    from contacts import db, ties

    browser, _, _ = app
    _build_circles()
    keys = [c["key"] for c in api(browser, "/api/circles")["circles"]]
    assert keys
    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    try:
        for key in keys:
            assert api(browser, f"/api/circles/{key}", {"hidden": True})["hidden"] is True
        # Every circle hidden: the list says so and how to see them, not "nenhum círculo".
        show(browser, "#/circles", "document.querySelector('#circles-list .empty')")
        said = browser.run("document.querySelector('#circles-list').textContent")
        assert "Todos os círculos estão ocultos." in said and "Marque a opção acima" in said
        assert browser.run("!!document.querySelector('#calc-circles')") is False
        click(browser, "#circles-hidden")
        browser.wait("document.querySelectorAll('.circle-card').length > 0")
    finally:
        for key in keys:
            api(browser, f"/api/circles/{key}", {"hidden": False})

    # Computed, but nothing came out: the empty state says why and offers to compute again.
    con = db.connect()
    ties.build(con)
    con.execute("DELETE FROM circle_members")
    con.execute("DELETE FROM circles")
    con.execute("DELETE FROM ties")
    con.commit()
    con.close()
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/circles", "document.querySelector('#calc-circles')")
    assert "Nenhum círculo encontrado." in browser.run("document.querySelector('#view').textContent")
    show(browser, "#/ties", "document.querySelector('#calc-ties')")
    assert "Nenhum laço encontrado nesta base." in browser.run("document.querySelector('#view').textContent")
    assert browser.run("window.__errors") == []
    _build_circles()


def test_circles_and_ties_ask_for_a_restart_when_their_module_is_missing(app, monkeypatch):
    from contacts.web import data

    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    real = data.optional
    monkeypatch.setattr(data, "optional", lambda name: None if name in ("circles", "ties") else real(name))
    # A rebuild cannot bring a module that does not load: no "Calcular agora", a restart.
    show(browser, "#/circles", "document.querySelector('#view .empty')")
    assert "Reinicie a interface" in browser.run("document.querySelector('#view').textContent")
    assert browser.run("!!document.querySelector('#calc-circles')") is False
    show(browser, "#/ties", "document.querySelector('#view .empty')")
    assert "Reinicie a interface" in browser.run("document.querySelector('#view').textContent")
    assert browser.run("!!document.querySelector('#calc-ties')") is False
    assert browser.run("window.__errors") == []


def test_job_polling_does_not_accumulate_across_screen_switches(app):
    import time

    from contacts.web import server

    browser, _, _ = app
    fake_id = "f" * 12
    fake = {"id": fake_id, "label": "trabalho longo teste", "detail": "Etapa 1/2…", "status": "running",
            "done": 0, "total": 2, "started": time.time(), "finished": None, "error": None,
            "result": None, "poll": None, "meta": {}}
    server.JOBS.items[fake_id] = fake
    try:
        # Count every /api/jobs/<fake_id> fetch made by the page.
        browser.run(f"""(() => {{
            if (!window.__origFetch) window.__origFetch = window.fetch.bind(window);
            window.__jobPolls = 0;
            window.fetch = (input, init) => {{
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (url.includes('/api/jobs/{fake_id}')) window.__jobPolls += 1;
                return window.__origFetch(input, init);
            }};
        }})()""")

        # Bounce Sources -> People -> Sources -> People -> Sources -> Preferences -> People.
        for _ in range(3):
            show(browser, "#/sources", "document.querySelector('#src-job .jobbar')")
            show(browser, "#/people", "document.querySelector('#q')")

        # While away from Sources/Preferences, active polls must stop completely.
        before_away = browser.run("window.__jobPolls")
        time.sleep(0.9)
        assert browser.run("window.__jobPolls") == before_away

        # Returning to Sources runs at most ONE 600ms polling loop (never 4 stacked loops!).
        show(browser, "#/sources", "document.querySelector('#src-job .jobbar')")
        browser.run("window.__jobPolls = 0")
        time.sleep(1.3)
        polls_on_fontes = browser.run("window.__jobPolls")
        assert 1 <= polls_on_fontes <= 3, f"expected 1-3 polls in 1.3s (1 loop @ 600ms), got {polls_on_fontes}"

        # Switching to Preferences cancels Sources's poll and keeps only 1 loop running.
        show(browser, "#/preferences", "document.querySelector('#set-status .jobbar')")
        browser.run("window.__jobPolls = 0")
        time.sleep(1.3)
        polls_on_prefs = browser.run("window.__jobPolls")
        assert 1 <= polls_on_prefs <= 3, f"expected 1-3 polls in 1.3s (1 loop @ 600ms), got {polls_on_prefs}"
    finally:
        fake["status"] = "done"
        browser.run("if (window.__origFetch) { window.fetch = window.__origFetch; delete window.__origFetch; }")
        show(browser, "#/", "document.querySelector('#view .page')")
        server.JOBS.items.pop(fake_id, None)
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_stars_multi_select_and_calib_doubt_merged_review(app):
    from contacts import db, resolve_calib

    browser, _, _ = app
    con = db.connect()
    resolve_calib.ensure_schema(con)

    # 1) Create a synthetic single-name star with 3 candidates, select 2 of them, confirm, and undo.
    hub_id = db.identity_id(con, "phone", "+5511988887777")
    c_ids = [db.identity_id(con, "email", f"clara{k}@estrela.example") for k in (1, 2, 3)]
    max_pid = con.execute("SELECT MAX(id) FROM people").fetchone()[0]
    p_hub = max_pid + 1
    p_cands = [max_pid + 2, max_pid + 3, max_pid + 4]
    con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, 'pstarhub', 'Clara', 0, 'pessoa')", (p_hub,))
    con.execute("INSERT INTO person_identities VALUES (?, ?)", (p_hub, hub_id))
    con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (?, 50.0, 50.0)", (p_hub,))
    for pid, iid, suffix in zip(p_cands, c_ids, ("Carvalhal", "Carvalhal Trabalho", "Corvelo")):
        con.execute("INSERT INTO people(id, uid, name, is_me, kind) VALUES (?, ?, ?, 0, 'pessoa')",
                    (pid, f"pstar{pid}", f"Clara {suffix}"))
        con.execute("INSERT INTO person_identities VALUES (?, ?)", (pid, iid))
        con.execute("INSERT INTO closeness(person_id, today, peak) VALUES (?, 15.0, 15.0)", (pid,))
    cand_rows = []
    for iid, prior in zip(c_ids, (0.72, 0.65, 0.50)):
        a, b = min(hub_id, iid), max(hub_id, iid)
        cur = con.execute(
            "INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
            " VALUES ('pstarhub', 'pstar', ?, ?, '{\"evidence\":\"first_only\",\"relation\":\"first_only\",\"names\":\"agree\"}', ?, 'pending', 0)",
            (a, b, prior),
        )
        cand_rows.append(cur.lastrowid)

    # 2) Flag the last weak merge in person_merges as calibration band='low' and tie its closeness with #1
    # so calibration doubt breaks the closeness tie and rises to #1 in "O sistema juntou".
    merged_before = api(browser, "/api/review/merged?limit=40")["items"]
    assert len(merged_before) >= 2
    top_pid = con.execute("SELECT id FROM people WHERE uid = ?", (merged_before[0]["uid"],)).fetchone()[0]
    top_close = con.execute("SELECT today, peak FROM closeness WHERE person_id = ?", (top_pid,)).fetchone()
    target_merge = merged_before[-1]
    target_pid = con.execute("SELECT id FROM people WHERE uid = ?", (target_merge["uid"],)).fetchone()[0]
    prev_target_close = con.execute("SELECT * FROM closeness WHERE person_id = ?", (target_pid,)).fetchone()
    if top_close:
        con.execute("UPDATE closeness SET today = ?, peak = ? WHERE person_id = ?",
                    (top_close[0], top_close[1], target_pid))
    t_a, t_b = min(target_merge["ident_a"], target_merge["ident_b"]), max(target_merge["ident_a"], target_merge["ident_b"])
    existing_mc = con.execute(
        "SELECT id FROM match_candidates WHERE ident_a = ? AND ident_b = ?", (t_a, t_b)
    ).fetchone()
    inserted_mc = None
    if existing_mc:
        target_cid = existing_mc[0]
    else:
        target_cid = con.execute(
            "INSERT INTO match_candidates(uid_a, uid_b, ident_a, ident_b, features, prior, status, created_at)"
            " VALUES (?, ?, ?, ?, '{\"evidence\":\"name\",\"relation\":\"same\"}', 0.80, 'auto', 0)",
            (target_merge["uid"], target_merge["uid"], t_a, t_b),
        ).lastrowid
        inserted_mc = target_cid
    prev_cal_state = con.execute("SELECT * FROM match_calibration_state").fetchall()
    prev_cal_rows = con.execute("SELECT * FROM match_calibration").fetchall()
    con.execute(
        "INSERT OR REPLACE INTO match_calibration_state"
        " (id, input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at)"
        " VALUES (1, 'test', 1, 20, 20, 0.95, 0.05, 0.20, 0.90, '{}', 1)"
    )
    con.execute(
        "INSERT OR REPLACE INTO match_calibration(candidate_id, p_cal, band, reason, updated_at)"
        " VALUES (?, 0.07, 'low', 'calibrado como diferentes: nome comum', 1)",
        (target_cid,),
    )
    con.commit()
    try:
        # Test E7 multi-select in "Quem é esta?"
        show(browser, "#/review/duplicates", "document.querySelector('[data-mode=\"estrelas\"]')")
        click(browser, '[data-mode="estrelas"]')
        browser.wait("document.querySelectorAll('[data-star-toggle]').length >= 3")
        # Nothing marked: each card still resolves in one click, and there is no pick bar yet.
        assert browser.run(f"!document.querySelector('[data-star-pick=\"{c_ids[0]}\"]').hidden") is True
        assert browser.run("document.querySelector('[data-star-bar]').hidden") is True
        click(browser, f'[data-star-toggle="{c_ids[0]}"]')
        click(browser, f'[data-star-toggle="{c_ids[1]}"]')
        browser.wait("document.querySelectorAll('.star-cand.selected').length === 2")
        assert "Confirmar escolha (2)" in browser.run("document.querySelector('[data-star-confirm]').textContent")
        assert browser.run("document.querySelector('[data-star-confirm]').disabled") is False
        # With marks, the one-click buttons step aside (no click drops the marked ones).
        assert browser.run("[...document.querySelectorAll('.star-cand [data-star-pick]')].every(b => b.hidden)") is True

        # On a phone, the confirmation stays in view after marking the last card.
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        try:
            click(browser, f'[data-star-toggle="{c_ids[2]}"]')
            browser.run(f"document.querySelector('[data-star-card=\"{c_ids[2]}\"]').scrollIntoView({{block: 'end'}})")
            in_view = ("(() => { const r = document.querySelector('[data-star-confirm]').getBoundingClientRect();"
                       " return r.top >= 0 && r.bottom <= innerHeight && r.width > 0; })()")
            browser.wait(in_view)
            browser.run("scrollTo(0, 0)")
            browser.wait(in_view)
        finally:
            browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        click(browser, f'[data-star-toggle="{c_ids[2]}"]')   # unmark the third again
        browser.wait("document.querySelectorAll('.star-cand.selected').length === 2")
        click(browser, "[data-star-confirm]")
        browser.wait("document.querySelector('#toast.show button')")
        # Chosen-chosen pair was confirmed in link_decisions!
        pair_cc = (min(c_ids[0], c_ids[1]), max(c_ids[0], c_ids[1]))
        assert con.execute("SELECT same FROM link_decisions WHERE a = ? AND b = ?", pair_cc).fetchone() == (1,)
        # Clicking Desfazer reverts every pair cleanly, including chosen-chosen!
        click(browser, "#toast button")
        browser.wait("document.querySelectorAll('[data-star-toggle]').length >= 3")
        assert con.execute("SELECT same FROM link_decisions WHERE a = ? AND b = ?", pair_cc).fetchone() is None

        # The common case is still one click: "É esta pessoa" on the third card.
        browser.wait("document.querySelector('[data-star-bar]').hidden")
        click(browser, f'[data-star-pick="{c_ids[2]}"]')
        pair_h3 = (min(hub_id, c_ids[2]), max(hub_id, c_ids[2]))
        browser.wait(f"!document.querySelector('[data-star-card=\"{c_ids[2]}\"]') && document.querySelector('#toast.show button')")
        assert con.execute("SELECT same FROM link_decisions WHERE a = ? AND b = ?", pair_h3).fetchone() == (1,)
        click(browser, "#toast button")
        browser.wait("document.querySelectorAll('[data-star-toggle]').length >= 3")
        assert con.execute("SELECT same FROM link_decisions WHERE a = ? AND b = ?", pair_h3).fetchone() is None

        # Test E8 calibration-doubted auto-merge breaking the closeness tie to #1 in "O sistema juntou"
        show(browser, "#/review/merged", "document.querySelector('.merged-card')")
        first_key = browser.run("document.querySelector('.merged-card').dataset.key")
        assert first_key == target_merge["key"]
        assert browser.run("document.querySelector('.merged-card').classList.contains('merged-doubt')") is True
        doubt_text = browser.run("document.querySelector('.merged-card [data-calib-doubt]').textContent")
        assert "calibração duvida" in doubt_text
        calib_li = browser.run("(() => { const el = document.querySelector('.merged-card ul.evidence li:last-child');"
                               " return el && {text: el.textContent, title: el.getAttribute('title'), isCalib: el.hasAttribute('data-calib-fact')}; })()")
        assert calib_li and calib_li["isCalib"] is True
        assert "Em casos parecidos que você já decidiu, a chance era 7%" in calib_li["text"]
        assert "calibrado como diferentes: nome comum" in calib_li["title"]
    finally:
        if prev_target_close:
            con.execute("DELETE FROM closeness WHERE person_id = ?", (target_pid,))
            con.execute("INSERT INTO closeness VALUES (?,?,?,?,?,?,?,?)", prev_target_close)
        con.execute("DELETE FROM match_calibration")
        con.execute("DELETE FROM match_calibration_state")
        if prev_cal_state:
            con.executemany("INSERT INTO match_calibration_state VALUES (?,?,?,?,?,?,?,?,?,?,?)", prev_cal_state)
        if prev_cal_rows:
            con.executemany("INSERT INTO match_calibration VALUES (?,?,?,?,?)", prev_cal_rows)
        if inserted_mc:
            con.execute("DELETE FROM match_candidates WHERE id = ?", (inserted_mc,))
        all_synth_ids = [hub_id, *c_ids]
        con.execute("DELETE FROM link_decisions WHERE a IN (SELECT value FROM json_each(?)) OR b IN (SELECT value FROM json_each(?))",
                    (json.dumps(all_synth_ids), json.dumps(all_synth_ids)))
        con.execute("DELETE FROM match_candidates WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(cand_rows),))
        all_pids = [p_hub, *p_cands]
        con.execute("DELETE FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))", (json.dumps(all_pids),))
        con.execute("DELETE FROM person_identities WHERE person_id IN (SELECT value FROM json_each(?))", (json.dumps(all_pids),))
        con.execute("DELETE FROM people WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(all_pids),))
        con.execute("DELETE FROM identities WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(all_synth_ids),))
        con.commit()
        con.close()
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_people_dossier_and_review_render_in_english(app):
    """People, Profile (including the back label saved in sessionStorage by the drawer) and every
    tab of Review show English UI text when switched to English, with no errors."""
    browser, _, _ = app
    show(browser, "#/people", "document.querySelectorAll('table.data tbody tr').length > 0")
    browser.run("window.__errors = []")
    try:
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en' && document.querySelector('#view h1')?.textContent === 'People'"
                     " && document.querySelectorAll('table.data tbody tr').length > 0")
        people_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("People", "Cooled off", "No role", "No working email", "Possible duplicates",
                         "With closeness", "More filters", "Last contact", "Channels"):
            assert expected in people_text, expected
        for leftover in ("Esfriaram", "Sem papel", "Mais filtros", "Último contato", "Próxima"):
            assert leftover not in people_text, leftover

        # Open drawer -> Open full screen: sessionStorage stores msgid "Pessoas", Profile displays "People".
        uid = browser.run("document.querySelector('table.data tbody tr').dataset.uid")
        browser.run("document.querySelector('table.data tbody tr td:nth-child(2)').click()")
        browser.wait(f"document.querySelector('#drawer:not([hidden])')?.dataset.loaded === {json.dumps(uid)}")
        click(browser, "#drawer [data-drawer-full]")
        browser.wait(f"location.hash === '#/p/{uid}' && document.querySelector('#view a.back')")
        assert browser.run("JSON.parse(sessionStorage.getItem('voltar') || '{}').label") == "Pessoas"
        assert browser.run("document.querySelector('#view a.back').textContent.trim()") == "People"
        assert browser.run("document.title").endswith("· Saudade")
        dossier_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("Over the years", "Identities", "Who they are to you", "Do not contact", "What it is", "Ask about this person"):
            assert expected in dossier_text, expected
        for leftover in ("Ao longo dos anos", "Quem é para você", "Não contatar", "Pergunte sobre esta pessoa"):
            assert leftover not in dossier_text, leftover

        # Review: pairs, uncertain roles, auto-merged, relations, and quality tabs in English.
        show(browser, "#/review/duplicates", "document.querySelector('[data-same]')")
        rev_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("Review", "Same person?", "Uncertain roles", "Auto-merged", "Relations", "Quality",
                         "Apply my decisions now", "Same person", "Different people", "Skip"):
            assert expected in rev_text, expected
        for leftover in ("Mesma pessoa?", "Papéis incertos", "Aplicar minhas decisões agora", "Pessoas diferentes"):
            assert leftover not in rev_text, leftover

        show(browser, "#/review/roles", "document.querySelector('.role-card, #body .empty')")
        roles_text = browser.run("document.querySelector('#body').textContent")
        assert ("Confirm" in roles_text and "Skip" in roles_text) or "No uncertain roles" in roles_text
        assert "Confirmar" not in roles_text and "Pular" not in roles_text

        show(browser, "#/review/merged", "document.querySelector('.merged-card, #body .empty')")
        merged_text = browser.run("document.querySelector('#body').textContent")
        assert "merged because:" in merged_text or "No weak merges to review." in merged_text
        assert "juntadas porque:" not in merged_text

        show(browser, "#/review/relations", "document.querySelector('#deduce')")
        rel_text = browser.run("document.querySelector('#body').textContent")
        assert "Deduce kinship" in rel_text and "Deduzir parentescos" not in rel_text

        show(browser, "#/review/quality", "document.querySelector('.card.quality')")
        qual_text = browser.run("document.querySelector('#body').textContent")
        for expected in ("Your marks", "Your decisions", "Your comments"):
            assert expected in qual_text, expected
        for leftover in ("Suas marcas", "Suas decisões", "Seus comentários"):
            assert leftover not in qual_text, leftover
    finally:
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")


def test_outreach_preferences_sources_and_ask_render_in_english_and_switch_live_from_preferences(app):
    """Saving `interface_language` in Preferences switches the page live to English, and Outreach
    (list, new form, detail), Preferences, Sources and Ask render their translated UI texts."""
    browser, _, _ = app
    cid, _ = _campaign_row(browser)
    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    try:
        # Switching interface_language in Preferences updates the whole page live without a reload.
        show(browser, "#/preferences", "document.querySelector('select[data-key=\"interface_language\"]')")
        browser.run("window.__samePageI2 = true")
        browser.run("""(() => {
            const sel = document.querySelector('select[data-key="interface_language"]');
            sel.value = 'en';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        })()""")
        click(browser, "#set-save")
        browser.wait("document.documentElement.lang === 'en' && document.querySelector('#view h1')?.textContent === 'Preferences'")
        assert browser.run("window.__samePageI2") is True
        prefs_text = browser.run("document.querySelector('#view').textContent")
        assert "Only what I changed" in prefs_text and "Expand all" in prefs_text
        assert browser.run("document.querySelector('#set-search').placeholder") == "Search preferences…"

        # Outreach: list, new-campaign form and campaign detail.
        show(browser, "#/outreach", "document.querySelector('.camp-list')")
        share_list = browser.run("document.querySelector('#view').textContent")
        assert "Outreach" in share_list and "New campaign" in share_list and "Reconnect" in share_list
        assert "people" in share_list and "drafts" in share_list

        show(browser, "#/outreach/new", "document.querySelector('#new')")
        share_new = browser.run("document.querySelector('#view').textContent")
        assert "New campaign" in share_new and "Read from link" in share_new and "Create and choose people" in share_new

        show(browser, f"#/outreach/{cid}", "document.querySelector('[data-filter]')")
        share_detail = browser.run("document.querySelector('#view').textContent")
        assert "Choose people again" in share_detail and "Generate drafts" in share_detail
        assert browser.run("document.querySelector('[data-filter=\"pendentes\"]').textContent") == "pending"
        assert browser.run("document.querySelector('[data-filter=\"todos\"]').textContent") == "all"

        # Sources.
        show(browser, "#/sources", "document.querySelector('#src-run-all')")
        sources_text = browser.run("document.querySelector('#view').textContent")
        assert "Sources" in sources_text and "Update all" in sources_text and "Quick steps" in sources_text
        assert "Contact methods" in sources_text and "Address book" in sources_text

        # Ask.
        show(browser, "#/ask", "document.querySelector('#ask-q')")
        ask_text = browser.run("document.querySelector('#view').textContent")
        assert "Ask" in ask_text and "Your question" in ask_text and "include groups" in ask_text
        assert "Examples:" in ask_text

        # Resetting interface_language to default ("auto" -> Portuguese) switches back live too.
        show(browser, "#/preferences", "document.querySelector('[data-default=\"interface_language\"]')")
        click(browser, '[data-default="interface_language"]')
        browser.wait("document.documentElement.lang === 'pt-BR' && document.querySelector('#view h1')?.textContent === 'Preferências'")
        assert browser.run("window.__samePageI2") is True
    finally:
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        api(browser, "/api/preferences", {"values": {"interface_language": "auto"}})
        show(browser, "#/", "document.querySelector('#view .page')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_home_and_visualizations_render_in_english(app):
    """Home, Map, Ties, Circles (list and detail) and Companies (list and detail) render
    their UI copy in English when the interface language is switched, with lazy source names."""
    from contacts import circles, db, ties

    browser, _, _ = app
    con = db.connect()
    circles.build(con, name_with_model=False)
    ties.build(con)
    con.close()
    circle_key = api(browser, "/api/circles")["circles"][0]["key"]
    org_uid = api(browser, "/api/companies?size=1")["rows"][0]["uid"]

    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    click(browser, '.lang-switch [data-lang="en"]')
    browser.wait("document.documentElement.lang === 'en' && document.querySelector('#view h1')?.textContent === 'Home'")
    try:
        # Home
        home = browser.run("document.querySelector('#view').textContent")
        for expected in ("Home", "Share something", "What needs you", "Active campaigns", "Close today", "Sources"):
            assert expected in home, expected
        for leaked in ("O que precisa de você", "Campanhas em andamento", "Divulgar algo"):
            assert leaked not in home, leaked
        # SOURCE_NAME / sourceName translate lazily when switching language
        assert browser.run("import('/static/views/home.js').then(m => [m.sourceName('agenda'), m.SOURCE_NAME.agenda, m.sourceName('email')])") == [
            "Address book", "Address book", "Email",
        ]

        # Map
        show(browser, "#/map", "document.querySelector('#canvas') && document.querySelector('#map-roles-card')")
        map_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("Map", "Closer to the center", "Roles", "Circles", "Hide without a role"):
            assert expected in map_text, expected
        assert "Esconder sem papel" not in map_text

        # Ties
        show(browser, "#/ties", "document.querySelector('#ties-canvas')")
        ties_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("Ties", "One person", "Distance between two people", "How to read"):
            assert expected in ties_text, expected
        assert "Como ler" not in ties_text

        # Circles (list and detail)
        show(browser, "#/circles", "document.querySelector('.circle-card')")
        circles_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("Circles", "Most present today", "How it works"):
            assert expected in circles_text, expected
        assert "Como funciona" not in circles_text

        show(browser, f"#/circles/{circle_key}", "document.querySelector('#circle-rename')")
        circle_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("What defines this circle", "View as graph", "Last contact"):
            assert expected in circle_text, expected
        assert browser.run("document.title").endswith("· Saudade")

        # Companies (list and detail)
        show(browser, "#/companies", "document.querySelector('table.orgs tbody tr')")
        orgs_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("Companies", "Company or service", "Your people there", "Why", "received", "sent"):
            assert expected in orgs_text, expected
        assert "Suas pessoas lá" not in orgs_text

        show(browser, f"#/companies/{org_uid}", "document.querySelector('#is-person, #is-org')")
        org_text = browser.run("document.querySelector('#view').textContent")
        for expected in ("History", "They wrote", "You wrote", "Addresses"):
            assert expected in org_text, expected
        assert "Eles escreveram" not in org_text
    finally:
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_divulgar_campaign_detail_groups_dnc_and_codes_in_english(app):
    """In English, Outreach campaign detail renders localized tier_labels, person & group
    reasons, left-out reasons, DNC badge via neutral `excluded_code === 'dnc'`, and group-covered
    skip notes (`reached via group ...`) with zero leftover Portuguese campaign strings."""
    browser, _, _ = app
    cid, rows = _campaign_row(browser, status="sugerido", excluded=None)
    detail_pt = api(browser, f"/api/campaigns/{cid}")
    group = next(g for g in detail_pt["groups"] if g["status"] == "sugerido" and not g["excluded"])
    gkey = group["key"]
    waiting_in_group = [
        e["uid"] for e in detail_pt["people"]
        if e["status"] == "sugerido" and not e["edited"] and any(g["key"] == gkey for g in e.get("groups", []))
    ]
    assert waiting_in_group
    # Pick a suggested person outside the group to test DNC badge rendering in English.
    dnc_uid = next((r["uid"] for r in rows if r["uid"] not in waiting_in_group), rows[0]["uid"])

    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    dnc_marked = False
    group_sent = False
    try:
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'en')")

        # Open campaign detail in English and verify server-driven campaign strings are English.
        show(browser, "#/outreach", "document.querySelector('.camp-list')")
        show(browser, f"#/outreach/{cid}", "document.querySelector('[data-filter]')")
        detail_en = api(browser, f"/api/campaigns/{cid}")
        assert detail_en["tier_labels"] == {"proximos": "close today", "reconectar": "reconnect", "relevantes": "by topic"}
        assert detail_en["skip_reasons"] == ["don't know anymore", "company", "ex", "wrong channel"]

        page_text = browser.run("document.querySelector('#view').textContent")
        assert "close today" in page_text
        assert "active chat:" in page_text
        for pt_leftover in ("perto hoje", "pelo tema", "você escreve aqui", "conversa viva:", "recebeu pelo grupo"):
            assert pt_leftover not in page_text, pt_leftover

        # Mark one person DNC -> neutral excluded_code === "dnc" renders "do not contact" (not doubled).
        assert api(browser, f"/api/person/{dnc_uid}/dnc", {"value": True})["dnc"] is True
        dnc_marked = True
        show(browser, "#/outreach", "document.querySelector('.camp-list')")
        show(browser, f"#/outreach/{cid}", "document.querySelector('[data-filter]')")
        click(browser, '[data-filter="todos"]')
        dnc_card = f'[data-uid="{dnc_uid}"]'
        browser.wait(f"document.querySelector({json.dumps(dnc_card + ' .flag.bad')})")
        badge = browser.run(f"document.querySelector({json.dumps(dnc_card + ' .flag.bad')}).textContent.trim()")
        assert badge == "do not contact", badge
        assert "não contatar" not in browser.run(f"document.querySelector({json.dumps(dnc_card)}).textContent")

        # Mark group sent -> waiting members get English skip note "reached via group ...", undo restores them.
        gcard = f"document.querySelector('[data-group=\"' + CSS.escape({json.dumps(gkey)}) + '\"]')"
        browser.run(f"{gcard}.querySelector('[data-group-status=\"enviado\"]').click()")
        group_sent = True
        done = f"fetch('/api/campaigns/{cid}').then(r => r.json())"
        browser.wait(
            f"{done}.then(d => d.people.filter(e => {json.dumps(waiting_in_group)}.includes(e.uid))"
            ".every(e => e.status === 'pulado' && e.note.startsWith('reached via group')))"
        )
        click(browser, '[data-filter="pulados"]')
        member_card = f'[data-uid="{waiting_in_group[0]}"]'
        browser.wait(f"document.querySelector({json.dumps(member_card)})")
        member_text = browser.run(f"document.querySelector({json.dumps(member_card)}).textContent")
        assert "reached via group" in member_text and "recebeu pelo grupo" not in member_text

        browser.run(f"{gcard}.querySelector('[data-group-status=\"sugerido\"]').click()")
        browser.wait(
            f"{done}.then(d => d.people.filter(e => {json.dumps(waiting_in_group)}.includes(e.uid))"
            ".every(e => e.status === 'sugerido'))"
        )
        group_sent = False
    finally:
        if group_sent:
            api(browser, f"/api/campaigns/{cid}/groups", {"key": gkey, "status": "sugerido"})
        if dnc_marked:
            api(browser, f"/api/person/{dnc_uid}/dnc", {"value": False})
            api(browser, f"/api/campaigns/{cid}/people/{dnc_uid}", {"status": "sugerido"})
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_ask_answers_in_english_with_understood_notes_and_table(app, monkeypatch):
    """Asking questions on #/ask in English renders English answers, 'I understood:',
    notes ('Not used:'), and table headers/actions with zero leftover Portuguese."""
    from contacts import memoria

    def model_off(*args, **kwargs):
        raise OSError("model off in browser test")

    monkeypatch.setattr(memoria, "_plan_chat", model_off)
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    browser.run("window.__errors = []")
    click(browser, '.lang-switch [data-lang="en"]')
    browser.wait("document.documentElement.lang === 'en' && document.querySelector('#view h1')?.textContent === 'Home'")
    try:
        show(browser, "#/ask", "document.querySelector('#ask-q')")

        def ask_and_wait(question: str, ready_js: str):
            browser.run(f"""(() => {{
                const box = document.querySelector('#ask-q');
                box.value = {json.dumps(question)};
                box.dispatchEvent(new Event('input', {{ bubbles: true }}));
                document.querySelector('#ask-go').click();
            }})()""")
            browser.wait(ready_js)

        # 1) Singular closeness question in English
        ask_and_wait(
            "who is the most important person in my life today",
            "document.querySelector('#ask-out .answer')?.textContent.includes('I understood:') && document.querySelector('#ask-list li')",
        )
        out = browser.run("document.querySelector('#ask-out').textContent")
        assert "I understood: the person closest to you today." in out
        assert "It is " in out and "exact database count" in out
        assert "closeness " in out and "/100" in out
        for leaked in ("Entendi:", "Depois vêm", "proximidade", "contagem exata"):
            assert leaked not in out, leaked

        # 2) List question with stream P multi-role & preserved comparator ("at least 2 messages")
        ask_and_wait(
            "emails of friends and family who sent me at least 2 messages",
            "document.querySelector('#ask-out .answer')?.textContent.includes('at least 2 messages')",
        )
        out2 = browser.run("document.querySelector('#ask-out').textContent")
        assert "I understood:" in out2 and "with the role “friend” or “family”" in out2
        assert "at least 2 messages" in out2 and "more than 1" not in out2
        if browser.run("!!document.querySelector('#ask-people table.data')"):
            headers = browser.run("[...document.querySelectorAll('#ask-people th')].map(el => el.textContent.trim())")
            assert headers == ["Name", "Email", "Sent", "Received", "Last contact"]
            assert "copy emails (one per line)" in out2 and "download CSV" in out2
        for leaked in ("Entendi:", "Enviadas", "Recebidas", "Último contato", "Não usei"):
            assert leaked not in out2, leaked

        # 3) Unused words note renders in English ("Not used:")
        ask_and_wait(
            "friends who like jazz",
            "document.querySelector('[data-note=\"unused\"]')?.textContent.includes('Not used:')",
        )
        note = browser.run("document.querySelector('[data-note=\"unused\"]').textContent")
        assert "Not used:" in note and "jazz" in note and "Não usei" not in note
    finally:
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_merged_review_clues_circles_org_band_and_english_facts(app):
    """#/review/merged orders by closeness with circle badges, leaves out company merges with a
    discreet notice + 'com empresa' band, and shows profile names, periods, shared groups and
    structured facts in both Portuguese and English."""
    browser, _, _ = app
    browser.run("window.__errors = []")
    show(browser, "#/review/merged", "document.querySelector('.merged-card')")

    # Portuguese checks: org notice + band, circle chip, judge merge clues (profile name, period, shared group, facts).
    pt_notice = browser.run("document.querySelector('[data-orgs-left-out]')?.textContent || ''")
    assert "junção com empresa ficou fora desta lista" in pt_notice
    assert "com empresa ·" in browser.run("document.querySelector('[data-band=\"org\"]')?.textContent || ''")
    assert browser.run("!!document.querySelector('.merged-card [data-circle]')") is True

    # Filter to the 'judge' band to inspect the number-change WhatsApp profile merge directly.
    click(browser, '[data-band="judge"]')
    browser.wait("document.querySelector('.merged-card')?.textContent.includes('o modelo local comparou os dois')")
    judge_pt = browser.run("document.querySelector('.merged-card').textContent")
    assert "(sem nome)" not in judge_pt
    assert 'se apresenta como "' in judge_pt and "no WhatsApp" in judge_pt
    assert "conversas" in judge_pt and "mensagens" in judge_pt
    assert "grupo em comum:" in judge_pt
    assert "o que você salvou na agenda" in judge_pt
    assert "parece troca de número" in judge_pt

    # Two bands clicked one after the other: the list under the chosen band is that band's own,
    # even when the answer for the band clicked first arrives last.
    browser.run("""(() => {
        const real = window.fetch;
        window.__slowJudge = real;
        window.fetch = (url, ...rest) => String(url).includes('evidence=judge')
            ? new Promise((done) => setTimeout(() => done(real(url, ...rest)), 700)) : real(url, ...rest);
    })()""")
    click(browser, '[data-band=""]')
    browser.wait("document.querySelector('[data-band=\"\"]').classList.contains('on')")
    click(browser, '[data-band="judge"]')
    click(browser, '[data-band="org"]')
    browser.wait("document.querySelector('[data-band=\"org\"]').classList.contains('on') && "
                 "document.querySelector('.merged-card')?.textContent.includes('clinica-modelo.example')")
    browser.run("new Promise((done) => setTimeout(done, 1100))")
    assert browser.run("document.querySelector('[data-band=\"org\"]').classList.contains('on')") is True
    assert "clinica-modelo.example" in browser.run("document.querySelector('.merged-card').textContent")
    browser.run("window.fetch = window.__slowJudge")
    click(browser, '[data-band=""]')
    browser.wait("document.querySelector('[data-band=\"\"]').classList.contains('on') && "
                 "document.querySelector('[data-orgs-left-out]')")

    # Clicking 'com empresa' shows the left-out desk-address merge and hides the main-list notice.
    click(browser, '[data-band="org"]')
    # Wait for the new band's own card: the card of the band before stays until the list redraws.
    browser.wait("document.querySelector('[data-band=\"org\"]').classList.contains('on') && "
                 "document.querySelector('.merged-card')?.textContent.includes('clinica-modelo.example')")
    assert browser.run("!document.querySelector('[data-orgs-left-out]')") is True

    # Switch to English: everything on #/review/merged (including facts and bands) renders in English.
    try:
        click(browser, '[data-band=""]')
        browser.wait("document.querySelector('[data-orgs-left-out]')")
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en' && document.querySelector('[data-orgs-left-out]')?.textContent.includes('left out of this list')")
        en_body = browser.run("document.querySelector('#body').textContent")
        assert "with company ·" in en_body
        assert "left out of this list" in en_body
        assert "ficou fora desta lista" not in en_body

        click(browser, '[data-band="judge"]')
        browser.wait("document.querySelector('.merged-card')?.textContent.includes('local model compared')")
        judge_en = browser.run("document.querySelector('.merged-card').textContent")
        assert "(unnamed)" not in judge_en and "(sem nome)" not in judge_en
        assert 'goes by "' in judge_en and "on WhatsApp" in judge_en
        assert "conversations" in judge_en and "messages" in judge_en
        assert "shared group:" in judge_en
        assert "saved in your contacts" in judge_en
        assert "looks like a number change" in judge_en
        for leaked in ("se apresenta como", "grupo em comum:", "parece troca de número", "salvou na agenda"):
            assert leaked not in judge_en, leaked
    finally:
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_community_context_pair_and_star_in_review_pt_and_en(app):
    """#/review/duplicates displays the completing-community context fact alongside profile links
    (LinkedIn) in both Portuguese and English, and groups multi-candidate context matches in stars."""
    from contacts import db

    browser, _, _ = app
    browser.run("window.__errors = []")
    con = db.connect()
    row = con.execute(
        "SELECT mc.id FROM match_candidates mc"
        " JOIN person_identities pi ON pi.identity_id IN (mc.ident_a, mc.ident_b)"
        " JOIN people p ON p.id = pi.person_id"
        " WHERE json_extract(mc.features, '$.context.unique') = 1 AND mc.status = 'pending'"
        "   AND p.name = 'Lívia Exemplo Tavares' LIMIT 1"
    ).fetchone()
    row_full = con.execute(
        "SELECT mc.id FROM match_candidates mc"
        " JOIN person_identities pi ON pi.identity_id IN (mc.ident_a, mc.ident_b)"
        " JOIN people p ON p.id = pi.person_id"
        " WHERE json_extract(mc.features, '$.context.unique') = 1 AND mc.status = 'pending'"
        "   AND json_extract(mc.features, '$.relation') = 'same' AND p.name = 'Ana Silva' LIMIT 1"
    ).fetchone()
    con.close()
    assert row is not None, "demo must include the unique community-context Lívia pair"
    assert row_full is not None, "demo must include the unique full-name community-context pair"
    cid = row[0]
    cid_full = row_full[0]

    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, f"#/review/duplicates?pair={cid}", "document.querySelector('[data-same]')")
    pt_body = browser.run("document.querySelector('#body').textContent")
    assert "Lívia Exemplo Tavares" in pt_body and "Lívia" in pt_body
    assert "evidência principal: só primeiro nome" in pt_body
    assert "está num grupo de conversa e" in pt_body
    assert "numa lista ou conversa de e-mail que têm" in pt_body
    assert "ninguém mais tem esse primeiro nome." in pt_body
    assert browser.run("!!document.querySelector('.side-card .ctx-profiles a.ctx-prof[href*=\"linkedin\"]')") is True

    # Full-name community-context pair (from rewritten "X via Group" Reply-To list member):
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, f"#/review/duplicates?pair={cid_full}", "document.querySelector('[data-same]')")
    pt_full = browser.run("document.querySelector('#body').textContent")
    assert "Ana Silva" in pt_full
    assert "ninguém mais tem esse nome." in pt_full
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, f"#/review/duplicates?pair={cid}", "document.querySelector('[data-same]')")

    # Multi-candidate Bruno pair appears in "Quem é esta?" with the context clue and profile links.
    click(browser, '[data-mode="estrelas"]')
    browser.wait("document.querySelectorAll('[data-star-card]').length >= 2")
    star_pt = browser.run("document.querySelector('#body').textContent")
    for _ in range(5):
        if "Bruno Exemplo Costa" in star_pt:
            break
        click(browser, "[data-star-skip]")
        browser.wait("document.querySelectorAll('[data-star-card]').length >= 2")
        star_pt = browser.run("document.querySelector('#body').textContent")
    assert "Bruno Exemplo Costa" in star_pt and "Bruno Exemplo Nogueira" in star_pt
    assert "outra pessoa tem esse primeiro nome." in star_pt
    assert browser.run("!!document.querySelector('.star-cand .ctx-profiles a.ctx-prof[href*=\"linkedin\"]')") is True

    try:
        click(browser, '[data-mode="pares"]')
        browser.wait("document.querySelector('[data-same]')")
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en' && document.querySelector('#body')?.textContent.includes('nobody else has this first name.')")
        en_body = browser.run("document.querySelector('#body').textContent")
        assert "main evidence: first name only" in en_body
        assert "is in a group chat and" in en_body
        assert "on a mailing list or email thread that share" in en_body
        assert "nobody else has this first name." in en_body
        assert "first_only" not in en_body
        assert "ninguém mais tem esse primeiro nome" not in en_body
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, f"#/review/duplicates?pair={cid_full}", "document.querySelector('[data-same]')")
        en_full = browser.run("document.querySelector('#body').textContent")
        assert "Ana Silva" in en_full
        assert "nobody else has this name." in en_full
    finally:
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []



def test_circle_detail_copy_emails_and_download_csv_in_pt_and_en(app):
    """On #/circles/<key>, the owner can copy all members' live e-mails (one per line or
    comma-separated) and download a clean CSV (name,email), in PT and EN; a circle with zero
    contactable e-mails disables the buttons with a title explaining why."""
    import re
    from contacts import circles, db

    browser, _, _ = app
    con = db.connect()
    circles.build(con, name_with_model=False)
    # Create a temporary phone-only circle to exercise the zero-email disabled state.
    phone_only_rows = con.execute(
        "SELECT p.id, p.uid FROM people p WHERE p.is_me = 0 AND p.kind = 'pessoa'"
        " AND NOT EXISTS (SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        "                 WHERE pi.person_id = p.id AND i.kind = 'email') LIMIT 3"
    ).fetchall()
    assert len(phone_only_rows) >= 2
    next_cid = (con.execute("SELECT MAX(id) FROM circles").fetchone()[0] or 0) + 1
    con.execute(
        "INSERT INTO circles(id, key, name, auto_name, name_kind, size, n_close, n_present, presence, sources)"
        " VALUES (?, 'csememail', 'Grupo Só Telefone', 'Grupo Só Telefone', 'whatsapp', ?, 0, 0, 0, '[]')",
        (next_cid, len(phone_only_rows)),
    )
    con.executemany(
        "INSERT INTO circle_members(circle_id, person_id, uid, weight, core) VALUES (?, ?, ?, 1.0, 1)",
        [(next_cid, pid, uid) for pid, uid in phone_only_rows],
    )
    con.commit()
    con.close()

    listing = api(browser, "/api/circles")["circles"]
    chosen = next(c["key"] for c in listing if c["key"] != "csememail" and api(browser, f"/api/circles/{c['key']}")["emails"])
    orig_detail = api(browser, f"/api/circles/{chosen}")
    orig_name = orig_detail["name"] if orig_detail["renamed"] else ""

    try:
        api(browser, f"/api/circles/{chosen}", {"name": "Círculo Café & Chá / 2026!"})
        detail = api(browser, f"/api/circles/{chosen}")
        expected_emails = [e["email"] for e in detail["emails"]]
        assert len(expected_emails) > 0

        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, f"#/circles/{chosen}", "document.querySelector('#circle-emails')")
        bar_text = browser.run("document.querySelector('#circle-emails').textContent")
        assert "copiar e-mails (um por linha)" in bar_text
        assert "copiar separados por vírgula" in bar_text
        assert "baixar CSV" in bar_text
        assert f"de {len(detail['members'])} pessoas" in bar_text

        browser.run("""(() => {
            window.__copied = null;
            window.__origWriteText = navigator.clipboard?.writeText;
            if (navigator.clipboard) navigator.clipboard.writeText = async (txt) => { window.__copied = txt; };
            window.__csv = null;
            window.__csvName = null;
            window.__origCreateObjectURL = URL.createObjectURL;
            URL.createObjectURL = (b) => { b.text().then((t) => { window.__csv = t; }); return 'blob:circle-test'; };
            window.__origAnchorClick = HTMLAnchorElement.prototype.click;
            HTMLAnchorElement.prototype.click = function () {
                if (this.download) { window.__csvName = this.download; return; }
                return window.__origAnchorClick.call(this);
            };
        })()""")

        click(browser, '#circle-emails [data-copy="lines"]')
        browser.wait("window.__copied !== null")
        assert browser.run("window.__copied") == "\n".join(expected_emails)

        browser.run("window.__copied = null")
        click(browser, '#circle-emails [data-copy="comma"]')
        browser.wait("window.__copied !== null")
        assert browser.run("window.__copied") == ", ".join(expected_emails)

        click(browser, "#circle-emails [data-csv]")
        browser.wait("window.__csv !== null && window.__csvName !== null")
        fname = browser.run("window.__csvName")
        assert re.fullmatch(r"circulo-cafe-cha-2026-\d{4}-\d{2}-\d{2}\.csv", fname), fname
        csv_lines = browser.run("window.__csv").lstrip("\ufeff").strip().split("\r\n")
        assert csv_lines[0] == "nome,email"
        assert len(csv_lines) == len(expected_emails) + 1
        assert [row.rsplit(",", 1)[1] for row in csv_lines[1:]] == expected_emails

        # English interface: buttons, count, and CSV header translate cleanly.
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en' && document.querySelector('#circle-emails')?.textContent.includes('download CSV')")
        en_bar = browser.run("document.querySelector('#circle-emails').textContent")
        assert "copy emails (one per line)" in en_bar
        assert "copy comma-separated" in en_bar
        assert f"of {len(detail['members'])} people" in en_bar

        browser.run("window.__csv = null; window.__csvName = null")
        click(browser, "#circle-emails [data-csv]")
        browser.wait("window.__csv !== null")
        assert browser.run("window.__csv").lstrip("\ufeff").splitlines()[0] == "name,email"

        # Zero-email circle in EN and PT: buttons disabled with explanatory title.
        show(browser, "#/circles/csememail", "document.querySelector('#circle-emails')")
        assert f"0 of {len(phone_only_rows)} people have an email" in browser.run("document.querySelector('#circle-emails').textContent")
        for sel in ('[data-copy="lines"]', '[data-copy="comma"]', "[data-csv]"):
            assert browser.run(f"document.querySelector('#circle-emails {sel}').disabled") is True
            assert "No one in this circle" in browser.run(f"document.querySelector('#circle-emails {sel}').title")

        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR' && document.querySelector('#circle-emails')?.textContent.includes('pessoas têm e-mail')")
        assert f"0 de {len(phone_only_rows)} pessoas têm e-mail" in browser.run("document.querySelector('#circle-emails').textContent")
        for sel in ('[data-copy="lines"]', '[data-copy="comma"]', "[data-csv]"):
            assert browser.run(f"document.querySelector('#circle-emails {sel}').disabled") is True
            assert "Nenhuma pessoa deste círculo" in browser.run(f"document.querySelector('#circle-emails {sel}').title")
    finally:
        browser.run("""(() => {
            if (window.__origCreateObjectURL) URL.createObjectURL = window.__origCreateObjectURL;
            if (window.__origAnchorClick) HTMLAnchorElement.prototype.click = window.__origAnchorClick;
            if (navigator.clipboard && window.__origWriteText) navigator.clipboard.writeText = window.__origWriteText;
        })()""")
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
        api(browser, f"/api/circles/{chosen}", {"name": orig_name})
        con = db.connect()
        con.execute("DELETE FROM circle_members WHERE circle_id = ?", (next_cid,))
        con.execute("DELETE FROM circles WHERE id = ?", (next_cid,))
        con.commit()
        con.close()
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []



def test_your_lists_answer_suggestions_and_tag_from_the_person_page_and_in_batch(app):
    """Your lists: S says yes to the suggestion on top (it joins the list at once), "Não"
    takes one out for good; the person page's chip takes someone off; People puts the
    selected on a list, filters by it, and "Desfazer" undoes it."""
    browser, _, _ = app
    made = api(browser, "/api/lists", {"name": "Vôlei de teste", "words": ["vôlei", "viagem"]})
    lid = made["id"]
    try:
        show(browser, f"#/lists/{lid}", "document.querySelector('.suggest li')")
        first = browser.run("document.querySelector('.suggest li').dataset.uid")
        # "citou … vezes" opens the messages behind it, the word marked; a second click closes them.
        click(browser, ".suggest [data-evidence]")
        browser.wait("document.querySelector('.suggest .evidence mark')")
        assert "viagem" in browser.run("document.querySelector('.suggest .evidence mark').textContent").lower()
        click(browser, ".suggest [data-evidence][aria-expanded=true]")
        browser.wait("!document.querySelector('.suggest .evidence')")
        browser.run("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'S', bubbles: true}))")
        browser.wait(f"document.querySelector('.members li[data-uid=\"{first}\"]')")
        assert not browser.run(f"!!document.querySelector('.suggest li[data-uid=\"{first}\"]')")
        second = browser.run("document.querySelector('.suggest li').dataset.uid")
        click(browser, f'[data-no="{second}"]')
        browser.wait(f"!document.querySelector('.suggest li[data-uid=\"{second}\"]')")
        browser.wait(f"fetch('/api/lists/{lid}').then(r => r.json()).then(j => window.__n = j.n), window.__n === 1")
        assert [r["uid"] for r in api(browser, f"/api/lists/{lid}")["rows"]] == [first]
        assert second not in [i["uid"] for i in api(browser, f"/api/lists/{lid}/suggestions")["items"]]

        show(browser, f"#/p/{first}", f"document.querySelector('[data-list-toggle=\"{lid}\"]')")
        chip = f"document.querySelector('[data-list-toggle=\"{lid}\"]')"
        assert browser.run(f"{chip}.getAttribute('aria-pressed')") == "true"
        click(browser, f'[data-list-toggle="{lid}"]')
        browser.wait(f"{chip}.getAttribute('aria-pressed') === 'false'")
        assert api(browser, f"/api/lists/{lid}")["n"] == 0

        r = api(browser, "/api/people/batch", {"uids": [second], "action": "list", "value": lid})
        assert r["count"] == 1
        assert api(browser, f"/api/people?list={lid}")["total"] == 1
        api(browser, "/api/people/batch-undo", {"undo": r["undo"]})
        assert api(browser, f"/api/people?list={lid}")["total"] == 0
        assert second not in [i["uid"] for i in api(browser, f"/api/lists/{lid}/suggestions")["items"]]   # the "Não" holds
        show(browser, "#/lists", "document.querySelector('.lists-table')")
        assert "Vôlei de teste" in browser.run("document.querySelector('.lists-table').textContent")
    finally:
        api(browser, f"/api/lists/{lid}/delete", {})


def test_person_photos_appear_with_ring_and_fall_back_to_initials_without_layout_shift(app):
    """Avatars render lazy-decoded local photos with the role ring on top, larger on the dossier,
    and fall back cleanly to initials without layout shift when an image fails to load."""
    from contacts import db

    browser, _, _ = app
    rows = api(browser, "/api/people?size=25&circle=ranking")["rows"]
    with_photo = [r for r in rows if r.get("has_photo")]
    without_photo = [r for r in rows if not r.get("has_photo")]
    assert with_photo and len(without_photo) >= 2

    first_uid = with_photo[0]["uid"]
    plain_uid = without_photo[0]["uid"]
    broken_uid = without_photo[1]["uid"]

    show(browser, "#/people", f"document.querySelector('tr[data-uid=\"{first_uid}\"] .avatar-photo img')")
    browser.wait(
        f"(() => {{ const i = document.querySelector('tr[data-uid=\"{first_uid}\"] .avatar-photo img');"
        " return i && i.complete && i.naturalWidth > 0; })()"
    )
    info = browser.run(f"""(() => {{
        const aPhoto = document.querySelector('tr[data-uid="{first_uid}"] .avatar');
        const aPlain = document.querySelector('tr[data-uid="{plain_uid}"] .avatar');
        const img = aPhoto.querySelector('img');
        const ring = aPhoto.querySelector('.ring');
        const rp = aPhoto.getBoundingClientRect();
        const rn = aPlain.getBoundingClientRect();
        return {{
            loaded: aPhoto.classList.contains('is-loaded'),
            loading: img.getAttribute('loading'),
            decoding: img.getAttribute('decoding'),
            alt: img.getAttribute('alt'),
            w: rp.width, h: rp.height,
            plainW: rn.width, plainH: rn.height,
            hasRing: !!ring && getComputedStyle(ring).zIndex === '2',
        }};
    }})()""")
    assert info["loaded"] is True
    assert info["loading"] == "lazy" and info["decoding"] == "async" and info["alt"] == ""
    assert info["w"] == info["plainW"] == 30 and info["h"] == info["plainH"] == 30
    assert info["hasRing"] is True

    # Full dossier page uses the larger `.xl` avatar (84x84 at 1280px, vs 56x56 `.lg` in the drawer).
    show(browser, f"#/p/{first_uid}", "document.querySelector('.dossier-head .avatar.xl img')")
    browser.wait("(() => { const i = document.querySelector('.dossier-head .avatar.xl img');"
                 " return i && i.complete && i.naturalWidth > 0; })()")
    xl_box = browser.run("(() => { const r = document.querySelector('.dossier-head .avatar.xl').getBoundingClientRect();"
                         " return {w: r.width, h: r.height}; })()")
    assert xl_box == {"w": 84, "h": 84}

    # Attach a missing photo path to `broken_uid` (never requested before -> never in browser HTTP cache)
    # so GET /api/people/<broken_uid>/photo returns 404: the avatar must drop `<img>` and show initials
    # at the exact same 84x84 box without shifting layout.
    con = db.connect()
    broken_iid = con.execute(
        "SELECT pi.identity_id FROM person_identities pi JOIN people p ON p.id = pi.person_id"
        " WHERE p.uid = ? LIMIT 1",
        (broken_uid,),
    ).fetchone()[0]
    try:
        con.execute(
            "INSERT INTO photos(identity_id, source, file, sha256, bytes, updated_at)"
            " VALUES (?, 'agenda', '00/missing-broken.png', 'deadbeef', 100, 1700000000)",
            (broken_iid,),
        )
        con.commit()
        show(browser, f"#/p/{broken_uid}", "document.querySelector('.dossier-head .avatar.xl')")
        browser.wait("!document.querySelector('.dossier-head .avatar.xl img')")
        fallback = browser.run("""(() => {
            const av = document.querySelector('.dossier-head .avatar.xl');
            const init = av.querySelector('.avatar-init');
            const r = av.getBoundingClientRect();
            return {
                hasPhotoClass: av.classList.contains('avatar-photo'),
                visible: getComputedStyle(init).visibility === 'visible',
                text: init.textContent.trim(),
                w: r.width, h: r.height,
            };
        })()""")
        assert fallback["hasPhotoClass"] is False
        assert fallback["visible"] is True and len(fallback["text"]) >= 1
        assert fallback["w"] == 84 and fallback["h"] == 84

        # Turning off `show_photos` in Preferences hides all photo avatars across screens.
        api(browser, "/api/preferences", {"values": {"show_photos": False}})
        show(browser, "#/people", "document.querySelector('table.data tbody tr')")
        assert browser.run("document.querySelectorAll('.avatar-photo').length") == 0
    finally:
        con.execute("DELETE FROM photos WHERE identity_id = ? AND file = '00/missing-broken.png'", (broken_iid,))
        con.commit()
        con.close()
        api(browser, "/api/preferences", {"values": {"show_photos": True}})
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_mobile_390_no_horizontal_scroll_and_sources_ticks(app):
    """At 390 px, Home, People, Person, Circles, Review, and Rewind fit without horizontal
    scroll, and the Sources coverage axis year ticks never overlap."""
    from contacts import circles, db

    browser, _, _ = app
    con = db.connect()
    circles.build(con, name_with_model=False)
    con.close()
    rows = api(browser, "/api/people?size=40&circle=ranking")["rows"]
    uid = rows[0]["uid"]
    browser.run("window.__errors = []")
    try:
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=900, deviceScaleFactor=1, mobile=False)
        targets = [
            ("#/", "document.querySelector('#view .page')"),
            ("#/people", "document.querySelector('table.data tbody tr')"),
            (f"#/p/{uid}", "document.querySelector('.dossier-head h1')"),
            ("#/circles", "document.querySelector('.circle-card')"),
            ("#/review/duplicates", "document.querySelector('[data-same], #body .empty')"),
            ("#/review/roles", "document.querySelector('.role-card, #body .empty')"),
            ("#/review/merged", "document.querySelector('.merged-card, #body .empty')"),
            ("#/review/relations", "document.querySelector('#deduce, #body .empty')"),
            *REWIND_READY.items(),
        ]
        for hash_, ready in targets:
            show(browser, hash_, ready)
            dims = browser.run("({sw: document.documentElement.scrollWidth, iw: window.innerWidth})")
            assert dims["sw"] <= dims["iw"], f"{hash_}: scrollWidth {dims['sw']} > innerWidth {dims['iw']}"

        # On Home at 390 px, visible axis ticks in the Sources chart must have positive horizontal separation.
        show(browser, "#/", "document.querySelector('.coverage .axis')")
        ticks = browser.run("""(() => {
            const els = [...document.querySelectorAll('.coverage .axis > span')].filter(s => s.offsetParent !== null);
            return els.map(s => { const r = s.getBoundingClientRect(); return {t: s.textContent, l: r.left, r: r.right}; });
        })()""")
        assert len(ticks) >= 2
        for a, b in zip(ticks, ticks[1:]):
            assert b["l"] > a["r"] + 4, f"overlapping ticks: {a} vs {b}"
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_brand_people_filters_mutual_quiet_picker_and_touch_targets(app):
    """Brand is Saudade everywhere; People labels its two filter groups and keeps Last contact on one line;
    Person hides repeated mutual relation button rows behind one quiet control and gives Facts buttons >=24x24px."""
    browser, _, _ = app
    browser.run("window.__errors = []")
    show(browser, "#/", "document.querySelector('#view .page')")
    assert browser.run("document.title") == "Saudade"
    assert browser.run("document.querySelector('.brand strong').textContent") == "Saudade"

    show(browser, "#/people", "document.querySelector('table.data tbody tr')")
    assert browser.run("document.title") == "Pessoas · Saudade"
    filter_info = browser.run("""(() => {
        const vLabel = document.querySelector('#saved-views .filter-group-label')?.textContent.trim();
        const cLabel = document.querySelector('#circle-chips .filter-group-label')?.textContent.trim();
        const cells = [...document.querySelectorAll('table.data td.col-last')];
        const allNowrap = cells.length > 0 && cells.every(td => getComputedStyle(td).whiteSpace === 'nowrap');
        return {vLabel, cLabel, allNowrap};
    })()""")
    assert filter_info["vLabel"] and filter_info["cLabel"] and filter_info["vLabel"] != filter_info["cLabel"]
    assert filter_info["allNowrap"] is True

    # Find a person with mutual contacts and facts to verify quiet picker and >=24x24px touch targets.
    rows = api(browser, "/api/people?size=80&circle=ranking")["rows"]
    rich_uid = None
    for r in rows:
        d = api(browser, f"/api/person/{r['uid']}")
        if len(d.get("mutual") or []) >= 2 and any(f.get("source") != "owner" for f in (d.get("facts") or [])):
            rich_uid = r["uid"]
            break
    assert rich_uid
    show(browser, f"#/p/{rich_uid}", "document.querySelector('li[data-mutual]')")
    assert browser.run("document.title").endswith("· Saudade")

    mutual_info = browser.run("""(() => {
        const items = [...document.querySelectorAll('li[data-mutual]')];
        const visiblePicks = items.flatMap(li => [...li.querySelectorAll('[data-pick]')].filter(b => b.offsetParent !== null && !b.classList.contains('on')));
        const triggers = items.map(li => li.querySelector('[data-more]')).filter(Boolean);
        return {rows: items.length, visibleUnpicked: visiblePicks.length, triggers: triggers.length};
    })()""")
    assert mutual_info["rows"] >= 2
    assert mutual_info["visibleUnpicked"] == 0
    assert mutual_info["triggers"] == mutual_info["rows"]

    # Clicking a quiet trigger opens choices only for that person; clicking the next closes the first.
    browser.run("document.querySelectorAll('li[data-mutual] [data-more]')[0].click()")
    assert browser.run("document.querySelectorAll('li[data-mutual] .rel-palette:not([hidden])').length") == 1
    browser.run("document.querySelectorAll('li[data-mutual] [data-more]')[1].click()")
    assert browser.run("document.querySelectorAll('li[data-mutual] .rel-palette:not([hidden])').length") == 1

    # Facts right/wrong icon buttons meet >=24x24px hit area with spacing (WCAG 2.5.8).
    fb_boxes = browser.run("""(() => {
        const groups = [...document.querySelectorAll('dl.facts .fb')];
        return groups.map(g => [...g.querySelectorAll('button')].map(b => {
            const r = b.getBoundingClientRect();
            return {w: r.width, h: r.height, l: r.left, r: r.right};
        }));
    })()""")
    assert len(fb_boxes) >= 1
    for btns in fb_boxes:
        assert len(btns) == 2
        for b in btns:
            assert b["w"] >= 24 and b["h"] >= 24, b
        assert btns[1]["l"] >= btns[0]["r"] + 2
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_design_system_bundled_fonts_tabular_nums_and_temperature_scale(app):
    """Bundled SIL OFL woff2 fonts load from 'self' with tabular numerals, the Saudade mark renders,
    and the 5-step relationship temperature scale appears consistently on avatars, People, Person, Map, and Circles."""
    from contacts import circles, db

    browser, _, _ = app
    con = db.connect()
    circles.build(con, name_with_model=False)
    con.close()
    browser.run("window.__errors = []")

    # Verify woff2 endpoints serve font/woff2 locally and @font-face loads both families with working tnum.
    font_check = browser.run("""(async () => {
        const r1 = await fetch('/static/fonts/PlusJakartaSans-Variable.woff2');
        const r2 = await fetch('/static/fonts/Lora-Variable.woff2');
        const iconRes = await fetch('/static/icon.svg');
        await document.fonts.ready;
        const probe = (txt) => {
            const s = document.createElement('span');
            s.className = 'num';
            s.style.cssText = 'position:fixed;left:-9999px;font-family:var(--font-sans);font-size:16px';
            s.textContent = txt;
            document.body.append(s);
            const w = s.getBoundingClientRect().width;
            s.remove();
            return w;
        };
        const w1 = probe('1111');
        const w8 = probe('8888');
        const accentProbe = probe('São Paulo · Nápoles · Coração');
        return {
            ct1: r1.headers.get('content-type'),
            ct2: r2.headers.get('content-type'),
            iconOk: iconRes.ok,
            hasMarkCore: !!document.querySelector('.brand-mark .mark-core'),
            sansLoaded: document.fonts.check('14px "Plus Jakarta Sans"'),
            serifLoaded: document.fonts.check('600 24px "Lora"'),
            tnumDiff: Math.abs(w8 - w1),
            accentWidth: accentProbe,
            railBg: getComputedStyle(document.querySelector('.side')).backgroundColor,
            bodyBg: getComputedStyle(document.body).backgroundColor,
        };
    })()""")
    assert font_check["ct1"] == "font/woff2" and font_check["ct2"] == "font/woff2"
    assert font_check["iconOk"] is True and font_check["hasMarkCore"] is True
    assert font_check["sansLoaded"] is True and font_check["serifLoaded"] is True
    assert font_check["tnumDiff"] < 0.5
    assert font_check["accentWidth"] > 50
    assert font_check["railBg"] != font_check["bodyBg"]

    # People: closeness pills, avatar rings, and Today meters all use the temperature scale.
    show(browser, "#/people", "document.querySelector('table.data tbody tr')")
    people_temp = browser.run("""(() => {
        const pills = [...document.querySelectorAll('#circle-chips .temp-pill')].map(b => b.dataset.circle);
        const rings = [...document.querySelectorAll('table.data .avatar[data-temp]')].map(a => a.dataset.temp);
        const meters = document.querySelectorAll('table.data .meter.temp-meter').length;
        return {pills, rings: [...new Set(rings)], meters};
    })()""")
    assert people_temp["pills"] == ["proximos", "presentes", "passado", "distantes", "fora"]
    assert "proximos" in people_temp["rings"] and people_temp["meters"] > 0

    # Person header: avatar ring and closeness chip share the person's circle temperature.
    top_uid = api(browser, "/api/people?size=1&circle=proximos")["rows"][0]["uid"]
    show(browser, f"#/p/{top_uid}", "document.querySelector('.dossier-head h1')")
    person_temp = browser.run("""(() => ({
        avTemp: document.querySelector('.dossier-head .avatar')?.dataset.temp,
        hasChip: !!document.querySelector('.dossier-head .temp-chip.temp-proximos'),
    }))()""")
    assert person_temp == {"avTemp": "proximos", "hasChip": True}

    # Map and Circles carry the same temperature classes.
    show(browser, "#/map", "document.querySelector('.ring-key')")
    assert browser.run("document.querySelectorAll('.ring-key .temp-dot').length") == 4
    show(browser, "#/circles", "document.querySelector('.circle-card')")
    assert browser.run("document.querySelectorAll('.circle-card .temp-dot').length") >= 1
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_home_reconnect_block_shows_people_respects_dnc_and_opens_person_page(app):
    """Stage 3 Home leads with 'Quem vale reencontrar', renders compact temperature & layer
    bars with one primary action, opens the person's page on click, and excludes anyone marked DNC."""
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#home-reconnect .reconnect-row')")
    browser.run("window.__errors = []")

    state = browser.run("""(() => {
        const ids = [...document.querySelectorAll('#view .page > section.card, #view .page > .home-quiet')]
            .map(el => el.id || el.className);
        const rows = [...document.querySelectorAll('#home-reconnect .reconnect-row')].map(r => ({
            uid: r.dataset.reconnect,
            name: r.querySelector('.reconnect-name')?.textContent.trim(),
            why: r.querySelector('.reconnect-why')?.textContent.trim(),
            reachHref: r.querySelector('[data-reconnect-reach]')?.getAttribute('href'),
            hasAvatar: !!r.querySelector('.avatar'),
        }));
        return {
            ids,
            rows,
            primaries: document.querySelectorAll('#view .btn.primary').length,
            tempStats: document.querySelectorAll('#home-temperature .temp-stat').length,
            tempSegs: document.querySelectorAll('#home-temperature .temp-bar-strip .temp-seg').length,
            layerSegs: document.querySelectorAll('#home-layers .layers-bar .layers-seg').length,
            howCollapsed: document.querySelector('#home-layers details.layers-how')?.open === false,
        };
    })()""")
    assert state["ids"][:4] == ["home-reconnect", "home-todo", "home-temperature", "home-layers"]
    assert state["primaries"] == 1
    assert len(state["rows"]) >= 3
    first = state["rows"][0]
    assert first["uid"] and first["name"] and first["why"] and first["hasAvatar"] is True
    assert first["reachHref"] and first["reachHref"].startswith(("mailto:", "https://wa.me/", "https://signal.me/", "https://t.me/"))
    assert state["tempStats"] == 5 and state["tempSegs"] >= 2
    assert state["layerSegs"] >= 2 and state["howCollapsed"] is True

    target_uid = first["uid"]
    try:
        # One-click action opens the person's page.
        click(browser, f'#home-reconnect .reconnect-row[data-reconnect="{target_uid}"] [data-reconnect-open]')
        browser.wait(f"location.hash === '#/p/{target_uid}' && document.querySelector('.dossier-head h1')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == first["name"]

        # Marking "do not contact" immediately excludes them from Home's reconnect suggestions.
        api(browser, f"/api/person/{target_uid}/dnc", {"value": True})
        show(browser, "#/", "document.querySelector('#home-reconnect .reconnect-row')")
        uids_after_dnc = browser.run("[...document.querySelectorAll('#home-reconnect .reconnect-row')].map(r => r.dataset.reconnect)")
        assert target_uid not in uids_after_dnc
    finally:
        api(browser, f"/api/person/{target_uid}/dnc", {"value": False})

    show(browser, "#/people", "document.querySelector('table.data tbody tr')")
    show(browser, "#/", "document.querySelector('#home-reconnect .reconnect-row')")
    uids_restored = browser.run("[...document.querySelectorAll('#home-reconnect .reconnect-row')].map(r => r.dataset.reconnect)")
    assert target_uid in uids_restored
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_person_page_action_first_order_and_single_primary_action(app):
    """Stage 3 Person page follows: header -> How to reach + recent conversations -> Story &
    Over the years -> Who they are to you -> Identities -> Lists -> Groups/People in common ->
    How this person was assembled, with one primary action on load."""
    browser, _, _ = app
    rows = api(browser, "/api/people?size=80&circle=ranking")["rows"]
    chosen = None
    for r in rows:
        d = api(browser, f"/api/person/{r['uid']}")
        if (d.get("reach") and d.get("timeline") and d.get("identities")
                and not d["web"].get("pending_apart") and not d["web"].get("pending_join")
                and (d.get("groups") or d.get("mutual")) and (d.get("merge") or {}).get("n_identities", 0) > 1):
            chosen = r["uid"]
            break
    assert chosen
    show(browser, f"#/p/{chosen}", "document.querySelector('.dossier-head h1') && document.querySelector('#recent-wrap .card')")
    browser.run("window.__errors = []")

    info = browser.run("""(() => {
        const headings = [...document.querySelectorAll('#view .card-head h2')].map(h => h.textContent.trim());
        const primaries = [...document.querySelectorAll('#view .btn.primary')].map(b => b.id || b.closest('.card')?.id || b.textContent.trim());
        const headTop = document.querySelector('#view .dossier-head').getBoundingClientRect().top;
        const reachTop = document.querySelector('#view #reach-card').getBoundingClientRect().top;
        return {headings, primaries, headBeforeReach: headTop < reachTop};
    })()""")
    assert info["headBeforeReach"] is True
    assert info["primaries"] == ["reach-card"]

    headings = info["headings"]
    idx = lambda title: headings.index(title)
    assert idx("Como chegar") < idx("Nossa história") < idx("Ao longo dos anos")
    assert idx("Ao longo dos anos") < idx("Quem é para você") < idx("Identidades") < idx("Suas listas")
    mutual_or_group = min(headings.index(h) for h in ("Grupos em comum", "Pessoas em comum") if h in headings)
    assert idx("Suas listas") < mutual_or_group < idx("Como esta pessoa foi montada")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_people_pager_first_last_and_page_jump(app):
    """People pager: first/prev disabled on page 1, last jumps to the final page and disables
    next/last, #page-input jumps on Enter and clamps out-of-range values on blur/Enter, keeping
    the page in the URL hash."""
    import math

    browser, _, _ = app
    total = api(browser, "/api/people?size=1")["total"]
    pages = math.ceil(total / 50)
    assert pages >= 4
    show(browser, "#/people", "document.querySelector('#pager #page-input')")
    browser.run("window.__errors = []")

    assert browser.run("document.querySelector('#first').disabled && document.querySelector('#prev').disabled") is True
    assert browser.run("!document.querySelector('#next').disabled && !document.querySelector('#last').disabled") is True
    assert browser.run("document.querySelector('#page-input').value") == "1"
    assert browser.run("document.querySelector('.pager-range').textContent").startswith("1–50 de ")

    # Jump straight to the last page.
    click(browser, "#last")
    browser.wait(f"location.hash.includes('page={pages}') && document.querySelector('#last')?.disabled === true")
    assert browser.run("document.querySelector('#next').disabled && !document.querySelector('#first').disabled") is True
    assert browser.run("document.querySelector('#page-input').value") == str(pages)

    # Editable page number: Enter jumps to page 3.
    browser.run("""(() => {
        const i = document.querySelector('#page-input');
        i.value = '3';
        i.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    })()""")
    browser.wait("location.hash.includes('page=3') && document.querySelector('.pager-range')?.textContent.startsWith('101–150 de ')")
    assert browser.run("document.querySelector('#page-input').value") == "3"

    # Out-of-range high value clamps to last page on blur; out-of-range low clamps to page 1.
    browser.run("""(() => {
        const i = document.querySelector('#page-input');
        i.value = '999';
        i.dispatchEvent(new Event('blur'));
    })()""")
    browser.wait(f"location.hash.includes('page={pages}') && document.querySelector('#last')?.disabled === true")
    browser.run("""(() => {
        const i = document.querySelector('#page-input');
        i.value = '0';
        i.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    })()""")
    browser.wait("!location.hash.includes('page=') && document.querySelector('#first')?.disabled === true")
    assert browser.run("document.querySelector('#page-input').value") == "1"
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_imported_addresses_without_a_person_are_linked_on_the_list_page(app):
    """The addresses of an imported file that nobody has wait on the list's page, each with the
    name that came with it: "Vincular" on a candidate gives the address to that person, who
    joins the list ("Desfazer" takes it back); a search finds whoever the guess missed; "Deixar
    de lado" takes an address out of the queue and "Trazer de volta" returns it."""
    from contacts import db, identity

    browser, _, _ = app
    con = db.connect()
    names = [r[0] for r in con.execute("SELECT name FROM people WHERE is_me = 0 AND kind = 'pessoa'")]
    words = [frozenset(identity.norm_name(n or "").split()) for n in names]
    alone = [r for r in con.execute(
        "SELECT uid, name FROM people WHERE is_me = 0 AND kind = 'pessoa' AND name LIKE '% %' ORDER BY id")
        if sum(frozenset(identity.norm_name(r[1]).split()) <= w for w in words) == 1][:2]
    con.close()
    (uid_a, name_a), (uid_b, name_b) = alone      # two people nobody else is named like
    text = f"Name,Email\n{name_a},novo.a@assinantes.example\n,zz.sem.nome@assinantes.example\nLeitora Nova,leitora.nova@assinantes.example\n"
    lid = api(browser, "/api/lists", {"name": "Assinantes sem pessoa"})["id"]
    rows = "document.querySelectorAll('#unmatched-card .um-row').length"
    in_list = "[...document.querySelectorAll('.members li')].map(li => li.dataset.uid)"
    try:
        show(browser, f"#/lists/{lid}", "document.querySelector('#list-import')")
        browser.run("window.__errors = []")
        assert browser.run("document.querySelector('#unmatched-card').hidden")     # nothing imported: no card
        click(browser, "#list-import")
        browser.wait("document.querySelector('#import-text')")
        browser.run(f"document.querySelector('#import-text').value = {json.dumps(text)}")
        click(browser, "#import-submit")
        browser.wait(f"document.querySelector('#import-see-unmatched') && {rows} === 3")
        assert "3 sem pessoa" in browser.run("document.querySelector('#list-count').textContent")
        shown = browser.run("[...document.querySelectorAll('#unmatched-card .um-row')].map(r => r.dataset.address)")
        assert shown == ["leitora.nova@assinantes.example", "novo.a@assinantes.example", "zz.sem.nome@assinantes.example"]
        # The first row is open, and the name that came with it already searched (nobody has it).
        browser.wait("document.querySelector('#unmatched-card .um-none')")
        assert browser.run("document.querySelector('[data-um-q]').value") == "Leitora Nova"
        assert "Leitora Nova" in browser.run("document.querySelector('.um-row .um-hint').textContent")

        # The line named its person: one click links the address, and the person is in the list.
        pick_a = f'[data-um-link="{uid_a}"][data-address="novo.a@assinantes.example"]'
        assert browser.run(f"document.querySelector({json.dumps(pick_a)}).closest('li').textContent").count(name_a) == 1
        click(browser, pick_a)
        browser.wait(f"{rows} === 2 && {in_list}.includes({json.dumps(uid_a)})")
        assert "novo.a@assinantes.example" in browser.run("document.querySelector('#toast').textContent")
        assert "2 sem pessoa" in browser.run("document.querySelector('#list-count').textContent")
        assert api(browser, "/api/people?q=novo.a@assinantes.example")["rows"][0]["uid"] == uid_a
        click(browser, "#toast button")                                             # Desfazer
        browser.wait(f"{rows} === 3 && !{in_list}.includes({json.dumps(uid_a)})")
        assert api(browser, "/api/people?q=novo.a@assinantes.example")["total"] == 0

        # An address that says nothing: open its row, search by name, link.
        click(browser, '[data-um-open="zz.sem.nome@assinantes.example"]')
        browser.wait("document.querySelector('[data-um-q]')?.dataset.umQ === 'zz.sem.nome@assinantes.example'"
                     " && document.activeElement === document.querySelector('[data-um-q]')")
        browser.run(f"""(() => {{
            const input = document.querySelector('[data-um-q]');
            input.value = {json.dumps(name_b)};
            input.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }})()""")
        pick_b = f'.um-found [data-um-link="{uid_b}"]'
        browser.wait(f"document.querySelector({json.dumps(pick_b)})")
        click(browser, pick_b)
        browser.wait(f"{rows} === 2 && {in_list}.includes({json.dumps(uid_b)})")
        assert api(browser, "/api/people?q=zz.sem.nome@assinantes.example")["rows"][0]["uid"] == uid_b

        # Set aside, see it among the ones set aside, bring it back.
        click(browser, '[data-um-aside="leitora.nova@assinantes.example"]')
        browser.wait(f"{rows} === 1 && document.querySelector('#um-aside-toggle')")
        assert "1 deixado de lado" in browser.run("document.querySelector('#um-aside-toggle').textContent")
        assert "1 sem pessoa" in browser.run("document.querySelector('#list-count').textContent")
        click(browser, "#um-aside-toggle")
        browser.wait("document.querySelector('[data-um-back=\"leitora.nova@assinantes.example\"]')")
        click(browser, '[data-um-back="leitora.nova@assinantes.example"]')
        browser.wait(f"{rows} === 2 && !document.querySelector('[data-um-back]') && document.querySelector('[data-um-aside]')")
        assert "2 sem pessoa" in browser.run("document.querySelector('#list-count').textContent")
        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        api(browser, f"/api/person/{uid_b}/remove-email", {"email": "zz.sem.nome@assinantes.example"})
        api(browser, f"/api/person/{uid_a}/remove-email", {"email": "novo.a@assinantes.example"})
        api(browser, f"/api/lists/{lid}/delete", {})
        show(browser, "#/lists", "document.querySelector('#new-list')")   # the next list may get this one's id


def test_list_email_import_and_people_not_in_list_filter(app):
    """Import subscriber emails into a list on its page (showing counts and quiet imported-email
    count), then filter People by 'Na lista' and 'Fora da lista' (list_out=1 in URL)."""
    from contacts import db

    browser, _, _ = app
    con = db.connect()
    sample = con.execute(
        "SELECT p.uid, i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
        " JOIN identities i ON i.id = pi.identity_id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND i.kind = 'email'"
        " GROUP BY p.id ORDER BY p.id LIMIT 3"
    ).fetchall()
    con.close()
    assert len(sample) == 3
    member_uids = {u for u, _ in sample}
    csv_text = "email,plan\n" + "\n".join(f"{addr},free" for _, addr in sample) + "\nassinante.fora1@blog.example,paid\nassinante.fora2@blog.example,free\n"

    total_all = api(browser, "/api/people?size=1")["total"]
    made = api(browser, "/api/lists", {"name": "Assinantes do blog"})
    lid = made["id"]
    try:
        show(browser, f"#/lists/{lid}", "document.querySelector('#list-import')")
        browser.run("window.__errors = []")
        click(browser, "#list-import")
        browser.wait("document.querySelector('#import-file')")
        # Choose a .csv file: FileReader loads its text into #import-text in the browser.
        browser.run(f"""(() => {{
            const dt = new DataTransfer();
            dt.items.add(new File([{json.dumps(csv_text)}], 'assinantes.csv', {{ type: 'text/csv' }}));
            const input = document.querySelector('#import-file');
            input.files = dt.files;
            input.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }})()""")
        browser.wait("document.querySelector('#import-file-name')?.textContent === 'assinantes.csv'"
                     " && document.querySelector('#import-text')?.value.includes('assinante.fora1@blog.example')")
        click(browser, "#import-submit")
        browser.wait("document.querySelector('#import-result') && document.querySelectorAll('.members li').length === 3")
        summary = browser.run("document.querySelector('#import-result').textContent")
        assert "5 endereços" in summary and "3 pessoas encontradas" in summary and "2 sem ninguém na base" in summary
        assert "5 e-mails importados" in browser.run("document.querySelector('#list-count').textContent")

        # Filter People by this list ("Na lista") and then switch to "Fora da lista" (list_out=1).
        show(browser, "#/people", "document.querySelector('#more-filters') && document.querySelectorAll('#list option').length > 1")
        click(browser, "#more-filters")
        browser.wait("!document.querySelector('#more-filters-panel').hidden")
        browser.run(f"""(() => {{
            const sel = document.querySelector('#list');
            sel.value = {json.dumps(str(lid))};
            sel.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }})()""")
        browser.wait(f"location.hash.includes('list={lid}') && document.querySelector('#count')?.textContent === '3 pessoas'")
        shown_in = set(browser.run("[...document.querySelectorAll('table.data tbody tr[data-uid]')].map(r => r.dataset.uid)"))
        assert shown_in == member_uids

        click(browser, "#list-out")
        want_out = total_all - 3
        browser.wait(f"location.hash.includes('list_out=1') && document.querySelector('#count')?.textContent === '{want_out} pessoas'")
        chip_text = browser.run("document.querySelector('.active-filter-chip[data-drop-filter=\"list\"]').textContent")
        assert "Fora da lista" in chip_text and "Assinantes do blog" in chip_text
        shown_out = browser.run("[...document.querySelectorAll('table.data tbody tr[data-uid]')].map(r => r.dataset.uid)")
        assert not (set(shown_out) & member_uids)

        # Batch action on "Fora da lista": putting a person into this list removes them from the filtered view in place.
        picked_uid = shown_out[0]
        click(browser, f'input.row-check[data-check="{picked_uid}"]')
        browser.wait("document.querySelector('[data-batch-list]')")
        click(browser, "[data-batch-list]")
        browser.wait(f"document.querySelector('[data-pick-list=\"{lid}\"]')")
        click(browser, f'[data-pick-list="{lid}"]')
        browser.wait(f"document.querySelector('#count')?.textContent === '{want_out - 1} pessoas'")
        assert not browser.run(f"!!document.querySelector('table.data tbody tr[data-uid=\"{picked_uid}\"]')")
        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        api(browser, f"/api/lists/{lid}/delete", {})


def test_a_new_list_can_be_made_from_email_addresses_in_one_step(app):
    """The 'Nova lista' form takes pasted addresses (or a file): the list is created with the
    people who have them already in it, and the import counts show in a toast."""
    from contacts import db

    browser, _, _ = app
    con = db.connect()
    sample = con.execute(
        "SELECT p.uid, i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
        " JOIN identities i ON i.id = pi.identity_id"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND i.kind = 'email'"
        " GROUP BY p.id ORDER BY p.id DESC LIMIT 2"
    ).fetchall()
    con.close()
    assert len(sample) == 2
    show(browser, "#/lists", "document.querySelector('#new-list-emails')")
    browser.run("window.__errors = []")
    browser.run(f"""(() => {{
        const form = document.querySelector('#new-list');
        form.elements.name.value = 'Leitores do blog';
        form.elements.emails.value = {json.dumps(", ".join(a for _, a in sample) + ", ninguem@blog.example")};
    }})()""")
    click(browser, "#new-list button[type=submit]")
    browser.wait("location.hash.startsWith('#/lists/') && document.querySelectorAll('.members li').length === 2")
    lid = browser.run("location.hash.split('/')[2]")
    try:
        assert set(browser.run("[...document.querySelectorAll('.members li')].map(li => li.dataset.uid)")) == {u for u, _ in sample}
        assert "3 endereços" in browser.run("document.querySelector('#toast').textContent")
        assert "3 e-mails importados" in browser.run("document.querySelector('#list-count').textContent")
        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        api(browser, f"/api/lists/{lid}/delete", {})


def test_owner_adds_and_removes_email_in_dossier(app):
    """On a profile (including one with no email), the owner can open the inline form, see
    inline validation errors (including the other person's name + Open/Merge buttons), add an
    email, see it marked 'adicionado por você', and remove it again."""
    from contacts import db

    browser, _, _ = app
    con = db.connect()
    try:
        no_mail = con.execute(
            "SELECT p.uid FROM people p"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND COALESCE(p.n_emails, 0) = 0"
            " AND EXISTS (SELECT 1 FROM person_identities pi WHERE pi.person_id = p.id)"
            " ORDER BY p.id LIMIT 1"
        ).fetchone()
        other = con.execute(
            "SELECT p.uid, p.name, i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND i.kind = 'email' AND p.name != ''"
            " ORDER BY p.id LIMIT 1"
        ).fetchone()
    finally:
        con.close()
    assert no_mail and other
    uid = no_mail[0]
    other_uid, other_name, other_email = other
    new_email = "manual.browser@exemplo.example"

    show(browser, f"#/p/{uid}", "document.querySelector('#add-email-open')")
    browser.run("window.__errors = []")

    # Open inline form and cancel with Escape.
    click(browser, "#add-email-open")
    browser.wait("document.querySelector('#add-email-input')")
    browser.run(
        "document.querySelector('#add-email-input').dispatchEvent("
        "new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))"
    )
    browser.wait("!document.querySelector('#add-email-form') && document.querySelector('#add-email-open')")

    # Open again, submit another person's email -> inline error shows their name plus Open and Merge buttons.
    click(browser, "#add-email-open")
    browser.wait("document.querySelector('#add-email-input')")
    browser.run(f"""(() => {{
        const inp = document.querySelector('#add-email-input');
        inp.value = {json.dumps(other_email)};
        inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
    }})()""")
    click(browser, "#add-email-save")
    browser.wait("document.querySelector('.add-email-error')")
    err_text = browser.run("document.querySelector('.add-email-error').textContent")
    assert other_name in err_text
    assert browser.run(f"!!document.querySelector('.add-email-error a[href=\"#/p/{other_uid}\"]')")
    assert browser.run(f"!!document.querySelector('.add-email-error button[data-join=\"{other_uid}\"]')")
    assert browser.run("document.querySelector('#add-email-input').value") == other_email

    # Type a new email and submit -> appears marked "adicionado por você" with a remove button.
    browser.run(f"""(() => {{
        const inp = document.querySelector('#add-email-input');
        inp.value = {json.dumps(new_email)};
        inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
    }})()""")
    click(browser, "#add-email-save")
    browser.wait(f"document.querySelector('[data-remove-email={json.dumps(new_email)}]')")
    ident_text = browser.run("document.querySelector('#ident-wrap').textContent")
    assert new_email in ident_text and "adicionado por você" in ident_text

    # Remove it -> disappears from the card.
    click(browser, f'[data-remove-email="{new_email}"]')
    browser.wait(f"document.querySelector('#ident-wrap') && !document.querySelector('[data-remove-email={json.dumps(new_email)}]')")
    assert new_email not in browser.run("document.querySelector('#ident-wrap').textContent")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_a_long_list_of_conversations_scrolls_and_keeps_its_pager_in_sight(app):
    browser, _, _ = app
    show(browser, "#/messages", "document.querySelectorAll('.msg-thr-list .msg-thr-item').length > 10"
                                " && !document.querySelector('#msg-reader-pane .loading')")
    total = api(browser, "/api/messages/threads?size=1")["total"]
    assert total > 50   # more than one page
    fits = browser.run("""(() => { const l = document.querySelector('.msg-thr-list'), p = document.querySelector('#msg-pager');
        const card = document.querySelector('#msg-list-pane').getBoundingClientRect(), box = p.getBoundingClientRect();
        return { overflow: getComputedStyle(l).overflowY, longer: l.scrollHeight > l.clientHeight + 100, pager: box.height > 0 && box.bottom <= card.bottom + 1 }; })()""")
    assert fits == {"overflow": "auto", "longer": True, "pager": True}
    # The last conversation can be reached and opened, and opening it leaves the list where it was.
    browser.run("(() => { const l = document.querySelector('.msg-thr-list'); l.scrollTop = l.scrollHeight; })()")
    reached = """(() => { const l = document.querySelector('.msg-thr-list').getBoundingClientRect();
        const i = [...document.querySelectorAll('.msg-thr-item')].at(-1).getBoundingClientRect(); return i.bottom <= l.bottom + 1 && i.top >= l.top - 1; })()"""
    assert browser.run(reached)
    before = browser.run("document.querySelector('.msg-thr-list').scrollTop")
    browser.run("[...document.querySelectorAll('.msg-thr-item')].at(-1).click()")
    browser.wait("[...document.querySelectorAll('.msg-thr-item')].at(-1).classList.contains('active') && !document.querySelector('#msg-reader-pane .loading')")
    assert before > 0 and abs(browser.run("document.querySelector('.msg-thr-list').scrollTop") - before) <= 1
    # The next page is another list: back to its top.
    click(browser, "#msg-pager #next")
    browser.wait("location.hash.includes('page=2') && document.querySelector('#msg-pager .pager-range')?.textContent.startsWith('51')"
                 " && !document.querySelector('#msg-reader-pane .loading')")
    assert browser.run("document.querySelector('.msg-thr-list').scrollTop") == 0


def test_messages_screen_filters_search_highlight_and_mobile_back(app):
    """#/messages: nav placement after People, links from Profile and Sources, source facets,
    opening ICQ and email threads, safe <mark> search highlighting + hit navigation, person
    autocomplete, and single-column 390 px layout with Back button and zero overflow."""
    browser, _, _ = app
    browser.run("window.__errors = []")

    # 1. Nav rail places "#/messages" immediately after "#/people"
    nav_hrefs = browser.run("[...document.querySelectorAll('#nav a')].map(a => a.getAttribute('href'))")
    assert nav_hrefs.index("#/messages") == nav_hrefs.index("#/people") + 1

    # 2. Sources links conversation sources and Gmail -> #/messages?source=<code>
    show(browser, "#/sources", "document.querySelector('.src-table')")
    assert browser.run("!!document.querySelector('a.src-link[href=\"#/messages?source=email\"]')")
    assert browser.run("!!document.querySelector('a.src-link[href=\"#/messages?source=icq\"]')")

    # 3. Person dossier links "Ver todas as mensagens" -> #/messages?person=<uid>
    uid = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
    show(browser, f"#/p/{uid}", "document.querySelector('.ctx-recent-card a.msg-all-link')")
    assert browser.run("document.querySelector('.ctx-recent-card a.msg-all-link').getAttribute('href')") == f"#/messages?person={uid}"
    # ...and a button at the top of the profile, before any scrolling
    assert browser.run("document.querySelector('.person-msgs a').getAttribute('href')") == f"#/messages?person={uid}"

    # 4. Open #/messages, filter by ICQ, check hash & Back button
    show(
        browser,
        "#/messages",
        "!document.querySelector('#msg-list-pane .loading, #msg-reader-pane .loading')"
        " && document.querySelector('.msg-thr-list .msg-thr-item')",
    )
    assert browser.run("Number(document.querySelector('[data-src=\"icq\"] .count').textContent.replace(/\\D/g, '')) > 0")
    assert browser.run("Number(document.querySelector('[data-src=\"email\"] .count').textContent.replace(/\\D/g, '')) > 0")

    click(browser, '[data-src="icq"]')
    browser.wait(
        "location.hash === '#/messages?source=icq'"
        " && !document.querySelector('#msg-reader-pane .loading')"
        " && [...document.querySelectorAll('.msg-thr-item .msg-src-badge')].every(b => b.textContent.includes('ICQ'))"
    )
    # Open the longest ICQ thread (>100 msgs) to verify cursor button and month jump
    browser.run(r"""(() => {
        const items = [...document.querySelectorAll('.msg-thr-item')];
        const big = items.find(li => Number(li.querySelector('.msg-thr-foot').textContent.trim().split(/\s+/)[0]) > 100);
        big.click();
    })()""")
    browser.wait(
        "decodeURIComponent(location.hash).includes('thread=chat:')"
        " && !document.querySelector('#msg-reader-pane .loading')"
        " && document.querySelector('#msg-load-before')"
    )
    assert browser.run("!!document.querySelector('#msg-month')")
    assert browser.run("!!document.querySelector('.msg-day-sep')")
    assert browser.run("!!document.querySelector('.msg-row.mine') && !!document.querySelector('.msg-row.theirs')")
    # Load earlier messages via cursor button
    click(browser, "#msg-load-before")
    browser.wait("!document.querySelector('#msg-reader-pane .loading') && document.querySelector('#msg-load-after')")

    # Browser Back returns to unfiltered ICQ list (without thread=), then Back again to #/messages
    browser.run("history.back()")
    browser.wait("location.hash === '#/messages?source=icq'")
    browser.run("history.back()")
    browser.wait("location.hash === '#/messages'")

    # 5. Search for 'disquete': highlights in <mark> and navigates matches
    browser.run("""(() => {
        const inp = document.querySelector('#msg-q');
        inp.value = 'disquete';
        inp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    })()""")
    browser.wait(
        "location.hash.includes('q=disquete')"
        " && !document.querySelector('#msg-reader-pane .loading')"
        " && document.querySelectorAll('#msg-reader-pane mark').length > 0"
    )
    assert browser.run("[...document.querySelectorAll('#msg-list-pane mark')].every(m => m.textContent.toLowerCase() === 'disquete')")
    assert browser.run("[...document.querySelectorAll('#msg-reader-pane mark')].every(m => m.textContent.toLowerCase() === 'disquete')")
    # Find a thread with >= 2 matches so we can step to match 2
    browser.run(r"""(() => {
        const items = [...document.querySelectorAll('.msg-thr-item')];
        const multi = items.find(li => Number(li.querySelector('.msg-thr-foot').textContent.trim().split(/\s+/)[0]) >= 2) || items[0];
        multi.click();
    })()""")
    browser.wait(
        "!document.querySelector('#msg-reader-pane .loading')"
        " && document.querySelector('.msg-hit-nav') && document.querySelector('.msg-hit-nav').textContent.includes('Achado 1 de')"
    )
    if browser.run("!document.querySelector('#msg-hit-next').disabled"):
        click(browser, "#msg-hit-next")
        browser.wait("document.querySelector('.msg-hit-nav').textContent.includes('Achado 2 de')")

    # 5b. Diacritic-insensitive search ('relatorio' matches 'relatório' and highlights accented word in <mark>)
    browser.run("""(() => {
        const inp = document.querySelector('#msg-q');
        inp.value = 'relatorio';
        inp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    })()""")
    browser.wait(
        "location.hash.includes('q=relatorio')"
        " && !document.querySelector('#msg-reader-pane .loading')"
        " && [...document.querySelectorAll('#msg-list-pane mark')].some(m => m.textContent.toLowerCase() === 'relatório')"
        " && [...document.querySelectorAll('#msg-reader-pane mark')].some(m => m.textContent.toLowerCase() === 'relatório')"
    )

    # 6. Person autocomplete (#msg-person-q -> /api/people/mini)
    click(browser, "#msg-clear-filters")
    browser.wait("location.hash === '#/messages' && document.querySelector('#msg-person-q')")
    target_name = api(browser, f"/api/person/{uid}")["name"].split()[0]
    browser.run(f"""(() => {{
        const inp = document.querySelector('#msg-person-q');
        inp.value = {json.dumps(target_name)};
        inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
    }})()""")
    browser.wait("document.querySelector('.msg-person-menu [data-pick-person]')")
    click(browser, ".msg-person-menu [data-pick-person]")
    browser.wait("location.hash.includes('person=') && document.querySelector('.msg-person-pill')")

    # 6. Email thread renders subject, From -> To, own body, and Gmail link
    click(browser, "#msg-clear-filters")
    browser.wait("location.hash === '#/messages' && !document.querySelector('#msg-reader-pane .loading')")
    click(browser, '[data-src="email"]')
    browser.wait(
        "location.hash === '#/messages?source=email'"
        " && !document.querySelector('#msg-reader-pane .loading')"
        " && document.querySelector('.msg-email')"
    )
    assert browser.run("!!document.querySelector('.msg-email a.gmail-link')")
    assert browser.run("document.querySelector('.msg-email-fromto').textContent.includes('→')")

    # 7. Mobile 390 px: one column at a time, Back button returns to list, zero horizontal overflow
    try:
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
        show(
            browser,
            "#/messages?source=icq",
            "!document.querySelector('#msg-list-pane .loading') && document.querySelector('.msg-thr-item')",
        )
        assert browser.run("getComputedStyle(document.querySelector('#msg-list-pane')).display !== 'none'")
        assert browser.run("getComputedStyle(document.querySelector('#msg-reader-pane')).display === 'none'")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")

        click(browser, ".msg-thr-item")
        browser.wait(
            "location.hash.includes('thread=')"
            " && !document.querySelector('#msg-reader-pane .loading')"
            " && getComputedStyle(document.querySelector('#msg-reader-pane')).display !== 'none'"
        )
        assert browser.run("getComputedStyle(document.querySelector('#msg-list-pane')).display === 'none'")
        assert browser.run("getComputedStyle(document.querySelector('#msg-back')).display !== 'none'")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")

        click(browser, "#msg-back")
        browser.wait(
            "!location.hash.includes('thread=')"
            " && getComputedStyle(document.querySelector('#msg-list-pane')).display !== 'none'"
        )
        assert browser.run("getComputedStyle(document.querySelector('#msg-reader-pane')).display === 'none'")
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)

    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_messages_person_filter_hides_other_people_in_shared_email_thread_and_toggles_all(app):
    """On #/messages?person=<uid>, an email thread shared with separate exchanges to another
    person shows only the filtered person's messages with a discreet notice, toggles to show
    all (`all=1`) and back in Portuguese and English, and fits 390 px without overflow."""
    from contacts import db, text_index

    browser, _, _ = app
    browser.run("window.__errors = []")

    con = db.connect()
    people_rows = con.execute(
        "SELECT p.uid, p.name, MIN(ad.id)"
        " FROM people p"
        " JOIN person_identities pi ON pi.person_id = p.id"
        " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
        " JOIN addresses ad ON ad.email = i.value"
        " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.name IS NOT NULL AND p.name != ''"
        " GROUP BY p.id ORDER BY p.id LIMIT 2"
    ).fetchall()
    assert len(people_rows) == 2
    (uid_a, name_a, aid_a), (_uid_b, name_b, aid_b) = people_rows
    me_aid = con.execute(
        "SELECT ad.id FROM addresses ad JOIN me ON me.email = ad.email WHERE me.confirmed = 1 LIMIT 1"
    ).fetchone()[0]
    base_mid = (con.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()[0]) + 100
    inserted_mids = [base_mid + k for k in range(5)]
    base_ts = 1796000000  # late 2026 so it sits at the top of email threads
    gm_key = "gm_browser_shared_ab"
    con.executemany(
        "INSERT INTO messages(id, gm_msgid, gm_thrid, message_id, ts, internal_ts, subject,"
        " body, body_new, body_kind, n_att, size) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'plain', 0, 420)",
        [
            (inserted_mids[0], f"gb{inserted_mids[0]}", gm_key, f"<{inserted_mids[0]}@test.example>", base_ts, base_ts,
             "Encontro de fim de ano", "Texto exclusivo com A 1", "Texto exclusivo com A 1"),
            (inserted_mids[1], f"gb{inserted_mids[1]}", gm_key, f"<{inserted_mids[1]}@test.example>", base_ts + 600, base_ts + 600,
             "Encontro de fim de ano", "Texto separado trocado so com B 1", "Texto separado trocado so com B 1"),
            (inserted_mids[2], f"gb{inserted_mids[2]}", gm_key, f"<{inserted_mids[2]}@test.example>", base_ts + 1200, base_ts + 1200,
             "Re: Encontro de fim de ano", "Texto separado trocado so com B 2", "Texto separado trocado so com B 2"),
            (inserted_mids[3], f"gb{inserted_mids[3]}", gm_key, f"<{inserted_mids[3]}@test.example>", base_ts + 1800, base_ts + 1800,
             "Re: Encontro de fim de ano", "Texto exclusivo com A 2", "Texto exclusivo com A 2"),
            (inserted_mids[4], f"gb{inserted_mids[4]}", gm_key, f"<{inserted_mids[4]}@test.example>", base_ts + 2400, base_ts + 2400,
             "Re: Encontro de fim de ano", "Texto exclusivo com A 3", "Texto exclusivo com A 3"),
        ],
    )
    con.executemany(
        "INSERT INTO message_flags VALUES (?, ?, ?, 0, 0, 0, 0, 0, ?)",
        [
            (inserted_mids[0], 1, 1, 1),
            (inserted_mids[1], 1, 1, 1),
            (inserted_mids[2], 0, 0, 0),
            (inserted_mids[3], 0, 0, 0),
            (inserted_mids[4], 1, 1, 1),
        ],
    )
    con.executemany(
        "INSERT INTO message_addresses(message_id, address_id, role, name) VALUES (?, ?, ?, ?)",
        [
            (inserted_mids[0], me_aid, "from", "Alex Prado"),
            (inserted_mids[0], aid_a, "to", name_a),
            (inserted_mids[1], me_aid, "from", "Alex Prado"),
            (inserted_mids[1], aid_b, "to", name_b),
            (inserted_mids[2], aid_b, "from", name_b),
            (inserted_mids[2], me_aid, "to", "Alex Prado"),
            (inserted_mids[3], aid_a, "from", name_a),
            (inserted_mids[3], me_aid, "to", "Alex Prado"),
            (inserted_mids[4], me_aid, "from", "Alex Prado"),
            (inserted_mids[4], aid_a, "to", name_a),
        ],
    )
    con.commit()

    tid = f"email:{gm_key}"
    try:
        show(
            browser,
            f"#/messages?person={uid_a}&source=email&thread={tid}",
            "!document.querySelector('#msg-list-pane .loading, #msg-reader-pane .loading')"
            " && document.querySelector('#msg-scope-note #msg-show-all')"
            " && document.querySelectorAll('#msg-stream .msg-email').length === 3",
        )
        # List item shows only person A (never person B or +1)
        list_row_text = browser.run(
            f"document.querySelector('[data-open-thread={json.dumps(tid)}] .msg-thr-name').textContent"
        )
        assert name_a in list_row_text and name_b not in list_row_text and "+1" not in list_row_text

        # Reader shows 3 messages, hides person B's text and header name, and displays the discreet Portuguese notice
        head_pt = browser.run("document.querySelector('.msg-reader-head').textContent")
        assert "3 mensagens" in head_pt and name_b not in head_pt
        note_pt = browser.run("document.querySelector('#msg-scope-note').textContent.trim()")
        assert note_pt == "2 mensagens desta conversa são com outras pessoas: mostrar"
        assert "Texto separado trocado so com B" not in browser.run("document.querySelector('#msg-stream').textContent")

        # Click "mostrar" -> reloads with all=1 (all 5 messages visible) and offers way back
        click(browser, "#msg-show-all")
        browser.wait(
            "!document.querySelector('#msg-reader-pane .loading')"
            " && document.querySelectorAll('#msg-stream .msg-email').length === 5"
            " && document.querySelector('#msg-scope-note #msg-show-person')"
        )
        head_all_pt = browser.run("document.querySelector('.msg-reader-head').textContent")
        assert "5 mensagens" in head_all_pt and name_b in head_all_pt
        assert "Texto separado trocado so com B 1" in browser.run("document.querySelector('#msg-stream').textContent")
        back_pt = browser.run("document.querySelector('#msg-scope-note').textContent.trim()")
        assert back_pt == f"Mostrando toda a conversa: mostrar só as mensagens com {name_a}"

        # Click way back -> returns to 3 messages of person A
        click(browser, "#msg-show-person")
        browser.wait(
            "!document.querySelector('#msg-reader-pane .loading')"
            " && document.querySelectorAll('#msg-stream .msg-email').length === 3"
            " && document.querySelector('#msg-scope-note #msg-show-all')"
        )
        assert "3 mensagens" in browser.run("document.querySelector('.msg-reader-head').textContent")

        # English UI catalog check + 390 px overflow check
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait(
            "document.documentElement.lang === 'en'"
            " && !document.querySelector('#msg-reader-pane .loading')"
            " && document.querySelector('#msg-scope-note #msg-show-all')"
        )
        note_en = browser.run("document.querySelector('#msg-scope-note').textContent.trim()")
        assert note_en == "2 messages in this conversation are with other people: show"
        click(browser, "#msg-show-all")
        browser.wait(
            "!document.querySelector('#msg-reader-pane .loading')"
            " && document.querySelector('#msg-scope-note #msg-show-person')"
        )
        back_en = browser.run("document.querySelector('#msg-scope-note').textContent.trim()")
        assert back_en == f"Showing the whole conversation: show only messages with {name_a}"

        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 1280")
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
            browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
        marks = ",".join("?" * len(inserted_mids))
        con.execute(f"DELETE FROM message_addresses WHERE message_id IN ({marks})", inserted_mids)
        con.execute(f"DELETE FROM message_flags WHERE message_id IN ({marks})", inserted_mids)
        con.execute(f"DELETE FROM messages WHERE id IN ({marks})", inserted_mids)
        con.commit()
        text_index.sync(con)
        con.commit()
        con.close()

    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_in_another_language_rewrite_badges_on_story_topics_and_circles(app, monkeypatch):
    """Switching to English shows 'in another language: rewrite' badges + buttons with local job
    progress on Profile (story + topics), Map (topics), and Circles (list + detail), and
    switching back to Portuguese reuses cached circle names without asking the model again."""
    from contacts import circles, db, story, topics

    browser, _, _ = app
    con = db.connect()
    try:
        story.ensure_schema(con)
        topics.ensure_schema(con)
        circles.ensure_schema(con)
        uid_row = con.execute(
            "SELECT s.uid FROM person_story s JOIN person_topics pt ON pt.uid = s.uid LIMIT 1"
        ).fetchone()
        assert uid_row is not None
        uid = uid_row[0]
        saved_story = con.execute(
            "SELECT text, model, input_hash, created_at, flags, lang FROM person_story WHERE uid = ?",
            (uid,),
        ).fetchone()
        saved_clusters = con.execute("SELECT id, label, label_lang FROM topic_clusters").fetchall()
        con.execute("UPDATE person_story SET lang = 'pt' WHERE uid = ?", (uid,))
        con.execute("UPDATE topic_clusters SET label_lang = 'pt' WHERE label IS NOT NULL")
        con.commit()

        asked_circles = []

        def fake_circle_name(_model, system, prompt, **_kw):
            asked_circles.append(system)
            first = next((ln for ln in prompt.splitlines() if ln.startswith("- ")), "- x: Group (5)")
            base = first.split(":", 1)[1].split("(")[0].strip()[:24]
            return f"EN {base}" if "in English" in system else f"PT {base}"

        monkeypatch.setattr(topics, "generate", fake_circle_name)
        circles.build(con, name_with_model=True, lang="pt")
        assert asked_circles
    finally:
        con.close()

    try:
        show(browser, "#/", "document.querySelector('#view .page')")
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'en')")

        # 1. Profile: story badge + rewrite button runs local job and updates story in place
        def fake_story_write(_model, _prompt, _supported, lang="pt"):
            return (
                "You worked together on several open-source releases between 2019 and 2024 and still "
                "exchange occasional project updates today, with your latest message in November 2026 "
                "covering the upcoming winter workshop schedule and shared technical notes."
                " " * 1 + ("Extra context words keeps length comfortably above one hundred words. " * 9),
                [],
            )

        monkeypatch.setattr(story, "write", fake_story_write)
        show(browser, f"#/p/{uid}", "document.querySelector('#story-card [data-lang-rewrite=\"story\"]')")
        story_bar = browser.run("document.querySelector('#story-card [data-lang-rewrite=\"story\"]').textContent")
        assert "Story in Portuguese — rewrite in English" in story_bar and "Rewrite" in story_bar
        assert "contacts " not in browser.run("document.querySelector('#story-card').textContent")
        assert browser.run("!!document.querySelector('#person-topics-card [data-lang-rewrite=\"topics\"]')")

        click(browser, "#rewrite-story")
        browser.wait(
            "!document.querySelector('#story-card [data-lang-rewrite=\"story\"]')"
            " && document.querySelector('#story-card .story')?.textContent.includes('open-source releases')",
            timeout=60,
        )

        # 2. Map: topics badge + rewrite button updates topic dropdown in place
        def fake_topics_build(job_con=None, labels=True, lang=None, on_progress=None, **_kw):
            c = job_con or db.connect()
            if on_progress:
                on_progress(1, 2)
            c.execute("UPDATE topic_clusters SET label = 'English ' || id, label_lang = ? WHERE label IS NOT NULL", (lang or "en",))
            c.commit()
            if on_progress:
                on_progress(2, 2)
            if job_con is None:
                c.close()
            return {"k": 2, "labelled": 2, "reused": 0, "failed": 0, "other_language": 0}

        monkeypatch.setattr(topics, "build", fake_topics_build)
        con_u = db.connect()
        try:
            topics.ensure_schema(con_u)
            if not con_u.execute("SELECT 1 FROM sqlite_master WHERE name = 'units'").fetchone():
                con_u.execute("CREATE TABLE units (id INTEGER PRIMARY KEY, vector BLOB)")
            if not con_u.execute("SELECT 1 FROM units WHERE vector IS NOT NULL LIMIT 1").fetchone():
                con_u.execute("INSERT INTO units(vector) VALUES (X'0000')")
                con_u.commit()
        finally:
            con_u.close()

        show(browser, "#/map", "document.querySelector('#map-topics-lang [data-lang-rewrite=\"topics\"]')")
        map_bar = browser.run("document.querySelector('#map-topics-lang').textContent")
        assert "in another language" in map_bar and "Rewrite" in map_bar
        click(browser, "#rewrite-map-topics")
        browser.wait("!document.querySelector('#map-topics-lang [data-lang-rewrite=\"topics\"]')", timeout=60)
        assert "English " in browser.run("document.querySelector('#topic').textContent")

        # 3. Circles: detail & list show badge; rewrite updates names in place; switching back to PT reuses cached PT names
        first_key = api(browser, "/api/circles")["circles"][0]["key"]
        show(browser, f"#/circles/{first_key}", "document.querySelector('[data-lang-rewrite=\"circle\"]')")
        assert "In another language" in browser.run("document.querySelector('[data-lang-rewrite=\"circle\"]').textContent")

        show(browser, "#/circles", "document.querySelector('#circles-lang-wrap [data-lang-rewrite=\"circles\"]')")
        assert "in another language" in browser.run("document.querySelector('#circles-lang-wrap').textContent")
        asked_circles.clear()
        click(browser, "#rewrite-circles")
        browser.wait("!document.querySelector('#circles-lang-wrap [data-lang-rewrite=\"circles\"]')", timeout=60)
        assert asked_circles and all("in English" in s for s in asked_circles)
        assert browser.run("document.querySelector('.circle-card h2').textContent").startswith("EN ")

        # Switch back to PT: cached PT circle names appear at once, with zero badge and zero model calls!
        asked_circles.clear()
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR' && document.querySelector('.circle-card h2')?.textContent.startsWith('PT ')")
        assert not browser.run("!!document.querySelector('#circles-lang-wrap [data-lang-rewrite=\"circles\"]')")
        assert asked_circles == []
    finally:
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
        con_restore = db.connect()
        try:
            if saved_story:
                con_restore.execute(
                    "UPDATE person_story SET text=?, model=?, input_hash=?, created_at=?, flags=?, lang=? WHERE uid=?",
                    (*saved_story, uid),
                )
            for cid, lbl, llang in saved_clusters:
                con_restore.execute("UPDATE topic_clusters SET label=?, label_lang=? WHERE id=?", (lbl, llang, cid))
            con_restore.execute("DELETE FROM circle_names")
            circles.build(con_restore, name_with_model=False)
            con_restore.commit()
        finally:
            con_restore.close()


def _portuguese_only_words(demo_con) -> tuple[set[str], set[str]]:
    """Build a comprehensive set of Portuguese-only lowercase words from every Portuguese msgid
    across `locales/en/*.json` minus every word that appears in any English translation, brand
    or language autonym, or in the demo database's own person/place/group/identity names."""
    import re
    from contacts import i18n

    word_re = re.compile(r"[^\W\d_]{2,}", re.UNICODE)
    field_re = re.compile(r"\{[a-zA-Z0-9_]+\}")

    pt_words: set[str] = set()
    en_words: set[str] = set()
    for path in sorted((i18n.LOCALES / "en").glob("*.json")):
        for key, val in json.loads(path.read_text(encoding="utf-8")).items():
            clean_key = field_re.sub(" ", key.split("\x04", 1)[-1])
            pt_words.update(w.lower() for w in word_re.findall(clean_key))
            vals = val.values() if isinstance(val, dict) else (val,)
            for text in vals:
                clean_val = field_re.sub(" ", text)
                en_words.update(w.lower() for w in word_re.findall(clean_val))

    # Brand, autonyms in the language selector, file/protocol tokens, and bilingual words.
    allowed = {
        "saudade", "português", "español", "italiano", "english",
        "vipassana", "substack", "whatsapp", "telegram", "signal", "linkedin",
        "facebook", "twitter", "instagram", "gmail", "gravatar", "github",
        "icq", "ollama", "tailscale", "dns", "csv", "json", "utc", "mbox",
        "sqlite", "vcf", "zip", "http", "https", "mailto", "tel",
        "ex", "colleghi", "milano", "torino", "bologna", "roma", "lisboa",
    }
    data_words: set[str] = set()
    for sql in (
        "SELECT name FROM people WHERE name IS NOT NULL",
        "SELECT value FROM identities WHERE value IS NOT NULL",
        "SELECT name FROM message_addresses WHERE name IS NOT NULL",
        "SELECT title FROM chat_threads WHERE title IS NOT NULL",
        "SELECT name FROM cards WHERE name IS NOT NULL",
        "SELECT nickname FROM cards WHERE nickname IS NOT NULL",
        "SELECT org FROM cards WHERE org IS NOT NULL",
        "SELECT title FROM cards WHERE title IS NOT NULL",
        "SELECT city FROM cards WHERE city IS NOT NULL",
        "SELECT country FROM cards WHERE country IS NOT NULL",
    ):
        for (text,) in demo_con.execute(sql):
            data_words.update(w.lower() for w in word_re.findall(str(text)))

    # Exclude short 2-letter tokens that collide with initials ("de", "da", "em" are checked
    # apart from 2-letter avatar initials by stripping `.avatar` elements in the DOM).
    pt_only = (pt_words - en_words - allowed - data_words) | {
        "pessoas", "mensagens", "círculos", "laços", "preferências", "fontes", "divulgar",
        "perguntar", "revisar", "empresas", "listas", "dossiê", "início", "próximos",
        "presentes", "distantes", "passado", "auge", "hoje", "ontem", "nenhum", "nenhuma",
        "você", "seus", "suas", "não", "ainda", "também", "quando", "onde", "sobre",
        "desde", "até", "então", "apenas", "todos", "todas", "salvar", "cancelar",
        "desfazer", "ocultar", "mostrar", "buscar", "atualizar", "aplicar", "confirmar",
        "história", "temas", "fatos", "papéis", "parentesco", "cônjuge", "sociedade",
        "carregando", "calculando", "conversa", "conversas", "ligação", "ligações",
    }
    return pt_only, (en_words | allowed | data_words)


def test_english_demo_every_screen_has_no_portuguese_only_words(tmp_path, monkeypatch):
    """Final browser sweep: open every screen in English on the English demo database and
    fail if any visible UI copy, tooltip, placeholder, or aria-label contains a Portuguese-only
    word (demo person names and message bodies excluded)."""
    import contextlib
    import io
    import re
    import demo
    from contacts import circles, db, lists, paths, pipeline, relations, roles_estimate, settings
    from contacts.web import server

    monkeypatch.setattr(pipeline, "missing_models", lambda: (_ for _ in ()).throw(SystemExit("offline")))

    en_dir = tmp_path / "en_sweep"
    en_dir.mkdir()
    monkeypatch.setenv("CONTACTS_CONFIG", str(en_dir / "config.json"))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(en_dir / "demo.memoria.db"))
    keep = (db.DB, paths.DB)
    srv = None
    browser = None
    try:
        demo.generate(en_dir / "demo.db", n_people=160, quiet=True, lang="en")
        settings.save({"interface_language": "en"})
        con = db.connect()
        with contextlib.redirect_stdout(io.StringIO()):
            circles.build(con, name_with_model=False)
            roles_estimate.build(con, quiet=True)
            relations.build(con, quiet=True)
        made = lists.create(con, "Volleyball and travel", ["volleyball", "travel"])
        for item in lists.suggestions(con, made["id"])["items"][:3]:
            lists.set_member(con, made["id"], item["pid"], True)
        pt_only, allowed_words = _portuguese_only_words(con)
        est_row = con.execute(
            "SELECT e.uid FROM role_estimates e JOIN people p ON p.uid = e.uid"
            " WHERE e.p >= 0.7 AND p.is_me = 0 AND p.kind = 'pessoa'"
            " AND NOT EXISTS (SELECT 1 FROM person_identities pi JOIN person_tags pt ON pt.anchor = pi.identity_id WHERE pi.person_id = p.id)"
            " AND NOT EXISTS (SELECT 1 FROM person_identities pi JOIN profile_overrides po ON po.anchor = pi.identity_id WHERE pi.person_id = p.id)"
            " LIMIT 1"
        ).fetchone()
        est_uid = est_row[0] if est_row else None
        org_row = con.execute("SELECT uid FROM people WHERE kind = 'organizacao' LIMIT 1").fetchone()
        org_uid = org_row[0] if org_row else None
        camp_row = con.execute("SELECT id FROM campaigns ORDER BY id LIMIT 1").fetchone()
        camp_id = camp_row[0] if camp_row else None
        con.close()

        srv = server.make_server(0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        browser = cdp.Browser(1280, 900)
        browser.go(f"{base}/?t={srv.key}")
        browser.wait("document.querySelector('#view .page') && document.documentElement.lang === 'en'")
        browser.wait("!document.querySelector('#home-reconnect-slot')")

        uid = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
        circle_key = (api(browser, "/api/circles").get("circles") or [{}])[0].get("key", "")
        icq_tid = (api(browser, "/api/messages/threads?source=icq&size=1").get("threads") or [{}])[0].get("id", "")

        routes = [
            "#/",
            "#/news",
            "#/people",
            f"#/people?p={uid}",
            f"#/p/{uid}",
            *([f"#/p/{est_uid}"] if est_uid else []),
            "#/messages",
            *([f"#/messages?source=icq&thread={icq_tid}"] if icq_tid else []),
            f"#/messages?person={uid}",
            "#/map",
            *REWIND_READY,
            "#/circles",
            *([f"#/circles/{circle_key}"] if circle_key else []),
            "#/ties",
            f"#/ties?p={uid}",
            "#/lists",
            f"#/lists/{made['id']}",
            "#/companies",
            *([f"#/companies/{org_uid}"] if org_uid else []),
            "#/review",
            "#/review/duplicates",
            "#/review/duplicates?mode=batch",
            "#/review/roles",
            "#/review/merged",
            "#/review/relations",
            "#/outreach",
            *([f"#/outreach/{camp_id}"] if camp_id else []),
            "#/ask",
            "#/sources",
            "#/preferences",
            "#/welcome?step=1",
            "#/welcome?step=2",
            "#/welcome?step=3",
            "#/welcome?step=4",
        ]

        # Extract visible UI text + tooltips/placeholders/aria-labels while stripping demo
        # message bodies/subjects, avatar initials, and the language selector autonyms.
        extract_js = """(() => {
          const clone = document.body.cloneNode(true);
          const strip = [
            '.avatar', '.lang-switch', 'select[data-key="interface_language"] option',
            'select[data-key="language"] option', 'select[data-key="shared_language"] option',
            '.msg-bubble-text', '.msg-thr-snip', '.msg-thr-subj', '.msg-email-body',
            '.msg-email-subj', '.msgs li span:last-child', '.rewind-words', 'script', 'style', '[hidden]'
          ];
          for (const sel of strip) clone.querySelectorAll(sel).forEach((n) => n.remove());
          const chunks = [clone.innerText || clone.textContent || ''];
          clone.querySelectorAll('[title], [placeholder], [aria-label]').forEach((el) => {
            for (const attr of ['title', 'placeholder', 'aria-label']) {
              const v = el.getAttribute(attr);
              if (v) chunks.push(v);
            }
          });
          return chunks.join('\\n');
        })()"""

        word_re = re.compile(r"[^\W\d_]{2,}", re.UNICODE)
        pt_diacritic_re = re.compile(r"[ãõçáéíóúâêôà]", re.IGNORECASE)
        leaks: list[str] = []

        for route_hash in routes:
            show(browser, route_hash, "document.querySelector('#view .page, #view .empty')")
            if "?p=" in route_hash and route_hash.startswith("#/people"):
                browser.wait("document.querySelector('#drawer:not([hidden])')?.dataset.loaded")
            if route_hash.startswith("#/messages"):
                browser.wait("!document.querySelector('#msg-list-pane .loading, #msg-reader-pane .loading')")
            if route_hash in REWIND_READY:   # the cover and a year are one view: wait for the one asked for
                browser.wait(REWIND_READY[route_hash])
            if route_hash == "#/ask":
                # Also exercise an Ask query on screen so the rendered answer is checked too.
                browser.run("""(() => {
                  const q = document.querySelector('#ask-q');
                  if (q) {
                    q.value = "Who haven't I talked to in over a year?";
                    q.form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
                  }
                })()""")
                browser.wait("!document.querySelector('#ask-answer .loading')", timeout=30)
            if route_hash == "#/sources" and browser.run("!!document.querySelector('#src-run-all')"):
                click(browser, "#src-run-all")
                browser.wait("document.querySelector('dialog[open]')")
            if route_hash == "#/preferences" and browser.run("!!document.querySelector('#comment-open')"):
                click(browser, "#comment-open")
                browser.wait("document.querySelector('#comment[open]')")
            if route_hash.startswith("#/welcome?step="):
                want_step = route_hash.split("step=", 1)[1]
                browser.wait(f"document.querySelector('.welcome-page')?.dataset.welcomeStep === '{want_step}'")
            if route_hash == "#/welcome?step=2":
                browser.run("""(() => {
                  const keys = [...document.querySelectorAll('[data-toggle-card]')].map(b => b.dataset.toggleCard);
                  for (const k of keys) document.querySelector(`[data-toggle-card="${k}"]`)?.click();
                })()""")
                browser.wait("document.querySelector('[data-source-card=\"gmail\"].is-open')")
            if route_hash == "#/welcome?step=4":
                browser.wait("document.querySelector('#intake-ai-card details.how-it-works')")
                browser.run("document.querySelector('#intake-ai-card details.how-it-works').open = true")

            assert not browser.run("!!document.querySelector('.error-box')"), route_hash
            text = browser.run(extract_js)
            browser.run("document.querySelectorAll('dialog[open]').forEach((d) => d.close())")
            # Strip email addresses and URLs before tokenizing words.
            cleaned = re.sub(r"https?://\S+|\S+@\S+", " ", text)
            bad_here: list[str] = []
            for match in word_re.finditer(cleaned):
                raw_w = match.group(0)
                w = raw_w.lower()
                if len(w) <= 2 and raw_w.isupper():
                    continue  # 2-letter uppercase codes (BR, GB, PT, US, AI, ICQ, etc.)
                if w in pt_only or (pt_diacritic_re.search(w) and w not in allowed_words):
                    start = max(0, match.start() - 25)
                    end = min(len(cleaned), match.end() + 25)
                    snippet = " ".join(cleaned[start:end].split())
                    bad_here.append(f"{raw_w!r} ({snippet!r})")
            if bad_here:
                uniq = list(dict.fromkeys(bad_here))[:12]
                leaks.append(f"{route_hash}: {', '.join(uniq)}")

        assert not leaks, "Portuguese words found on English screens:\n" + "\n".join(leaks)
        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        if browser is not None:
            browser.close()
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        db.DB, paths.DB = keep


def test_news_screen_periods_reload_leave_mark_seen_and_mobile(app):
    """#/news: nav placement right after Home, two lists linked to #/p/<uid> and
    #/messages?person=<uid>, both new-person proofs, long-silence badge, collapsed groups row,
    reload never emptying the screen, period hash chips, 'Marcar tudo como visto' with Undo,
    advancing last_seen on leaving the screen, English localization, and 390 px zero overflow."""
    browser, _, _ = app
    browser.run("window.__errors = []")

    # 1. Nav rail places "#/news" immediately after "#/"
    nav_hrefs = browser.run("[...document.querySelectorAll('#nav a')].map(a => a.getAttribute('href'))")
    assert nav_hrefs.index("#/news") == nav_hrefs.index("#/") + 1

    # Reset last_seen to simulate first visit (30-day window).
    api(browser, "/api/news/seen", {"restore": None})
    show(browser, "#/news", "document.querySelector('#news-people') && document.querySelector('#news-conversations')")

    people_count = browser.run("document.querySelectorAll('#news-people [data-news-person]').length")
    conv_count = browser.run("document.querySelectorAll('#news-conversations [data-news-conv]').length")
    assert people_count >= 4 and conv_count >= 5

    # Both proofs render in distinct badges, and every row links to #/p/<uid> and #/messages?person=<uid>.
    assert browser.run("!!document.querySelector('#news-people [data-proof=\"conversa\"]')")
    assert browser.run("!!document.querySelector('#news-people [data-proof=\"importacao\"]')")
    assert browser.run(
        "[...document.querySelectorAll('#news-people .news-row, #news-conversations .news-row')].every("
        "r => r.querySelector('a[href^=\"#/p/\"]') && r.querySelector('a[href^=\"#/messages?person=\"]'))"
    )
    # Long-silence badge ("depois de N anos") and collapsed groups row.
    assert browser.run("document.querySelector('#news-conversations [data-silence-years]')?.textContent.includes('depois de')")
    assert browser.run("document.querySelector('#news-groups')?.open === false")
    click(browser, "#news-groups summary")
    browser.wait("document.querySelector('#news-groups').open === true")
    assert browser.run("!!document.querySelector('#news-groups a[href^=\"#/messages?groups=only&thread=chat\"]')")

    # 2. Reloading must NOT advance last_seen or empty the screen.
    browser.run("window.__beforeNewsReload = true; location.reload()")
    browser.wait(
        "!window.__beforeNewsReload && document.querySelector('#news-people') && document.querySelector('#news-conversations')"
    )
    assert browser.run("document.querySelectorAll('#news-people [data-news-person]').length") == people_count
    assert api(browser, "/api/news")["first_visit"] is True

    # 3. Period chips update hash without advancing last_seen.
    click(browser, '[data-period="7d"]')
    browser.wait("location.hash === '#/news?period=7d' && document.querySelector('[data-period=\"7d\"].on')")
    click(browser, '[data-period="90d"]')
    browser.wait("location.hash === '#/news?period=90d' && document.querySelector('[data-period=\"90d\"].on')")
    click(browser, '[data-period="visita"]')
    browser.wait("location.hash === '#/news' && document.querySelector('[data-period=\"visita\"].on')")
    assert api(browser, "/api/news")["first_visit"] is True

    # 4. "Marcar tudo como visto" empties the 'visita' view in place, and Undo restores it.
    click(browser, "#news-mark-seen")
    browser.wait("document.querySelector('#news-empty') && document.querySelector('#toast.show button')")
    assert "Nada novo desde" in browser.run("document.querySelector('#news-empty').textContent")
    click(browser, "#toast button")
    browser.wait("document.querySelector('#news-people') && document.querySelector('#news-conversations')")

    # 5. Leaving the screen advances last_seen; coming back shows 'Nada novo desde ...', while 30d still shows history.
    show(browser, "#/people", "document.querySelector('#q')")
    browser.wait("fetch('/api/news').then(r => r.json()).then(d => d.first_visit === false)")
    show(browser, "#/news", "document.querySelector('#news-empty')")
    assert "Nada novo desde" in browser.run("document.querySelector('#news-empty').textContent")
    click(browser, '[data-period="30d"]')
    browser.wait("location.hash === '#/news?period=30d' && document.querySelector('#news-conversations')")

    # 6. English UI & 390 px mobile viewport with zero horizontal scroll.
    try:
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en' && document.querySelector('h1')?.textContent === \"What's new\"")
        page_text = browser.run("document.querySelector('#view').textContent")
        assert "New people" in page_text and "Conversations that moved" in page_text
        assert "first conversation" in page_text and "imported ·" in page_text and "after " in page_text

        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        api(browser, "/api/news/seen", {"restore": None})

    assert [e for e in browser.run("window.__errors || []") if "ResizeObserver" not in e] == []



def test_story_paragraphs_and_low_support_render_on_profile_and_drawer(app):
    from contacts import db, story

    browser, _, _ = app
    con = db.connect()
    uid = None
    saved = None
    try:
        story.ensure_schema(con)
        row = con.execute(
            "SELECT p.uid FROM people p JOIN closeness c ON c.person_id = p.id"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' ORDER BY c.today DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        uid = row[0]
        saved = con.execute(
            "SELECT text, model, input_hash, created_at, flags, lang FROM person_story WHERE uid = ?",
            (uid,),
        ).fetchone()
        multi_text = (
            "Primeiro parágrafo com como se conheceram na universidade e os primeiros projetos juntos.\n\n"
            "Segundo parágrafo com as viagens, os grupos em comum e a retomada depois de anos.\n\n"
            "Terceiro parágrafo fechando no presente, com conversas ativas nesta semana."
        )
        con.execute(
            "INSERT OR REPLACE INTO person_story(uid, text, model, input_hash, created_at, flags, lang)"
            " VALUES (?, ?, 'gemma-local', 'h', 1795000000, ?, 'pt')",
            (uid, multi_text, json.dumps(["pouco_apoio"])),
        )
        con.commit()
    finally:
        con.close()

    try:
        show(browser, f"#/p/{uid}", "document.querySelector('#story-card .story p')")
        n_paras = browser.run("document.querySelectorAll('#story-card .story p').length")
        assert n_paras == 3
        paras = browser.run("[...document.querySelectorAll('#story-card .story p')].map(p => p.textContent)")
        assert paras[0].startswith("Primeiro parágrafo")
        assert paras[1].startswith("Segundo parágrafo")
        assert paras[2].startswith("Terceiro parágrafo")
        assert browser.run("!!document.querySelector('#story-card [data-low-support]')")
        assert "mais de um terço" in browser.run("document.querySelector('#story-card [data-low-support]').textContent")

        # Side drawer on People also renders all 3 paragraphs cleanly
        show(browser, f"#/people?p={uid}", "document.querySelector('#drawer:not([hidden]) #story-card .story p')")
        assert browser.run("document.querySelectorAll('#drawer #story-card .story p').length") == 3

        # Mobile width (390 px): zero horizontal overflow
        show(browser, f"#/p/{uid}", "document.querySelector('#story-card .story p')")
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        con2 = db.connect()
        try:
            if saved:
                con2.execute(
                    "INSERT OR REPLACE INTO person_story(uid, text, model, input_hash, created_at, flags, lang)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (uid, *saved),
                )
            elif uid:
                con2.execute("DELETE FROM person_story WHERE uid = ?", (uid,))
            con2.commit()
        finally:
            con2.close()

    assert [e for e in browser.run("window.__errors || []") if "ResizeObserver" not in e] == []


# ---------------------------------------------------------------- Rewind (#/rewind)


def rewind_day() -> str:
    """The day the demo tells its yearly conversations on (tests/demo.py)."""
    import demo

    return demo.rewind_day()


def pt_num(n: int) -> str:
    return f"{n:,}".replace(",", ".")


@contextlib.contextmanager
def utc_clock(browser):
    """The page's own calendar in UTC, as the demo's days are: "today" is the same day for both."""
    browser.call("Emulation.setTimezoneOverride", timezoneId="UTC")
    try:
        yield
    finally:
        browser.call("Emulation.setTimezoneOverride", timezoneId="")


def hover(browser, selector):
    """The mouse over the middle of an element, as the charts hear it."""
    browser.run(f"""(() => {{
        const hit = document.querySelector({json.dumps(selector)});
        const r = hit.getBoundingClientRect();
        hit.dispatchEvent(new MouseEvent('mousemove', {{ bubbles: true, clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 }}));
    }})()""")


@contextlib.contextmanager
def answering(browser, path, change):
    """Inside, what the page asks of `path` comes back changed by `change`, a JavaScript function
    `(answer, url) => answer` (or a Response, to answer something else altogether)."""
    browser.run(f"""(() => {{
        const real = window.fetch, change = {change};
        window.__realFetch = real;
        window.fetch = async (url, init) => {{
            if (!String(url).split('?')[0].endsWith({json.dumps(path)})) return real(url, init);
            const out = await change(await (await real(url, init)).json(), String(url));
            return out instanceof Response ? out
                : new Response(JSON.stringify(out), {{ status: 200, headers: {{ 'Content-Type': 'application/json' }} }});
        }};
    }})()""")
    try:
        yield
    finally:
        browser.run("window.fetch = window.__realFetch; delete window.__realFetch")


# The text of the tooltip on screen (each chart owns one; at most one shows).
TIP = "([...document.querySelectorAll('.tooltip')].find(e => e.style.display === 'block')?.textContent || '')"


def reader_at(browser, thread, at):
    """What the Messages reader shows of the moment `at` (an epoch second) of a conversation:
    whether the first message from then on is drawn and inside the reader's window."""
    return browser.run(f"""fetch('/api/messages/thread?limit=100&id=' + encodeURIComponent({json.dumps(thread)}) + '&around={at}:0')
      .then(r => r.json()).then((res) => {{
        const first = res.messages.find((m) => m.ts >= {at}) ?? res.messages.at(-1);
        const stream = document.querySelector('#msg-stream');
        const node = stream?.querySelector(`[data-msg-id="${{first.id}}"]`);
        if (!node) return {{ drawn: false }};
        const a = stream.getBoundingClientRect(), b = node.getBoundingClientRect();
        return {{
          drawn: true,
          seen: b.bottom > a.top && b.top < a.bottom && b.top < window.innerHeight && b.bottom > 0,
          year: new Date(first.ts * 1000).getFullYear(),
          days: [...stream.querySelectorAll('.msg-day-sep')].map((s) => s.textContent.trim()),
        }};
      }})""")


MESSAGES_READY = ("location.hash.startsWith('#/messages?') && document.querySelector('#msg-stream [data-msg-id]')"
                  " && !document.querySelector('#msg-list-pane .loading, #msg-reader-pane .loading')")


def test_rewind_cover_shows_this_day_traditions_and_eras_and_opens_the_conversation_on_that_day(app):
    """#/rewind?day=<the demo's day>: the date in earlier years, oldest first, each row with one
    line of that day's words (written as text); who usually writes around this date, with both
    chips; the people of each era; and "Abrir a conversa" opens Messages on that day."""
    browser, _, _ = app
    day = rewind_day()
    browser.run("window.__errors = []")
    nav = browser.run("[...document.querySelectorAll('#nav a')].map(a => a.getAttribute('href'))")
    assert nav.index("#/places") == nav.index("#/map") + 1 and nav.index("#/rewind") == nav.index("#/places") + 1 and len(nav) == 16
    with utc_clock(browser):
        today = api(browser, f"/api/rewind/today?day={day}&tz=0")
        life = api(browser, "/api/rewind/life")
        show(browser, f"#/rewind?day={day}", f"document.querySelector('#rewind-body')?.dataset.day === '{day}'")
        assert browser.run("document.querySelector('#nav a.active').getAttribute('href')") == "#/rewind"
        assert browser.run("document.querySelector('.rewind-page h1').textContent") == "Retrospectiva"
        sub = browser.run("document.querySelector('.rewind-page .page-head .sub').textContent")
        assert str(life["span"]["first"]) in sub and str(life["span"]["last"]) in sub
        assert len(life["years"]) >= 25
        # The cover has no year selected: no arrows, the select on "Toda a vida", no band on the strip.
        assert not browser.run("!!document.querySelector('#rewind-prev, #rewind-next, #rewind-strip-chart .life-band')")
        assert browser.run("document.querySelector('#rewind-year').selectedOptions[0].textContent") == "Toda a vida"
        assert browser.run("document.querySelectorAll('#rewind-strip-chart .year-hit').length") == len(life["years"])
        # The strip is one stop for the Tab key, however many years: with no year open, the newest.
        assert browser.run("[...document.querySelectorAll('#rewind-strip-chart .year-hit[tabindex=\"0\"]')].map(h => h.dataset.year)") == [
            str(life["span"]["last"])]
        assert browser.run("document.querySelectorAll('#rewind-strip-chart .year-hit[tabindex=\"-1\"]').length") == len(life["years"]) - 1

        # On this day: the years, oldest first; the first six show, the rest on request.
        years = [g["year"] for g in today["years"]]
        assert len(years) >= 5 and years == sorted(years)
        groups = "[...document.querySelectorAll('#rewind-today .rewind-year')]"
        assert browser.run(f"{groups}.map(g => Number(g.dataset.year))") == years
        assert browser.run(f"{groups}.filter(g => !g.hidden).length") == min(6, len(years))
        oldest = today["years"][0]
        head = browser.run("document.querySelector('#rewind-today .rewind-year-head').textContent")
        assert str(oldest["year"]) in head and f"há {oldest['years_ago']} ano" in head
        if len(years) > 6:
            assert str(len(years) - 6) in browser.run("document.querySelector('#rewind-more-years').textContent")
            click(browser, "#rewind-more-years")
            assert browser.run(f"{groups}.every(g => !g.hidden)")
            assert not browser.run("!!document.querySelector('#rewind-more-years')")
        # One line of that day's words per row, written as text (never as markup).
        said = [(g["year"], p) for g in today["years"] for p in g["people"] if (p.get("words") or {}).get("text")]
        assert len({year for year, _ in said}) >= 5
        year, person = said[0]
        words = person["words"]
        line = f'#rewind-today .rewind-year[data-year="{year}"] .rewind-row[data-uid="{person["uid"]}"] .rewind-words'
        assert browser.run(f"document.querySelector({json.dumps(line)}).textContent") == (
            f"Você: {words['text']}" if words["mine"] else words["text"])
        assert browser.run("[...document.querySelectorAll('.rewind-words')].every(w => w.children.length === 0 && w.textContent)")
        assert browser.run("document.querySelectorAll('#rewind-today .rewind-words').length") == len(said)

        # Who usually writes around this date: both chips, and both ways out of each row.
        usual = today["traditions"]
        assert len(usual) >= 3 and {bool(p["this_year"]) for p in usual} == {True, False}
        rows = "[...document.querySelectorAll('#rewind-traditions .rewind-row')]"
        assert browser.run(f"{rows}.map(r => r.dataset.uid)") == [p["uid"] for p in usual]
        assert "já se falaram este ano" in browser.run("document.querySelector('#rewind-traditions [data-this-year=\"1\"]').textContent")
        assert "este ano, ainda não" in browser.run("document.querySelector('#rewind-traditions [data-this-year=\"0\"]').textContent")
        assert browser.run(f"{rows}.every(r => r.querySelector('a[data-rewind-talk][href^=\"#/messages?person=\"]')"
                           " && r.querySelector('a[data-rewind-profile][href^=\"#/p/\"]'))")
        first = usual[0]
        text = browser.run(f"document.querySelector('#rewind-traditions .rewind-row[data-uid=\"{first['uid']}\"]').textContent")
        assert f"em {first['seasons']} anos diferentes, desde {first['first_year']}" in text

        # Who marked each era: one lane per person, in the order of their time, a cell per year.
        lanes = life["eras"]["lanes"]
        assert len(lanes) >= 6
        drawn = "[...document.querySelectorAll('#rewind-eras .era-lane[data-uid]')]"
        assert browser.run(f"{drawn}.map(l => l.dataset.uid)") == [lane["uid"] for lane in lanes]
        assert browser.run(f"{drawn}.every(l => l.querySelector('a.news-name[href^=\"#/p/\"]') && l.querySelector('svg .era-cell'))")
        lane = lanes[0]
        cells = [y for y in lane["years"] if y["days"] > 0]
        assert browser.run(f"document.querySelectorAll('.era-lane[data-uid=\"{lane['uid']}\"] .era-cell').length") == len(cells)
        hover(browser, f'.era-lane[data-uid="{lane["uid"]}"] .era-hit[data-year="{cells[0]["year"]}"]')
        tip = browser.run(TIP)
        assert str(cells[0]["year"]) in tip and f"{cells[0]['days']} dia" in tip and "com contato" in tip
        # The three shades of a cell and its height are said under the lanes.
        assert browser.run("[...document.querySelectorAll('#rewind-eras .era-legend > span')].map(s => s.textContent.trim())") == [
            "altura: dias com contato no ano", "1º lugar no ano", "2º ou 3º lugar", "outros anos com contato"]

        # A reading screen: every row leads to the person's page, and there is no main action.
        assert browser.run("[...document.querySelectorAll('.rewind-page .rewind-row')].every(r => r.querySelector('a[href^=\"#/p/\"]'))")
        assert not browser.run("!!document.querySelector('.rewind-page .btn.primary')")
        assert browser.run("document.querySelector('#rewind-how').open") is False

        # "Abrir a conversa" opens Messages at that moment: a message of that day is in view.
        year, person = next((g["year"], p) for g in today["years"] for p in g["people"] if p.get("thread"))
        talk = f'#rewind-today .rewind-year[data-year="{year}"] .rewind-row[data-uid="{person["uid"]}"] a[data-rewind-talk]'
        href = browser.run(f"document.querySelector({json.dumps(talk)}).getAttribute('href')")
        assert href.startswith(f"#/messages?person={person['uid']}&thread=") and href.endswith(f"&at={person['at']}")
        click(browser, talk)
        browser.wait(MESSAGES_READY)
        assert browser.run("location.hash") == href
        reader = reader_at(browser, person["thread"], person["at"])
        assert reader["drawn"] and reader["seen"] and reader["year"] == year
        assert any(str(year) in text for text in reader["days"])
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_rewind_travels_between_years_by_strip_keyboard_arrows_and_select_without_remounting(app):
    """One mount for the whole trip: a click on a bar, Enter or Space on a focused bar (the arrows
    move the focus), previous and next, the select, "Toda a vida", a cell of an era and the
    browser's Back only load the year asked for; leaving the screen takes its tooltips away."""
    browser, _, _ = app
    browser.run("window.__errors = []")
    life = api(browser, "/api/rewind/life")
    years = [y["year"] for y in life["years"]]

    def shown(year):
        return (f"document.querySelector('#rewind-body')?.dataset.year === '{year}'"
                f" && document.querySelector('.rewind-page h1').textContent === '{year}'")

    def choose(value):
        browser.run(f"""(() => {{
            const s = document.querySelector('#rewind-year');
            s.value = '{value}';
            s.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }})()""")

    key = "document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: %s, bubbles: true, cancelable: true }))"
    focused = "document.activeElement.dataset.year"
    show(browser, "#/people", "document.querySelector('#q')")
    tips = browser.run("document.querySelectorAll('.tooltip').length")
    show(browser, "#/rewind", REWIND_READY["#/rewind"] + " && document.querySelector('#rewind-strip-chart .year-hit')")
    browser.run("window.__rewindPage = document.querySelector('.rewind-page');"
                " window.__rewindStrip = document.querySelector('#rewind-strip'); performance.clearResourceTimings()")
    asked = "performance.getEntriesByType('resource').filter(e => e.name.includes('/api/rewind/%s')).length"

    # A click on a bar opens that year: the band, the bold tick, the head and the select follow.
    browser.run("document.querySelector('.year-hit[data-year=\"2016\"]').dispatchEvent(new MouseEvent('click', { bubbles: true }))")
    browser.wait(shown(2016))
    assert browser.run("location.hash") == "#/rewind?year=2016"
    assert browser.run("[...document.querySelectorAll('.year-hit[aria-pressed=\"true\"]')].map(h => h.dataset.year)") == ["2016"]
    assert browser.run("document.querySelectorAll('#rewind-strip-chart .life-band').length") == 1
    assert browser.run("document.querySelector('#rewind-strip-chart text.year-tick-on').textContent") == "2016"
    assert browser.run("document.querySelector('#rewind-year').value") == "2016"
    assert browser.run("document.querySelector('.rewind-crumb').getAttribute('href')") == "#/rewind"
    stops = "[...document.querySelectorAll('#rewind-strip-chart .year-hit[tabindex=\"0\"]')].map(h => h.dataset.year)"
    assert browser.run(stops) == ["2016"]              # the Tab key stops once on the strip: at the year open

    # The keyboard: the arrows move the focus along the bars and open nothing; Enter and Space
    # open the bar in focus, and the focus stays on it after the redraw.
    browser.run("document.querySelector('.year-hit[data-year=\"2016\"]').focus()")
    browser.run(key % "'ArrowRight'")
    assert browser.run(focused) == "2017"
    assert browser.run(stops) == ["2017"]              # ...and the stop goes with the arrows, so Shift+Tab comes back here
    browser.run(key % "'ArrowRight'")
    browser.run(key % "'ArrowLeft'")
    assert browser.run(focused) == "2017" and browser.run("location.hash") == "#/rewind?year=2016"
    browser.run(key % "'Enter'")
    browser.wait(shown(2017))
    assert browser.run(focused) == "2017"
    browser.run(key % "'ArrowLeft'")
    browser.run(key % "'ArrowLeft'")
    browser.run(key % "' '")
    browser.wait(shown(2015))
    assert browser.run(focused) == "2015" and browser.run(stops) == ["2015"]
    # At the ends the focus has nowhere further to go.
    browser.run(f"document.querySelector('.year-hit[data-year=\"{years[0]}\"]').focus()")
    browser.run(key % "'ArrowLeft'")
    assert browser.run(focused) == str(years[0])

    # Previous and next, as the year itself names them.
    y2015 = api(browser, "/api/rewind/year?year=2015")
    assert browser.run("document.querySelector('#rewind-prev').getAttribute('href')") == f"#/rewind?year={y2015['prev']}"
    click(browser, "#rewind-next")
    browser.wait(shown(y2015["next"]))
    click(browser, "#rewind-prev")
    browser.wait(shown(2015))

    # The select lists every year, newest first, after "Toda a vida"; the first year has no way back.
    span = life["span"]
    assert browser.run("[...document.querySelector('#rewind-year').options].map(o => o.value)") == [
        "", *(str(year) for year in range(span["last"], span["first"] - 1, -1))]
    choose(years[0])
    browser.wait(shown(years[0]))
    assert browser.run("document.querySelector('#rewind-prev').disabled") is True
    assert browser.run("document.querySelector('#rewind-next').tagName") == "A"
    choose(years[-1])
    browser.wait(shown(years[-1]))
    assert browser.run("document.querySelector('#rewind-next').disabled") is True
    choose("")
    browser.wait("location.hash === '#/rewind' && " + REWIND_READY["#/rewind"]
                 + " && document.querySelector('.rewind-page h1').textContent === 'Retrospectiva'")
    assert not browser.run("!!document.querySelector('#rewind-strip-chart .life-band, #rewind-prev, .rewind-crumb')")

    # A cell of an era opens its year; the browser's Back returns to the cover.
    era_year = browser.run("Number(document.querySelector('#rewind-eras .era-hit').dataset.year)")
    browser.run("document.querySelector('#rewind-eras .era-hit').dispatchEvent(new MouseEvent('click', { bubbles: true }))")
    browser.wait(shown(era_year))
    browser.run("history.back()")
    browser.wait(REWIND_READY["#/rewind"])

    # The same page all along: nothing was mounted again and the life was asked for once.
    assert browser.run("window.__rewindPage === document.querySelector('.rewind-page') && window.__rewindPage.isConnected")
    assert browser.run("window.__rewindStrip === document.querySelector('#rewind-strip')")
    assert browser.run(asked % "life") == 0 and browser.run(asked % "year") >= 8

    # Leaving the screen takes its tooltips with it.
    assert browser.run("document.querySelectorAll('.tooltip').length") > tips
    show(browser, "#/people", "document.querySelector('#q')")
    assert browser.run("document.querySelectorAll('.tooltip').length") == tips
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_rewind_year_shows_numbers_people_arrivals_reunions_missed_and_the_day_grid(app):
    """#/rewind?year=2015: the tiles and the channel counts are the API's; the year's people in
    their order with how each moved; who arrived, who came back, who was missed; the day grid
    with its months, its busiest day and a tooltip; and what a year without reunions, a year
    with no conversation and a year that is no year show."""
    browser, _, _ = app
    browser.run("window.__errors = []")
    life = api(browser, "/api/rewind/life")
    y = api(browser, "/api/rewind/year?year=2015")
    show(browser, "#/rewind?year=2015", REWIND_READY["#/rewind?year=2015"])
    assert browser.run("document.querySelector('.rewind-page h1').textContent") == "2015"
    totals = y["totals"]
    sub = browser.run("document.querySelector('.rewind-page .page-head .sub').textContent")
    assert sub == f"Você conversou com {totals['people']} pessoas em {totals['days']} dos {totals['days_total']} dias do ano."

    # The numbers are the API's.
    tile = "document.querySelector('#rewind-hero [data-tile=\"%s\"] .value')?.textContent"
    for code, value in (("people", totals["people"]), ("days", totals["days"]), ("in", totals["n_in"]), ("out", totals["n_out"])):
        assert browser.run(tile % code) == pt_num(value), code
    assert browser.run(tile % "calls") == (pt_num(totals["calls"]) if totals["calls"] else None)
    assert f"de {totals['days_total']} dias" in browser.run("document.querySelector('#rewind-hero [data-tile=\"days\"] .foot').textContent")
    counts = browser.run("Object.fromEntries([...document.querySelectorAll('.rewind-channels .legend [data-channel]')]"
                         ".map(s => [s.dataset.channel, s.querySelector('b').textContent]))")
    assert counts == {c["channel"]: pt_num(c["n"]) for c in y["channels"] if c["n"] > 0}
    assert browser.run("document.querySelectorAll('.rewind-mix > span').length") == len(counts)

    # The year's people, in their order, each with how it moved (said in words for who asks).
    people = y["people"]
    assert len(people) == 10
    rows = "[...document.querySelectorAll('#rewind-people .rewind-row')]"
    assert browser.run(f"{rows}.map(r => r.dataset.uid)") == [p["uid"] for p in people]
    assert browser.run(f"{rows}.map(r => r.querySelector('.rewind-rank').textContent)") == [str(p["rank"]) for p in people]
    assert browser.run(f"{rows}.map(r => r.querySelector('.rewind-move').dataset.move)") == [p["move"] for p in people]
    assert browser.run(f"{rows}.every(r => r.querySelector('.rewind-move').getAttribute('aria-label')"
                       " && r.querySelector('.rewind-move').title === r.querySelector('.rewind-move').getAttribute('aria-label'))")
    top = people[0]
    assert browser.run(f"{rows}[0].querySelector('a[data-rewind-msgs]').getAttribute('href')") == f"#/messages?person={top['uid']}&from=2015&to=2015"
    top_text = browser.run(f"{rows}[0].textContent")
    assert f"{pt_num(top['days'])} dias" in top_text and f"{pt_num(top['n'])} mensagens" in top_text
    assert "ligaç" not in browser.run("document.querySelector('#rewind-people').textContent")

    # Who arrived and who came back, side by side.
    assert len(y["new"]) >= 3 and len(y["back"]) >= 1
    assert browser.run("[...document.querySelectorAll('#rewind-new .rewind-row')].map(r => r.dataset.uid)") == [p["uid"] for p in y["new"]]
    assert browser.run("[...document.querySelectorAll('#rewind-back .rewind-row')].map(r => r.dataset.uid)") == [p["uid"] for p in y["back"]]
    assert browser.run("document.querySelector('.rewind-pair > #rewind-new + #rewind-back') !== null")
    assert browser.run("document.querySelector('#rewind-new .hint').textContent") == f"{y['new_total']} pessoas"
    back = y["back"][0]
    back_text = browser.run("document.querySelector('#rewind-back .rewind-row').textContent")
    assert f"depois de {back['silent_years']} anos" in back_text and "voltou em" in back_text
    assert browser.run("[...document.querySelectorAll('#rewind-new .rewind-row, #rewind-back .rewind-row')]"
                       ".every(r => r.querySelector('a[data-rewind-talk][href^=\"#/messages?person=\"]'))")

    # A card's corner counts everyone; when its list is shorter, one line says how many it leaves out.
    def left_out(card):
        rest = y[f"{card}_total"] - len(y[card])
        return None if rest <= 0 else "e mais 1 pessoa" if rest == 1 else f"e mais {rest} pessoas"

    assert left_out("new") and left_out("missed")             # the demo's 2015 has more of both than it lists
    for card in ("new", "back", "missed"):
        assert browser.run(f"document.querySelector('#rewind-{card} [data-rewind-more]')?.textContent ?? null") == left_out(card), card
    assert browser.run("document.querySelector('#rewind-missed .hint').textContent") == f"{y['missed_total']} pessoas"

    # Who was missed: no conversation to open, the person's page instead; whoever came back
    # later links to that year, and one quiet link leads to the suggestions.
    missed = y["missed"]
    assert len(missed) >= 3
    rows = "[...document.querySelectorAll('#rewind-missed .rewind-row')]"
    assert browser.run(f"{rows}.map(r => r.dataset.uid)") == [p["uid"] for p in missed]
    assert browser.run(f"{rows}.every(r => r.querySelector('a[data-rewind-profile]') && !r.querySelector('[data-rewind-talk]'))")
    assert browser.run(f"{rows}.map(r => r.querySelector('a.rewind-came-back')?.getAttribute('href') ?? null)") == [
        f"#/rewind?year={p['back_year']}" if p.get("back_year") else None for p in missed]
    assert browser.run("document.querySelector('#rewind-missed .rewind-reconnect')?.getAttribute('href') ?? null") == (
        "#/outreach/new?kind=reconnect" if any(not p.get("back_year") for p in missed) else None)

    # Every row leads to the person's page; a reading screen has no main action.
    assert browser.run("[...document.querySelectorAll('.rewind-page .rewind-row')].every(r => r.querySelector('a[href^=\"#/p/\"]'))")
    assert not browser.run("!!document.querySelector('.rewind-page .btn.primary')")

    # The day grid: twelve months that open Messages, every day of the year, the busiest outlined.
    assert browser.run("[...document.querySelectorAll('#rewind-grid text.yg-month')].map(m => m.textContent)") == [
        "jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
    assert browser.run("[...document.querySelectorAll('#rewind-grid a')].map(a => a.getAttribute('href'))") == [
        f"#/messages?from=2015-{m:02d}&to=2015-{m:02d}" for m in range(1, 13)]
    assert browser.run("document.querySelectorAll('#rewind-grid .yg-cell').length") == 365
    # The legend starts with the day without contact, then the shades.
    assert browser.run("[...document.querySelectorAll('#rewind-grid-legend .legend > span')].slice(0, 2).map(s => s.textContent.trim())") == [
        "pessoas por dia", "nenhum contato"]
    assert browser.run("[...document.querySelectorAll('#rewind-grid-legend i')].map(i => i.className)")[:2] == ["yg-0", "yg-1"]
    busiest = y["records"]["busiest"]
    by_day = {md: (people_n, messages) for md, people_n, messages in y["days"]}
    assert busiest and by_day[busiest["day"][5:]][0] == busiest["people"] == max(p for p, _ in by_day.values())
    assert browser.run("document.querySelectorAll('#rewind-grid .yg-busiest').length") == 1
    hover(browser, "#rewind-grid .yg-busiest")
    tip = browser.run(TIP)
    assert f"{busiest['people']} pessoa" in tip and f"{pt_num(by_day[busiest['day'][5:]][1])} mensage" in tip and "2015" in tip
    assert f"{busiest['people']} pessoa" in browser.run("document.querySelector('[data-record=\"busiest\"]').textContent")
    streak = y["records"]["streak"]
    assert streak and browser.run("document.querySelector('[data-record=\"streak\"] a').getAttribute('href')") == f"#/p/{streak['uid']}"
    assert f"{streak['days']} dias seguidos com {streak['name']}" in browser.run("document.querySelector('[data-record=\"streak\"]').textContent")

    # The strip marks the year, and its tooltip tells that year's numbers.
    hover(browser, '#rewind-strip-chart .year-hit[data-year="2015"]')
    in_life = next(row for row in life["years"] if row["year"] == 2015)
    tip = browser.run(TIP)
    assert "2015" in tip and f"{in_life['people']} pessoas" in tip and f"{pt_num(in_life['n_in'] + in_life['n_out'])} mensagens" in tip

    # A year without reunions draws no reunions card (and no empty column beside the arrivals).
    quiet = next((row["year"] for row in life["years"] if not api(browser, f"/api/rewind/year?year={row['year']}")["back"]), None)
    assert quiet is not None
    show(browser, f"#/rewind?year={quiet}", f"document.querySelector('#rewind-body')?.dataset.year === '{quiet}'")
    assert not browser.run("!!document.querySelector('#rewind-back, .rewind-pair')")
    assert browser.run("!!document.querySelector('#rewind-hero')")

    # A year whose fullest day had one person has no busiest day to tell: no sentence, no outline.
    plain = next((row["year"] for row in life["years"]
                  if (api(browser, f"/api/rewind/year?year={row['year']}")["records"]["busiest"] or {}).get("people") == 1), None)
    assert plain is not None
    show(browser, f"#/rewind?year={plain}", f"document.querySelector('#rewind-body')?.dataset.year === '{plain}' && document.querySelector('#rewind-grid svg')")
    assert not browser.run("!!document.querySelector('[data-record=\"busiest\"], #rewind-grid .yg-busiest')")
    assert browser.run("document.querySelectorAll('#rewind-grid .yg-cell').length") >= 365

    # Someone only phoned in a year is told by their calls, never as "0 mensagens".
    with answering(browser, "/api/rewind/year", "(y) => { y.people[0].n = 0; y.people[0].calls = 7; y.people[1].calls = 3; return y; }"):
        show(browser, "#/rewind?year=2015", REWIND_READY["#/rewind?year=2015"])
        told = browser.run("[...document.querySelectorAll('#rewind-people .rewind-row .news-count')].slice(0, 2).map(c => c.textContent)")
        assert told == ["7 ligações", f"{pt_num(people[1]['n'])} mensagens"]
    show(browser, f"#/rewind?year={plain}", f"document.querySelector('#rewind-body')?.dataset.year === '{plain}'")

    # A year with no conversation says so, with the strip still there; what is no year is ignored.
    before = life["span"]["first"] - 1
    show(browser, f"#/rewind?year={before}", f"document.querySelector('#rewind-body')?.dataset.year === '{before}'")
    assert browser.run("document.querySelector('#rewind-empty').textContent").strip() == f"Nenhuma conversa em {before}."
    assert browser.run("!!document.querySelector('#rewind-strip-chart .year-hit') && !document.querySelector('#rewind-hero')")
    # One step away is the archive's first year; there is nothing before.
    assert browser.run("document.querySelector('#rewind-next').getAttribute('href')") == f"#/rewind?year={life['span']['first']}"
    assert browser.run("document.querySelector('#rewind-prev').disabled")
    for address in ("#/rewind?year=abcd", "#/rewind?year=0001", "#/rewind?day=2015-02-30", "#/rewind?day=0001-01-02"):
        show(browser, address, REWIND_READY["#/rewind"])
        assert browser.run("document.querySelector('.rewind-page h1').textContent") == "Retrospectiva", address
        assert not browser.run("!!document.querySelector('.error-box')"), address
        show(browser, "#/rewind?year=2015", REWIND_READY["#/rewind?year=2015"])
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_rewind_tells_the_year_still_going_on_as_so_far(app):
    """The current year: "Até agora…", no next year to go to, the days so far in the grid and
    the days not lived yet as outlines without a tooltip."""
    browser, _, _ = app
    life = api(browser, "/api/rewind/life")
    now = life["span"]["current"]
    y = api(browser, f"/api/rewind/year?year={now}")
    shown = f"document.querySelector('#rewind-body')?.dataset.year === '{now}'"
    if y["empty"]:   # the first hours of a year: nobody yet, and the page says so
        show(browser, f"#/rewind?year={now}", shown)
        assert browser.run("document.querySelector('#rewind-empty').textContent").strip() == f"Nenhuma conversa em {now}."
        return
    assert y["partial"] and y["next"] is None
    show(browser, f"#/rewind?year={now}", f"{shown} && document.querySelector('#rewind-grid svg')")
    totals = y["totals"]
    sub = browser.run("document.querySelector('.rewind-page .page-head .sub').textContent")
    people = "1 pessoa" if totals["people"] == 1 else f"{totals['people']} pessoas"
    assert sub == f"Até agora, você conversou com {people}. Dias com contato: {totals['days']}."
    assert f"de {totals['days_total']} dia" in browser.run("document.querySelector('#rewind-hero [data-tile=\"days\"] .foot').textContent")
    # No year after this one: the arrow stays in its place, switched off.
    assert browser.run("(() => { const b = document.querySelector('#rewind-next'); return [b.tagName, b.disabled]; })()") == ["BUTTON", True]
    assert browser.run("document.querySelector('#rewind-prev').getAttribute('href')") == f"#/rewind?year={y['prev']}"
    whole = browser.run(f"Math.round((Date.UTC({now} + 1, 0, 1) - Date.UTC({now}, 0, 1)) / 86400000)")
    assert browser.run("[document.querySelectorAll('#rewind-grid .yg-cell').length, document.querySelectorAll('#rewind-grid .yg-later').length]") == [
        totals["days_total"], whole - totals["days_total"]]
    if y["missed"]:
        assert f"ainda sem contato em {now}" in browser.run("document.querySelector('#rewind-missed .card-sub').textContent")
    # The first day with someone in a year: the sentence holds no word that must agree with the days.
    with answering(browser, "/api/rewind/year", "(y) => { y.totals.days = 1; y.totals.people = 1; return y; }"):
        show(browser, "#/rewind", REWIND_READY["#/rewind"])
        show(browser, f"#/rewind?year={now}", f"{shown} && document.querySelector('#rewind-grid svg')")
        assert browser.run("document.querySelector('.rewind-page .page-head .sub').textContent") == (
            "Até agora, você conversou com 1 pessoa. Dias com contato: 1.")
    show(browser, "#/rewind", REWIND_READY["#/rewind"])


def test_rewind_with_no_conversation_to_tell_says_so_and_draws_no_chart(app):
    """An archive with nobody yet (the life answer without a span): one quiet sentence that
    says what to do, and no strip, no year control and no empty card."""
    browser, _, _ = app
    browser.run("window.__errors = []")
    show(browser, "#/", "document.querySelector('#view .page')")
    nothing = {"span": None, "shows_kept_out": False, "years": [], "eras": {"max_days": 0, "lanes": []}}
    browser.run(f"""(() => {{
        const real = window.fetch;
        window.__realFetch = real;
        window.fetch = (url, init) => (String(url).split('?')[0].endsWith('/api/rewind/life')
            ? Promise.resolve(new Response({json.dumps(json.dumps(nothing))}, {{ status: 200, headers: {{ 'Content-Type': 'application/json' }} }}))
            : real(url, init));
    }})()""")
    try:
        show(browser, "#/rewind", "document.querySelector('#rewind-empty')")
        assert browser.run("document.querySelector('.rewind-page h1').textContent") == "Retrospectiva"
        assert browser.run("[...document.querySelectorAll('#rewind-empty p')].map(p => p.textContent)") == [
            "Ainda não há conversas para contar.", "Importe suas fontes e volte aqui."]
        assert not browser.run("!!document.querySelector('#rewind-strip, #rewind-body, #rewind-year, .rewind-page svg:not(.icon), .rewind-page .btn')")
        assert browser.run("window.__errors") == []
    finally:
        browser.run("window.fetch = window.__realFetch; delete window.__realFetch")
    # With the archive back, the same address tells the story again.
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/rewind", REWIND_READY["#/rewind"])
    assert browser.run("!!document.querySelector('#rewind-strip-chart .year-hit')")


def test_rewind_cover_says_so_when_this_date_has_no_earlier_conversation(app):
    """A date nobody wrote on in earlier years (a young archive): the cover still names the
    date, with one quiet sentence, so it does not read as a page that failed to load. When
    there were conversations and nobody in them may be named, the years are counted, no row."""
    browser, _, _ = app
    day = rewind_day()
    browser.run("window.__errors = []")
    show(browser, "#/people", "document.querySelector('#q')")
    ready = f"document.querySelector('#rewind-body')?.dataset.day === '{day}'"
    with utc_clock(browser):
        with answering(browser, "/api/rewind/today", "(a) => ({ ...a, total_years: 0, total_people: 0, years: [], traditions: [] })"):
            show(browser, f"#/rewind?day={day}", ready)
            assert browser.run("document.querySelector('#rewind-today h2').textContent").startswith("Neste dia, ")
            assert browser.run("[...document.querySelectorAll('#rewind-today p')].map(p => p.textContent)") == [
                "Nenhuma conversa nesta data em anos anteriores."]
            assert not browser.run("!!document.querySelector('#rewind-today .rewind-year, #rewind-traditions, #rewind-more-years')")
            assert browser.run("!!document.querySelector('#rewind-eras') && !!document.querySelector('#rewind-strip-chart .year-hit')")
        show(browser, "#/people", "document.querySelector('#q')")
        with answering(browser, "/api/rewind/today", "(a) => ({ ...a, total_years: 3, years: [], traditions: [] })"):
            show(browser, f"#/rewind?day={day}", ready)
            assert browser.run("[...document.querySelectorAll('#rewind-today p')].map(p => p.textContent)") == [
                "Você falou com alguém nesta data em 3 anos do seu arquivo."]
            assert not browser.run("!!document.querySelector('#rewind-today .rewind-year')")
    show(browser, "#/people", "document.querySelector('#q')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_rewind_keeps_the_readers_place_across_a_conversation_and_the_focus_across_a_travel(app):
    """Open a conversation far down "Neste dia" and come back: every year is still open and the
    page is where it was; a fresh visit starts at the top. Travelling by a link of the body,
    the keyboard's focus goes to the new body (named by the title), not back to the window."""
    browser, _, _ = app
    day = rewind_day()
    browser.run("window.__errors = []")
    cover = f"document.querySelector('#rewind-body')?.dataset.day === '{day}'"
    hidden = "document.querySelectorAll('#rewind-today .rewind-year[hidden]').length"
    with utc_clock(browser):
        today = api(browser, f"/api/rewind/today?day={day}&tz=0")
        groups = today["years"]
        assert len(groups) > 6
        show(browser, "#/people", "document.querySelector('#q')")
        show(browser, f"#/rewind?day={day}", cover)
        assert browser.run(hidden) == len(groups) - 6 and browser.run("window.scrollY") == 0
        click(browser, "#rewind-more-years")
        last = groups[-1]
        person = last["people"][0]
        talk = f'#rewind-today .rewind-year[data-year="{last["year"]}"] .rewind-row[data-uid="{person["uid"]}"] a[data-rewind-talk]'
        browser.run(f"document.querySelector({json.dumps(talk)}).scrollIntoView({{ block: 'center' }})")
        place = browser.run("window.scrollY")
        assert place > 400
        click(browser, talk)
        browser.wait(MESSAGES_READY)
        assert browser.run("window.scrollY") == 0

        # Back: the same years open, the same place.
        browser.run("history.back()")
        browser.wait(f"{cover} && Math.abs(window.scrollY - {place}) <= 2")
        assert browser.run(hidden) == 0 and not browser.run("!!document.querySelector('#rewind-more-years')")
        box = browser.run(f"document.querySelector({json.dumps(talk)}).getBoundingClientRect().top")
        assert 0 < box < 900

        # A link of the body that travels inside Rewind (the year of a group): the new body takes
        # the focus, named by its title, and starts at its top.
        year_link = f'#rewind-today .rewind-year[data-year="{last["year"]}"] .rewind-year-head a'
        browser.run(f"document.querySelector({json.dumps(year_link)}).focus()")
        click(browser, year_link)
        browser.wait(f"document.querySelector('#rewind-body')?.dataset.year === '{last['year']}'")
        assert browser.run("document.activeElement.id") == "rewind-body" and browser.run("window.scrollY") == 0
        assert browser.run("document.getElementById(document.activeElement.getAttribute('aria-labelledby')).textContent") == str(last["year"])
        assert browser.run("document.activeElement.getAttribute('role')") == "region"
        # Back to the cover without leaving the screen: the same place again.
        browser.run("history.back()")
        browser.wait(f"{cover} && Math.abs(window.scrollY - {place}) <= 2")
        assert browser.run(hidden) == 0
        # The crumb above a year is gone on the cover: the focus goes to the year select beside it.
        click(browser, year_link)
        browser.wait(f"document.querySelector('#rewind-body')?.dataset.year === '{last['year']}'")
        browser.run("document.querySelector('#rewind-crumb').focus()")
        click(browser, "#rewind-crumb")
        browser.wait("location.hash === '#/rewind' && " + REWIND_READY["#/rewind"])
        assert browser.run("document.activeElement.id") == "rewind-year"

        # A fresh visit to the same date starts at the top, with the first six years.
        show(browser, "#/people", "document.querySelector('#q')")
        show(browser, f"#/rewind?day={day}", cover)
        assert browser.run("window.scrollY") == 0 and browser.run(hidden) == len(groups) - 6
        assert browser.run("document.activeElement.id") != "rewind-body"
    show(browser, "#/people", "document.querySelector('#q')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_rewind_stays_on_the_year_shown_when_another_fails_and_reads_the_address_again_after_a_slow_start(app):
    """A year that fails to load leaves the page, the address and the select on the year shown,
    so asking again tries again. An address that changes while the first answer is still on its
    way is the one that gets drawn."""
    browser, _, _ = app
    browser.run("window.__errors = []")

    def shown(year):
        return (f"document.querySelector('#rewind-body')?.dataset.year === '{year}'"
                f" && document.querySelector('.rewind-page h1').textContent === '{year}'")

    state = ("[location.hash, document.querySelector('.rewind-page h1').textContent, document.querySelector('#rewind-year').value,"
             " document.querySelector('#rewind-body').dataset.year]")
    bar = "document.querySelector('.year-hit[data-year=\"2016\"]').dispatchEvent(new MouseEvent('click', { bubbles: true }))"
    fail_once = """(y, url) => (url.includes('year=2016') && !window.__failed
        ? (window.__failed = true, new Response(JSON.stringify({ error: 'ocupado', code: 'internal' }),
                                               { status: 500, headers: { 'Content-Type': 'application/json' } }))
        : y)"""
    show(browser, "#/people", "document.querySelector('#q')")
    show(browser, "#/rewind?year=2015", REWIND_READY["#/rewind?year=2015"])
    with answering(browser, "/api/rewind/year", fail_once):
        # By the strip: the failure is said, and everything still says 2015.
        browser.run("window.__failed = false")
        browser.run(bar)
        browser.wait("window.__failed && document.querySelector('#toast.show.bad')")
        assert browser.run(state) == ["#/rewind?year=2015", "2015", "2015", "2015"]
        assert browser.run("[...document.querySelectorAll('.year-hit[aria-pressed=\"true\"]')].map(h => h.dataset.year)") == ["2015"]
        # The same bar again: this time the year comes.
        browser.run(bar)
        browser.wait(shown(2016))
        assert browser.run(state) == ["#/rewind?year=2016", "2016", "2016", "2016"]
        # By the select, the same: it goes back to the year shown, and choosing again works.
        choose = """(() => { const s = document.querySelector('#rewind-year'); s.value = '%s';
                            s.dispatchEvent(new Event('change', { bubbles: true })); })()"""
        browser.run(choose % 2015)
        browser.wait(shown(2015))
        browser.run("window.__failed = false; document.querySelector('#toast')?.classList.remove('show')")
        browser.run(choose % 2016)
        browser.wait("window.__failed && document.querySelector('#toast.show.bad')")
        assert browser.run(state) == ["#/rewind?year=2015", "2015", "2015", "2015"]
        click(browser, "#rewind-next")
        browser.wait(shown(2016))
    assert not browser.run("!!document.querySelector('.error-box')")

    # The first answer takes its time (after an upgrade it rebuilds the stream) and the owner
    # asks for the cover meanwhile: the cover is drawn, and the page answers from then on.
    show(browser, "#/people", "document.querySelector('#q')")
    with answering(browser, "/api/rewind/life", "async (life) => { await new Promise((done) => setTimeout(done, 500)); return life; }"):
        browser.run("location.hash = '#/rewind?year=2015'; setTimeout(() => { location.hash = '#/rewind'; }, 120)")
        browser.wait("location.hash === '#/rewind' && " + REWIND_READY["#/rewind"]
                     + " && document.querySelector('.rewind-page h1').textContent === 'Retrospectiva'")
        assert browser.run("document.querySelector('#rewind-year').value") == ""
        assert not browser.run("!!document.querySelector('#rewind-strip-chart .life-band, #rewind-crumb')")
    browser.run(bar)
    browser.wait(shown(2016))
    show(browser, "#/people", "document.querySelector('#q')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_rewind_in_english_at_390_px_has_no_horizontal_scroll_and_readable_ticks(app):
    """On a phone, in English: the cover and a year fit the window, the labels inside the charts
    keep a readable size, and the arrows and the select are the way to travel (large enough)."""
    browser, _, _ = app
    day = rewind_day()
    browser.run("window.__errors = []")
    show(browser, "#/people", "document.querySelector('#q')")
    fits = "document.documentElement.scrollWidth <= window.innerWidth"
    heights = "[...document.querySelectorAll('%s')].map(e => e.getBoundingClientRect().height)"
    try:
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en'")
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 390")
        with utc_clock(browser):
            show(browser, f"#/rewind?day={day}", f"document.querySelector('#rewind-body')?.dataset.day === '{day}'")
            assert browser.run(fits)
            assert browser.run("document.querySelector('.rewind-page h1').textContent") == "Rewind"
            text = browser.run("document.querySelector('#view').innerText")
            for said in ("Your life, year by year", "On this day", "Around this time of year", "Who marked each era", "How Rewind counts"):
                assert said in text, said
            for left in ("Retrospectiva", "Neste dia", "Nesta época", "Quem marcou"):
                assert left not in text, left
            ticks = browser.run(heights % "#rewind-strip-chart svg text")
            assert len(ticks) >= 5 and min(ticks) >= 9
            # Each lane keeps its name above its years, and the years keep their height.
            lane = browser.run("""(() => {
                const l = document.querySelector('#rewind-eras .era-lane[data-uid]');
                const who = l.querySelector('.era-who').getBoundingClientRect(), svg = l.querySelector('svg').getBoundingClientRect();
                return { above: who.bottom <= svg.top + 1, height: svg.height, width: svg.width };
            })()""")
            assert lane["above"] and lane["height"] >= 24 and lane["width"] >= 200

        show(browser, "#/rewind?year=2015", REWIND_READY["#/rewind?year=2015"])
        assert browser.run(fits)
        text = browser.run("document.querySelector('#view').innerText")
        for said in ("The people of 2015", "Arrived in 2015", "Reunions", "Missed", "The year, day by day", "Messages by channel"):
            assert said in text, said
        for left in ("As pessoas de", "Chegaram em", "Fizeram falta", "dia a dia"):
            assert left not in text, left
        assert browser.run("[...document.querySelectorAll('#rewind-grid text.yg-month')].map(m => m.textContent)") == [
            "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        for labels in ("#rewind-strip-chart svg text", "#rewind-grid svg text"):
            sizes = browser.run(heights % labels)
            assert len(sizes) >= 5 and min(sizes) >= 9, labels
        # The grid is drawn at the phone's width: all 31 days inside its box.
        assert browser.run("""(() => {
            const box = document.querySelector('#rewind-grid').getBoundingClientRect();
            return [...document.querySelectorAll('#rewind-grid .yg-cell')].every((c) => {
              const r = c.getBoundingClientRect();
              return r.left >= box.left - 1 && r.right <= box.right + 1 && r.width >= 6;
            });
        })()""")
        # The bars are thin here: the arrows and the select are the way to travel.
        sizes = browser.run("[...document.querySelectorAll('#rewind-prev, #rewind-year, #rewind-next')]"
                            ".map(e => { const r = e.getBoundingClientRect(); return Math.min(r.width, r.height); })")
        assert len(sizes) == 3 and min(sizes) >= 24
        click(browser, "#rewind-next")
        browser.wait("document.querySelector('#rewind-body')?.dataset.year === '2016'")
        assert browser.run(fits)
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
            browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_news_shows_a_quiet_on_this_day_card_that_opens_rewind(app):
    """#/news ends with "Neste dia": the three oldest years of today's date, one person each,
    each row opening that conversation at its moment, no message text, and the way into
    Rewind. The card stays when the period changes and under "Nada novo desde …"."""
    browser, _, _ = app
    browser.run("window.__errors = []")
    with utc_clock(browser):
        api(browser, "/api/news/seen", {"restore": None})
        today = api(browser, f"/api/rewind/today?day={rewind_day()}&tz=0")
        years = today["years"]
        assert years
        try:
            show(browser, "#/news", "document.querySelector('#news-conversations') && document.querySelector('#news-today')")
            assert browser.run("document.querySelector('.news-page').lastElementChild.id") == "news-today"
            assert browser.run("document.querySelector('#news-today').classList.contains('quiet-card')")
            assert browser.run("document.querySelector('#news-today h2').textContent") == "Neste dia"
            assert f"em {today['total_years']} anos do seu arquivo" in browser.run("document.querySelector('#news-today .card-sub').textContent")
            shown = years[:3]
            rows = "[...document.querySelectorAll('#news-today .news-today-row')]"
            assert browser.run(f"{rows}.map(r => Number(r.dataset.newsToday))") == [g["year"] for g in shown]
            assert browser.run(f"{rows}.map(r => r.querySelector('.news-today-name').textContent)") == [g["people"][0]["name"] for g in shown]
            assert browser.run(f"{rows}.map(r => r.querySelector('.news-today-when').textContent)") == [
                "há 1 ano" if g["years_ago"] == 1 else f"há {g['years_ago']} anos" for g in shown]
            first = shown[0]["people"][0]
            assert first["thread"] and first["at"]
            assert browser.run(f"{rows}[0].getAttribute('href')") == browser.run(
                f"import('/static/links.js').then(m => m.link('/messages', {json.dumps({'person': first['uid'], 'thread': first['thread'], 'at': first['at']})}))")
            # Names only: no line of a message here, no main action.
            words = [p["words"]["text"] for g in shown for p in g["people"][:1] if len((p.get("words") or {}).get("text") or "") >= 6]
            card = browser.run("document.querySelector('#news-today').textContent")
            assert not any(text in card for text in words)
            assert not browser.run("!!document.querySelector('#news-today .rewind-words, #news-today .btn.primary')")

            # The card stays through a redraw: another period, and "nothing new" (then Undo).
            click(browser, '[data-period="7d"]')
            browser.wait("location.hash === '#/news?period=7d' && document.querySelector('[data-period=\"7d\"].on')")
            assert browser.run("document.querySelectorAll('#news-today').length") == 1
            click(browser, '[data-period="visita"]')
            browser.wait("location.hash === '#/news' && document.querySelector('[data-period=\"visita\"].on') && document.querySelector('#news-conversations')")
            click(browser, "#news-mark-seen")
            browser.wait("document.querySelector('#news-empty') && document.querySelector('#toast.show button')")
            assert browser.run("document.querySelector('#news-empty').nextElementSibling.id") == "news-today"
            click(browser, "#toast button")
            browser.wait("document.querySelector('#news-conversations')")
            assert browser.run("document.querySelector('.news-page').lastElementChild.id") == "news-today"

            # A row opens that conversation at its moment; the link under them opens Rewind.
            click(browser, "#news-today .news-today-row")
            browser.wait(MESSAGES_READY)
            reader = reader_at(browser, first["thread"], first["at"])
            assert reader["drawn"] and reader["seen"] and reader["year"] == shown[0]["year"]
            show(browser, "#/news", "document.querySelector('#news-today .news-today-open')")
            assert browser.run("document.querySelector('#news-today .news-today-open').textContent") == "Abrir a Retrospectiva"
            click(browser, "#news-today .news-today-open")
            browser.wait("location.hash === '#/rewind' && " + REWIND_READY["#/rewind"])
            assert browser.run("document.querySelector('#nav a.active').getAttribute('href')") == "#/rewind"
        finally:
            show(browser, "#/people", "document.querySelector('#q')")
            api(browser, "/api/news/seen", {"restore": None})
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_messages_opens_a_conversation_at_the_moment_the_address_gives(app):
    """#/messages?…&thread=…&at=<epoch second>: a long conversation opens on the first message
    from that moment on, not at its end; a choice made inside Messages drops the moment from
    the address; an `at` that is no number is ignored."""
    browser, _, _ = app
    browser.run("window.__errors = []")
    uid = api(browser, "/api/people?size=1&circle=ranking")["rows"][0]["uid"]
    threads = api(browser, f"/api/messages/threads?person={uid}&size=50")["threads"]
    long = max((th for th in threads if th["source"] != "email" and not th["is_group"]), key=lambda th: th["count"])
    assert long["count"] > 400
    tid = long["id"]
    newest = api(browser, f"/api/messages/thread?id={tid}&limit=100")
    early = api(browser, f"/api/messages/thread?id={tid}&limit=100&month={newest['months'][1]}")["messages"]
    moment = early[len(early) // 2]
    last_id = newest["messages"][-1]["id"]
    drawn = "!!document.querySelector('#msg-stream [data-msg-id=\"%s\"]')"
    opened = "new URLSearchParams(location.hash.split('?')[1]).get('thread')"

    show(browser, f"#/messages?person={uid}&thread={tid}&at={moment['ts']}", MESSAGES_READY)
    browser.wait(drawn % moment["id"])
    reader = reader_at(browser, tid, moment["ts"])
    assert reader["drawn"] and reader["seen"] and any(str(reader["year"]) in text for text in reader["days"])
    assert not browser.run(drawn % last_id)   # the end of the conversation is far from here
    assert browser.run(opened) == tid and f"at={moment['ts']}" in browser.run("location.hash")
    # Earlier and later messages are still one step away.
    assert browser.run("!!document.querySelector('#msg-load-before') && !!document.querySelector('#msg-load-after')")

    # A choice made inside Messages (another conversation) leaves the moment behind.
    other = next(th["id"] for th in threads if th["id"] != tid)
    browser.run(f"document.querySelector('[data-open-thread={json.dumps(other)}]').click()")
    browser.wait(f"{opened} === {json.dumps(other)} && !document.querySelector('#msg-reader-pane .loading')")
    assert "at=" not in browser.run("location.hash")
    # Back in the first conversation without a moment: it opens at its end, as always.
    browser.run(f"document.querySelector('[data-open-thread={json.dumps(tid)}]').click()")
    browser.wait(f"{opened} === {json.dumps(tid)} && " + drawn % last_id)
    assert not browser.run(drawn % moment["id"])

    # Another moment in the address moves the reader, with Messages already open.
    later = early[-1]
    show(browser, f"#/messages?person={uid}&thread={tid}&at={later['ts']}", MESSAGES_READY + " && " + drawn % later["id"])
    assert reader_at(browser, tid, later["ts"])["seen"]
    # What is no number is ignored: coming from another screen, the conversation opens at its end.
    show(browser, "#/people", "document.querySelector('#q')")
    show(browser, f"#/messages?person={uid}&thread={tid}&at=ontem", MESSAGES_READY + " && " + drawn % last_id)
    assert not browser.run(drawn % moment["id"])
    # So is a number too long to be a moment: no error, the conversation at its end.
    show(browser, "#/people", "document.querySelector('#q')")
    show(browser, f"#/messages?person={uid}&thread={tid}&at=99999999999999999999", MESSAGES_READY + " && " + drawn % last_id)
    assert not browser.run("!!document.querySelector('.error-box')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_day_and_month_formats_follow_the_language(app):
    """dayMonth and monthShort (i18n.js through lib.js): a day without its year, 29 February
    included, and the short month names, in Portuguese and in English."""
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    got = browser.run("""import('/static/lib.js').then(async (L) => {
      const sample = () => [L.dayMonth('2015-03-09'), L.dayMonth('11-30'), L.dayMonth('02-29'), L.dayMonth('2016-07-01'), L.dayMonth(''),
        L.monthShort(1), L.monthShort('05'), L.monthShort(12)];
      const pt = sample();
      await L.setLocale('en', { remember: false });
      const en = sample();
      await L.setLocale('pt', { remember: false });
      return { pt, en, back: L.dayMonth('2015-03-09') };
    })""")
    assert got["pt"] == ["9 de março", "30 de novembro", "29 de fevereiro", "1 de julho", "–", "jan", "mai", "dez"]
    assert got["en"] == ["March 9", "November 30", "February 29", "July 1", "–", "Jan", "May", "Dec"]
    assert got["back"] == "9 de março"


def test_the_navigation_foot_stays_reachable_on_a_short_window(app):
    """Sixteen items in the navigation: on a short window (1280 x 640) the list scrolls on its
    own, so the foot (comment, language) stays on screen and the last item can still be reached,
    and a section opened far down the list comes into sight; on the usual window nothing scrolls."""
    browser, _, _ = app
    show(browser, "#/", "document.querySelector('#view .page')")
    measure = """(() => {
        const nav = document.querySelector('#nav'), foot = document.querySelector('#side-foot');
        nav.scrollTop = nav.scrollHeight;
        const last = nav.querySelector('a:last-child').getBoundingClientRect(), box = nav.getBoundingClientRect();
        const end = foot.getBoundingClientRect();
        return { items: nav.querySelectorAll('a').length, scrolls: nav.scrollHeight > nav.clientHeight + 1,
                 foot_bottom: end.bottom, foot_top: end.top, nav_bottom: box.bottom, last_bottom: last.bottom,
                 window: window.innerHeight, page_scrolls: document.documentElement.scrollWidth > window.innerWidth };
    })()"""
    usual = browser.run(measure)
    assert usual["items"] == 16 and not usual["scrolls"] and usual["foot_bottom"] <= usual["window"]
    try:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=640, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerHeight === 640")
        short = browser.run(measure)
        assert short["scrolls"]                                       # the list scrolls, not the page's rail
        assert short["foot_bottom"] <= 640 and short["foot_top"] >= short["nav_bottom"] - 1   # the foot is whole, under the list
        assert short["last_bottom"] <= short["nav_bottom"] + 1        # scrolled to its end, the last item shows
        assert not short["page_scrolls"]
        # The language switch in the foot can be pressed where it is.
        spot = browser.run("""(() => {
            const b = document.querySelector('.lang-switch [data-lang="en"]').getBoundingClientRect();
            const top = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
            return !!top?.closest('.lang-switch');
        })()""")
        assert spot
        # A section at the end of the list, opened from the list's top: its item scrolls into sight.
        in_sight = """(() => {
            const nav = document.querySelector('#nav').getBoundingClientRect();
            const item = document.querySelector('#nav a.active').getBoundingClientRect();
            return item.top >= nav.top - 1 && item.bottom <= nav.bottom + 1;
        })()"""
        browser.run("document.querySelector('#nav').scrollTop = 0")
        show(browser, "#/preferences", "document.querySelector('#nav a.active')?.getAttribute('href') === '#/preferences'"
                                       " && document.querySelector('#view .page')")
        assert browser.run(in_sight) and browser.run("document.querySelector('#nav').scrollTop") > 0
        assert browser.run("window.scrollY") == 0
        show(browser, "#/", "document.querySelector('#nav a.active')?.getAttribute('href') === '#/' && document.querySelector('#view .page')")
        assert browser.run(in_sight)
    finally:
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        show(browser, "#/", "document.querySelector('#view .page')")
        browser.run("document.querySelector('#nav').scrollTop = 0")


def test_welcome_wizard_end_to_end_with_file_inputs_empty_home_and_mobile(tmp_path, monkeypatch):
    """Full first-run onboarding journey in headless Chromium using DOM.setFileInputFiles:
    first-run redirect -> language switch -> Not now -> empty Home invitation -> Sources Add data ->
    cross-source upload recognition -> build with owner email -> pending owner address confirmation ->
    local AI card -> populated Home, with zero horizontal overflow at 390 px."""
    import io
    import zipfile

    from contacts import (
        db,
        ingest,
        paths,
        pipeline,
        settings,
        sources,
        sources_facebook as fb,
        sources_icq as icq,
        sources_twitter as tw,
    )
    from contacts.web import server
    from test_ingest import InlinePool

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    mbox_file = takeout_dir / "all-mail.mbox"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", mbox_file)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    for mod in (sources, fb, icq, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)
    monkeypatch.setattr(ingest.mp, "Pool", InlinePool)

    # Simulate Ollama via `ollama._open` without touching local test server or Chromium CDP HTTP calls.
    class FakeOllama(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    from contacts import ollama

    monkeypatch.setattr(ollama, "_open", lambda _req, *a, **kw: FakeOllama(b'{"models": []}'))

    # Build tiny synthetic Takeout zip (with an extra address carrying the owner's display name) + vCard
    incoming = tmp_path / "downloads"
    incoming.mkdir()
    takeout_zip = incoming / "takeout-2026.zip"
    mbox_bytes = (
        b"From 1700000000000001001@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-GM-THRID: 1700000000000002001\nX-Gmail-Labels: Sent\n"
        b"Date: Mon, 05 Mar 2018 10:00:00 +0000\nMessage-ID: <w1@mail.example>\n"
        b"From: Dono Inventado <dono@mail.example>\nTo: Clara Inventada <clara@amigo.example>\n"
        b"Subject: oi Clara\n\nTudo bem por ai?\n\n"
        b"From 1700000000000001002@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-GM-THRID: 1700000000000002001\nX-Gmail-Labels: Inbox\n"
        b"Date: Mon, 05 Mar 2018 10:15:00 +0000\nMessage-ID: <w2@mail.example>\n"
        b"From: Clara Inventada <clara@amigo.example>\nTo: Dono Inventado <dono@mail.example>\n"
        b"Subject: Re: oi Clara\n\nTudo otimo!\n\n"
        b"From 1700000000000001003@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-GM-THRID: 1700000000000002001\nX-Gmail-Labels: Sent\n"
        b"Date: Mon, 05 Mar 2018 10:20:00 +0000\nMessage-ID: <w3@mail.example>\n"
        b"From: Dono Inventado <dono@mail.example>\nTo: Beto Inventado <beto@amigo.example>\n"
        b"Subject: oi Beto\n\nVamos conversar.\n\n"
        b"From 1700000000000001004@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-GM-THRID: 1700000000000002002\nX-Gmail-Labels: Inbox\n"
        b"Date: Tue, 06 Mar 2018 09:00:00 +0000\nMessage-ID: <w4@mail.example>\n"
        b"From: Dono Inventado <antigo@outro.example>\nTo: Dono Inventado <dono@mail.example>\n"
        b"Subject: encaminhando 1\n\nNota antiga 1.\n\n"
        b"From 1700000000000001005@xxx Thu Dec 02 15:01:35 +0000 2021\n"
        b"X-GM-THRID: 1700000000000002003\nX-Gmail-Labels: Inbox\n"
        b"Date: Tue, 06 Mar 2018 09:05:00 +0000\nMessage-ID: <w5@mail.example>\n"
        b"From: Dono Inventado <antigo@outro.example>\nTo: Dono Inventado <dono@mail.example>\n"
        b"Subject: encaminhando 2\n\nNota antiga 2.\n\n"
    )
    with zipfile.ZipFile(takeout_zip, "w") as z:
        z.writestr("Takeout/Mail/All mail.mbox", mbox_bytes)

    vcard_file = incoming / "contacts.vcf"
    vcard_file.write_text(
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Clara Inventada\r\n"
        "EMAIL:clara@amigo.example\r\nTEL;TYPE=CELL:+55 11 90000-2222\r\nEND:VCARD\r\n",
        encoding="utf-8",
    )

    settings.reset_cache()
    db.invalidate_init_cache()
    db.connect().close()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    wb = cdp.Browser(1280, 900)
    try:
        # 1. First visit without a chosen hash redirects straight to #/welcome (Step 1)
        wb.go(f"{base}/?t={srv.key}")
        wb.wait("location.hash.startsWith('#/welcome') && document.querySelector('#welcome-start')")
        assert "Tudo fica neste computador" in wb.run("document.querySelector('#view').textContent")

        # Language switch on Step 1 translates live to English and back
        click(wb, '.welcome-hero .lang-switch [data-lang="en"]')
        wb.wait("document.documentElement.lang === 'en' && document.querySelector('#view h1')?.textContent === 'Welcome to Saudade'")
        assert "Everything stays on this computer" in wb.run("document.querySelector('#view').textContent")
        click(wb, '.welcome-hero .lang-switch [data-lang="pt"]')
        wb.wait("document.documentElement.lang === 'pt-BR' && document.querySelector('#view h1')?.textContent === 'Bem-vindo ao Saudade'")

        # 2. "Agora não" dismisses setup and shows the empty Home invitation (not zeros)
        click(wb, "#welcome-later")
        wb.wait("location.hash === '#/' && document.querySelector('#home-empty')")
        empty_text = wb.run("document.querySelector('#view').textContent")
        assert "Trazer meus dados" in empty_text and "0 pessoas" not in empty_text

        # Sources screen has "Adicionar dados" opening Step 2
        show(wb, "#/sources", "document.querySelector('#src-add-data')")
        click(wb, "#src-add-data")
        wb.wait("location.hash.startsWith('#/sources/add') && document.querySelector('#intake-global-input')")

        # 3. Open LinkedIn card, mark "Já pedi, estou esperando", then drop Gmail zip onto LinkedIn input
        click(wb, '[data-toggle-card="linkedin"]')
        wb.wait('document.querySelector(\'[data-wait="linkedin"]\')')
        click(wb, '[data-wait="linkedin"]')
        wb.wait('document.querySelector(\'[data-unwait="linkedin"]\')')

        wb.call("DOM.enable")

        def set_files(selector, paths_list):
            root_id = wb.call("DOM.getDocument")["root"]["nodeId"]
            node_id = wb.call("DOM.querySelector", nodeId=root_id, selector=selector)["nodeId"]
            wb.call("DOM.setFileInputFiles", nodeId=node_id, files=[str(p) for p in paths_list])

        set_files('input[data-intake-input="linkedin"]', [takeout_zip])
        wb.wait("document.querySelector('.intake-recognized')")
        rec_text = wb.run("document.querySelector('.intake-recognized').textContent")
        assert "LinkedIn" in rec_text and "Gmail" in rec_text  # cross-source mismatch detected and explained
        click(wb, ".intake-recognized [data-accept-upload]")
        wb.wait('document.querySelector(\'[data-source-card="gmail"].st-received\')')

        # Upload vCard via the page-level file input
        set_files("#intake-global-input", [vcard_file])
        wb.wait("document.querySelector('.intake-recognized')")
        assert "Agenda de contatos" in wb.run("document.querySelector('.intake-recognized').textContent")
        click(wb, ".intake-recognized [data-accept-upload]")
        wb.wait('document.querySelector(\'[data-source-card="contacts"].st-received\')')

        # 390 px responsive check on Step 2 (with open card)
        wb.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        wb.wait("window.innerWidth === 390")
        assert not wb.run("document.documentElement.scrollWidth > window.innerWidth")
        wb.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        wb.wait("window.innerWidth === 1280")

        # 4. Step 3 — Montar: enter owner email and run full build
        click(wb, "#welcome-go-build")
        wb.wait("document.querySelector('#intake-build-btn') && document.querySelector('#intake-owner-email')")
        wb.run("""(() => {
            const inp = document.querySelector('#intake-owner-email');
            inp.value = 'dono@mail.example';
            inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        click(wb, "#intake-build-btn")

        # Advances automatically to Step 4 (Pronto) once build job completes
        wb.wait("document.querySelector('#welcome-open-app') && document.querySelector('#intake-ai-card .how-it-works')", timeout=30.0)
        step4_text = wb.run("document.querySelector('#view').textContent")
        assert "encontrada" in step4_text and "ollama pull" in step4_text

        # Confirm/reject pending owner candidate address ("Estes endereços também são seus?")
        assert wb.run("!!document.querySelector('[data-me-reject=\"antigo@outro.example\"]')")
        click(wb, '[data-me-reject="antigo@outro.example"]')
        wb.wait("!document.querySelector('[data-me-row=\"antigo@outro.example\"]')")

        # 390 px responsive check on Step 4
        wb.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        wb.wait("window.innerWidth === 390")
        assert not wb.run("document.documentElement.scrollWidth > window.innerWidth")
        wb.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        wb.wait("window.innerWidth === 1280")

        # 5. "Abrir o Saudade" goes to populated Home
        click(wb, "#welcome-open-app")
        wb.wait("location.hash === '#/' && document.querySelector('#home-layers')")
        assert "Clara Inventada" in wb.run("fetch('/api/people').then(r => r.json()).then(j => JSON.stringify(j.rows))")
        assert [e for e in wb.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        wb.close()
        srv.shutdown()
        srv.server_close()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_welcome_whatsapp_card_multiple_emails_extra_address_and_three_ai_states(tmp_path, monkeypatch):
    """Browser E2E covering Frente 20:
    WhatsApp card from start to finish with an invented chat export (including who-is-me prompt) + vCard,
    multiple owner email addresses on Step 3 (with structured invalid-address feedback),
    the 'Outro endereço seu que não apareceu' field on Step 4 (even with zero pending suggestions),
    and all three states of the Local AI card via fake Ollama responses + 'Verificar de novo'."""
    import zipfile

    from contacts import (
        db,
        ingest,
        intake,
        paths,
        pipeline,
        settings,
        sources,
        sources_facebook as fb,
        sources_icq as icq,
        sources_twitter as tw,
    )
    from contacts.web import server
    from test_ingest import InlinePool

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    mbox_file = takeout_dir / "all-mail.mbox"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", mbox_file)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    for mod in (sources, fb, icq, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)
    monkeypatch.setattr(ingest.mp, "Pool", InlinePool)

    # Controllable fake Ollama state: 1) offline -> 2) online missing models -> 3) ready
    ai_mode = {"state": "offline"}
    monkeypatch.setattr(intake.sys, "platform", "darwin")
    monkeypatch.setattr(intake.platform_mod, "machine", lambda: "arm64")

    def fake_ollama_tags(*_a, **_kw):
        if ai_mode["state"] == "offline":
            raise ConnectionRefusedError("offline")
        if ai_mode["state"] == "partial":
            return [{"name": "modelo-ja-instalado:7b", "size": 4_500_000_000}]
        return [{"name": m, "size": 3_200_000_000} for m in pipeline.gpu_models()]

    monkeypatch.setattr(intake, "_fetch_ollama_tags", fake_ollama_tags)

    incoming = tmp_path / "incoming"
    incoming.mkdir()

    # Untitled WhatsApp export (triggers "Qual destes nomes é você?") + vCard + Takeout zip (0 pending namesakes)
    wa_zip = incoming / "_chat.zip"
    with zipfile.ZipFile(wa_zip, "w") as z:
        z.writestr(
            "_chat.txt",
            "[15/04/2024, 10:00:00] Dono Exemplo: Oi Ana!\n"
            "[15/04/2024, 10:01:00] Ana Exemplo: Oi! Tudo ótimo por aqui.\n",
        )

    vcard_file = incoming / "contacts.vcf"
    vcard_file.write_text(
        "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ana Exemplo\r\n"
        "EMAIL:ana@amigo.example\r\nTEL;TYPE=CELL:+55 11 90000-0001\r\nEND:VCARD\r\n",
        encoding="utf-8",
    )

    takeout_zip = incoming / "takeout.zip"
    with zipfile.ZipFile(takeout_zip, "w") as z:
        z.writestr(
            "Takeout/Mail/All mail.mbox",
            b"From 1700000000000003001@xxx Thu Dec 02 15:01:35 +0000 2021\n"
            b"X-GM-THRID: 1700000000000003001\nX-Gmail-Labels: Sent\n"
            b"Date: Mon, 05 Mar 2024 10:00:00 +0000\nMessage-ID: <m1@mail.example>\n"
            b"From: Dono Exemplo <dono@mail.example>\nTo: Ana Exemplo <ana@amigo.example>\n"
            b"Subject: oi Ana\n\nMensagem pelo e-mail.\n\n"
            b"From 1700000000000003002@xxx Thu Dec 02 15:01:35 +0000 2021\n"
            b"X-GM-THRID: 1700000000000003001\nX-Gmail-Labels: Inbox\n"
            b"Date: Mon, 05 Mar 2024 10:05:00 +0000\nMessage-ID: <m2@mail.example>\n"
            b"From: Ana Exemplo <ana@amigo.example>\nTo: Dono Exemplo <dono.alias@outro.example>\n"
            b"Subject: Re: oi Ana\n\nResposta para outro dominio!\n\n",
        )

    settings.reset_cache()
    db.invalidate_init_cache()
    db.connect().close()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    wb = cdp.Browser(1280, 900)
    try:
        wb.go(f"{base}/?t={srv.key}#/welcome?step=2")
        wb.wait("document.querySelector('[data-toggle-card=\"whatsapp\"]')")

        # 1. Open WhatsApp card: no longer "coming soon", shows phone guide + collapsed advanced guide
        click(wb, '[data-toggle-card="whatsapp"]')
        wb.wait('document.querySelector(\'[data-source-card="whatsapp"].is-open\')')
        wa_text = wb.run('document.querySelector(\'[data-source-card="whatsapp"]\').textContent')
        assert "Exportar conversa" in wa_text and "Sem mídia" in wa_text and "Em breve" not in wa_text

        wb.call("DOM.enable")

        def set_files(selector, paths_list):
            root_id = wb.call("DOM.getDocument")["root"]["nodeId"]
            node_id = wb.call("DOM.querySelector", nodeId=root_id, selector=selector)["nodeId"]
            wb.call("DOM.setFileInputFiles", nodeId=node_id, files=[str(p) for p in paths_list])

        # Upload WhatsApp export, vCard, and Gmail zip
        set_files('input[data-intake-input="whatsapp"]', [wa_zip])
        wb.wait("document.querySelector('.intake-recognized')")
        click(wb, ".intake-recognized [data-accept-upload]")

        # Ambiguous untitled export prompts "Qual destes nomes é você?" right inside the WhatsApp card
        wb.wait('document.querySelector(\'[data-wa-me-pick="Dono Exemplo"]\')')
        click(wb, '[data-wa-me-pick="Dono Exemplo"]')
        wb.wait('document.querySelector(\'[data-source-card="whatsapp"].st-received\')')
        assert "1 conversa exportada recebida" in wb.run('document.querySelector(\'[data-source-card="whatsapp"]\').textContent')

        set_files("#intake-global-input", [vcard_file, takeout_zip])
        wb.wait("document.querySelectorAll('.intake-recognized').length === 2")
        click(wb, ".intake-recognized [data-accept-upload]")
        wb.wait("document.querySelectorAll('.intake-recognized').length === 1")
        click(wb, ".intake-recognized [data-accept-upload]")
        wb.wait('document.querySelector(\'[data-source-card="gmail"].st-received\')')

        # 2. Step 3 — Montar: enter multiple addresses (first with an invalid one -> structured error preserves text)
        click(wb, "#welcome-go-build")
        wb.wait("document.querySelector('#intake-owner-email')")
        wb.run("""(() => {
            const ta = document.querySelector('#intake-owner-email');
            ta.value = 'dono@mail.example\\ninvalido-sem-arroba';
            ta.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        click(wb, "#intake-build-btn")
        wb.wait("document.querySelector('.intake-email-err')")
        assert "invalido-sem-arroba" in wb.run("document.querySelector('.intake-email-err').textContent")
        assert "dono@mail.example" in wb.run("document.querySelector('#intake-owner-email').value")

        # Fix to two valid owner addresses across domains and run full build
        wb.run("""(() => {
            const ta = document.querySelector('#intake-owner-email');
            ta.value = 'dono@mail.example\\ndono.alias@outro.example';
            ta.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        click(wb, "#intake-build-btn")
        wb.wait("document.querySelector('#welcome-open-app') && document.querySelector('#intake-ai-card #intake-ai-recheck')", timeout=30.0)

        # 3. Step 4 — "Estes endereços também são seus?" is shown even with 0 pending addresses, with "Outro endereço"
        assert wb.run("!!document.querySelector('#intake-pending-me #intake-me-add-input')")
        wb.run("""(() => {
            const inp = document.querySelector('#intake-me-add-input');
            inp.value = 'extra.dono@terceiro.example';
            inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        click(wb, "#intake-me-add-btn")
        wb.wait("document.querySelector('#intake-pending-me').textContent.includes('extra.dono@terceiro.example')")

        # 4. Three states of Local AI card via "Verificar de novo":
        # State 1: Ollama offline (ConnectionRefusedError) + Apple Silicon memory note + macOS install instructions (no Terminal prompt)
        ai_text_1 = wb.run("document.querySelector('#intake-ai-card').textContent")
        assert "Ollama não respondeu" in ai_text_1 and "ConnectionRefusedError" in ai_text_1
        assert "Por padrão o Saudade só usa o Ollama deste computador." in ai_text_1
        assert "arraste para Aplicativos" in ai_text_1 and "Cmd+Espaço" not in ai_text_1
        assert "Prefere o terminal?" in ai_text_1

        # State 2: Ollama running, non-Saudade model installed -> "Ollama ligado · faltam modelos" + "Baixar este modelo" buttons
        ai_mode["state"] = "partial"
        click(wb, "#intake-ai-recheck")
        wb.wait("document.querySelector('#intake-ai-card').textContent.includes('Ollama ligado · faltam modelos')")
        ai_text_2 = wb.run("document.querySelector('#intake-ai-card').textContent")
        assert "modelo-ja-instalado:7b" in ai_text_2
        assert "ainda não podem ser escolhidos pela tela" in ai_text_2
        assert "Baixar este modelo" in ai_text_2 and "ollama.com" in ai_text_2

        # State 3: Ollama running with all required models -> "Pronta neste computador"
        ai_mode["state"] = "ready"
        click(wb, "#intake-ai-recheck")
        wb.wait("document.querySelector('#intake-ai-card').textContent.includes('Pronta neste computador')")
        ai_text_3 = wb.run("document.querySelector('#intake-ai-card').textContent")
        assert "usado pelo Saudade" in ai_text_3

        # Ana Exemplo (vCard + Gmail + WhatsApp export) merged into ONE single person!
        people_rows = wb.run("fetch('/api/people').then(r => r.json()).then(j => j.rows)")
        assert len(people_rows) == 1 and people_rows[0]["name"] == "Ana Exemplo"

        # Responsive check at 390 px
        wb.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        wb.wait("window.innerWidth === 390")
        assert not wb.run("document.documentElement.scrollWidth > window.innerWidth")
        assert [e for e in wb.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        wb.close()
        srv.shutdown()
        srv.server_close()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_browser_ollama_host_alert_manual_private_host_and_model_pull(tmp_path, monkeypatch):
    """End-to-end browser test for the OLLAMA_HOST alert (reject & accept), manual private host,
    public internet address refusal, and one-click model downloading without a terminal."""
    import io
    import socket

    if not cdp.chromium():
        pytest.skip("sem Chromium nesta máquina")

    from contacts import db, intake, ollama, paths, pipeline, settings
    from contacts.web import server

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"
    data_dir.mkdir()
    sources_dir.mkdir()

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)

    all_models = list(pipeline.gpu_models())
    remote_models: dict[str, list[dict]] = {
        "http://mac-remoto.ts.net:11434": [{"name": m, "size": 3_000_000_000} for m in all_models[:-1]],
        "http://100.64.2.3:11434": [{"name": m, "size": 3_000_000_000} for m in all_models[:-1]],
    }
    local_models = [{"name": m, "size": 3_000_000_000} for m in all_models]

    def fake_dns(host, _port):
        if host in ("93.184.216.34", "publico.exemplo"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.64.2.3", 0))]

    real_getaddrinfo = socket.getaddrinfo

    def selective_dns(host, port, *a, **kw):
        if host in ("127.0.0.1", "localhost"):
            return real_getaddrinfo(host, port, *a, **kw)
        return fake_dns(host, port)

    monkeypatch.setattr(socket, "getaddrinfo", selective_dns)

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def fake_open(req, timeout=0):
        target = req if isinstance(req, str) else req.full_url
        if target == "http://127.0.0.1:11434/api/tags":
            return FakeResp(json.dumps({"models": local_models}).encode())
        for base_url, mod_list in remote_models.items():
            if target == f"{base_url}/api/tags":
                return FakeResp(json.dumps({"models": mod_list}).encode())
            if target == f"{base_url}/api/pull":
                pulled = json.loads(req.data)["model"]
                mod_list.append({"name": pulled, "size": 2_200_000_000})
                return FakeResp(
                    b'{"status":"pulling manifest"}\n'
                    b'{"status":"downloading","completed":1100000000,"total":2200000000}\n'
                    b'{"status":"success"}\n'
                )
        raise ConnectionRefusedError(f"offline {target}")

    monkeypatch.setattr(ollama, "_open", fake_open)
    monkeypatch.setenv("OLLAMA_HOST", "primeiro-remoto.ts.net:11434")
    ollama.reset_cache()
    settings.reset_cache()
    db.invalidate_init_cache()
    db.connect().close()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    wb = cdp.Browser(1280, 900)
    try:
        wb.go(f"{base}/?t={srv.key}#/welcome?step=4")
        wb.wait("document.querySelector('#intake-ai-env-alert')")

        # 1. Alert shows OLLAMA_HOST; clicking "Usar só o deste computador" dismisses and remembers refusal.
        alert_text = wb.run("document.querySelector('#intake-ai-env-alert').textContent")
        assert "http://primeiro-remoto.ts.net:11434" in alert_text
        # On a narrow screen the long address wraps inside the button instead of spilling out of the alert.
        wb.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=False)
        wb.wait("window.innerWidth === 390")
        fits = wb.run("""(() => {
            const box = document.querySelector('#intake-ai-env-alert').getBoundingClientRect();
            const el = document.querySelector('#intake-ai-accept-env');
            const btn = el.getBoundingClientRect();
            const inside = [...el.children].every((c) => {
                const r = c.getBoundingClientRect();
                return r.left >= btn.left - 0.5 && r.right <= btn.right + 0.5;
            });
            return btn.left >= box.left && btn.right <= box.right + 0.5 && inside
                && el.scrollWidth <= el.clientWidth + 1
                && document.documentElement.scrollWidth <= window.innerWidth;
        })()""")
        assert fits is True
        wb.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        wb.wait("window.innerWidth === 1280")
        click(wb, "#intake-ai-reject-env")
        wb.wait("!document.querySelector('#intake-ai-env-alert')")
        assert wb.run("document.querySelector('#intake-ai-card').textContent").count("Pronta neste computador") >= 1
        click(wb, "#intake-ai-recheck")
        wb.wait("!document.querySelector('#intake-ai-recheck').disabled")
        assert not wb.run("!!document.querySelector('#intake-ai-env-alert')")

        # 2. If OLLAMA_HOST points to another address, accepting it switches the card to that machine.
        monkeypatch.setenv("OLLAMA_HOST", "mac-remoto.ts.net:11434")
        ollama.reset_cache()
        click(wb, "#intake-ai-recheck")
        wb.wait("document.querySelector('#intake-ai-env-alert')")
        click(wb, "#intake-ai-accept-env")
        wb.wait("document.querySelector('#intake-ai-remote-active')")
        remote_card = wb.run("document.querySelector('#intake-ai-card').textContent")
        assert "Faltam modelos em http://mac-remoto.ts.net:11434" in remote_card
        assert "Voltar a usar só este computador" in remote_card

        # 3. Manual collapsed field refuses public internet address with clear message, then accepts Tailscale IP.
        wb.run("document.querySelector('#intake-ai-remote-details').open = true")
        wb.run("""(() => {
            const inp = document.querySelector('#intake-ai-host-input');
            inp.value = 'http://publico.exemplo:11434';
            inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        click(wb, "#intake-ai-host-save")
        wb.wait("document.querySelector('#intake-ai-host-err')")
        err_txt = wb.run("document.querySelector('#intake-ai-host-err').textContent")
        assert "internet pública" in err_txt and "rede privada" in err_txt

        wb.run("""(() => {
            const inp = document.querySelector('#intake-ai-host-input');
            inp.value = '100.64.2.3:11434';
            inp.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")
        click(wb, "#intake-ai-host-save")
        wb.wait("document.querySelector('#intake-ai-card').textContent.includes('Faltam modelos em http://100.64.2.3:11434')")

        # 4. One-click model download ("Baixar este modelo") downloads on the active host and refreshes to Ready!
        missing_model = all_models[-1]
        click(wb, f'[data-pull-model="{missing_model}"]')
        wb.wait("document.querySelector('#intake-ai-card').textContent.includes('Pronta · no Ollama de http://100.64.2.3:11434')", timeout=15.0)

        # Switch back to local computer with one click
        click(wb, "#intake-ai-use-local")
        wb.wait("!document.querySelector('#intake-ai-remote-active') && document.querySelector('#intake-ai-card').textContent.includes('Pronta neste computador')")

        # Responsive check at 390 px
        wb.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        wb.wait("window.innerWidth === 390")
        assert not wb.run("document.documentElement.scrollWidth > window.innerWidth")
        assert [e for e in wb.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        wb.close()
        srv.shutdown()
        srv.server_close()
        ollama.reset_cache()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_welcome_instagram_card_pt_en_upload_imported_counts_and_390px(tmp_path, monkeypatch):
    """Browser E2E covering Frente 23:
    Instagram card in the welcome guide in Portuguese and English, uploading an invented zip,
    building the map, seeing 'Importado'/'Imported' with counts, verifying the Instagram channel
    on Messages and Dossier, and checking 390 px width without horizontal scroll."""
    if not cdp.chromium():
        pytest.skip("sem Chromium nesta máquina")

    from contacts import (
        db,
        intake,
        paths,
        settings,
        sources,
        sources_facebook as fb,
        sources_icq as icq,
        sources_instagram as ig,
        sources_twitter as tw,
    )
    from contacts.web import server
    from test_instagram import MEDIA_ONLY, layout_a_files, write_zip

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", data_dir / "takeout")
    monkeypatch.setattr(paths, "MBOX", data_dir / "takeout" / "all-mail.mbox")
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    for mod in (sources, fb, icq, ig, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)
    monkeypatch.setattr(
        intake,
        "_fetch_ollama_tags",
        lambda *_a, **_kw: (_ for _ in ()).throw(ConnectionRefusedError("offline")),
    )

    ig_zip = write_zip(tmp_path / "incoming" / "instagram-teste.zip", layout_a_files())
    media_zip = write_zip(tmp_path / "incoming" / "download-so-midia.zip", MEDIA_ONLY)

    def send(path):
        wb.call("DOM.enable")
        root = wb.call("DOM.getDocument")["root"]["nodeId"]
        node = wb.call("DOM.querySelector", nodeId=root, selector='input[data-intake-input="instagram"]')["nodeId"]
        wb.call("DOM.setFileInputFiles", nodeId=node, files=[str(path)])

    settings.reset_cache()
    db.invalidate_init_cache()
    db.connect().close()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    wb = cdp.Browser(1280, 900)
    try:
        wb.go(f"{base}/?t={srv.key}#/welcome?step=2")
        wb.wait('document.querySelector(\'[data-toggle-card="instagram"]\')')

        # 1. Open Instagram card in Portuguese
        click(wb, '[data-toggle-card="instagram"]')
        wb.wait('document.querySelector(\'[data-source-card="instagram"].is-open\')')
        ig_pt = wb.run('document.querySelector(\'[data-source-card="instagram"]\').textContent')
        assert "Quem você segue e quem segue você, conversas diretas, amigos próximos." in ig_pt
        assert "JSON" in ig_pt and "vários arquivos .zip" in ig_pt

        # Switch to English on Step 1, return to Step 2, verify English Instagram card & 390 px layout
        click(wb, '[data-go-step="1"]')
        wb.wait('document.querySelector(\'.welcome-hero .lang-switch [data-lang="en"]\')')
        click(wb, '.welcome-hero .lang-switch [data-lang="en"]')
        wb.wait("document.documentElement.lang === 'en' && document.querySelector('#welcome-start') && document.querySelector('#view h1')?.textContent === 'Welcome to Saudade'")
        click(wb, "#welcome-start")
        wb.wait('document.querySelector(\'[data-toggle-card="instagram"]\')')
        if not wb.run('document.querySelector(\'[data-source-card="instagram"]\').classList.contains("is-open")'):
            click(wb, '[data-toggle-card="instagram"]')
            wb.wait('document.querySelector(\'[data-source-card="instagram"].is-open\')')
        ig_en = wb.run('document.querySelector(\'[data-source-card="instagram"]\').textContent')
        assert "Who you follow and who follows you, direct messages, and close friends." in ig_en
        assert "JSON" in ig_en and "multiple .zip files" in ig_en

        # A download with media only is named as such, with what to do next, and is not kept.
        send(media_zip)
        wb.wait("document.querySelector('.intake-alert-row')")
        alert_en = wb.run("document.querySelector('.intake-alert-row').textContent")
        assert "holds media only (8 photos, videos and voice clips)" in alert_en
        assert "another .zip file of the same download" in alert_en and '"All time"' in alert_en
        assert not list((sources_dir / "instagram").glob("*.zip"))

        wb.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        wb.wait("window.innerWidth === 390")
        assert not wb.run("document.documentElement.scrollWidth > window.innerWidth")
        wb.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        wb.wait("window.innerWidth === 1280")

        # Switch back to Portuguese, upload invented Instagram zip, build map, and verify "Importado" + counts
        click(wb, '[data-go-step="1"]')
        wb.wait('document.querySelector(\'.welcome-hero .lang-switch [data-lang="pt"]\')')
        click(wb, '.welcome-hero .lang-switch [data-lang="pt"]')
        wb.wait("document.documentElement.lang === 'pt-BR' && document.querySelector('#welcome-start') && document.querySelector('#view h1')?.textContent === 'Bem-vindo ao Saudade'")
        click(wb, "#welcome-start")
        wb.wait('document.querySelector(\'[data-toggle-card="instagram"]\')')
        if not wb.run('document.querySelector(\'[data-source-card="instagram"]\').classList.contains("is-open")'):
            click(wb, '[data-toggle-card="instagram"]')
            wb.wait('document.querySelector(\'[data-source-card="instagram"].is-open\')')

        send(media_zip)
        wb.wait("document.querySelector('.intake-alert-row')?.textContent.includes('só traz mídia')")
        alert_pt = wb.run("document.querySelector('.intake-alert-row').textContent")
        assert "só traz mídia (8 fotos, vídeos e áudios)" in alert_pt and "outro arquivo .zip do mesmo download" in alert_pt
        assert not wb.run("!!document.querySelector('.intake-recognized')")
        click(wb, "[data-dismiss-alert]")
        wb.wait("!document.querySelector('.intake-alert-row')")
        assert not list((sources_dir / "instagram").glob("*.zip"))

        send(ig_zip)

        wb.wait("document.querySelector('.intake-recognized')")
        rec_text = wb.run("document.querySelector('.intake-recognized').textContent")
        assert "Instagram" in rec_text
        click(wb, ".intake-recognized [data-accept-upload]")
        wb.wait('document.querySelector(\'[data-source-card="instagram"].st-received\')')

        click(wb, "#welcome-go-build")
        wb.wait("document.querySelector('#intake-build-btn')")
        click(wb, "#intake-build-btn")
        wb.wait("document.querySelector('#welcome-open-app')", timeout=30.0)

        # Go back to Step 2 ("Adicionar mais dados"): Instagram card shows "Importado" and message/people counts
        click(wb, '[data-go-step="2"]')
        wb.wait('document.querySelector(\'[data-source-card="instagram"].st-imported\')')
        imp_text = wb.run('document.querySelector(\'[data-source-card="instagram"]\').textContent')
        assert "Importado" in imp_text and "6 mensagens" in imp_text

        # Messages screen filters Instagram conversations cleanly, with no horizontal overflow at 390 px
        wb.run("location.hash = '#/messages?source=instagram'")
        wb.wait("document.querySelector('#msg-list-pane .msg-thr-list') && !document.querySelector('#msg-list-pane .loading')")
        assert "Ana Exemplo" in wb.run("document.querySelector('#msg-list-pane').textContent")

        # Person dossier renders Instagram handle/link and activity without overflow at 390 px
        ana_uid = wb.run(
            "fetch('/api/people').then(r => r.json()).then(j => j.rows.find(r => r.name === 'Ana Exemplo')?.uid || '')"
        )
        assert ana_uid
        wb.run(f"location.hash = '#/p/{ana_uid}'")
        wb.wait("location.hash.startsWith('#/p/') && document.querySelector('#view .page') && !document.querySelector('#view .loading')")
        person_text = wb.run("document.querySelector('#view').textContent")
        assert "@ana.exemplo" in person_text and "Instagram" in person_text

        wb.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        wb.wait("window.innerWidth === 390")
        assert not wb.run("document.documentElement.scrollWidth > window.innerWidth")
        assert [e for e in wb.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        wb.close()
        srv.shutdown()
        srv.server_close()
        settings.reset_cache()
        db.invalidate_init_cache()


def test_people_gender_filter_profile_inline_correction_i18n_preference_and_390px(app):
    from contacts import db

    browser, _, _ = app
    browser.run("window.__errors = []")
    con = db.connect()
    try:
        org_uid = con.execute("SELECT uid FROM people WHERE kind = 'organizacao' AND is_me = 0 LIMIT 1").fetchone()[0]
    finally:
        con.close()

    target_uid = None
    try:
        # 1. People screen: gender chips with counts, URL sync (#/people?gender=women), combined with circle
        show(browser, "#/people", "document.querySelector('#gender-chips [data-gender=\"f\"] .chip-count')")
        counts = browser.run("""(() => {
            const read = (k) => Number((document.querySelector(`#gender-chips [data-gender="${k}"] .chip-count`)?.textContent || '0').replace(/\\D/g, ''));
            return { f: read('f'), m: read('m'), none: read('none') };
        })()""")
        total = api(browser, "/api/people?size=1")["total"]
        assert counts["f"] > 0 and counts["m"] > 0
        assert counts["f"] + counts["m"] + counts["none"] == total

        click(browser, '#gender-chips [data-gender="f"]')
        browser.wait("location.hash.includes('gender=women') && document.querySelector('#gender-chips [data-gender=\"f\"].on')")
        target_uid = browser.run("document.querySelector('table.data tbody tr[data-uid]')?.dataset.uid || ''")
        assert target_uid

        # Combine with Próximos (circle=close)
        click(browser, '#circle-chips [data-circle="proximos"]')
        browser.wait("location.hash.includes('circle=close') && location.hash.includes('gender=women')")
        close_counts = browser.run("""(() => {
            const read = (k) => Number((document.querySelector(`#gender-chips [data-gender="${k}"] .chip-count`)?.textContent || '0').replace(/\\D/g, ''));
            return { f: read('f'), m: read('m'), none: read('none') };
        })()""")
        assert close_counts["f"] <= counts["f"]

        # 390 px mobile check on People with active filters
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 1280")

        click(browser, "#clear")
        browser.wait("!location.hash.includes('gender=') && !location.hash.includes('circle=')")

        # 2. Profile: a line at the top with its own button (never a chip among the roles) and the
        # quiet line inside Fatos; both correct in place, with Undo and Clear
        show(browser, f"#/p/{target_uid}", "document.querySelector('#person-facts-card dd.fact-gender')")
        head_gender = "document.querySelector('.dossier-head [data-head-said=\"gender\"]')"
        head_text = browser.run(f"{head_gender}.textContent")
        assert "mulher" in head_text and "corrigir" in head_text
        assert "mulher" not in browser.run("document.querySelector('.dossier-head .chips').textContent").lower()
        row_text = browser.run("document.querySelector('dd.fact-gender').textContent")
        assert "mulher" in row_text and "corrigir" in row_text

        # At the top: one click opens the choices right there, a choice is saved and shown in both places
        click(browser, '.dossier-head [data-gender-toggle="head"]')
        browser.wait("document.querySelector('#head-said .head-said-options [data-set-gender=\"m\"]')")
        assert not browser.run("!!document.querySelector('dd.fact-gender [data-set-gender]')")   # one set of choices at a time
        click(browser, '#head-said .head-said-options [data-set-gender="m"]')
        browser.wait(f"{head_gender}?.textContent.includes('homem') && document.querySelector('#toast.show button')")
        assert "você" in browser.run(f"{head_gender}.textContent")
        assert "homem" in browser.run("document.querySelector('dd.fact-gender').textContent")
        assert not browser.run("!!document.querySelector('#head-said .head-said-options')")
        assert api(browser, f"/api/person/{target_uid}")["web"]["gender"]["owner_said"] == "m"
        click(browser, "#toast button")
        browser.wait(f"{head_gender}?.textContent.includes('mulher') && !document.querySelector('.dossier-head [data-head-said=\"gender\"] .src.owner')")
        browser.wait("!document.querySelector('#toast.show')", timeout=12)

        # The side panel of People has the same line, so one can go down the list filling it in:
        # Escape closes the choices and leaves the panel open; a choice is saved from there
        drawer_gender = "document.querySelector('#drawer [data-head-said=\"gender\"]')"
        show(browser, f"#/people?p={target_uid}",
             "document.querySelector('#drawer:not([hidden])')?.dataset.loaded && document.querySelector('#drawer [data-gender-toggle=\"head\"]')")
        assert browser.run("!!document.querySelector('#drawer [data-place-toggle=\"head\"]')")
        click(browser, '#drawer [data-gender-toggle="head"]')
        browser.wait("document.querySelector('#drawer .head-said-options [data-set-gender=\"m\"]')")
        browser.run("document.querySelector('#drawer [data-gender-toggle=\"head\"]')"
                    ".dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))")
        browser.wait("!document.querySelector('#drawer .head-said-options')")
        assert browser.run("document.querySelector('#drawer').hidden") is False
        assert browser.run("document.activeElement?.dataset.genderToggle") == "head"
        click(browser, '#drawer [data-gender-toggle="head"]')
        browser.wait("document.querySelector('#drawer .head-said-options [data-set-gender=\"m\"]')")
        click(browser, '#drawer .head-said-options [data-set-gender="m"]')
        browser.wait(f"{drawer_gender}?.textContent.includes('homem') && document.querySelector('#toast.show button')")
        assert api(browser, f"/api/person/{target_uid}")["web"]["gender"]["owner_said"] == "m"
        click(browser, "#toast button")
        browser.wait(f"{drawer_gender}?.textContent.includes('mulher')")
        browser.wait("!document.querySelector('#toast.show')", timeout=12)
        assert api(browser, f"/api/person/{target_uid}")["web"]["gender"]["owner_said"] is None
        show(browser, f"#/p/{target_uid}", "document.querySelector('#view #person-facts-card dd.fact-gender') && document.querySelector('#drawer').hidden")

        click(browser, "dd.fact-gender [data-gender-toggle]")
        browser.wait("document.querySelector('dd.fact-gender [data-set-gender=\"m\"]')")

        # Check 390 px overflow with inline correction open
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 1280")

        click(browser, 'dd.fact-gender [data-set-gender="m"]')
        browser.wait("document.querySelector('dd.fact-gender')?.textContent.includes('homem') && document.querySelector('#toast.show button')")
        assert "você" in browser.run("document.querySelector('dd.fact-gender').textContent")
        assert "homem" in browser.run(f"{head_gender}.textContent")

        # Undo via toast button restores automatic 'mulher'
        click(browser, "#toast button")
        browser.wait("document.querySelector('dd.fact-gender')?.textContent.includes('mulher') && !document.querySelector('dd.fact-gender .src.owner')")

        # Clear ('Limpar') sets 'não identificado'
        click(browser, "dd.fact-gender [data-gender-toggle]")
        browser.wait("document.querySelector('dd.fact-gender [data-set-gender=\"none\"]')")
        click(browser, 'dd.fact-gender [data-set-gender="none"]')
        browser.wait("document.querySelector('dd.fact-gender')?.textContent.includes('não identificado')")
        cleared_head = browser.run(f"{head_gender}.textContent")
        assert "gênero não informado" in cleared_head and "informar" in cleared_head

        # 3. Company profile has NO gender row, nor a line at the top
        show(browser, f"#/p/{org_uid}", "document.querySelector('.dossier-head h1')")
        assert not browser.run("!!document.querySelector('dd.fact-gender')")
        assert not browser.run("!!document.querySelector('.dossier-head [data-head-said]')")

        # 4. English switch translates People filter and Profile gender line immediately
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en'")
        show(browser, "#/people", "document.querySelector('#gender-chips [data-gender=\"f\"]')?.textContent.includes('Women')")
        chips_en = browser.run("document.querySelector('#gender-chips').textContent")
        assert "Gender" in chips_en and "Women" in chips_en and "Men" in chips_en and "Not identified" in chips_en
        show(browser, f"#/p/{target_uid}", "document.querySelector('#person-facts-card dd.fact-gender')")
        assert "not identified" in browser.run("document.querySelector('dd.fact-gender').textContent")
        en_head = browser.run(f"{head_gender}.textContent")
        assert "gender not known" in en_head and "add" in en_head

        # 5. Turning preference off hides People filter and Profile line immediately
        api(browser, "/api/preferences", {"values": {"estimate_gender": False}})
        show(browser, "#/people", "document.querySelector('table.data tbody tr')")
        assert browser.run("document.querySelector('#gender-chips').hidden") is True
        show(browser, f"#/p/{target_uid}", "document.querySelector('.dossier-head h1')")
        assert not browser.run("!!document.querySelector('dd.fact-gender')")
        assert not browser.run("!!document.querySelector('.dossier-head [data-head-said=\"gender\"]')")

        # Turning preference back on restores them (including the saved 'none' override)
        api(browser, "/api/preferences", {"values": {"estimate_gender": True}})
        show(browser, "#/people", "!document.querySelector('#gender-chips').hidden && document.querySelector('#gender-chips [data-gender=\"f\"]')")
        show(browser, f"#/p/{target_uid}", "document.querySelector('dd.fact-gender')")
        assert "not identified" in browser.run("document.querySelector('dd.fact-gender').textContent")

        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        api(browser, "/api/preferences", {"values": {"estimate_gender": True}})
        if target_uid:
            api(browser, f"/api/person/{target_uid}/gender", {"gender": None})
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)


def test_people_known_default_scope_toggle_search_home_and_preference(app):
    """People opens on known contacts with a discreet scope note + toggle to scope=all and back,
    search finds stored contacts and states how many, Clear filters returns to default scope,
    Home's layer card states both counts with matching links, and Preferences toggles everyone."""
    from contacts import db, kinds

    browser, _, _ = app
    con = db.connect()
    try:
        kept = kinds.owner_kept(con)
        stored_rows = con.execute(
            f"SELECT p.id, p.uid, p.name, i.value FROM people p"
            f" JOIN person_identities pi ON pi.person_id = p.id"
            f" JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            f" WHERE p.is_me = 0 AND {kinds.PERSON_ONLY} AND NOT ({kinds.known_condition('p')})"
            f" GROUP BY p.id ORDER BY p.id"
        ).fetchall()
        _, stored_uid, _, stored_email = next(r for r in stored_rows if r[0] not in kept)
    finally:
        con.close()

    try:
        # 1. Home layers card shows both counts with links to #/people and #/people?scope=all.
        home_data = api(browser, "/api/home")["people"]
        assert home_data["known"] > 0 and home_data["stored"] > 0
        assert home_data["known"] + home_data["stored"] == home_data["total"]
        show(browser, "#/", "document.querySelector('#home-layers .card-sub a[href=\"#/people?scope=all\"]')")
        home_sub = browser.run("document.querySelector('#home-layers .card-sub').textContent")
        assert "na lista de pessoas" in home_sub and "sem conversa direta" in home_sub

        # 2. People opens on known scope; #scope-note offers `mostrar todas` -> #/people?scope=all.
        show(browser, "#/people", "document.querySelector('#scope-note:not([hidden]) [data-set-scope=\"all\"]')")
        assert browser.run("document.querySelector('#count').textContent") == f"{home_data['known']} pessoas"
        note_pt = browser.run("document.querySelector('#scope-note').textContent")
        assert "Mostrando quem já trocou mensagem direta com você." in note_pt
        assert str(home_data["stored"]) in note_pt and "mostrar todas" in note_pt
        assert browser.run("document.querySelector('#layer option[value=\"\"]').textContent") == "Com mensagem direta (padrão)"

        click(browser, '#scope-note [data-set-scope="all"]')
        browser.wait("location.hash === '#/people?scope=all' && document.querySelector('#scope-note [data-set-scope=\"\"]')")
        assert browser.run("document.querySelector('#count').textContent") == f"{home_data['total']} pessoas"
        note_all_pt = browser.run("document.querySelector('#scope-note').textContent")
        assert "Incluindo" in note_all_pt and "mostrar só quem trocou mensagem" in note_all_pt
        assert browser.run("document.querySelector('#layer option[value=\"\"]').textContent") == "Todas as camadas"

        # Way back button returns to #/people (known scope).
        click(browser, '#scope-note [data-set-scope=""]')
        browser.wait("location.hash === '#/people' && document.querySelector('#scope-note [data-set-scope=\"all\"]')")
        assert browser.run("document.querySelector('#count').textContent") == f"{home_data['known']} pessoas"

        # Clear filters from scope=all + circle=fora returns to default known scope.
        show(browser, "#/people?scope=all&circle=none", "document.querySelector('#clear')")
        click(browser, "#clear")
        browser.wait("location.hash === '#/people' && document.querySelector('#scope-note [data-set-scope=\"all\"]')")

        # 3. Search finds a stored person even in default scope, and states how many stored people matched.
        browser.run(f"""(() => {{
            const q = document.querySelector('#q');
            q.value = {json.dumps(stored_email)};
            q.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }})()""")
        browser.wait(f"document.querySelector('table.data tbody tr[data-uid=\"{stored_uid}\"]')"
                     " && document.querySelector('#scope-note:not([hidden])')?.textContent.includes('Inclui')")
        assert "sem conversa direta" in browser.run("document.querySelector('#scope-note').textContent")

        # 4. Stored person's profile still opens normally by direct link.
        show(browser, f"#/p/{stored_uid}", "document.querySelector('.dossier-head h1')")
        assert not browser.run("!!document.querySelector('.error-box')")

        # 5. English translation and 390 px mobile fit.
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en'")
        show(browser, "#/people", "document.querySelector('#scope-note:not([hidden]) [data-set-scope=\"all\"]')")
        note_en = browser.run("document.querySelector('#scope-note').textContent")
        assert "Showing people who exchanged direct messages with you." in note_en and "show all" in note_en
        assert browser.run("document.querySelector('#layer option[value=\"\"]').textContent") == "With direct messages (default)"

        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 1280")

        # 6. Turning `people_list_everyone` on in Preferences hides Home's split and People's #scope-note.
        api(browser, "/api/preferences", {"values": {"people_list_everyone": True}})
        show(browser, "#/", "document.querySelector('#home-layers')")
        assert not browser.run("!!document.querySelector('#home-layers .card-sub')")
        show(browser, "#/people", "document.querySelector('table.data tbody tr')")
        assert browser.run("document.querySelector('#scope-note').hidden") is True
        assert browser.run("document.querySelector('#count').textContent") == f"{home_data['total']} people"

        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        api(browser, "/api/preferences", {"values": {"people_list_everyone": False}})
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)


def test_the_world_is_drawn_by_the_published_formula(app):
    """Natural Earth I (Savric and others, 2011): two exponents were wrong, and everything above 75
    degrees came out stretched."""
    from math import radians

    def published(lat, lon):
        f, g = radians(lat), radians(lon)
        x = g * (0.8707 - 0.131979 * f**2 - 0.013791 * f**4 + 0.003971 * f**10 - 0.001529 * f**12)
        y = f * (1.007226 + 0.015085 * f**2 - 0.044475 * f**6 + 0.028874 * f**8 - 0.005916 * f**10)
        return [480 + x / 2.7354 * 456, 260 - y / 1.425 * 227.5]

    spots = [[0, 0], [-23.5, -46.6], [41.2, -8.6], [60, 25], [78, 15], [-85, 170]]
    browser, _, _ = app
    drawn = browser.run(f"import('/static/views/places.js').then((m) => {spots}.map(([a, b]) => m.project(a, b)))")
    for spot, got in zip(spots, drawn):
        assert got == pytest.approx(published(*spot), abs=1e-6), spot


def test_places_world_map_people_filters_profile_override_english_and_mobile(app):
    """Places (#/places) draws the embedded world map offline with shaded countries and
    area-proportional city circles, matches People's scope and counts to the single person,
    links countries/cities/likely/unknown into #/people, supports Country & City filters on
    People and inline place correction + clear + undo on Profile, translates to English, and
    fits 390 px without horizontal scroll."""
    from contacts import db, places

    browser, _, _ = app
    browser.run("window.__errors = []")

    # Add a synthetic person with phones from 2 countries and no declared place to verify the tie UI
    con = db.connect()
    tie_uid = "ptieplace01"
    try:
        if not con.execute("SELECT 1 FROM people WHERE uid = ?", (tie_uid,)).fetchone():
            max_pid = con.execute("SELECT COALESCE(MAX(id), 0) FROM people").fetchone()[0] + 1
            max_iid = con.execute("SELECT COALESCE(MAX(id), 0) FROM identities").fetchone()[0] + 1
            con.execute(
                "INSERT INTO people(id, uid, name, is_me, kind, n_in_personal, n_out) VALUES (?, ?, 'Lucas Dois Países', 0, 'pessoa', 2, 2)",
                (max_pid, tie_uid),
            )
            con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'phone', '+447700900881')", (max_iid,))
            con.execute("INSERT INTO identities(id, kind, value) VALUES (?, 'phone', '+14155550181')", (max_iid + 1,))
            con.executemany("INSERT INTO person_identities VALUES (?, ?)", [(max_pid, max_iid), (max_pid, max_iid + 1)])
            places.ensure(con)
            places.refresh_people(con, [max_pid])
            con.commit()
    finally:
        con.close()

    target_uid = None
    try:
        # 1. Navigation has both Mapa (#/map) and Lugares (#/places)
        nav_hrefs = browser.run("[...document.querySelectorAll('#nav a')].map(a => [a.getAttribute('href'), a.textContent.trim()])")
        assert ["#/map", "Mapa"] in nav_hrefs
        assert ["#/places", "Lugares"] in nav_hrefs

        # 2. #/places draws offline world map, countries, area-proportional circles, scope banner & attribution
        pl_known = api(browser, "/api/places?scope=known")
        assert pl_known["with_place"] > 0 and pl_known["unknown_count"] > 0 and len(pl_known["countries"]) >= 3
        show(browser, "#/places", "document.querySelector('#places-svg .pl-land.is-active') && document.querySelectorAll('#places-svg circle.pl-city').length > 0")

        attrib = browser.run("document.querySelector('#places-attribution').textContent")
        assert "GeoNames" in attrib and "CC BY 4.0" in attrib and "Natural Earth" in attrib

        # Area proportionality: larger city count => strictly >= circle radius
        radii = browser.run("""(() => {
            return [...document.querySelectorAll('#places-svg circle.pl-city')].map(c => Number(c.getAttribute('r')));
        })()""")
        assert len(radii) >= 2 and radii[0] >= radii[-1]

        # Region shortcut and zoom controls update viewBox and meet >=24x24px hit targets
        vb0 = browser.run("document.querySelector('#places-svg').getAttribute('viewBox')")
        click(browser, '[data-region="eu"]')
        vb_eu = browser.run("document.querySelector('#places-svg').getAttribute('viewBox')")
        assert vb_eu != vb0
        zbox = browser.run("(() => { const r = document.querySelector('#places-zoom-in').getBoundingClientRect(); return {w: r.width, h: r.height}; })()")
        assert zbox["w"] >= 24 and zbox["h"] >= 24
        click(browser, "#places-zoom-reset")
        assert browser.run("document.querySelector('#places-svg').getAttribute('viewBox')") == vb0

        # Scope toggle on #/places matches #/people
        if pl_known["stored_out"] > 0:
            click(browser, '#places-scope-note [data-set-scope="all"]')
            browser.wait("location.hash === '#/places?scope=all' && document.querySelector('#places-summary')?.dataset.loadedScope === 'all'")
            click(browser, '#places-scope-note [data-set-scope=""]')
            browser.wait("location.hash === '#/places' && document.querySelector('#places-summary')?.dataset.loadedScope === 'known'")

        # 3. Clicking "Sem lugar conhecido", "Só provável", a country, and a city opens #/people with exact count
        click(browser, "#places-unknown-link")
        browser.wait("location.hash === '#/people?country=unknown' && document.querySelector('[data-drop-filter=\"country\"]') && document.querySelector('#table table.data, #table .empty')")
        assert browser.run("document.querySelector('#count').textContent").startswith(f"{pl_known['unknown_count']} ")

        show(browser, "#/places", "document.querySelector('#places-likely-link')")
        click(browser, "#places-likely-link")
        browser.wait("location.hash === '#/people?place_sure=likely' && document.querySelector('[data-drop-filter=\"place_sure\"]') && document.querySelector('#table table.data, #table .empty')")
        assert browser.run("document.querySelector('#count').textContent").startswith(f"{pl_known['likely_count']} ")

        top_city = pl_known["cities"][0]
        show(browser, "#/places", "document.querySelector('[data-city-link]')")
        click(browser, '[data-city-link]')
        browser.wait("location.hash.startsWith('#/people?') && document.querySelector('[data-drop-filter=\"city\"]') && document.querySelector('#table table.data, #table .empty')")
        assert browser.run("document.querySelector('#count').textContent").startswith(f"{top_city['count']} ")

        # Clear filters on People clears country & city too
        click(browser, "#clear")
        browser.wait("location.hash === '#/people' && !document.querySelector('[data-drop-filter]') && document.querySelector('#count')?.textContent !== '\\u00a0'")

        # Open "Mais filtros" and pick a country via #country dropdown
        top_cc = pl_known["countries"][0]
        click(browser, "#more-filters")
        browser.wait("!document.querySelector('#more-filters-panel').hidden && document.querySelectorAll('#country option').length > 2")
        browser.run(f"""(() => {{
            const s = document.querySelector('#country');
            s.value = {json.dumps(top_cc['country'])};
            s.dispatchEvent(new Event('change', {{ bubbles: true }}));
        }})()""")
        browser.wait(f"location.hash.includes('country={top_cc['country']}') && document.querySelector('#count')?.textContent.startsWith('{top_cc['count']} ')")
        assert browser.run("document.querySelector('#count').textContent").startswith(f"{top_cc['count']} ")

        # 4. Profile: two-country phone tie shows both evidences and neither wins alone
        show(browser, f"#/p/{tie_uid}", "document.querySelector('dd.fact-place')")
        tie_text = browser.run("document.querySelector('dd.fact-place').textContent")
        assert "dois países" in tie_text and "Reino Unido" in tie_text and "Estados Unidos" in tie_text

        # Profile with an automatic place: edit, invalid text warning, suggestion pick, undo, clear, auto
        placed_rows = api(browser, f"/api/people?country={top_cc['country']}&size=5")["rows"]
        target_uid = placed_rows[0]["uid"]
        show(browser, f"#/p/{target_uid}", "document.querySelector('dd.fact-place')")
        head0 = browser.run("document.querySelector('.dossier-head .head-place')?.textContent || ''")
        assert "mora em " in head0 or "provável: " in head0

        click(browser, "dd.fact-place [data-place-toggle]")
        browser.wait("document.querySelector('#place-edit-input')")
        # Unrecognized text keeps input and shows error
        browser.run("""(() => {
            const inp = document.querySelector('#place-edit-input');
            inp.value = 'Wakanda';
            inp.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector('#place-edit-form').requestSubmit();
        })()""")
        browser.wait("document.querySelector('.place-edit-error')")
        assert browser.run("document.querySelector('#place-edit-input').value") == "Wakanda"

        # Valid correction saves immediately, updates header & facts in place, and offers Undo
        browser.run("""(() => {
            const inp = document.querySelector('#place-edit-input');
            inp.value = 'Tóquio, Japão';
            inp.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector('#place-edit-form').requestSubmit();
        })()""")
        browser.wait("document.querySelector('dd.fact-place .src.owner') && document.querySelector('#toast.show button')")
        assert "mora em Tóquio, Japão" in browser.run("document.querySelector('.dossier-head .head-place').textContent")
        assert "Tóquio, Japão" in browser.run("document.querySelector('dd.fact-place').textContent")

        # Undo via toast restores automatic place
        click(browser, "#toast button")
        browser.wait("!document.querySelector('dd.fact-place .src.owner')")
        assert browser.run("document.querySelector('.dossier-head .head-place').textContent") == head0

        # Clear ("Não sei / apagar") clears place
        click(browser, "dd.fact-place [data-place-toggle]")
        browser.wait("document.querySelector('[data-place-clear]')")
        click(browser, "[data-place-clear]")
        browser.wait("document.querySelector('dd.fact-place')?.textContent.includes('Sem lugar conhecido')")
        assert not browser.run("!!document.querySelector('.dossier-head .head-place')")

        cleared_head = browser.run("document.querySelector('.dossier-head [data-head-said=\"place\"]').textContent")
        assert "lugar não informado" in cleared_head and "informar" in cleared_head

        # Return to automatic
        click(browser, "dd.fact-place [data-place-toggle]")
        browser.wait("document.querySelector('[data-place-auto]')")
        click(browser, "[data-place-auto]")
        browser.wait("!document.querySelector('dd.fact-place .src.owner')")
        assert browser.run("document.querySelector('.dossier-head .head-place').textContent") == head0

        # The same editor opens at the top of the profile, by its own visible button: one form at a
        # time on the page, saved from there, shown in both places, with Undo
        browser.wait("!document.querySelector('#toast.show')", timeout=12)
        assert "corrigir" in browser.run("document.querySelector('.dossier-head [data-place-toggle=\"head\"]').textContent")
        click(browser, "dd.fact-place [data-place-toggle]")
        browser.wait("document.querySelector('dd.fact-place #place-edit-input')")
        click(browser, '.dossier-head [data-place-toggle="head"]')
        browser.wait("document.querySelector('#head-said #place-edit-input') && document.activeElement?.id === 'place-edit-input'")
        assert browser.run("document.querySelectorAll('#place-edit-input').length") == 1
        browser.run("""(() => {
            const inp = document.querySelector('#head-said #place-edit-input');
            inp.value = 'Lisboa, Portugal';
            inp.dispatchEvent(new Event('input', { bubbles: true }));
            document.querySelector('#place-edit-form').requestSubmit();
        })()""")
        browser.wait("document.querySelector('.dossier-head [data-head-said=\"place\"] .src.owner') && document.querySelector('#toast.show button')")
        assert "mora em Lisboa, Portugal" in browser.run("document.querySelector('.dossier-head .head-place').textContent")
        assert "Lisboa, Portugal" in browser.run("document.querySelector('dd.fact-place').textContent")
        assert not browser.run("!!document.querySelector('#place-edit-input')")
        assert api(browser, f"/api/person/{target_uid}")["web"]["place"]["owner_said"]["city"]
        click(browser, "#toast button")
        browser.wait("!document.querySelector('.dossier-head [data-head-said=\"place\"] .src.owner')")
        assert browser.run("document.querySelector('.dossier-head .head-place').textContent") == head0

        # 5. Switch to English: Places, People filters, and Profile place line translate cleanly
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en'")
        show(browser, "#/places", "document.querySelector('.places-page h1')?.textContent === 'Places' && document.querySelector('#places-unknown-link')")
        assert "Countries" in browser.run("document.querySelector('#places-countries-card h2').textContent")
        assert "Cities" in browser.run("document.querySelector('#places-cities-card h2').textContent")
        assert "No known place" in browser.run("document.querySelector('#places-unknown-link').textContent")

        show(browser, f"#/p/{target_uid}", "document.querySelector('dd.fact-place')")
        en_head = browser.run("document.querySelector('.dossier-head .head-place').textContent")
        assert en_head.startswith(("lives in ", "likely: "))

        # 6. Responsive 390 px check on #/places and Profile place editor (zero horizontal scroll)
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        click(browser, "dd.fact-place [data-place-toggle]")
        browser.wait("document.querySelector('#place-edit-input')")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
        click(browser, '.dossier-head [data-place-toggle="head"]')
        browser.wait("document.querySelector('#head-said #place-edit-input')")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")

        show(browser, "#/places", "document.querySelector('#places-svg .pl-land.is-active')")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")

        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        if target_uid:
            api(browser, f"/api/person/{target_uid}/place", {"place": None})
        con_clean = db.connect()
        try:
            row_t = con_clean.execute("SELECT id FROM people WHERE uid = ?", (tie_uid,)).fetchone()
            if row_t:
                t_pid = row_t[0]
                t_iids = [r[0] for r in con_clean.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (t_pid,))]
                con_clean.execute("DELETE FROM person_place_evidence WHERE person_id = ?", (t_pid,))
                con_clean.execute("DELETE FROM person_place WHERE person_id = ?", (t_pid,))
                con_clean.execute("DELETE FROM person_identities WHERE person_id = ?", (t_pid,))
                con_clean.execute("DELETE FROM people WHERE id = ?", (t_pid,))
                for tiid in t_iids:
                    con_clean.execute("DELETE FROM identities WHERE id = ?", (tiid,))
                db.set_meta(con_clean, "places_fingerprint", places.fingerprint(con_clean))
                con_clean.commit()
        finally:
            con_clean.close()
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)


def _tiny_valid_wav(duration_ms: int = 250, sample_rate: int = 8000) -> bytes:
    """Build a valid PCM WAV audio clip that Chromium's `<audio>` decoder loads cleanly."""
    import struct

    n_samples = max(1, (sample_rate * duration_ms) // 1000)
    pcm = b"\x00\x00" * n_samples
    byte_rate = sample_rate * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        byte_rate,
        2,
        16,
        b"data",
        len(pcm),
    )
    return header + pcm


def test_voice_messages_player_missing_file_transcript_sources_and_mobile(app, tmp_path, monkeypatch):
    from contacts import db, voice

    browser, _, _ = app
    monkeypatch.setattr(voice.paths, "SOURCES", tmp_path / "sources")

    wav_bytes = _tiny_valid_wav(300)
    sha_wav, size_wav = voice.store(wav_bytes, "wav")
    amr_bytes = b"#!AMR\n" + (b"\x3c" * 64)
    sha_amr, size_amr = voice.store(amr_bytes, "amr")

    inserted_mids: list[int] = []
    con = db.connect()
    try:
        voice.ensure_schema(con)
        row = con.execute(
            """
            SELECT t.id, t.source, p.uid, COALESCE((SELECT MAX(ts) FROM chat_messages WHERE thread_id = t.id), 1710000000)
            FROM chat_threads t
            JOIN chat_members cm ON cm.thread_id = t.id
            JOIN person_identities pi ON pi.identity_id = cm.identity_id
            JOIN people p ON p.id = pi.person_id
            WHERE t.is_group = 0 AND p.is_me = 0 AND t.source IN ('whatsapp', 'telegram', 'signal')
            ORDER BY t.source = 'whatsapp' DESC, t.id ASC
            LIMIT 1
            """
        ).fetchone()
        assert row is not None
        tid, src_key, person_uid, max_ts = int(row[0]), str(row[1]), str(row[2]), int(row[3])
        base_max_id = int(con.execute("SELECT COALESCE(MAX(id), 0) FROM chat_messages").fetchone()[0] or 0)
        voice.insert_chat_messages_with_media(
            con,
            [
                (tid, max_ts + 100, None, 0, "voice", None, 1, 0, (sha_wav, "wav", "audio/wav", size_wav, 42)),
                (tid, max_ts + 200, None, 1, "voice", None, 1, 0, (sha_amr, "amr", "audio/amr", size_amr, 75)),
                (tid, max_ts + 300, None, 0, "voice", None, 1, 0, (None, None, None, None, 18)),
            ],
        )
        inserted_mids = [base_max_id + 1, base_max_id + 2, base_max_id + 3]
        con.execute(
            "INSERT INTO voice_transcripts(sha256, text, language, engine, model, seconds, created_ts)"
            " VALUES (?, ?, 'pt', 'manual', 'test', 42, ?)",
            (sha_wav, "Trouxe os cadernos azuis da biblioteca central.", max_ts + 400),
        )
        con.commit()
    finally:
        con.close()

    mid_wav, mid_amr, mid_missing = inserted_mids
    try:
        # 1. Open the conversation on #/messages: check list preview + all three voice bubble variants
        show(
            browser,
            f"#/messages?thread=chat:{tid}",
            f"document.querySelector('[data-msg-id=\"{mid_missing}\"]') && !document.querySelector('#msg-reader-pane .loading')",
        )
        active_snip = browser.run("document.querySelector('.msg-thr-item.active [data-thr-snip]')?.textContent || ''")
        assert active_snip == "mensagem de voz · 0:18"

        # Bubble 1: playable WAV -> <audio controls preload="none">, never autoplay, loads metadata via HTTP Range,
        # and displays the transcript below marked "transcrito neste computador"
        b1 = browser.run(
            f"""(() => {{
                const row = document.querySelector('[data-msg-id="{mid_wav}"]');
                const audio = row.querySelector('audio.msg-voice-player');
                return {{
                    head: row.querySelector('.msg-voice-head')?.textContent || '',
                    hasAudio: Boolean(audio),
                    controls: Boolean(audio?.controls),
                    preload: audio?.getAttribute('preload'),
                    autoplay: Boolean(audio?.autoplay || audio?.hasAttribute('autoplay')),
                    src: audio?.getAttribute('src'),
                    hasOpenLink: Boolean(row.querySelector('.msg-voice-open')),
                    transcript: row.querySelector('.msg-voice-tr-text')?.textContent || '',
                    trNote: row.querySelector('.msg-voice-tr-note')?.textContent || '',
                }};
            }})()"""
        )
        assert b1 == {
            "head": "Mensagem de voz · 0:42",
            "hasAudio": True,
            "controls": True,
            "preload": "none",
            "autoplay": False,
            "src": f"/api/voice/{sha_wav}",
            "hasOpenLink": False,
            "transcript": "Trouxe os cadernos azuis da biblioteca central.",
            "trNote": "transcrito neste computador",
        }
        # Verify Chromium actually fetches `/api/voice/<sha>` without CSP or Range errors when requested
        loaded_meta = browser.run(
            f"""new Promise((resolve) => {{
                const audio = document.querySelector('[data-msg-id="{mid_wav}"] audio.msg-voice-player');
                if (audio.readyState >= 1) return resolve({{ ok: true, dur: audio.duration }});
                const timer = setTimeout(() => resolve({{ ok: false, timeout: true, ns: audio.networkState, rs: audio.readyState }}), 5000);
                const finish = (val) => {{ clearTimeout(timer); resolve(val); }};
                audio.addEventListener('loadedmetadata', () => finish({{ ok: true, dur: audio.duration }}), {{ once: true }});
                audio.addEventListener('error', () => finish({{ ok: false, err: audio.error?.code }}), {{ once: true }});
                audio.preload = 'metadata';
                audio.load();
            }})"""
        )
        assert loaded_meta["ok"] is True and loaded_meta["dur"] > 0

        # Bubble 2: AMR (`canPlayType('audio/amr') === ''` in Chromium) -> shows the "Baixar o áudio" fallback link too
        b2 = browser.run(
            f"""(() => {{
                const row = document.querySelector('[data-msg-id="{mid_amr}"]');
                const link = row.querySelector('a.msg-voice-open');
                return {{
                    head: row.querySelector('.msg-voice-head')?.textContent || '',
                    hasAudio: Boolean(row.querySelector('audio.msg-voice-player')),
                    linkText: link?.textContent?.trim() || '',
                    linkHref: link?.getAttribute('href') || '',
                    saves: link?.getAttribute('download') || '',
                    newTab: link?.getAttribute('target') || '',
                }};
            }})()"""
        )
        # A download, never a new tab: inside the desktop app a link to the file would take the only
        # window away from the screen.
        assert b2 == {
            "head": "Mensagem de voz · 1:15",
            "hasAudio": True,
            "linkText": "Baixar o áudio",
            "linkHref": f"/api/voice/{sha_amr}",
            "saves": f"voice-{sha_amr[:8]}.amr",
            "newTab": "",
        }

        # Bubble 3: missing audio file -> "Mensagem de voz · 0:18 · o áudio não veio neste arquivo" and no <audio>
        b3 = browser.run(
            f"""(() => {{
                const row = document.querySelector('[data-msg-id="{mid_missing}"]');
                return {{
                    head: row.querySelector('.msg-voice-head')?.textContent || '',
                    hasAudio: Boolean(row.querySelector('audio')),
                }};
            }})()"""
        )
        assert b3 == {
            "head": "Mensagem de voz · 0:18 · o áudio não veio neste arquivo",
            "hasAudio": False,
        }

        # 2. Search finds `voice_transcripts.text` and highlights `<mark>` safely inside the voice bubble
        show(
            browser,
            f"#/messages?q=biblioteca&thread=chat:{tid}",
            f"document.querySelector('[data-msg-id=\"{mid_wav}\"] .msg-voice-tr-text mark')",
        )
        assert browser.run(f"document.querySelector('[data-msg-id=\"{mid_wav}\"] .msg-voice-tr-text mark').textContent") == "biblioteca"

        # 3. Dossier "Conversas recentes" shows "mensagem de voz · 0:18"
        show(browser, f"#/p/{person_uid}", "document.querySelector('.ctx-recent-card .ctx-msgs')")
        assert "mensagem de voz · 0:18" in browser.run("document.querySelector('.ctx-recent-card .ctx-msgs').textContent")

        # 4. Sources screen shows voice count, "com o áudio", hours, and missing-files hint
        show(browser, "#/sources", f"document.querySelector('.src-voice-item[data-voice-source=\"{src_key}\"]')")
        src_voice_pt = browser.run(
            f"""(() => {{
                const item = document.querySelector('.src-voice-item[data-voice-source="{src_key}"]');
                return {{
                    stats: item.querySelector('.src-voice-stats')?.textContent || '',
                    hint: item.querySelector('.src-voice-hint')?.textContent || '',
                }};
            }})()"""
        )
        assert "3 mensagens de voz · 2 com o áudio · 0,1 horas" == src_voice_pt["stats"]
        assert len(src_voice_pt["hint"]) > 20

        # 5. Switch to English and check Sources + Messages translations
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en'")
        browser.wait(
            f"document.querySelector('.src-voice-item[data-voice-source=\"{src_key}\"] .src-voice-stats')?.textContent.includes('voice messages')"
        )
        assert (
            browser.run(f"document.querySelector('.src-voice-item[data-voice-source=\"{src_key}\"] .src-voice-stats').textContent")
            == "3 voice messages · 2 with audio · 0.1 hours"
        )

        show(
            browser,
            f"#/messages?thread=chat:{tid}",
            f"document.querySelector('[data-msg-id=\"{mid_missing}\"] .msg-voice-head')?.textContent.includes('Voice message')",
        )
        assert browser.run(f"document.querySelector('[data-msg-id=\"{mid_wav}\"] .msg-voice-head').textContent") == "Voice message · 0:42"
        assert browser.run(f"document.querySelector('[data-msg-id=\"{mid_wav}\"] .msg-voice-tr-note').textContent") == "transcribed on this computer"
        assert browser.run(f"document.querySelector('[data-msg-id=\"{mid_amr}\"] a.msg-voice-open').textContent.trim()") == "Download audio"
        assert (
            browser.run(f"document.querySelector('[data-msg-id=\"{mid_missing}\"] .msg-voice-head').textContent")
            == "Voice message · 0:18 · audio not included in this file"
        )

        # 6. Narrow viewport (390 px): zero horizontal overflow and voice bubbles/players fit inside 390 px
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        show(
            browser,
            f"#/messages?thread=chat:{tid}",
            f"document.querySelector('[data-msg-id=\"{mid_wav}\"] audio.msg-voice-player')",
        )
        mobile_fit = browser.run(
            """(() => {
                const docOk = document.documentElement.scrollWidth <= window.innerWidth;
                const bubblesOk = [...document.querySelectorAll('.msg-bubble.is-voice, audio.msg-voice-player')].every((el) => {
                    const r = el.getBoundingClientRect();
                    return r.left >= 0 && r.right <= window.innerWidth;
                });
                return { docOk, bubblesOk };
            })()"""
        )
        assert mobile_fit == {"docOk": True, "bubblesOk": True}

        show(browser, "#/sources", f"document.querySelector('.src-voice-item[data-voice-source=\"{src_key}\"]')")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")

        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        con_clean = db.connect()
        try:
            if inserted_mids:
                marks = ",".join("?" * len(inserted_mids))
                con_clean.execute(f"DELETE FROM chat_media WHERE message_id IN ({marks})", inserted_mids)
                con_clean.execute(f"DELETE FROM chat_messages WHERE id IN ({marks})", inserted_mids)
            con_clean.execute("DELETE FROM voice_transcripts WHERE sha256 = ?", (sha_wav,))
            con_clean.commit()
        finally:
            con_clean.close()
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)




def test_voice_filter_in_messages_and_its_link_from_sources(app, tmp_path, monkeypatch):
    """Messages has a voice filter (shown only when the archive holds voice messages): it lists
    the conversations with voice messages, counts by them and walks them one by one; "with audio"
    keeps only those that can be played. Sources links each source's voice line to it."""
    from contacts import db, voice

    browser, _, _ = app
    monkeypatch.setattr(voice.paths, "SOURCES", tmp_path / "sources")
    sha_wav, size_wav = voice.store(_tiny_valid_wav(300), "wav")

    inserted_mids: list[int] = []
    con = db.connect()
    try:
        voice.ensure_schema(con)
        tid, src_key, max_ts = con.execute(
            """
            SELECT t.id, t.source, COALESCE((SELECT MAX(ts) FROM chat_messages WHERE thread_id = t.id), 1710000000)
            FROM chat_threads t
            WHERE t.is_group = 0 AND t.source IN ('whatsapp', 'telegram', 'signal')
            ORDER BY t.source = 'whatsapp' DESC, t.id ASC LIMIT 1
            """
        ).fetchone()
        base_max_id = int(con.execute("SELECT COALESCE(MAX(id), 0) FROM chat_messages").fetchone()[0] or 0)
        voice.insert_chat_messages_with_media(con, [
            (tid, max_ts + 100, None, 0, "voice", None, 1, 0, (sha_wav, "wav", "audio/wav", size_wav, 42)),
            (tid, max_ts + 200, None, 1, "voice", None, 1, 0, (None, None, None, None, 18)),
        ])
        inserted_mids = [base_max_id + 1, base_max_id + 2]
        con.commit()
        in_thread = con.execute("SELECT COUNT(*) FROM chat_messages WHERE thread_id = ? AND kind = 'voice'", (tid,)).fetchone()[0]
        with_audio = con.execute(
            "SELECT COUNT(*) FROM chat_media cm JOIN chat_messages m ON m.id = cm.message_id"
            " WHERE m.thread_id = ? AND cm.sha256 IS NOT NULL", (tid,)).fetchone()[0]
    finally:
        con.close()
    mid_wav, mid_mine = inserted_mids
    assert with_audio == 1

    try:
        show(browser, "#/messages", "document.querySelector('#msg-voice-filter [data-voz=\"1\"]')")
        assert browser.run("[...document.querySelectorAll('#msg-voice-filter [data-voz]')].map((b) => b.textContent.trim())") == [
            "Tudo", "Só voz", "Com áudio"]
        assert browser.run("document.querySelector('#msg-voice-filter [data-voz=\"\"]').classList.contains('on')")

        # Voice messages only: the address keeps the choice, the list counts by them.
        click(browser, '#msg-voice-filter [data-voz="1"]')
        browser.wait("location.hash.includes('voice=1') && document.querySelector('#msg-sub')?.textContent.includes('de voz')")
        browser.wait(f"document.querySelector('[data-open-thread=\"chat:{tid}\"]')")
        assert browser.run("document.querySelector('#msg-voice-filter [data-voz=\"1\"]').classList.contains('on')")
        assert browser.run("[...document.querySelectorAll('.msg-thr-item [data-thr-snip]')].every((n) => n.textContent.startsWith('mensagem de voz'))")

        # The conversation opens at its first voice message and walks them.
        # (Each wait names what this conversation must show: the reader still holds the one before.)
        show(browser, f"#/messages?voice=1&thread=chat:{tid}",
             f"document.querySelector('.msg-thr-item.active[data-open-thread=\"chat:{tid}\"]')"
             f" && document.querySelector('.msg-hit-nav .num')?.textContent.trim() === 'Mensagem de voz 1 de {in_thread}'"
             " && document.querySelector('.msg-bubble.is-hit')")
        assert browser.run("document.querySelector('.msg-bubble.is-hit')?.classList.contains('is-voice')") is True
        # ... and that voice message is on screen, not somewhere up or down the conversation.
        hit_on_screen = """(() => {
            const box = document.querySelector('#msg-stream').getBoundingClientRect();
            const hit = document.querySelector('.msg-bubble.is-hit').getBoundingClientRect();
            return hit.top >= box.top && hit.bottom <= box.bottom;
        })()"""
        browser.wait(hit_on_screen, timeout=5)
        for _ in range(in_thread - 1):
            click(browser, "#msg-hit-next")
        browser.wait(f"document.querySelector('.msg-hit-nav .num')?.textContent.trim() === 'Mensagem de voz {in_thread} de {in_thread}'")
        browser.wait(f"document.querySelector('[data-msg-id=\"{mid_mine}\"] .msg-bubble.is-hit')")
        browser.wait(hit_on_screen, timeout=5)

        # With audio to play: only the one whose file is here.
        click(browser, '#msg-voice-filter [data-voz="audio"]')
        browser.wait("location.hash.includes('voice=audio')")
        show(browser, f"#/messages?voice=audio&thread=chat:{tid}",
             "document.querySelector('.msg-hit-nav .num')?.textContent.trim() === 'Mensagem de voz 1 de 1'"
             f" && document.querySelector('[data-msg-id=\"{mid_wav}\"] .msg-bubble.is-hit audio.msg-voice-player')")

        # "Limpar filtros" takes the voice filter away too.
        click(browser, "#msg-clear-filters")
        browser.wait("!location.hash.includes('voice=') && document.querySelector('#msg-voice-filter [data-voz=\"\"]')?.classList.contains('on')")

        # Sources: each source's voice line leads to the filter (to the playable ones, when there are).
        show(browser, "#/sources", f"document.querySelector('.src-voice-item[data-voice-source=\"{src_key}\"] a.src-voice-open')")
        link = browser.run(
            f"""(() => {{
                const a = document.querySelector('.src-voice-item[data-voice-source="{src_key}"] a.src-voice-open');
                return {{ text: a.textContent.trim(), href: a.getAttribute('href') }};
            }})()"""
        )
        assert link == {"text": "Ouvir em Mensagens", "href": f"#/messages?source={src_key}&voice=audio"}
        click(browser, f'.src-voice-item[data-voice-source="{src_key}"] a.src-voice-open')
        browser.wait("location.hash.startsWith('#/messages') && document.querySelector('#msg-voice-filter [data-voz=\"audio\"]')?.classList.contains('on')")

        # In English.
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en'")
        browser.wait("document.querySelector('#msg-voice-filter [data-voz=\"1\"]')?.textContent.trim() === 'Voice only'")
        assert browser.run("[...document.querySelectorAll('#msg-voice-filter [data-voz]')].map((b) => b.textContent.trim())") == [
            "Everything", "Voice only", "With audio"]

        # Narrow screen: the filter row fits.
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        show(browser, "#/messages?voice=1", "document.querySelector('#msg-voice-filter [data-voz=\"1\"].on')")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        con_clean = db.connect()
        try:
            if inserted_mids:
                marks = ",".join("?" * len(inserted_mids))
                con_clean.execute(f"DELETE FROM chat_media WHERE message_id IN ({marks})", inserted_mids)
                con_clean.execute(f"DELETE FROM chat_messages WHERE id IN ({marks})", inserted_mids)
            con_clean.commit()
        finally:
            con_clean.close()
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)


def test_whatsapp_on_this_mac_is_looked_at_after_the_click_and_audio_comes_only_when_chosen(tmp_path, monkeypatch):
    """The "Deste Mac" box of the WhatsApp card: opening the card touches nothing of WhatsApp (macOS
    would ask for its permission out of the blue); the click counts first and says how many voice
    messages there are and how big, and audio is copied only when the person then chooses it."""
    import sqlite3
    import time

    from contacts import (
        db,
        intake,
        paths,
        sources,
        sources_facebook as fb,
        sources_icq as icq,
        sources_twitter as tw,
    )
    from contacts.web import server

    data_dir = tmp_path / "data"
    sources_dir = tmp_path / "sources"
    takeout_dir = data_dir / "takeout"
    db_file = data_dir / "contacts.db"
    cfg_file = data_dir / "config.json"
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.setattr(paths, "DATA", data_dir)
    monkeypatch.setattr(paths, "SOURCES", sources_dir)
    monkeypatch.setattr(paths, "TAKEOUT", takeout_dir)
    monkeypatch.setattr(paths, "MBOX", takeout_dir / "all-mail.mbox")
    monkeypatch.setattr(paths, "DB", db_file)
    monkeypatch.setattr(paths, "CONFIG", cfg_file)
    monkeypatch.setenv("CONTACTS_CONFIG", str(cfg_file))
    monkeypatch.setenv("CONTACTS_DB", str(db_file))
    monkeypatch.setenv("CONTACTS_MEMORIA_DB", str(data_dir / "contacts.memoria.db"))
    monkeypatch.setattr(db, "DATA", data_dir)
    monkeypatch.setattr(db, "SOURCES", sources_dir)
    monkeypatch.setattr(db, "DB", db_file)
    for mod in (sources, fb, icq, tw):
        monkeypatch.setattr(mod, "SOURCES", sources_dir)
    data_dir.mkdir(parents=True)
    sources_dir.mkdir(parents=True)
    db.invalidate_init_cache()
    db.connect().close()

    # What WhatsApp for Mac keeps: one chat with a text and a voice message, and its audio file.
    mac = tmp_path / "whatsapp_do_mac"
    chat_dir = mac / "Message" / "Media" / "5511987654321@s.whatsapp.net"
    chat_dir.mkdir(parents=True)
    (chat_dir / "nota1.opus").write_bytes(b"OggS" + b"\x01" * 2044)
    cs = sqlite3.connect(mac / "ChatStorage.sqlite")
    cs.executescript(
        """
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT);
        CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT);
        CREATE TABLE ZWAPROFILEPUSHNAME (ZJID TEXT, ZPUSHNAME TEXT);
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMESSAGEDATE REAL,
            ZISFROMME INTEGER, ZMESSAGETYPE INTEGER, ZTEXT TEXT, ZGROUPMEMBER INTEGER,
            ZMEDIAITEM INTEGER, ZSTANZAID TEXT
        );
        CREATE TABLE ZWAMEDIAITEM (
            Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMETADATA BLOB,
            ZMOVIEDURATION REAL, ZMEDIALOCALPATH TEXT
        );
        INSERT INTO ZWACHATSESSION VALUES (1, '5511987654321@s.whatsapp.net', 'Ana Exemplo');
        INSERT INTO ZWAMEDIAITEM VALUES (1, 2, NULL, 42.0, 'Media/5511987654321@s.whatsapp.net/nota1.opus');
        INSERT INTO ZWAMESSAGE VALUES
            (1, 1, 700000100, 0, 0, 'Oi!', NULL, NULL, 'st-1'),
            (2, 1, 700000200, 0, 3, NULL, NULL, 1, 'st-2');
        """
    )
    cs.commit()
    cs.close()

    monkeypatch.setattr(intake, "whatsapp_local_available", lambda: True)
    monkeypatch.setattr(intake, "whatsapp_desktop_dir", lambda: mac)
    looks: list[int] = []
    copies: list[bool] = []
    real_inspect, real_copy = intake.inspect_whatsapp_desktop, intake.copy_whatsapp_desktop
    counted = {"override": None}

    def spy_inspect():
        looks.append(1)
        return counted["override"] or real_inspect()

    def spy_copy(on_progress=None, *, include_voice=True):
        copies.append(include_voice)
        return real_copy(on_progress=on_progress, include_voice=include_voice)

    monkeypatch.setattr(intake, "inspect_whatsapp_desktop", spy_inspect)
    monkeypatch.setattr(intake, "copy_whatsapp_desktop", spy_copy)

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    wb = cdp.Browser(1280, 900)
    copied_note = (
        "(document.querySelector('#intake-wa-local-job')?.textContent || '')"
        ".includes('Conversas copiadas do WhatsApp deste Mac')"
    )
    try:
        wb.go(f"{base}/?t={srv.key}#/welcome?step=2")
        wb.wait("document.querySelector('[data-toggle-card=\"whatsapp\"]')")
        click(wb, '[data-toggle-card="whatsapp"]')
        wb.wait("document.querySelector('#intake-wa-local-btn')")
        time.sleep(0.6)   # time enough for a request the open card would have made
        assert looks == [] and copies == []
        assert wb.run("document.querySelector('#intake-wa-voice-ask') === null") is True

        # The click looks, says the numbers and waits for the choice: nothing is copied yet.
        click(wb, "#intake-wa-local-btn")
        wb.wait("document.querySelector('#intake-wa-voice-ask')")
        assert looks == [1] and copies == []
        asked = wb.run("document.querySelector('#intake-wa-voice-ask').textContent")
        assert "Este Mac guarda 1 mensagem de voz (2 KB). Trazer o áudio também?" in asked
        assert "fotos e vídeos ficam de fora" in asked

        click(wb, '[data-wa-local-start="chats"]')
        wb.wait(copied_note)
        assert copies == [False]
        assert not (sources_dir / "whatsapp" / "Message").exists()
        assert wb.run("document.querySelector('#intake-wa-voice-ask') === null") is True

        # Again, this time with the audio.
        click(wb, "#intake-wa-local-btn")
        wb.wait("document.querySelector('#intake-wa-voice-ask')")
        click(wb, '[data-wa-local-start="voice"]')
        wb.wait(copied_note + " && document.querySelector('#intake-wa-local-job').textContent.includes('1 áudio de voz')")
        assert copies == [False, True]
        assert [p.name for p in (sources_dir / "whatsapp" / "Message").rglob("*") if p.is_file()] == ["nota1.opus"]

        # A Mac with no voice message kept: nothing to choose, the chats come at once, without audio.
        counted["override"] = {"voice_files": 0, "voice_bytes": 0}
        click(wb, "#intake-wa-local-btn")
        deadline = time.time() + 20
        while len(copies) < 3 and time.time() < deadline:
            time.sleep(0.1)
        assert copies == [False, True, False]
        assert wb.run("document.querySelector('#intake-wa-voice-ask') === null") is True
    finally:
        wb.close()
        srv.shutdown()
        srv.server_close()
        db.invalidate_init_cache()


def test_profile_inline_rename_revert_undo_drawer_company_owner_english_and_mobile(app):
    """Profile (`#/p/<uid>`, People side drawer `#/people?p=<uid>`, `#/companies/<uid>`, and
    the owner's own `is_me` record) offers a discreet pencil next to the heading: clicking
    opens an input prefilled with the current name, Escape cancels (keeping the side drawer
    open), Enter / Save updates in place, shows 'Nome dado por você · original: …' with
    'voltar ao original' and Undo in the toast, translates to English, and fits 390 px."""
    from contacts import db

    browser, _, _ = app
    browser.run("window.__errors = []")

    con = db.connect()
    try:
        person_uid, person_orig = con.execute(
            "SELECT p.uid, p.name FROM people p JOIN closeness c ON c.person_id = p.id"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' ORDER BY c.today DESC LIMIT 1"
        ).fetchone()
        org_uid, org_orig = con.execute(
            "SELECT uid, name FROM people WHERE is_me = 0 AND kind = 'organizacao' ORDER BY id LIMIT 1"
        ).fetchone()
        me_uid, me_orig = con.execute(
            "SELECT uid, name FROM people WHERE is_me = 1 LIMIT 1"
        ).fetchone()
    finally:
        con.close()

    new_person = "Clarice Ventosa Brastomil"
    drawer_person = "Clarice Brastomil Gaveta"
    new_org = "Oficina Xarbelina Exemplo"
    new_me = "Eudoro Quorvinal Exemplo"

    try:
        # 1. Person profile (`#/p/<uid>`): discreet pencil opens prefilled input; Escape cancels.
        show(browser, f"#/p/{person_uid}", "document.querySelector('.dossier-head h1') && document.querySelector('#name-edit-open')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == person_orig
        assert not browser.run("!!document.querySelector('[data-owner-name-note]')")

        click(browser, "#name-edit-open")
        browser.wait("document.querySelector('#name-edit-input')")
        assert browser.run("document.querySelector('#name-edit-input').value") == person_orig

        # Mobile 390 px check with inline rename form open: zero horizontal overflow.
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 1280")

        browser.run(
            "document.querySelector('#name-edit-input')"
            ".dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))"
        )
        browser.wait("!document.querySelector('#name-edit-form') && document.querySelector('.dossier-head h1')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == person_orig

        # 2. Save new name via form submit (Enter / Save): updates heading, title, aliases, and original note.
        click(browser, "#name-edit-open")
        browser.wait("document.querySelector('#name-edit-input')")
        browser.run(f"""(() => {{
            const inp = document.querySelector('#name-edit-input');
            inp.value = {json.dumps(new_person)};
            inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
            document.querySelector('#name-edit-form').requestSubmit();
        }})()""")
        browser.wait("document.querySelector('[data-owner-name-note]') && document.querySelector('#toast.show button')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == new_person
        note_pt = browser.run("document.querySelector('[data-owner-name-note]').textContent")
        assert f"Nome dado por você · original: {person_orig}" in note_pt
        assert "voltar ao original" in note_pt

        # Mobile 390 px check with owner-name subtitle & action visible: zero horizontal overflow.
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 1280")

        # 3. "voltar ao original" restores automatic name in place; toast "Desfazer" brings owner name back.
        click(browser, "#name-reset-orig")
        browser.wait("!document.querySelector('[data-owner-name-note]') && document.querySelector('.dossier-head h1')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == person_orig
        click(browser, "#toast button")
        browser.wait("document.querySelector('[data-owner-name-note]')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == new_person

        # 4. Side drawer on `#/people?p=<uid>`: Escape keeps drawer open; saving updates table row in place.
        show(
            browser,
            f"#/people?p={person_uid}",
            "document.querySelector('#drawer:not([hidden])')?.dataset.loaded && document.querySelector('#drawer #name-edit-open')",
        )
        assert browser.run("document.querySelector('#drawer .dossier-head h1').textContent.trim()") == new_person
        click(browser, "#drawer #name-edit-open")
        browser.wait("document.querySelector('#drawer #name-edit-input')")
        browser.run(
            "document.querySelector('#drawer #name-edit-input')"
            ".dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))"
        )
        browser.wait("!document.querySelector('#drawer #name-edit-form')")
        assert browser.run("document.querySelector('#drawer').hidden") is False

        click(browser, "#drawer #name-edit-open")
        browser.wait("document.querySelector('#drawer #name-edit-input')")
        browser.run(f"""(() => {{
            const inp = document.querySelector('#drawer #name-edit-input');
            inp.value = {json.dumps(drawer_person)};
            inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
        }})()""")
        click(browser, "#drawer #name-edit-save")
        browser.wait(
            f"document.querySelector('#drawer .dossier-head h1')?.textContent.trim() === {json.dumps(drawer_person)}"
        )
        row_text = browser.run(
            f"document.querySelector('table.data tbody tr[data-uid=\"{person_uid}\"]')?.textContent || ''"
        )
        assert drawer_person in row_text

        # 5. English switch translates note, button, and form controls immediately.
        show(browser, f"#/p/{person_uid}", "document.querySelector('[data-owner-name-note]') && document.querySelector('#drawer').hidden")
        click(browser, '.lang-switch [data-lang="en"]')
        browser.wait("document.documentElement.lang === 'en' && document.querySelector('[data-owner-name-note]')?.textContent.includes('Name set by you')")
        note_en = browser.run("document.querySelector('[data-owner-name-note]').textContent")
        assert f"Name set by you · original: {person_orig}" in note_en
        assert "restore original" in note_en
        assert browser.run("document.querySelector('#name-edit-open').getAttribute('aria-label')") == "Rename"

        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR'")

        # 6. Company detail (`#/companies/<uid>` and `#/p/<org_uid>`) and owner profile (`is_me`, `#/p/<me_uid>`) both rename & revert.
        show(browser, f"#/companies/{org_uid}", "document.querySelector('.person-title-row h1') && document.querySelector('#name-edit-open')")
        click(browser, "#name-edit-open")
        browser.wait("document.querySelector('#name-edit-input')")
        browser.run(f"""(() => {{
            const inp = document.querySelector('#name-edit-input');
            inp.value = {json.dumps(new_org)};
            inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
            document.querySelector('#name-edit-form').requestSubmit();
        }})()""")
        browser.wait("document.querySelector('[data-owner-name-note]')")
        assert browser.run("document.querySelector('.person-title-row h1').textContent.trim()") == new_org
        assert org_orig in browser.run("document.querySelector('[data-owner-name-note]').textContent")
        show(browser, f"#/p/{org_uid}", "document.querySelector('.dossier-head h1') && document.querySelector('[data-owner-name-note]')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == new_org
        click(browser, "#name-reset-orig")
        browser.wait("!document.querySelector('[data-owner-name-note]')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == org_orig

        show(browser, f"#/p/{me_uid}", "document.querySelector('.dossier-head h1') && document.querySelector('#name-edit-open')")
        click(browser, "#name-edit-open")
        browser.wait("document.querySelector('#name-edit-input')")
        browser.run(f"""(() => {{
            const inp = document.querySelector('#name-edit-input');
            inp.value = {json.dumps(new_me)};
            inp.dispatchEvent(new Event('input', {{ bubbles: true }}));
            document.querySelector('#name-edit-form').requestSubmit();
        }})()""")
        browser.wait("document.querySelector('[data-owner-name-note]')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == new_me
        click(browser, "#name-reset-orig")
        browser.wait("!document.querySelector('[data-owner-name-note]')")
        assert browser.run("document.querySelector('.dossier-head h1').textContent.trim()") == me_orig

        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        for u in (person_uid, org_uid, me_uid):
            api(browser, f"/api/person/{u}/name", {"name": None})
        if browser.run("document.documentElement.lang") != "pt-BR":
            click(browser, '.lang-switch [data-lang="pt"]')
            browser.wait("document.documentElement.lang === 'pt-BR'")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)

