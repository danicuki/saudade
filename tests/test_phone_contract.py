"""The iPhone app reads the answers of the web server: a change here that takes a field away, or
changes its type, fails this test instead of breaking the app in somebody's hand.

`ios/Contract/reads.json` says which fields the app reads (its own code writes that list), and
tools/ios_fixtures.py asks a real server over an invented demo base each question the app asks. It
runs as a program of its own, so the demo never touches the base of the other tests.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ios_fixtures  # noqa: E402


def test_the_server_still_answers_what_the_iphone_app_reads():
    run = subprocess.run([sys.executable, str(ROOT / "tools" / "ios_fixtures.py"), "--check"],
                         capture_output=True, text=True, timeout=600)
    assert run.returncode == 0, f"the iPhone app would miss:\n{run.stdout}\n{run.stderr[-2000:]}"


def test_the_kept_answers_have_what_the_app_reads():
    """The files the app shows without a computer agree with the list (they were made from it)."""
    reads = json.loads(ios_fixtures.READS.read_text(encoding="utf-8"))
    for name, fields in reads.items():
        kept = json.loads((ios_fixtures.CONTRACT / f"{name}.json").read_text(encoding="utf-8"))
        answers = [call["answer"] for call in kept["calls"]]
        lost = [line for line in ios_fixtures.problems(name, answers, fields) if "never appears" not in line]
        assert lost == [], "run: python tools/ios_fixtures.py"


def test_a_line_of_the_map_of_closeness_has_its_parts_in_order():
    """The app reads these by their place: uid, name, today, peak, year of the peak, role, topics."""
    kept = json.loads((ios_fixtures.CONTRACT / "closeness_map.json").read_text(encoding="utf-8"))
    for uid, name, today, peak, year, role, *_topics in kept["calls"][0]["answer"]["points"]:
        assert uid.startswith("p") and isinstance(name, str) and 0 <= today <= 100 and 0 <= peak <= 100
        assert year.isdigit() and (role is None or role.isalpha())


def test_a_lost_a_null_and_a_changed_field_are_told():
    reads = {"rows": "list", "rows[]": "object", "rows[].name": "string", "rows[].today": "number?", "years{}": "number", "why": "text?"}
    good = {"rows": [{"name": "Ana", "today": None}, {"name": "Rui", "today": 2.5}], "years": {"2020": 3}, "why": {"k": "x", "a": {}}}
    assert ios_fixtures.problems("x", [good], reads) == []
    for change, said in (({"rows": [{"today": 1}]}, "rows[].name is missing"), ({"rows": [{"name": None, "today": 1}]}, "rows[].name is null"),
                         ({"rows": [{"name": 3, "today": 1}]}, "rows[].name should be string"), ({"rows": [{"name": "Ana"}]}, "rows[].today never appears"),
                         ({"years": {"2020": "3"}}, "years{} should be number"), ({"why": 3}, "why should be text")):
        assert any(said in line for line in ios_fixtures.problems("x", [{**good, **change}], reads)), said


def test_the_kept_answers_hold_only_what_is_read():
    answer = {"rows": [{"name": "Ana", "secret": 1}], "undo": [{"any": {"thing": 1}}], "years": {"2020": {"n": 1, "m": 2}}, "left": 1}
    reads = {"rows": "list", "rows[]": "object", "rows[].name": "string", "undo": "list", "undo[]": "any", "years": "dictionary", "years{}": "object", "years{}.n": "number"}
    assert ios_fixtures.keep(answer, reads) == {"rows": [{"name": "Ana"}], "undo": [{"any": {"thing": 1}}], "years": {"2020": {"n": 1}}}
