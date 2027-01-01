"""Text handling: charset recovery, HTML to text, and separating what a person
actually wrote from quoted replies and signatures. Stdlib only."""

from __future__ import annotations

import codecs
import json
import re
import unicodedata
from html.parser import HTMLParser

# Declared charsets lie often in old mail. Treat Latin-1 as its Windows superset
# (as browsers do) and let "ascii" fall through to the UTF-8/cp1252 guess.
_ALIASES = {
    "iso-8859-1": "cp1252",
    "iso8859-1": "cp1252",
    "iso_8859-1": "cp1252",
    "latin-1": "cp1252",
    "latin1": "cp1252",
    "windows-1252": "cp1252",
    "us-ascii": "utf-8",
    "ascii": "utf-8",
    "utf8": "utf-8",
}


# U+FFFD in UTF-8. Inside mail of another encoding it is the mark some exporter left where it
# lost a letter (Google Takeout does), never three letters of that encoding.
_LOST = b"\xef\xbf\xbd"
_WIDE = ("utf", "ucs", "iso-2022", "iso2022", "hz", "gb", "big5", "euc", "shift", "sjis", "cp932", "cp936", "cp949", "cp950")


def plain(text: str | None) -> str:
    """Lowercase and without accents, as FTS5 sees words. Every name and every message read goes
    through here: plain English letters have nothing to drop and take the short way, and the
    accents leave one kind at a time, not letter by letter in Python."""
    text = text or ""
    if not text.isascii():
        text = unicodedata.normalize("NFKD", text)
        for mark in [c for c in set(text) if unicodedata.combining(c)]:
            text = text.replace(mark, "")
    return text.lower()


def smart_decode(data: bytes, charset: str | None = None) -> str:
    """Decode bytes using the declared charset when it works, else guess."""
    if _LOST in data and charset and not charset.strip().strip("\"'").lower().startswith(_WIDE):
        return "\ufffd".join(smart_decode(piece, charset) if piece else "" for piece in data.split(_LOST))
    if charset:
        cs = charset.strip().strip("\"'").lower()
        cs = _ALIASES.get(cs, cs)
        try:
            codecs.lookup(cs)
            return data.decode(cs)
        except (LookupError, UnicodeDecodeError, ValueError):
            pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


# Half of an emoji: a text cut in the middle of one, or a header that spells it wrong. UTF-8, and
# so the database, refuses it.
_HALVES = re.compile("[\ud800-\udfff]+")


