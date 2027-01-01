"""No regular expression of the package may hang on a text made to confuse it.

One that read the numbers at the end of a note had two ways to read "#123", so a long list with no
closing bracket was tried in every combination, for hours and with no error to see.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
import signal

import pytest

import contacts

PIECES = ["1", " ", "a", "A", "é", ",", ".", "-", "=", "_", "*", "**", "'", '"', "/", ":", ";", "<", "<a", "&", ">", "> ", "(", "[", "{", "\n", "\n ", "#1", "#12, ", "#123 ",
          "1, ", "a ", "Aa ", "a, ", "a.", "a@", "a.a@", "e ", "e 1", "em ", "de ", "da ", "o a ", "quem ", "quando ", "que ", "eu ", "foi ", "N12, ", "[N12]", "[1] ", "P1 ", "[P1",
          "http://a", "2012-", "2012 a ", "+1 "]
TEXTS = [before + piece * 60 + after for piece in PIECES for before in ("", "(", "[") for after in ("", "!x")]


def _expressions():
    seen = set()
    for info in pkgutil.walk_packages(contacts.__path__, "contacts."):
        if info.name.endswith("__main__"):
            continue
        try:
            module = importlib.import_module(info.name)
        except ImportError:             # an optional part that is not installed here
            continue
        for name, value in vars(module).items():
            values = list(value.values()) if isinstance(value, dict) else list(value) if isinstance(value, (tuple, list)) else [value]
            for v in values:
                for p in v if isinstance(v, (tuple, list)) else (v,):
                    if isinstance(p, re.Pattern) and isinstance(p.pattern, str) and p not in seen:
                        seen.add(p)
                        yield f"{info.name}.{name}", p


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="needs a timer that interrupts a search")
def test_no_expression_hangs_on_a_hostile_text():
    class TooSlow(Exception):
        pass

    def ring(*_):
        raise TooSlow

    slow, tried = {}, 0
    before = signal.signal(signal.SIGALRM, ring)
    try:
        for name, expression in _expressions():
            tried += 1
            for text in TEXTS:
                signal.setitimer(signal.ITIMER_REAL, 2)
                try:
                    expression.search(text)
                except TooSlow:
                    slow[name] = text[:20]
                    break
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
    finally:
        signal.signal(signal.SIGALRM, before)
    assert tried > 300
    assert slow == {}
