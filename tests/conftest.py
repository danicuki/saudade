"""Tests never read the user's own preferences: every run starts from the defaults
(settings.py), in a config file of its own that no test leaves behind."""

import os
import tempfile
from pathlib import Path

import pytest

_HOME = Path(tempfile.mkdtemp(prefix="contacts-tests-"))
os.environ["CONTACTS_CONFIG"] = str(_HOME / "config.json")   # before any module reads paths
# The interface speaks Portuguese in tests, whatever the machine's language (contacts.i18n);
# a test of another language asks for it (i18n.using, the page's header).
os.environ["CONTACTS_LANG"] = "pt"


@pytest.fixture(autouse=True)
def _default_settings(tmp_path, monkeypatch):
    """Each test gets a config path of its own, missing until a test writes it."""
    from contacts import paths, settings

    monkeypatch.setattr(paths, "CONFIG", tmp_path / "config.json")
    settings.reset_cache()
    yield
    settings.reset_cache()
