"""Protocol markers: the fixed words the code writes into model prompts and stored text, and
reads back. They are not interface text and never pass through translation (docs/I18N.md):
the snippets a model reads ("[2019-03-04 e-mail] EU: (assunto: Reunião) ..."), the LinkedIn
messages stored with their subject, the passage codes of an answer (P1, P2...). They also
enter the hashes of what the local model produced, so changing one reruns the model for
everyone: keep them as they are.
"""

from __future__ import annotations

import re

ME = "EU"                   # the owner, in snippets, prompts and passage lines
CONTACT = "CONTATO"         # the other person
SUBJECT = "(assunto:"       # a message's subject, before its text
PASSAGE = "P"               # passage codes in an answer: P1, P2...
TRANSCRIBED = "[áudio transcrito]"   # before what was said in a voice message

# "[2019-03-04 e-mail] EU: (assunto: Reunião) " at the start of a snippet (classify.snippets).
SNIPPET_HEAD = re.compile(r"^\[[^\]]*\]\s*(EU|CONTATO):\s*(\(assunto:[^)]*\)\s*)?")
# A passage code as a model writes it in an answer: "P3", "[P3]".
PASSAGE_CODE = re.compile(r"\[?\b(P\d{1,2})\b\]?")


def who(from_me) -> str:
    """The marker of who wrote a line: EU (the owner) or CONTATO."""
    return ME if from_me else CONTACT


def subject(text: str) -> str:
    """'(assunto: <text>)', the subject in front of a message's text."""
    return f"{SUBJECT} {text})"


def passage(n: int) -> str:
    """The code of the n-th passage shown to the model: P1, P2..."""
    return f"{PASSAGE}{n}"


def by_contact(snippet: str) -> bool:
    """A snippet the other person wrote ("[date channel] CONTATO: ...")."""
    return f"] {CONTACT}:" in snippet[:40]


def stamp(snippet: str) -> str:
    """The "[date channel]" a snippet starts with ("" when it has none)."""
    return snippet[: snippet.find("]") + 1]
