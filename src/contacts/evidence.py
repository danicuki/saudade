"""Find, in a whole correspondence, the passages that say what the relationship is.

A random sample of a long correspondence almost never contains the one line
that shows two people are siblings or business partners. So before asking a
model anything, every message is scanned for words that tend to carry that
kind of evidence, and the model is shown those passages (with their dates)
next to a general sample. The words only choose what to show; the model still
has to judge who is who ("oi pai" versus "meu pai está doente").
"""

from __future__ import annotations

import re
import unicodedata

from . import classify, markers

# The kinds of evidence, each a list of accent-free, lowercase words and fragments per language
# (lexicon "cues.<kind>"), read in the archive's languages.
CUE_TAGS = ("familia", "socio", "romance", "academico", "prestador", "equipe", "colega_trabalho")
# Sensitive topics that must not surface in outreach drafts (see docs/PERSONAL-MEMORY.md):
# romance/breakup (the romance cues plus lexicon "sensitive.romance"), billing/debt/firing
# ("sensitive.money_hr"), and health/mental-health/grief ("sensitive.health_grief").
SENSITIVE = r"\b({cues.romance})\b|\b({sensitive.romance})\b|\b({sensitive.money_hr})\b|\b({sensitive.health_grief})\b"
WINDOW = 320          # characters kept around the cue
PER_TAG = 14          # passages kept per kind of evidence
GENERAL = 30          # general sample, spread over the years


def plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def cue_patterns(langs: tuple[str, ...] | None = None) -> dict[str, re.Pattern]:
    """{kind of evidence: its cue pattern} in these languages (default: the archive's)."""
    from . import lexicon

    langs = langs if langs is not None else lexicon.langs("archive")
    return {tag: lexicon.compile(rf"\b({{cues.{tag}}})\b", langs) for tag in CUE_TAGS}


def is_sensitive(text: str, langs: tuple[str, ...] | None = None) -> bool:
    """True when `text` touches romance/breakup, billing/debt/firing, or health/grief cues
    that must not be surfaced in outreach drafts (see docs/PERSONAL-MEMORY.md)."""
    from . import lexicon

    langs = langs if langs is not None else lexicon.langs("archive")
    return bool(lexicon.compile(SENSITIVE, langs).search(plain(text or "")))


def _around(text: str, start: int, end: int) -> str:
    a, b = max(0, start - WINDOW), min(len(text), end + WINDOW)
    return ("…" if a else "") + text[a:b].strip() + ("…" if b < len(text) else "")


def _items(con, person_id: int) -> tuple[list[tuple[int, str]], list[str]]:
    """-> (every snippet, longer than usual; the general sample, spread over the years)."""
    items = classify.snippets(con, person_id, snippet_chars=4000)
    general = [text[:500] for text in classify.sample(items, max_snippets=GENERAL)]
    return items, general


def general_sample(con, person_id: int) -> list[str]:
    """The general sample alone, in chronological order, each item as `gather` shows it,
    excluding sensitive passages (romance, money/billing, firing, health/grief). For a
    message to the person: those passages are for judging the relationship, never for
    writing to them."""
    from . import lexicon

    items = classify.snippets(con, person_id, snippet_chars=4000)
    langs = lexicon.langs("archive")
    safe = [(ts, text) for ts, text in items if not is_sensitive(text, langs)]
    return [text[:500] for text in classify.sample(safe, max_snippets=GENERAL)]


def gather(con, person_id: int) -> tuple[str, dict[str, int]]:
    """-> (text for the model, how many passages were found per kind of evidence)."""
    items, general = _items(con, person_id)

    found: dict[str, int] = {}
    chosen: dict[int, str] = {}  # index in items -> passage (so a line is shown once)
    for tag, pattern in cue_patterns().items():
        hits = []
        for index, (_, text) in enumerate(items):
            flat = plain(text)  # same length as text for the scripts in this archive is not guaranteed,
            matches = list(pattern.finditer(flat))  # so cut the window on the flattened copy's positions
            if matches:
                head = markers.stamp(text)  # "[date channel]"
                passage = _around(flat if len(flat) != len(text) else text, matches[0].start(), matches[0].end())
                hits.append((len({m.group(0) for m in matches}), index, head, passage))
        found[tag] = len(hits)
        if len(hits) > PER_TAG:  # spread over time, strongest in each stretch
            size = len(hits) / PER_TAG
            hits = [max(hits[int(b * size): max(int((b + 1) * size), int(b * size) + 1)]) for b in range(PER_TAG)]
        for _, index, head, passage in hits:
            chosen.setdefault(index, passage if passage.startswith("[") else f"{head} {passage}")
    evidence = [chosen[i] for i in sorted(chosen)]
    text = ("AMOSTRA GERAL DA CORRESPONDÊNCIA (em ordem cronológica):\n" + "\n".join(general)
            + "\n\nTRECHOS QUE PODEM INDICAR O TIPO DE RELAÇÃO (em ordem cronológica):\n" + "\n".join(evidence))
    return text, found
