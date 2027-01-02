"""Gmail Takeout mbox: find message boundaries and parse one message into a
plain dict. Stdlib only, and tolerant of decades of malformed mail."""

from __future__ import annotations

import email
import re
from datetime import datetime, timezone
from email.header import decode_header
from email.utils import getaddresses, parsedate_to_datetime

from .text import clean_text, html_to_text, mend_halves, smart_decode, strip_quotes

MAX_PART_BYTES = 2_000_000  # per text part, before decoding
MAX_BODY_CHARS = 200_000

# Takeout separators look like: "From 1638457295838578593@xxx Thu Dec 02 15:01:35 +0000 2021"
GMAIL_FROM = re.compile(rb"From (\d+)@xxx ([^\r\n]*)")
_FOLD = re.compile(r"\r?\n[ \t]*")
_CUT_LETTER = re.compile(rb"[\xc2-\xf4][\x80-\xbf]*\Z")
_MSGID = re.compile(r"<([^<>\s]+)>")
MIN_TS = int(datetime(1990, 1, 1, tzinfo=timezone.utc).timestamp())
MAX_TS = int(datetime(2100, 1, 1, tzinfo=timezone.utc).timestamp())


def scan_boundaries(buf) -> tuple[list[int], int]:
    """Offsets where messages start, plus how many "From " lines were ignored
    because they do not look like Gmail separators."""
    offsets: list[int] = []
    ignored = 0
    if GMAIL_FROM.match(buf, 0):
        offsets.append(0)
    pos = 0
    find = buf.find
    while (pos := find(b"\nFrom ", pos)) >= 0:
        pos += 1
        if GMAIL_FROM.match(buf, pos):
            offsets.append(pos)
        else:
            ignored += 1
    return offsets, ignored


# --- headers ----------------------------------------------------------------


def header_text(value: str) -> str:
    """Raw header value -> unfolded unicode (RFC 2047 words still encoded).

    The parser keeps non-ASCII header bytes as surrogate escapes; recover the
    bytes and guess the charset, since 1990s mail rarely declared one."""
    raw = value.encode("utf-8", "surrogateescape")
    return _FOLD.sub(" ", smart_decode(raw)).strip()


def decode_words(s: str) -> str:
    """Decode RFC 2047 encoded words ("=?utf-8?q?...?=")."""
    if "=?" not in s:
        return s
    try:
        parts = decode_header(s)
    except Exception:
        return s
    out = []
    for data, charset in parts:
        if isinstance(data, str):
            out.append(data)
        elif charset is None:
            out.append(data.decode("raw-unicode-escape", "replace"))
        else:
            out.append(smart_decode(data, charset))
    return mend_halves("".join(out))


def _clean_name(name: str, addr: str) -> str:
    name = " ".join(name.replace("\x00", "").split()).strip("\"' ")
    if name.lower() == addr or "@" in name and name.lower().strip("<>") == addr:
        return ""
    return name[:200]


def parse_addresses(values: list[str]) -> list[tuple[str, str]]:
    """Header values -> [(display name, lowercased address)], deduplicated."""
    raws = [header_text(v) for v in values]
    try:
        pairs = getaddresses(raws, strict=False)
    except TypeError:  # Python without the `strict` parameter
        pairs = getaddresses(raws)
    seen: dict[str, str] = {}
    for name, addr in pairs:
        addr = addr.strip().strip("<>'\"").lower()
        if addr.count("@") != 1 or " " in addr or len(addr) > 254:
            continue
        local, domain = addr.split("@")
        if not local or "." not in domain:
            continue
        name = _clean_name(decode_words(name), addr)
        if addr not in seen or (name and not seen[addr]):
            seen[addr] = name
    return [(name, addr) for addr, name in seen.items()]


