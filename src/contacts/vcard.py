"""Minimal vCard (2.1/3.0/4.0) reader for address-book exports. Stdlib only."""

from __future__ import annotations

import quopri
import re

from .text import smart_decode

_CARD = re.compile(r"^BEGIN:VCARD\s*$(.*?)^END:VCARD\s*$", re.S | re.M | re.I)
_SPLIT = re.compile(r"(?<!\\);")
_ESCAPE = re.compile(r"\\([nN,;\\])")
_LINE_END = re.compile(r"\r\n|\r|\n")   # not splitlines(): a note may hold other line marks (U+2028)
# Bytes that were not UTF-8, and a letter some programs cut in two when they fold a long line.
_STRAY = re.compile("[\udc80-\udcff](?:(?:\r?\n[ \t])?[\udc80-\udcff])*")


def read_text(raw: bytes) -> str:
    """The text of a .vcf file. Most are UTF-8; old address books write UTF-16 (marked as such),
    and Outlook and old phones write accents in Windows-1252."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    text = raw.decode("utf-8-sig", "surrogateescape")
    return _STRAY.sub(lambda m: smart_decode(
        re.sub(r"\r?\n[ \t]", "", m[0]).encode("utf-8", "surrogateescape")), text)


def _unescape(value: str) -> str:
    return _ESCAPE.sub(lambda m: "\n" if m.group(1) in "nN" else m.group(1), value).strip()


def _parts(value: str) -> list[str]:
    return [_unescape(p) for p in _SPLIT.split(value)]


def _types(params: list[str]) -> list[str]:
    out = []
    for p in params:
        key, _, val = p.partition("=")
        if not val:  # vCard 2.1 bare type, e.g. "TEL;CELL"
            out.append(key.lower())
        elif key.upper() == "TYPE":
            out.extend(t.strip().strip('"').lower() for t in val.split(","))
    return [t for t in out if t and t not in ("internet", "pref", "voice")]


def _is_qp(params: list[str]) -> bool:
    return any(p.upper() in ("ENCODING=QUOTED-PRINTABLE", "QUOTED-PRINTABLE") for p in params)


def _charset(params: list[str]) -> str | None:
    return next((p[8:] for p in params if p.upper().startswith("CHARSET=")), None)


def _logical_lines(text: str) -> list[str]:
    """Physical lines -> logical lines, in one pass. A line starting with a space or tab
    continues the previous one (RFC folding). A line ending in '=' continues on the next
    only inside a QUOTED-PRINTABLE property (vCard 2.1 soft break): a base64 PHOTO ends in
    '=' padding too, and joining after it would swallow END:VCARD and fuse two cards."""
    out: list[str] = []
    parts: list[str] = []  # the physical pieces of the logical line being built (a photo has hundreds)
    qp = None  # whether its property is quoted-printable, once its header (up to ':') is complete
    soft = False  # the piece before ended in a quoted-printable soft break
    for line in _LINE_END.split(text):
        if parts and soft:
            parts[-1] = parts[-1][:-1]
            parts.append(line)
        elif parts and line[:1] in (" ", "\t"):
            parts.append(line[1:])
        else:
            if parts:
                out.append("".join(parts))
            parts, qp = [line], None
        if qp is None and ":" in line:
            _name, *params = "".join(parts).split(":", 1)[0].split(";")
            qp = _is_qp(params)
        soft = bool(qp) and parts[-1].endswith("=")
    if parts:
        out.append("".join(parts))
    return out


def parse_vcards(text: str) -> list[dict]:
    text = "\n".join(_logical_lines(text))
    cards = []
    for block in _CARD.findall(text):
        card = {
            "name": "", "given": "", "family": "", "nickname": "", "org": "", "title": "",
            "note": "", "birthday": "", "categories": [], "phones": [], "emails": [],
            "places": [], "urls": [],
        }
        labels: dict[str, str] = {}
        pending: list[tuple[str, dict]] = []  # entries waiting for their itemN label
        for line in block.split("\n"):
            head, sep, value = line.partition(":")
            if not sep:
                continue
            name, *params = head.split(";")
            group, _, name = name.rpartition(".")
            name = name.upper()
            if _is_qp(params):
                value = smart_decode(quopri.decodestring(value.encode()), _charset(params))
            if name == "FN":
                card["name"] = _unescape(value)
            elif name == "N":
                parts = _parts(value) + ["", ""]
                card["family"], card["given"] = parts[0], parts[1]
            elif name == "NICKNAME":
                card["nickname"] = _unescape(value)
            elif name == "ORG":
                card["org"] = " / ".join(p for p in _parts(value) if p)
            elif name == "TITLE":
                card["title"] = _unescape(value)
            elif name == "NOTE":
                card["note"] = _unescape(value)
            elif name == "BDAY":
                card["birthday"] = value.strip()
            elif name == "CATEGORIES":
                card["categories"] = [c for c in (_unescape(c) for c in value.split(",")) if c]
            elif name == "URL":
                card["urls"].append(_unescape(value))
            elif name == "X-ABLABEL":
                labels[group] = re.sub(r"^_\$!<(.*)>!\$_$", r"\1", _unescape(value))
            elif name in ("TEL", "EMAIL"):
                entry = {"value": _unescape(value), "types": _types(params)}
                card["phones" if name == "TEL" else "emails"].append(entry)
                pending.append((group, entry))
            elif name == "ADR":
                parts = _parts(value) + [""] * 7
                place = {"city": parts[3], "region": parts[4], "country": parts[6], "types": _types(params)}
                if place["city"] or place["country"]:
                    card["places"].append(place)
        for group, entry in pending:
            if group in labels:
                entry["types"].append(labels[group].lower())
        if not card["name"]:
            card["name"] = " ".join(p for p in (card["given"], card["family"]) if p)
        cards.append(card)
    return cards
