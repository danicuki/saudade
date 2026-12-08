"""Where things live. Everything private sits under data/, which is gitignored."""

import os
from pathlib import Path

ROOT = Path(os.environ.get("CONTACTS_ROOT") or Path(__file__).resolve().parents[2])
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
