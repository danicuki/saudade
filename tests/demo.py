"""Thin wrapper re-exporting `contacts.demo` so `import demo` and `python tests/demo.py` keep working."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import contacts.demo as _demo  # noqa: E402
from contacts.demo import *  # noqa: E402,F401,F403
from contacts.demo import main  # noqa: E402,F401

for _k, _v in vars(_demo).items():
    if _k.startswith("_") and not _k.startswith("__"):
        globals()[_k] = _v

if __name__ == "__main__":
    main()
else:
    sys.modules[__name__] = _demo
