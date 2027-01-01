"""identity.py: the helpers every name and message goes through. All data is invented."""

import re
import sys
import unicodedata

from contacts import evidence, gender, identity, places


def slow_plain(text: str) -> str:
    """The rule as first written, one character at a time."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def slow_norm_name(name: str) -> str:
    return " ".join(re.findall(r"[a-z]+", slow_plain(name)))


def test_the_quick_way_to_drop_accents_gives_the_same_text_for_every_character():
    letters = [chr(code) for code in range(sys.maxunicode + 1)]
    for start in range(0, len(letters), 97):
        text = "aB".join(letters[start:start + 97])
        assert identity.plain(text) == slow_plain(text)
        assert identity.norm_name(text) == slow_norm_name(text)


def test_the_quick_way_gives_the_same_names():
    for name in ("", "Ana", "ANA  DE-SOUZA", "  José d'Ávila Jr. ", "İpek Şahin", "Zoe\u0308 Ren\u00e9e", "ﬁlipa ①",
                 "Ωmega K", "K", "ana\x00b\x1fc", "Łucja Ørsted", "\ud800 x", "名前 Ana", "e\u0301\u0323o"):
        assert identity.plain(name) == slow_plain(name)
        assert identity.norm_name(name) == slow_norm_name(name)
    assert evidence.plain is identity.plain
    assert gender._plain("Weiß É") == "weiss e"
    assert places._norm_token("São  Tomé-Açú 2") == "sao tome acu 2"
