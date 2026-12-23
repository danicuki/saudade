"""`contacts web`: the local web interface (see server.py).

The page is the one place where names and content appear, for the owner only:
it runs on 127.0.0.1, loads nothing from outside and sends nothing anywhere,
and answers only whoever opened the address with the key the terminal shows
at start (a new key every start; other accounts on this machine reach
127.0.0.1 too). `--demo` points it at data/demo.db, the invented database made
by tests/demo.py, with preferences of its own (data/demo.config.json), so trying the
Preferences screen there never changes the real ones.
"""

from __future__ import annotations

import os


def register(sub) -> list[str]:
    p = sub.add_parser("web", help="abre a interface local no navegador (só em 127.0.0.1, com a chave mostrada ao iniciar)")
    p.add_argument("--port", type=int, default=8765, help="porta em 127.0.0.1 (padrão: 8765)")
    p.add_argument("--demo", action="store_true", help="usa a base de demonstração inventada (data/demo.db)")
    return ["web"]


def use_database(path) -> None:
    """Point every later db.connect() at `path` (db.py read the location at import time)."""
    from .. import db, paths

    os.environ["CONTACTS_DB"] = str(path)
    paths.DB = db.DB = path


def run(args) -> None:
    if args.cmd != "web":
        return
    if args.demo:
        from ..i18n import t
        from ..paths import DEMO_DB

        if not DEMO_DB.is_file():
            raise SystemExit(t("Base de demonstração não encontrada: rode `uv run python tests/demo.py` antes."))
        use_database(DEMO_DB)
        if not os.environ.get("CONTACTS_CONFIG"):
            from .. import paths

            paths.CONFIG = paths.config_for(DEMO_DB)
    from .server import serve

    serve(args.port)
