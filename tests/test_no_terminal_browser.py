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
    assert "Ligar a busca por significado" in after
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


def test_ask_meaning_search_download_stop_resume_and_concurrent_word_query(app, monkeypatch):
    import re
    import time

    import numpy as np
    from contacts import intake, memoria
    from contacts.web import server

    browser, _, _ = app
    browser.run("window.__errors = []")
    if not memoria.status()["indexed"]:
        memoria.index(quiet=True)
    release_batch2 = threading.Event()
    try:
        # 1) Plain-words offer with passage count and unmeasured honest estimate before any vectors run
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, "#/ask", "document.querySelector('#ask-q')")
        offer = text(browser, "#ask-status")
        assert "Hoje a busca só acha as palavras da pergunta" in offer
        assert "Roda neste computador" in offer
        assert "leva de minutos a horas, conforme o computador" in offer
        assert "Ligar a busca por significado" in offer

        # 2) Missing vector model in Ollama -> offers one-click download via /api/intake/ai-pull
        installed_tags: list[dict] = []
        monkeypatch.setattr(intake, "_fetch_ollama_tags", lambda *_a, **_kw: list(installed_tags))

        def fake_pull(model_name, on_progress=None):
            if on_progress:
                on_progress(60, 100, f"Baixando {model_name} (60%)")
            installed_tags.append({"name": model_name, "size": 274_000_000})
            return {"model": model_name, "status": "success"}

        monkeypatch.setattr(intake, "pull_ollama_model", fake_pull)
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, "#/ask", "document.querySelector('#ask-status [data-pull-vector-model]')")
        missing_txt = text(browser, "#ask-status")
        assert f"O modelo {memoria.VECTOR_MODEL} ainda não está no Ollama." in missing_txt
        click(browser, "#ask-status [data-pull-vector-model]")
        browser.wait("document.querySelector('#ask-status [data-index-vectors]')", timeout=30)
        assert "baixado" in text(browser, "#toast")

        # 3) Start vector build -> shows measured remaining time, allows concurrent Ask, stops cleanly, resumes from X of Y
        monkeypatch.setattr(memoria, "EMBED_BATCH", 128)
        monkeypatch.setattr(memoria, "EMBED_WORKERS", 1)
        monkeypatch.setattr(memoria, "_plan_chat", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("off")))
        batch2_entered = threading.Event()
        calls = 0

        def fake_embed(texts, model, dim):
            nonlocal calls
            calls += 1
            if calls == 1:
                time.sleep(0.02)
            elif calls == 2 and not release_batch2.is_set():
                batch2_entered.set()
                release_batch2.wait(timeout=30)
            out = np.ones((len(texts), dim), dtype=np.float32)
            return out / np.linalg.norm(out, axis=1, keepdims=True)

        monkeypatch.setattr(memoria, "ollama_embed", fake_embed)
        click(browser, "#ask-status [data-index-vectors]")
        browser.wait("document.querySelector('#ask-status [data-index-vectors-go]')")
        click(browser, "#ask-status [data-index-vectors-go]")
        assert batch2_entered.wait(timeout=30)
        browser.wait(
            "document.querySelector('#ask-status [data-stop-vectors]') && document.querySelector('#ask-status').textContent.includes('128 de ')",
            timeout=20,
        )
        running_txt = text(browser, "#ask-status")
        assert ("falta ~" in running_txt or "faltam ~" in running_txt)
        assert "Durante a construção, a busca por palavras continua funcionando." in running_txt

        # Ask a question while vectors are actively building
        browser.run("""(() => {
            const box = document.querySelector('#ask-q');
            box.value = 'qual a pessoa mais importante da minha vida hoje';
            document.querySelector('#ask-go').click();
        })()""")
        browser.wait("document.querySelector('#ask-out .answer')?.textContent.includes('Entendi:')", timeout=20)
        assert browser.run("!!document.querySelector('#ask-status [data-stop-vectors]')")

        # Stop mid-way -> wait for server stop event before releasing batch 2 -> incomplete "X de Y trechos" + "Continuar"
        click(browser, "#ask-status [data-stop-vectors]")
        for _ in range(100):
            cur_job = server.JOBS.running()
            if cur_job is None or cur_job["_stop"].is_set():
                break
            time.sleep(0.02)
        release_batch2.set()
        browser.wait("document.querySelector('#ask-status [data-index-vectors-resume]')", timeout=30)
        incomplete_txt = text(browser, "#ask-status")
        assert "Busca por significado incompleta:" in incomplete_txt
        m_inc = re.search(r"Busca por significado incompleta:\s*(\d[\d.]*) de (\d[\d.]*) trechos", incomplete_txt)
        assert m_inc is not None
        done_mid = int(m_inc.group(1).replace(".", ""))
        total_mid = int(m_inc.group(2).replace(".", ""))
        assert 0 < done_mid < total_mid
        assert "Continuar" in incomplete_txt

        # 390 px check on incomplete meaning-search box
        browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
        browser.wait("window.innerWidth === 390")
        assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
        browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
        browser.wait("window.innerWidth === 1280")

        # Click "Continuar" -> finishes remaining passages
        click(browser, "#ask-status [data-index-vectors-resume]")
        browser.wait(
            "document.querySelector('#ask-status').textContent.includes('busca por palavras e por significado') && !document.querySelector('#ask-status').textContent.includes('incompleta')",
            timeout=60,
        )
        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        release_batch2.set()
        for _ in range(100):
            if server.JOBS.any_running() is None:
                break
            time.sleep(0.05)