def mend_halves(s: str) -> str:
    """`s` with the two halves of an emoji joined, and a half alone replaced by U+FFFD."""
    return _HALVES.sub(lambda m: m[0].encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace"), s)


def _mended(value):
    if isinstance(value, str):
        return mend_halves(value)
    if isinstance(value, list):
        return [_mended(v) for v in value]
    if isinstance(value, dict):
        return {k: _mended(v) for k, v in value.items()}
    return value


def json_lines(path) -> list[dict]:
    """The rows of a .jsonl file (one JSON object per line), [] when there is no such file. A line
    cut by a crash mid-write is left out; only a line feed ends a line, never the other line
    marks a text may carry inside (U+2028)."""
    if not path.is_file():
        return []
    out = []
    for line in path.read_bytes().split(b"\n"):
        try:
            row = json.loads(line.decode("utf-8-sig", "replace"))
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(_mended(row) if b"\\ud" in line.lower() else row)
    return out


_SPACES = re.compile(r"[ \t ​﻿]+")
_BLANKS = re.compile(r"\n{3,}")


def clean_text(s: str) -> str:
    s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    s = "\n".join(_SPACES.sub(" ", line).strip() for line in s.split("\n"))
    return _BLANKS.sub("\n\n", s).strip()


# --- HTML to text -----------------------------------------------------------

_BLOCK = frozenset(
    "p div tr li h1 h2 h3 h4 h5 h6 table ul ol pre hr section article header footer dt dd".split()
)
_SKIP = frozenset(("script", "style", "title"))
_HTML_WS = re.compile(r"\s+")
_TAGS = re.compile(r"<[^>]{0,2000}>")


def _quote(inner: str) -> str:
    lines = [line for line in inner.split("\n") if line.strip()]
    return "\n" + "\n".join("> " + line for line in lines) + "\n"


class _HTMLText(HTMLParser):
    """Collects visible text; <blockquote> content is emitted with "> " prefixes
    so quoted replies can be recognised the same way as in plain-text mail."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[list[str]] = [[]]
        self.skip = 0

    def _close_quote(self) -> None:
        inner = self.stack.pop()  # pop first: the quote belongs to the parent buffer
        self.stack[-1].append(_quote("".join(inner)))

    def _break(self) -> None:
        """Start a new line unless we are already at the start of one."""
        buf = self.stack[-1]
        if buf and not buf[-1].endswith("\n"):
            buf.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
        elif self.skip:
            return
        elif tag == "blockquote":
            self.stack.append([])
        elif tag == "br":
            self.stack[-1].append("\n")
        elif tag in _BLOCK:
            self._break()
        elif tag in ("td", "th"):
            self.stack[-1].append(" ")

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
        elif self.skip:
            return
        elif tag == "blockquote":
            if len(self.stack) > 1:
                self._close_quote()
        elif tag == "p":
            self._break()
            self.stack[-1].append("\n")  # paragraphs are separated by a blank line
        elif tag in _BLOCK:
            self._break()

    def handle_data(self, data):
        if not self.skip:
            self.stack[-1].append(_HTML_WS.sub(" ", data))

    def text(self) -> str:
        while len(self.stack) > 1:  # unclosed blockquotes
            self._close_quote()
        return "".join(self.stack[0])


def html_to_text(html: str) -> str:
    parser = _HTMLText()
    try:
        parser.feed(html)
        parser.close()
        text = clean_text(parser.text())
    except Exception:
        text = ""
    if not text and len(html) > 200:
        # An unclosed <style>/<script> swallows the document; fall back to a blunt strip.
        text = clean_text(_TAGS.sub(" ", html))
    return text


# --- What did the sender actually write? ------------------------------------

# Everything from the first of these to the end is someone else's earlier text: the line a mail
# client writes above a quoted reply, a dashed "Original Message", an Outlook header block. The
# words are each language's (lexicon "mail.*"), read in the archive's languages.
REPLY_HEADER = (
    r"^(?:{mail.quote.attribution}"
    r"|-{2,} ?{mail.quote.separator} ?-{2,}"
    r"|_{10,}\n{mail.outlook.from}:"
    r"|{mail.outlook.from}: [^\n]+\n(?:{mail.outlook.to}: [^\n]+\n){0,3}?{mail.outlook.sent}: "
    r")"
)
_SIGNATURE = re.compile(r"^-- ?$", re.M)
# A mail client's own line under what the person wrote, in the client's language.
FOOTER = r"^{mail.footer}[^\n]*$"


def reply_header(langs: tuple[str, ...] | None = None) -> re.Pattern:
    """Where a quoted reply starts, in these languages (default: the archive's)."""
    from . import lexicon

    return lexicon.compile(REPLY_HEADER, langs if langs is not None else lexicon.langs("archive"), re.M)


def footer(langs: tuple[str, ...] | None = None) -> re.Pattern:
    """A mail client's footer line, in these languages (default: the archive's)."""
    from . import lexicon

    return lexicon.compile(FOOTER, langs if langs is not None else lexicon.langs("archive"), re.M | re.I)


def drop_footers(text: str, langs: tuple[str, ...] | None = None) -> str:
    """The text without a mail client's footer lines ("Sent from Mail for Windows")."""
    return footer(langs).sub("", text or "")


def strip_quotes(text: str, langs: tuple[str, ...] | None = None) -> str:
    """Return only the part of a (cleaned) body the sender newly wrote."""
    if langs is None:
        from . import lexicon

        langs = lexicon.langs("archive")
    m = reply_header(langs).search(text)
    if m:
        text = text[: m.start()]
    text = "\n".join(line for line in text.split("\n") if not line.startswith(">"))
    m = _SIGNATURE.search(text)
    if m:
        text = text[: m.start()]
    text = footer(langs).sub("", text)
    return clean_text(text)
