"""The suite runs in a folder of its own: no test can read the archives, the base or the
preferences of whoever runs it, even one that forgets to point a module at its own files."""

import importlib
import pkgutil
from pathlib import Path

import contacts

REPO = Path(__file__).resolve().parents[1]
PLACES = ("ROOT", "DATA", "SOURCES", "DB", "CONFIG", "MEMORIA_DB", "MBOX", "TAKEOUT", "BACKUPS")


def _inside_repo(value) -> bool:
    try:
        path = Path(value).resolve()
    except TypeError:
        return False
    return path == REPO or REPO in path.parents


def test_no_module_points_at_the_working_copy_for_archives_or_data():
    """Every module-level place (`SOURCES`, `DB`, ...) is outside the repository, where the
    real `sources/` and `data/` of a person live."""
    seen, wrong = 0, []
    for info in pkgutil.walk_packages(contacts.__path__, "contacts."):
        if info.name.endswith(("__main__", ".desktop_main")):
            continue
        module = importlib.import_module(info.name)
        for name in PLACES + tuple(f"_{n}_AT_IMPORT" for n in PLACES) + ("_DEFAULT_SOURCES",):
            value = getattr(module, name, None)
            if isinstance(value, (str, Path)):
                seen += 1
                if _inside_repo(value):
                    wrong.append(f"{info.name}.{name}")
    assert seen > 10 and wrong == []
