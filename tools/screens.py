"""Screenshots of every screen of the web interface, on the invented demo database.

    uv run --no-sync python tools/screens.py OUT_DIR [WIDTH] [screen,screen...] [--lang en] [--theme light|dark]

Builds a fresh demo (160 invented people, circles computed) in OUT_DIR, with its own
preferences and search index there too, so the real data/ is never read or written. One PNG
per screen, full page: OUT_DIR/<width>-<screen>.png, or OUT_DIR/<lang>-<width>-<screen>.png
with --lang (the interface language, set in the demo's own preferences). Use it before and
after a change to a screen, at 1280 and at 390 (phone), in Portuguese and in English.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCREENS = ("inicio", "boas-vindas", "boas-vindas-dados", "boas-vindas-montar", "boas-vindas-pronto",
           "novidades", "pessoas", "pessoas-todas", "gaveta", "dossie", "mensagens", "msg-conversa", "msg-busca", "msg-pessoa",
           "mapa", "lugares", "retrospectiva", "retro-ano", "circulos", "circulo", "listas", "lista", "lacos", "empresas", "revisar",
           "rev-lote", "rev-papeis", "rev-juncoes", "rev-relacoes", "divulgar", "perguntar", "fontes", "prefs")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fotos de cada tela, na base de demonstração.",
                                     usage=__doc__.strip().splitlines()[2].strip())
    parser.add_argument("out", type=Path)
    parser.add_argument("width", nargs="?", type=int, default=1280)
    parser.add_argument("screens", nargs="?", default=",".join(SCREENS))
    parser.add_argument("--lang", choices=("pt", "en", "it", "es"), default=None,
                        help="a língua da interface (padrão: a da preferência, português)")
    parser.add_argument("--theme", choices=("light", "dark"), default=None,
                        help="esquema de cores forçado (light ou dark)")
    parser.add_argument("--showcase", action="store_true",
                        help="usa o perfil vitrine (dados de exemplo completos, na língua escolhida)")
    parser.add_argument("--disguised", action="store_true",
                        help="monta e abre uma base disfarçada a partir do formato numérico de uma base sintética")
    args = parser.parse_args()
    out = args.out.resolve()
    width = args.width
    only = set(args.screens.split(","))
    prefix = f"{args.lang}-" if args.lang else ""
    out.mkdir(parents=True, exist_ok=True)
    # Before anything imports contacts.paths: preferences and index next to the demo, never data/.
    os.environ["CONTACTS_CONFIG"] = str(out / "config.json")
    os.environ["CONTACTS_MEMORIA_DB"] = str(out / "demo.memoria.db")
    if args.showcase and not args.disguised:
        os.environ["CONTACTS_ROOT"] = str(out)
        os.environ["CONTACTS_DEMO"] = "1"
    sys.path.insert(0, str(ROOT / "tests"))
    import cdp
    import demo

    if not cdp.chromium():
        raise SystemExit("sem Chromium nesta máquina")
    demo_lang = "en" if ((args.showcase or args.disguised) and args.lang == "en") else "pt"
    if args.disguised:
        from contacts import demo_mode, paths

        syn_home = out / "_disg_home"
        (syn_home / "data").mkdir(parents=True, exist_ok=True)
        paths.activate_root(syn_home, demo=False)
        demo.generate(syn_home / "data" / "contacts.db", n_people=170, quiet=True, lang=demo_lang, showcase=True)
        demo_mode.build_disguised(syn_home, seed=19, in_subprocess=True)
        paths.activate_root(syn_home / "demo", demo=True, real_root=syn_home)
    elif args.showcase:
        demo.generate(out / "demo.db", quiet=True, lang=demo_lang, showcase=True)
    else:
        demo.generate(out / "demo.db", n_people=160, quiet=True)
    from contacts import circles, db, identity, intake, lists, pipeline, settings
    from contacts.web import server

    # Never contact a running local Ollama while taking deterministic demo screenshots.
    pipeline.missing_models = lambda: (_ for _ in ()).throw(SystemExit("offline"))
    intake._fetch_ollama_tags = lambda *_a, **_kw: (_ for _ in ()).throw(ConnectionRefusedError("offline"))

    # The demo's own preferences say the language (a run before may have left another one).
    settings.save({"interface_language": args.lang or "auto"})
    con = db.connect()
    if args.showcase or args.disguised:
        existing_lists = lists.listing(con)
        made = {"id": existing_lists[0]["id"] if existing_lists else 1}
    else:
        circles.build(con, name_with_model=False)
        # One list of the owner's, with a few people in and suggestions left to answer.
        made = lists.create(con, "Vôlei e viagens", ["vôlei", "viagem"])
        for item in lists.suggestions(con, made["id"])["items"][:3]:
            lists.set_member(con, made["id"], item["pid"], True)
        # ... and an imported file of names and addresses: two are known, the others belong to
        # people of the demo under another address, or to nobody.
        known = con.execute(
            "SELECT p.name, MIN(i.value) FROM people p JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " WHERE p.is_me = 0 AND p.kind = 'pessoa' AND p.name LIKE '% %' GROUP BY p.id ORDER BY p.id LIMIT 6").fetchall()
        lines = ["Name,Email"] + [f"{name},{email}" for name, email in known[:2]]
        for n, (name, _) in enumerate(known[2:]):
            words = [w for w in identity.norm_name(name).split() if len(w) > 2]
            local = (".".join(words[:2]), "".join(words[:2]), words[0][0] + words[-1], words[0] + "77")[n]
            lines.append(f"{name if n != 1 else ''},{local}@assinantes.example")
        lines += ["Leitora Nova,leitora.nova@boletim.example", ",contato@boletim.example"]
        lists.import_addresses(con, made["id"], "\n".join(lines))
        # The owner's own addresses in each state the Preferences screen shows: found in his
        # sent mail, found by his name only, and one he said is not his.
        con.executemany("INSERT OR IGNORE INTO me(email, source, n_sent, confirmed) VALUES (?, ?, ?, ?)", [
            ("alex.prado@antigo.example", "sent", 212, None), ("a.prado@escola.example", "name", 9, None),
            ("alex.prado@homonimo.example", "name", 4, 0)])
        con.commit()
    con.close()

    srv = server.make_server(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    browser = cdp.Browser(width, 900)
    try:
        if args.theme:
            browser.call("Emulation.setEmulatedMedia",
                         features=[{"name": "prefers-color-scheme", "value": args.theme}])
        browser.go(f"{base}/?t={srv.key}")
        browser.wait("document.querySelector('#view .page')")
        uid = browser.run("fetch('/api/people?size=1&circle=ranking').then(r => r.json()).then(j => j.rows[0].uid)")
        circle = browser.run("fetch('/api/circles').then(r => r.json()).then(j => (j.circles || [])[0]?.key || '')")
        search_word = "floppy" if demo_lang == "en" else "disquete"
        icq_tid = browser.run("fetch('/api/messages/threads?source=icq&size=1').then(r => r.json()).then(j => (j.threads || [])[0]?.id || '')")
        hit_tid = browser.run(f"fetch('/api/messages/threads?q={search_word}&size=1').then(r => r.json()).then(j => (j.threads || [])[0]?.id || '')")
        person_tid = browser.run(f"fetch('/api/messages/threads?person={uid}&size=1').then(r => r.json()).then(j => (j.threads || [])[0]?.id || '')")
        hashes = {"inicio": "#/",
                  "boas-vindas": "#/welcome?step=1", "boas-vindas-dados": "#/welcome?step=2",
                  "boas-vindas-montar": "#/welcome?step=3", "boas-vindas-pronto": "#/welcome?step=4",
                  "novidades": "#/news", "pessoas": "#/people", "pessoas-todas": "#/people?scope=all",
                  "gaveta": f"#/people?p={uid}", "dossie": f"#/p/{uid}",
                  "mensagens": "#/messages",
                  "msg-conversa": f"#/messages?source=icq&thread={icq_tid}",
                  "msg-busca": f"#/messages?q={search_word}&thread={hit_tid}",
                  "msg-pessoa": f"#/messages?person={uid}&thread={person_tid}",
                  "mapa": "#/map", "lugares": "#/places", "circulos": "#/circles", "circulo": f"#/circles/{circle}", "lacos": "#/ties",
                  # The cover is pinned to the day the demo tells its yearly conversations on.
                  "retrospectiva": f"#/rewind?day={demo.rewind_day()}", "retro-ano": "#/rewind?year=2015",
                  "listas": "#/lists", "lista": f"#/lists/{made['id']}",
                  "empresas": "#/companies", "revisar": "#/review", "rev-papeis": "#/review/roles",
                  "rev-lote": "#/review/duplicates?mode=batch", "rev-juncoes": "#/review/merged", "rev-relacoes": "#/review/relations",
                  "divulgar": "#/outreach", "perguntar": "#/ask",
                  "fontes": "#/sources", "prefs": "#/preferences"}
        for name in SCREENS:
            if name not in only:
                continue
            browser.run(f"location.hash = {json.dumps(hashes[name])}")
            browser.wait("!document.querySelector('#view .loading') && document.querySelector('#view .page, #view .empty')")
            if name == "gaveta":   # the side panel over the list
                browser.wait("document.querySelector('#drawer:not([hidden])')?.dataset.loaded")
            if name == "lugares":
                browser.wait("document.querySelector('#places-svg .pl-land') && document.querySelector('#places-summary')?.dataset.loadedScope")
            if name in ("pessoas", "pessoas-todas"):   # one view for both scopes: wait for the scope asked for
                browser.wait("document.querySelector('#table')?.dataset.loadedScope === '%s'" % ("all" if name == "pessoas-todas" else "known"))
            if name.startswith("boas-vindas"):
                want_step = {"boas-vindas": "1", "boas-vindas-dados": "2", "boas-vindas-montar": "3", "boas-vindas-pronto": "4"}[name]
                browser.wait(f"document.querySelector('.welcome-page')?.dataset.welcomeStep === '{want_step}'")
            if name == "boas-vindas-dados":
                browser.run("document.querySelector('[data-toggle-card=\"whatsapp\"]')?.click()")
                browser.wait("document.querySelector('[data-source-card=\"whatsapp\"].is-open')")
            if name == "boas-vindas-pronto":
                browser.wait("document.querySelector('#intake-ai-card details.how-it-works')")
                browser.run("document.querySelector('#intake-ai-card details.how-it-works').open = true")
            if name in ("retrospectiva", "retro-ano"):   # one view for both: wait for the page asked for
                browser.wait("document.querySelector('#rewind-body')?.dataset.year === '%s'" % ("2015" if name == "retro-ano" else ""))
            if name == "mensagens" or name.startswith("msg-"):
                browser.wait("!document.querySelector('#msg-list-pane .loading, #msg-reader-pane .loading')"
                             " && document.querySelector('#msg-list-pane .msg-thr-list, #msg-list-pane .empty')")
            browser.run("document.querySelectorAll('img[loading=\"lazy\"]').forEach(i => { i.loading = 'eager'; if (!i.complete) { const s = i.getAttribute('src'); if (s) { i.removeAttribute('src'); i.setAttribute('src', s); } } })")
            browser.wait("[...document.images].every(i => i.complete)")
            time.sleep(1.0)   # charts and graphs settle
            overflow = browser.run("document.documentElement.scrollWidth > window.innerWidth")
            browser.screenshot(out / f"{prefix}{width}-{name}.png", full=True)
            print(f"{name}{'  (rolagem horizontal!)' if overflow else ''}")
    finally:
        browser.close()
        srv.shutdown()


if __name__ == "__main__":
    main()
