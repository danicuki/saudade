"""Every sentence of the iPhone app exists in both languages.

Xcode finds the sentences when it builds, and only on a Mac. This test reads the Swift files itself,
so a sentence without its Portuguese fails here, on any machine. In a key, `%lld` stands for a whole
number and `%@` for a text; which of them it is, is checked by the build (.github/workflows/ios.yml).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import ios_fixtures  # noqa: E402

APP = ROOT / "ios" / "App"
# The calls whose first argument is a sentence to translate, and how many of their arguments are.
CALLS = {name: 1 for name in (
    "Text", "Label", "Button", "Section", "Toggle", "Picker", "TextField", "Menu", "DisclosureGroup", "LabeledContent", "ContentUnavailableView",
    "navigationTitle", "accessibilityLabel", "accessibilityHint", "alert", "confirmationDialog", "value", "String")} | {"waitingRow": 2, "step": 2, "year": 1, "mark": 1, "SmallNote": 1, "row": 1, "part": 1, "PeoplePicker": 1, "ListForm": 1, "TwoAnswers": 2, "others": 3, "section": 1, "end": 1, "languagePicker": 3}
CALL = re.compile(r"\b(" + "|".join(CALLS) + r")\(")


def _string(source: str, at: int) -> tuple[str, int]:
    """The literal that opens at `at`, with each interpolation as "%", and where it ends."""
    out, at = [], at + 1
    while source[at] != '"':
        if source.startswith("\\(", at):
            at, depth = at + 2, 1
            while depth:
                if source[at] == '"':
                    _, at = _string(source, at)
                    continue
                depth += {"(": 1, ")": -1}.get(source[at], 0)
                at += 1
            out.append("%")
        elif source[at] == "\\":
            out.append({"n": "\n"}.get(source[at + 1], source[at + 1]))
            at += 2
        else:
            out.append(source[at])
            at += 1
    return "".join(out), at + 1


def sentences(source: str) -> set[str]:
    """The sentences to translate of one Swift file."""
    source = re.sub(r"^\s*//.*$", "", source, flags=re.M)
    found = set()
    for call in CALL.finditer(source):
        name, at, depth, argument, start = call[1], call.end(), 0, 1, call.end()
        while depth >= 0 and argument <= CALLS[name]:
            if source[at] == '"':
                before = source[start:at].strip()
                text, at = _string(source, at)
                # A code it is compared with, or words shown as they are, are not sentences.
                fits = before.startswith("localized:") if name == "String" else not before.startswith("verbatim:")
                if depth == 0 and fits and not before.endswith(("==", "!=")) and re.search(r"[^\W\d_]", text):
                    found.add(text)
                continue
            if source[at] == "," and depth == 0:
                argument, start = argument + 1, at + 1
            depth += {"(": 1, "{": 1, "[": 1, ")": -1, "}": -1, "]": -1}.get(source[at], 0)
            at += 1
    return found


def _plain(key: str) -> str:
    return re.sub(r"%(?:\d+\$)?(?:lld|@)", "%", key).replace("%%", "%")


def _values(entry: dict, lang: str) -> list[str]:
    said = entry.get("localizations", {}).get(lang, {})
    if "stringUnit" in said:
        return [said["stringUnit"]["value"]]
    plural = said.get("variations", {}).get("plural", {})
    return [plural[form]["stringUnit"]["value"] for form in ("one", "other")] if {"one", "other"} <= plural.keys() else []


def test_every_sentence_of_the_iphone_app_is_in_both_languages():
    catalog = json.loads((APP / "Localizable.xcstrings").read_text(encoding="utf-8"))
    assert catalog["sourceLanguage"] == "en"
    kept = {_plain(key): entry for key, entry in catalog["strings"].items()}
    used = set().union(*(sentences(file.read_text(encoding="utf-8")) for file in APP.rglob("*.swift")))
    assert sorted(used - kept.keys()) == [], "add them to ios/App/Localizable.xcstrings"
    assert sorted(kept.keys() - used) == [], "nothing says these any more"
    assert [key for key, entry in kept.items() if not _values(entry, "pt")] == [], "no Portuguese"


def test_a_translation_keeps_the_values_and_a_plural_both_forms():
    catalog = json.loads((APP / "Localizable.xcstrings").read_text(encoding="utf-8"))
    def marks(text: str) -> list[str]:
        return sorted(re.sub(r"\d+\$", "", mark) for mark in re.findall(r"%(?:\d+\$)?(?:lld|@)", text))
    for key, entry in catalog["strings"].items():
        for lang in ("en", "pt"):
            for value in _values(entry, lang):
                assert value and set(marks(value)) <= set(marks(key)), key
            if "variations" in entry.get("localizations", {}).get("pt", {}):
                assert len(_values(entry, lang)) == 2, key


def test_the_permissions_are_explained_in_both_languages():
    strings = json.loads((APP / "InfoPlist.xcstrings").read_text(encoding="utf-8"))["strings"]
    for key in ("NSCameraUsageDescription", "NSFaceIDUsageDescription", "NSLocalNetworkUsageDescription"):
        assert _values(strings[key], "en") and _values(strings[key], "pt"), key


def test_the_reader_of_swift_files_finds_sentences_and_only_them():
    source = '''
        // Text("a comment")
        Text("Hello \\(name(of: "x")), \\(n) left") + Text(verbatim: "as is")
        Button(kind == "ok" ? "Yes" : "No", systemImage: "checkmark") { say(String(localized: "Done “\\(x)”")) }
        Picker("Role", selection: $role) { Text("Any").tag("") }
        String(decoding: bytes, as: UTF8.self)
        waitingRow("\\(n) people", "See them", "person")
    '''
    assert sentences(source) == {"Hello %, % left", "Yes", "No", "Done “%”", "Role", "Any", "% people", "See them"}


def test_the_examples_answer_the_questions_the_app_offers():
    """The suggestions of Ask are recorded in both languages, word for word."""
    strings = json.loads((APP / "Localizable.xcstrings").read_text())["strings"]
    offered = [*ios_fixtures.QUESTIONS, ios_fixtures.ABOUT_ONE[0], ios_fixtures.ABOUT_ONE[2]]
    assert [(en, strings[en]["localizations"]["pt"]["stringUnit"]["value"]) for en, _ in offered] == offered