def test_ask_verdicts_marked_section_english_and_mobile_layout(app, monkeypatch):
    import re

    from contacts import memoria

    browser, _, _ = app
    browser.run("window.__errors = []")
    if not memoria.status()["indexed"]:
        memoria.index(quiet=True)

    def plan_off(*_a, **_kw):
        raise OSError("planner off")

    monkeypatch.setattr(memoria, "_plan_chat", plan_off)
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/ask", "document.querySelector('#ask-q')")

    def ask_q(q: str, extra_wait: str = "true"):
        browser.run(f"""(() => {{
            const out = document.querySelector('#ask-out');
            if (out) out.innerHTML = '';
            const box = document.querySelector('#ask-q');
            box.value = {json.dumps(q)};
            document.querySelector('#ask-go').click();
        }})()""")
        browser.wait(f"document.querySelector('#ask-out .answer') && ({extra_wait})", timeout=30)

    # 1) Count / closeness structural answer: mark Certa, click again to remove, mark Certa again
    q1 = "qual a pessoa mais importante da minha vida hoje"
    ask_q(q1, "document.querySelector('#ask-list li')")
    assert browser.run("!!document.querySelector('[data-ask-verdict=\"ok\"]') && !!document.querySelector('[data-ask-verdict=\"errado\"]')")
    click(browser, '[data-ask-verdict="ok"]')
    browser.wait("document.querySelector('[data-ask-verdict=\"ok\"]')?.classList.contains('on')")
    assert browser.run("document.querySelector('[data-ask-verdict=\"ok\"]').getAttribute('aria-pressed') === 'true'")
    # Clicking active Certa again removes the mark
    click(browser, '[data-ask-verdict="ok"]')
    browser.wait("!document.querySelector('[data-ask-verdict=\"ok\"]')?.classList.contains('on')")
    assert browser.run("!document.querySelector('#ask-marked')")
    # Mark Certa to keep it
    click(browser, '[data-ask-verdict="ok"]')
    browser.wait("document.querySelector('[data-ask-verdict=\"ok\"]')?.classList.contains('on')")

    # 2) People table answer: mark Errada -> opens "O que seria o certo?", save optional correction
    q2 = "lista os emails das 20 pessoas mais próximas"
    ask_q(q2, "document.querySelector('#ask-people table.data')")
    click(browser, '[data-ask-verdict="errado"]')
    browser.wait("document.querySelector('[data-ask-verdict=\"errado\"]')?.classList.contains('on') && document.querySelector('.ask-expected-input')")
    browser.run("""(() => {
        const inp = document.querySelector('.ask-expected-input');
        inp.value = 'Faltou incluir Dra. Helena Exemplo na lista.';
        document.querySelector('.ask-expected-form').requestSubmit();
    })()""")
    browser.wait("document.querySelector('#toast').textContent.includes('Correção guardada')")

    # 3) Cited prose answer: mark Errada with correction, then ask again when model gives a NEW answer,
    #    click Errada -> keeps stored correction and pre-fills `.ask-expected-input`, then switch to Certa!
    reply_state = {"text": "Primeira versão sobre projetos"}

    def cited_chat(model, messages, schema, *_a, **_kw):
        if schema is memoria.PLAN_SCHEMA:
            return {"ferramenta": "busca"}
        handles = re.findall(r"\[(P\d+)\]", messages[-1]["content"])
        h = handles[0] if handles else "P1"
        return {"acao": "responder", "consulta": "", "resposta": f"{reply_state['text']} [{h}].", "citacoes": [h]}

    monkeypatch.setattr(memoria, "_plan_chat", cited_chat)
    monkeypatch.setattr(memoria, "ollama_json", cited_chat)
    q3 = "O que conversamos sobre projetos nas mensagens?"
    ask_q(q3, "document.querySelector('#ask-out .cite')")
    click(browser, '[data-ask-verdict="errado"]')
    browser.wait("document.querySelector('.ask-expected-input')")
    browser.run("""(() => {
        const inp = document.querySelector('.ask-expected-input');
        inp.value = 'Correção preservada na resposta nova.';
        document.querySelector('.ask-expected-form').requestSubmit();
    })()""")
    browser.wait("document.querySelector('#toast').textContent.includes('Correção guardada')")

    # Model changes its answer -> re-ask q3 -> unmarked -> click Errada -> input immediately shows stored correction!
    reply_state["text"] = "Segunda versão diferente sobre projetos"
    ask_q(q3, "document.querySelector('#ask-out .answer')?.textContent.includes('Segunda versão')")
    assert not browser.run("document.querySelector('[data-ask-verdict=\"errado\"]')?.classList.contains('on')")
    click(browser, '[data-ask-verdict="errado"]')
    browser.wait("document.querySelector('[data-ask-verdict=\"errado\"]')?.classList.contains('on') && document.querySelector('.ask-expected-input')")
    assert browser.run("document.querySelector('.ask-expected-input')?.value") == "Correção preservada na resposta nova."

    # Switch q3 to Certa so we have 2 certas and 1 errada
    click(browser, '[data-ask-verdict="ok"]')
    browser.wait("document.querySelector('[data-ask-verdict=\"ok\"]')?.classList.contains('on')")

    # 4) Collapsed "Perguntas marcadas" section lists all 3, offers "Perguntar de novo" and "Tirar" on each row
    assert browser.run("document.querySelector('#ask-marked') && document.querySelector('#ask-marked').open === false")
    assert "2 certas · 1 errada" in text(browser, "#ask-marked summary")
    click(browser, "#ask-marked > summary")
    browser.wait("document.querySelector('#ask-marked').open === true")
    marked_txt = text(browser, "#ask-marked")
    assert q1 in marked_txt and q2 in marked_txt and q3 in marked_txt
    assert "Certo: Faltou incluir Dra. Helena Exemplo na lista." in marked_txt
    assert browser.run("document.querySelectorAll('#ask-marked [data-unmark]').length") == 3

    # Re-ask q2 (which was marked Errada with expected text) -> restores verdict & correction input
    monkeypatch.setattr(memoria, "_plan_chat", plan_off)
    browser.run(f"""(() => {{
        const rows = [...document.querySelectorAll('.ask-marked-row')];
        const row = rows.find(r => r.textContent.includes({json.dumps(q2)}));
        row.querySelector('[data-reask]').click();
    }})()""")
    browser.wait(
        "document.querySelector('#ask-people table.data') && document.querySelector('[data-ask-verdict=\"errado\"]')?.classList.contains('on')",
        timeout=30,
    )
    assert browser.run("document.querySelector('.ask-expected-input')?.value") == "Faltou incluir Dra. Helena Exemplo na lista."

    # 5) 390 px mobile layout with Errada + expected input + open Perguntas marcadas: zero horizontal scroll
    browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    browser.wait("window.innerWidth === 390")
    assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
    browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
    browser.wait("window.innerWidth === 1280")

    # 6) English UI renders all new verdict & marked-questions controls (including "Remove") in English
    click(browser, '.lang-switch [data-lang="en"]')
    browser.wait("document.documentElement.lang === 'en' && document.querySelector('#view h1')?.textContent === 'Ask'")
    try:
        click(browser, "#ask-marked > summary")
        browser.wait("document.querySelector('#ask-marked').open === true")
        en_view = text(browser, "#view")
        assert "This answer is:" in en_view and "Right" in en_view and "Wrong" in en_view
        assert "Marked questions" in en_view and "2 right · 1 wrong" in en_view and "Remove" in en_view
        assert "Esta resposta está:" not in en_view and "Perguntas marcadas" not in en_view and "Tirar" not in en_view
    finally:
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR' && document.querySelector('#view h1')?.textContent === 'Perguntar'")
        browser.wait("fetch('/api/meta').then(r => r.json()).then(j => j.lang === 'pt')")

    # 7) "Tirar" removes a marked question in place (and unmarks the displayed answer if it is the same one)
    click(browser, "#ask-marked > summary")
    browser.wait("document.querySelector('#ask-marked').open === true")
    browser.run(f"""(() => {{
        const rows = [...document.querySelectorAll('.ask-marked-row')];
        const row = rows.find(r => r.textContent.includes({json.dumps(q2)}));
        row.querySelector('[data-unmark]').click();
    }})()""")
    browser.wait("document.querySelectorAll('.ask-marked-row').length === 2")
    assert q2 not in text(browser, "#ask-marked")
    assert "2 certas · 0 erradas" in text(browser, "#ask-marked summary")
    assert not browser.run("document.querySelector('[data-ask-verdict=\"errado\"]')?.classList.contains('on')")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_ask_legacy_vector_model_offers_switch_and_keeps_active_setting(app, monkeypatch):
    import numpy as np
    from contacts import intake, memoria

    browser, _, _ = app
    browser.run("window.__errors = []")
    if not memoria.status()["indexed"]:
        memoria.index(quiet=True)

    old_model = "nomic-embed-text:latest"
    old_space = memoria.make_space(old_model)
    default_space = memoria.make_space()
    used_models: list[str] = []

    def fake_embed(texts, model, dim):
        used_models.append(model)
        out = np.ones((len(texts), dim), dtype=np.float32)
        return out / np.linalg.norm(out, axis=1, keepdims=True)

    monkeypatch.setattr(memoria, "ollama_embed", fake_embed)
    monkeypatch.setattr(
        intake,
        "_fetch_ollama_tags",
        lambda *_a, **_kw: [{"name": old_model, "size": 274_000_000}, {"name": memoria.VECTOR_MODEL, "size": 620_000_000}],
    )

    mem = memoria.connect()
    try:
        mem.execute("DELETE FROM vectors")
        total_p = mem.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
        memoria.build_vectors(mem, old_space, limit=total_p - 1, embedder=fake_embed, quiet=True)
    finally:
        mem.close()

    # 1) Active legacy model with 1 missing passage: "Continuar" completes the legacy model (not the new default!)
    used_models.clear()
    show(browser, "#/", "document.querySelector('#view .page')")
    show(browser, "#/ask", "document.querySelector('#ask-status [data-index-vectors-resume]')")
    status_before = text(browser, "#ask-status")
    assert f"Trocar para {memoria.VECTOR_MODEL}" in status_before
    click(browser, "#ask-status [data-index-vectors-resume]")
    browser.wait("document.querySelector('#ask-status [data-upgrade-vectors]') && !document.querySelector('#ask-status').textContent.includes('Busca por significado incompleta')", timeout=30)
    assert set(used_models) == {old_model}

    # 2) Legacy model is now complete: screen offers switching, explaining full rebuild, time estimate, and keeping current search active
    offer_pt = text(browser, "#ask-status")
    assert old_model in offer_pt and memoria.VECTOR_MODEL in offer_pt
    assert "refazer todos" in offer_pt and "continua" in offer_pt

    # Check English translation & 390 px width of the model-switch offer
    click(browser, '.lang-switch [data-lang="en"]')
    browser.wait("document.documentElement.lang === 'en' && document.querySelector('#ask-status [data-upgrade-vectors]')")
    try:
        offer_en = text(browser, "#ask-status")
        assert f"Switch to {memoria.VECTOR_MODEL}" in offer_en
        assert "rebuild all" in offer_en and "keeps using" in offer_en
    finally:
        click(browser, '.lang-switch [data-lang="pt"]')
        browser.wait("document.documentElement.lang === 'pt-BR' && document.querySelector('#view h1')?.textContent === 'Perguntar'")

    browser.call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    browser.wait("window.innerWidth === 390")
    assert not browser.run("document.documentElement.scrollWidth > window.innerWidth")
    browser.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
    browser.wait("window.innerWidth === 1280")

    # 3) Confirm switch -> rebuilds all passages in default_space and removes the legacy-model upgrade notice
    used_models.clear()
    click(browser, "#ask-status [data-upgrade-vectors]")
    browser.wait("document.querySelector('#ask-status [data-upgrade-vectors-go]')")
    click(browser, "#ask-status [data-upgrade-vectors-go]")
    browser.wait("document.querySelector('#ask-status [data-index]') && !document.querySelector('#ask-status [data-upgrade-vectors]')", timeout=60)
    assert set(used_models) == {memoria.VECTOR_MODEL}
    assert browser.run("fetch('/api/memory/status').then(r => r.json()).then(s => s.vector_space === s.default_vector_space)")
    assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []


def test_ask_draws_before_slow_ollama_and_cancels_job_wait_on_leave(app, monkeypatch):
    """Item 9B & Item 11:
    - Ask draws immediately from local SQLite counts before Ollama answers, then updates when Ollama responds.
    - Leaving #/ask while vector construction runs cancels waitJob polling for the left view, so returning
      does not stack duplicate completion toasts (and finishing while on another screen fires zero Ask toasts).
    """
    import time

    import numpy as np
    from contacts import intake, memoria
    from contacts.web import server

    browser, _, _ = app
    browser.run("window.__errors = []")
    if not memoria.status()["indexed"]:
        memoria.index(quiet=True)

    mem = memoria.connect()
    try:
        mem.execute("DELETE FROM vectors")
        mem.execute("DELETE FROM meta WHERE key = 'vector_space'")
        mem.commit()
    finally:
        mem.close()

    release_ollama = threading.Event()
    ollama_entered = threading.Event()
    release_embed = threading.Event()
    embed_entered = threading.Event()
    try:
        # 1) Slow Ollama probe: Ask screen draws #ask-q and indexed passage counts BEFORE Ollama answers!
        def slow_tags(*_a, **_kw):
            ollama_entered.set()
            release_ollama.wait(timeout=15)
            return []  # vector model not installed -> [data-pull-vector-model] should appear once released

        monkeypatch.setattr(intake, "_fetch_ollama_tags", slow_tags)
        show(browser, "#/", "document.querySelector('#view .page')")
        browser.run("location.hash = '#/ask'")
        browser.wait(
            "!document.querySelector('#view .loading') && document.querySelector('#ask-q') && document.querySelector('#ask-status').textContent.includes('indexado')",
            timeout=3,
        )
        assert not release_ollama.is_set()
        assert ollama_entered.wait(timeout=5)
        release_ollama.set()
        browser.wait("document.querySelector('#ask-status [data-pull-vector-model]')", timeout=10)

        # 2) Start vector construction, leave #/ask and come back multiple times -> completion toast fires ONCE!
        monkeypatch.setattr(
            intake,
            "_fetch_ollama_tags",
            lambda *_a, **_kw: [{"name": memoria.VECTOR_MODEL, "size": 620_000_000}],
        )

        def gated_embed(texts, model, dim):
            if not release_embed.is_set():
                embed_entered.set()
                release_embed.wait(timeout=30)
            out = np.ones((len(texts), dim), dtype=np.float32)
            return out / np.linalg.norm(out, axis=1, keepdims=True)

        monkeypatch.setattr(memoria, "ollama_embed", gated_embed)
        show(browser, "#/", "document.querySelector('#view .page')")
        show(browser, "#/ask", "document.querySelector('#ask-status [data-index-vectors]')")

        browser.run("""(() => {
            window.__readyToasts = 0;
            let toastEl = document.querySelector('#toast');
            if (!toastEl) {
                toastEl = document.createElement('div');
                toastEl.id = 'toast';
                toastEl.setAttribute('role', 'status');
                document.body.append(toastEl);
            }
            if (window.__toastObs) window.__toastObs.disconnect();
            window.__toastObs = new MutationObserver(() => {
                if (toastEl.textContent.includes('Índice de busca pronto')) {
                    window.__readyToasts += 1;
                }
            });
            window.__toastObs.observe(toastEl, { childList: true });
        })()""")

        click(browser, "#ask-status [data-index-vectors]")
        browser.wait("document.querySelector('#ask-status [data-index-vectors-go]')")
        click(browser, "#ask-status [data-index-vectors-go]")
        assert embed_entered.wait(timeout=30)
        browser.wait("document.querySelector('#ask-status [data-stop-vectors]')", timeout=15)

        # Leave and return twice while construction is running:
        show(browser, "#/", "document.querySelector('#view .page h1')")
        show(browser, "#/ask", "document.querySelector('#ask-status [data-stop-vectors]')")
        show(browser, "#/", "document.querySelector('#view .page h1')")
        show(browser, "#/ask", "document.querySelector('#ask-status [data-stop-vectors]')")

        release_embed.set()
        browser.wait(
            "document.querySelector('#ask-status [data-index]') && document.querySelector('#ask-status').textContent.includes('busca por palavras e por significado')",
            timeout=30,
        )
        time.sleep(0.5)
        assert browser.run("window.__readyToasts") == 1
        assert [e for e in browser.run("window.__errors") if "ResizeObserver" not in e] == []
    finally:
        release_ollama.set()
        release_embed.set()
        for _ in range(100):
            if server.JOBS.any_running() is None:
                break
            time.sleep(0.05)