def parse_date(value: str | None) -> tuple[int | None, int | None]:
    """Date header -> (UTC epoch, sender's UTC offset in minutes)."""
    if not value:
        return None, None
    try:
        dt = parsedate_to_datetime(header_text(value))
        if dt.tzinfo is None:
            return int(dt.replace(tzinfo=timezone.utc).timestamp()), None
        return int(dt.timestamp()), int(dt.utcoffset().total_seconds() // 60)
    except Exception:
        return None, None


def _from_line_ts(raw: bytes) -> int | None:
    try:
        dt = datetime.strptime(raw.decode("ascii").strip(), "%a %b %d %H:%M:%S %z %Y")
        return int(dt.timestamp())
    except Exception:
        return None


# --- body -------------------------------------------------------------------


def _part_text(part) -> str:
    try:
        data = part.get_payload(decode=True)
    except Exception:
        return ""
    if not data:
        return ""
    try:
        charset = part.get_content_charset()
    except Exception:
        charset = None
    if len(data) > MAX_PART_BYTES:
        data = data[:MAX_PART_BYTES]
        if (charset or "utf-8") in ("utf-8", "utf8", "us-ascii"):   # never end in half a letter: none would decode
            data = data[:-3] + _CUT_LETTER.sub(b"", data[-3:])
    return mend_halves(smart_decode(data, charset))


def _part_size(part) -> int:
    payload = part.get_payload()
    if not isinstance(payload, str):
        return 0
    cte = str(part.get("Content-Transfer-Encoding") or "").strip().lower()
    return len(payload) * 3 // 4 if cte == "base64" else len(payload)


def extract_body(msg) -> tuple[str, str, list[tuple[str, str, int]]]:
    """-> (clean body text, 'plain'|'html'|'none', [(filename, content type, size)])."""
    plain = html = None
    attachments: list[tuple[str, str, int]] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        try:
            filename = part.get_filename()
        except Exception:
            filename = None
        disposition = str(part.get("Content-Disposition") or "").lower()
        if filename or "attachment" in disposition or not ctype.startswith("text/"):
            name = decode_words(header_text(str(filename))) if filename else ""
            attachments.append((name[:300], ctype, _part_size(part)))
        elif ctype == "text/plain" and plain is None:
            plain = _part_text(part)
        elif ctype == "text/html" and html is None:
            html = _part_text(part)
    if plain and plain.strip():
        return clean_text(plain)[:MAX_BODY_CHARS], "plain", attachments
    if html and html.strip():
        return html_to_text(html)[:MAX_BODY_CHARS], "html", attachments
    return "", "none", attachments


# --- one message ------------------------------------------------------------

ROLES = (("from", "from"), ("to", "to"), ("cc", "cc"), ("bcc", "bcc"), ("reply-to", "reply_to"))


def parse_message(raw: bytes, langs: tuple[str, ...] | None = None) -> dict:
    """One mbox entry (including its "From " separator line) -> dict of fields."""
    nl = raw.find(b"\n")
    m = GMAIL_FROM.match(raw)
    gm_msgid = m.group(1).decode() if m else None
    internal_ts = _from_line_ts(m.group(2)) if m else None

    msg = email.message_from_bytes(raw[nl + 1 :])
    h: dict[str, list[str]] = {}
    for key, value in msg.raw_items():
        h.setdefault(key.lower(), []).append(value if isinstance(value, str) else str(value))

    def first(name: str) -> str | None:
        return header_text(h[name][0]) if name in h else None

    if gm_msgid is None:
        raw_gm = (first("x-gm-msgid") or "").strip()
        gm_msgid = raw_gm or None

    def msgid(name: str) -> str | None:
        found = _MSGID.search(first(name) or "")
        return found.group(1)[:500] if found else None

    ts, tz_min = parse_date(h["date"][0] if "date" in h else None)
    if ts is None or not MIN_TS <= ts <= MAX_TS:
        ts, tz_min = internal_ts, None

    labels = [s.strip() for s in decode_words(first("x-gmail-labels") or "").split(",") if s.strip()]
    addrs = [
        (role, name, addr)
        for header, role in ROLES
        if header in h
        for name, addr in parse_addresses(h[header])
    ]
    body, body_kind, attachments = extract_body(msg)
    precedence = (first("precedence") or "").lower()[:40] or None
    auto = (first("auto-submitted") or "no").lower()

    return {
        "gm_msgid": gm_msgid,
        "gm_thrid": first("x-gm-thrid"),
        "message_id": msgid("message-id"),
        "in_reply_to": msgid("in-reply-to"),
        "ts": ts,
        "tz_min": tz_min,
        "internal_ts": internal_ts,
        "subject": decode_words(first("subject") or "")[:1000],
        "labels": labels,
        "list_id": (decode_words(first("list-id") or "")[:300] or None),
        "has_unsub": int("list-unsubscribe" in h),
        "precedence": precedence,
        "auto_submitted": int(not auto.startswith("no")),
        "body": body,
        "body_new": strip_quotes(body, langs),
        "body_kind": body_kind,
        "addrs": addrs,
        "attachments": attachments,
        "size": len(raw),
        "parse_error": None,
    }
