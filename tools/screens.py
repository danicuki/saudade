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

SCREENS = ("inicio", "novidades", "pessoas", "gaveta", "dossie", "mensagens", "msg-conversa", "msg-busca", "msg-pessoa",
           "mapa", "circulos", "circulo", "listas", "lista", "lacos", "empresas", "revisar", "rev-lote",
           "rev-papeis", "rev-juncoes", "rev-relacoes", "divulgar", "perguntar", "fontes", "prefs")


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
    args = parser.parse_args()
    out = args.out.resolve()
    width = args.width
    only = set(args.screens.split(","))
    prefix = f"{args.lang}-" if args.lang else ""
    out.mkdir(parents=True, exist_ok=True)
    # Before anything imports contacts.paths: preferences and index next to the demo, never data/.
    os.environ["CONTACTS_CONFIG"] = str(out / "config.json")
    os.environ["CONTACTS_MEMORIA_DB"] = str(out / "demo.memoria.db")
    sys.path.insert(0, str(ROOT / "tests"))
    import cdp
    import demo

    if not cdp.chromium():
        raise SystemExit("sem Chromium nesta máquina")
    demo.generate(out / "demo.db", n_people=160, quiet=True)
    from contacts import circles, db, lists, settings
    from contacts.web import server

    # The demo's own preferences say the language (a run before may have left another one).
    settings.save({"interface_language": args.lang or "auto"})
    con = db.connect()
    circles.build(con, name_with_model=False)
    # One list of the owner's, with a few people in and suggestions left to answer.
    made = lists.create(con, "Vôlei e viagens", ["vôlei", "viagem"])
    for item in lists.suggestions(con, made["id"])["items"][:3]:
        lists.set_member(con, made["id"], item["pid"], True)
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
        icq_tid = browser.run("fetch('/api/messages/threads?fonte=icq&size=1').then(r => r.json()).then(j => (j.threads || [])[0]?.id || '')")
        hit_tid = browser.run("fetch('/api/messages/threads?q=disquete&size=1').then(r => r.json()).then(j => (j.threads || [])[0]?.id || '')")
        hashes = {"inicio": "#/", "novidades": "#/novidades", "pessoas": "#/pessoas", "gaveta": f"#/pessoas?p={uid}", "dossie": f"#/p/{uid}",
                  "mensagens": "#/mensagens",
                  "msg-conversa": f"#/mensagens?fonte=icq&conversa={icq_tid}",
                  "msg-busca": f"#/mensagens?q=disquete&conversa={hit_tid}",
                  "msg-pessoa": f"#/mensagens?pessoa={uid}",
                  "mapa": "#/mapa", "circulos": "#/circulos", "circulo": f"#/circulos/{circle}", "lacos": "#/lacos",
                  "listas": "#/listas", "lista": f"#/listas/{made['id']}",
                  "empresas": "#/empresas", "revisar": "#/revisar", "rev-papeis": "#/revisar/papeis",
                  "rev-lote": "#/revisar/duplicatas?modo=lote", "rev-juncoes": "#/revisar/juncoes", "rev-relacoes": "#/revisar/relacoes",
                  "divulgar": "#/divulgar", "perguntar": "#/perguntar",
                  "fontes": "#/fontes", "prefs": "#/preferencias"}
        for name in SCREENS:
            if name not in only:
                continue
            browser.run(f"location.hash = {json.dumps(hashes[name])}")
            browser.wait("!document.querySelector('#view .loading') && document.querySelector('#view .page, #view .empty')")
            if name == "gaveta":   # the side panel over the list
                browser.wait("document.querySelector('#drawer:not([hidden])')?.dataset.loaded")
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
