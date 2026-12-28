"""`contacts web`: the local web interface (see server.py).

The page is the one place where names and content appear, for the owner only:
it runs on 127.0.0.1, loads nothing from outside and sends nothing anywhere,
and answers only whoever opened the address with the key the terminal shows
at start (one key per base; other accounts on this machine reach 127.0.0.1 too).
`--demo` serves `<root>/demo/`, building the showcase sample database automatically
when none is built yet, with its own preferences and its own access key.
"""

from __future__ import annotations

import os
from pathlib import Path


def register(sub) -> list[str]:
    p = sub.add_parser("web", help="abre a interface local no navegador (só em 127.0.0.1, com a chave mostrada ao iniciar)")
    p.add_argument("--port", type=int, default=8765, help="porta em 127.0.0.1 (padrão: 8765)")
    p.add_argument("--demo", action="store_true", help="abre os dados de exemplo, numa pasta à parte (montados na primeira vez)")
    return ["web"]


def use_database(path) -> None:
    """Point every later db.connect() at `path` (db.py read the location at import time)."""
    from .. import db, paths

    os.environ["CONTACTS_DB"] = str(path)
    paths.DB = db.DB = Path(path)


def enter_demo(real_root: Path | None = None) -> Path:
    """Ensure `<real_root>/demo/` has a built demonstration base and activate it."""
    from .. import demo_mode, i18n, paths
    from ..i18n import t

    base = Path(real_root).resolve() if real_root is not None else Path(paths.REAL_ROOT).resolve()
    demo_dir = demo_mode.demo_folder(base)
    if not (demo_dir / "data" / "contacts.db").is_file():
        lang = "en" if i18n.current() == "en" else "pt"
        print(t("Montando dados de exemplo em {path}…", path=demo_dir), flush=True)
        demo_mode.build_sample(base, lang=lang)
    return paths.activate_root(demo_dir, demo=True, real_root=base)


def run(args) -> None:
    if args.cmd != "web":
        return
    if args.demo:
        enter_demo()
    from .server import serve

    serve(args.port)
