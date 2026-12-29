"""Where things live. Everything private sits under data/, which is gitignored."""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CONTACTS_ROOT") or Path(__file__).resolve().parents[2])
REAL_ROOT = Path(os.environ.get("CONTACTS_REAL_ROOT") or ROOT)
DEMO_MODE = os.environ.get("CONTACTS_DEMO") == "1"
DEMO_DIR = REAL_ROOT / "demo"
DATA = ROOT / "data"
SOURCES = ROOT / "sources"
TAKEOUT = DATA / "takeout"
MBOX = TAKEOUT / "all-mail.mbox"
# CONTACTS_DB points everything at another database (the synthetic demo, tests).
DB = Path(os.environ.get("CONTACTS_DB") or DATA / "contacts.db")
DEMO_DB = DATA / "demo.db"


def config_for(db_path: Path | str) -> Path:
    """Preferences next to `db_path`: config.json for contacts.db, '<stem>.config.json'
    for any other (the demo, a scratch base), like memoria.path()."""
    base = Path(db_path)
    return base.with_name("config.json" if base.name == "contacts.db" else f"{base.stem}.config.json")


# CONTACTS_CONFIG points the preferences elsewhere (tests, the demo); when unset and
# CONTACTS_DB points to another database, preferences go beside that database, never data/config.json.
CONFIG = Path(os.environ.get("CONTACTS_CONFIG") or config_for(DB))


# Places a person may point somewhere else by an environment variable (CONTACTS_<name>).
OWN_BASE_NAMES = ("DB", "CONFIG", "MEMORIA_DB")


def activate_root(new_root: Path | str, *, demo: bool = False, real_root: Path | str | None = None) -> Path:
    """Point `paths` (and any already-imported modules that copied path constants) at `new_root`."""
    global ROOT, REAL_ROOT, DEMO_MODE, DEMO_DIR, DATA, SOURCES, TAKEOUT, MBOX, DB, DEMO_DB, CONFIG

    resolved = Path(new_root).expanduser().resolve()
    real_resolved = Path(real_root).expanduser().resolve() if real_root is not None else (
        REAL_ROOT.resolve() if demo else resolved
    )
    ROOT = resolved
    REAL_ROOT = real_resolved
    DEMO_MODE = bool(demo)
    DEMO_DIR = real_resolved / "demo"
    DATA = ROOT / "data"
    SOURCES = ROOT / "sources"
    TAKEOUT = DATA / "takeout"
    MBOX = TAKEOUT / "all-mail.mbox"
    DB = DATA / "contacts.db"
    DEMO_DB = DATA / "demo.db"
    CONFIG = DATA / "config.json"

    os.environ["CONTACTS_ROOT"] = str(ROOT)
    for name in OWN_BASE_NAMES:
        # A base the person keeps somewhere of their choice is remembered while the examples are
        # open, so that going back returns there and not to the default place.
        chosen = os.environ.pop(f"CONTACTS_{name}", None)
        if demo and chosen and not os.environ.get(f"CONTACTS_REAL_{name}"):
            os.environ[f"CONTACTS_REAL_{name}"] = chosen
        if not demo:
            os.environ.pop(f"CONTACTS_REAL_{name}", None)
    if DEMO_MODE:
        os.environ["CONTACTS_DEMO"] = "1"
        os.environ["CONTACTS_REAL_ROOT"] = str(REAL_ROOT)
    else:
        os.environ.pop("CONTACTS_DEMO", None)
        os.environ.pop("CONTACTS_REAL_ROOT", None)

    for mod_name, attrs in (
        ("contacts.db", {"DATA": DATA, "DB": DB, "SOURCES": SOURCES}),
        ("contacts.classify", {"DATA": DATA}),
        ("contacts.deliverability", {"MBOX": MBOX}),
        ("contacts.owner", {"DATA": DATA, "SOURCES": SOURCES}),
        ("contacts.sources", {"SOURCES": SOURCES}),
        ("contacts.sources_facebook", {"SOURCES": SOURCES}),
        ("contacts.sources_icq", {"SOURCES": SOURCES}),
        # Its default moves too: the module reads `paths.SOURCES` while its own copy is the default.
        ("contacts.sources_instagram", {"SOURCES": SOURCES, "_DEFAULT_SOURCES": SOURCES}),
        ("contacts.sources_twitter", {"SOURCES": SOURCES}),
    ):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            for attr, val in attrs.items():
                if hasattr(mod, attr):
                    setattr(mod, attr, val)

    settings_mod = sys.modules.get("contacts.settings")
    if settings_mod is not None and hasattr(settings_mod, "_PATH_CACHE"):
        settings_mod._PATH_CACHE.clear()

    return ROOT
