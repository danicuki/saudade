"""Tests never read the user's own preferences: every run starts from the defaults
(settings.py), in a config file of its own that no test leaves behind. They never read the
archives or the base of whoever runs the suite: the program's folder is an empty one. And
they never talk to a real Ollama: a test that needs an answer brings its own stand-in."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

_HOME = Path(tempfile.mkdtemp(prefix="contacts-tests-"))
os.environ["CONTACTS_CONFIG"] = str(_HOME / "config.json")   # before any module reads paths
# The program's folder (contacts.paths) is an empty one for the whole run, not the working
# copy: a test that forgets to point one importer at its own files finds nothing there,
# instead of the real `sources/` and `data/` of the person running the suite.
os.environ["CONTACTS_ROOT"] = str(_HOME / "root")
for _name in ("CONTACTS_DB", "CONTACTS_MEMORIA_DB"):
    os.environ.pop(_name, None)
# The interface speaks Portuguese in tests, whatever the machine's language (contacts.i18n);
# a test of another language asks for it (i18n.using, the page's header).
os.environ["CONTACTS_LANG"] = "pt"
# No test reaches the models of whoever runs the suite (contacts.ollama.NO_REAL_ENV): a call
# that no test stood in for fails at once, here as on a machine with no Ollama at all.
os.environ["CONTACTS_NO_REAL_OLLAMA"] = "1"


@pytest.fixture(autouse=True)
def _default_settings(tmp_path, monkeypatch):
    """Each test gets a config path of its own, missing until a test writes it."""
    from contacts import paths, settings

    monkeypatch.setattr(paths, "CONFIG", tmp_path / "config.json")
    settings.reset_cache()
    yield
    settings.reset_cache()
    if "contacts.web.memo" in sys.modules:   # lets go of the test's database file
        sys.modules["contacts.web.memo"].clear()
