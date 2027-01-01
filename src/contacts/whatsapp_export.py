"""Parse per-conversation WhatsApp chat exports (.txt or .zip) from iPhone and Android.

Handles both iOS bracketed timestamps (`[31/12/2023, 23:59:59] Name: text`) and Android
hyphenated timestamps (`31/12/2023 23:59 - Name: text`), 12-hour and 24-hour clocks
(including U+202F / U+00A0 spaces and Spanish `a. m.` / `p. m.`), UTF-8 BOM and bidi
control marks, day-first vs. month-first disambiguation across the whole file, multiline
messages, system notices, and media / sticker / deleted placeholders in pt, en, es, and it.

No network calls and no model inference happen here.
"""

from __future__ import annotations

import codecs
import contextlib
import json
import os
import re
import secrets
import unicodedata
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Iterable

from . import settings, voice
from .phones import normalize_phone

# Unicode bidi / zero-width marks WhatsApp inserts around timestamps, names, and media markers.
_BIDI_RE = re.compile(r"[\ufeff\u200e\u200f\u202a-\u202e\u2066-\u2069]")

# Timestamp header at the start of a line (after stripping leading BOM / bidi marks):
# - iOS:     [31/12/2023, 23:59:59] payload
# - Android: 31/12/2023 23:59 - payload
_AMPM = r"(?:[aApP]\.?[\s\u00a0\u202f]*[mM]\.?)"
_IOS_LINE_RE = re.compile(
    r"^\[(?P<n1>\d{1,2})(?P<sep>[/.-])(?P<n2>\d{1,2})(?P=sep)(?P<y>\d{2,4})"
    r",?[\s\u00a0\u202f]+"
    r"(?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2}))?"
    r"(?:[\s\u00a0\u202f]*(?P<ampm>" + _AMPM + r"))?\]"
    r"[\s\u00a0\u202f]+(?P<rest>.*)$"
)
_ANDROID_LINE_RE = re.compile(
    r"^(?P<n1>\d{1,2})(?P<sep>[/.-])(?P<n2>\d{1,2})(?P=sep)(?P<y>\d{2,4})"
    r",?[\s\u00a0\u202f]+"
    r"(?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2}))?"
    r"(?:[\s\u00a0\u202f]*(?P<ampm>" + _AMPM + r"))?"
    r"[\s\u00a0\u202f]+[-–][\s\u00a0\u202f]+(?P<rest>.*)$"
)

# Standard filenames WhatsApp generates when exporting a chat on iOS and Android (pt/en/es/it).
_TITLE_PREFIX_RE = re.compile(
    r"^(?:"
    r"WhatsApp[\s_]+Chat[\s_]+(?:[-–]|with)"
    r"|Conversa[\s_]+(?:d[eo]|no)[\s_]+WhatsApp[\s_]+(?:[-–]|com)"
    r"|Chat[\s_]+(?:d[ei][\s_]+)?WhatsApp[\s_]+(?:[-–]|con)"
    r")[\s_]+(.+)$",
    re.I,
)

# Attachment filenames inside a WhatsApp export .zip (when exported with media).
_WA_MEDIA_NAME_RE = re.compile(
    r"^(?:"
    r"\d{8}-(?:PHOTO|VIDEO|AUDIO|STICKER|GIF|DOC)-\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}\.[a-z0-9]{2,6}"
    r"|(?:IMG|VID|AUD|PTT|STK|DOC)-\d{8}-WA\d+\.[a-z0-9]{2,6}"
    r"|WhatsApp (?:Image|Video|Audio|Ptt|Sticker|Animated Gifs|Documents?) .+\.[a-z0-9]{2,6}"
    r"|(?:Imagem|Vídeo|Video|Áudio|Audio|Figurinha|Documento) do WhatsApp .+\.[a-z0-9]{2,6}"
    r")$",
    re.I,
)
_MEDIA_EXTS = frozenset({
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".3gp",
    ".opus", ".ogg", ".m4a", ".mp3", ".aac", ".wav", ".pdf", ".vcf",
})

# Message kind placeholders (matched whole on the bidi-stripped body, case-insensitive).
_STICKER_RE = re.compile(
    r"^<?(?:"
    r"figurinha (?:omitida|ocultada|oculta)"
    r"|sticker (?:omitted|omitido|omesso)"
    r"|adesivo omesso"
    r")>?\.?$",
    re.I,
)
_DELETED_RE = re.compile(
    r"^(?:"
    r"(?:esta |essa )?mensagem (?:foi )?apagada"
    r"|voc[eê] apagou (?:esta|essa) mensagem"
    r"|this message was deleted"
    r"|you deleted this message"
    r"|este mensaje fue eliminado"
    r"|se elimin[oó] este mensaje"
    r"|eliminaste este mensaje"
    r"|questo messaggio [eè] stato eliminato"
    r"|hai eliminato questo messaggio"
    r")\.?$",
    re.I,
)
_VOICE_OMITTED_RE = re.compile(
    r"^<?(?:"
    r"(?:[aá]udio|audio) (?:ocultado|oculto|omitido|omitted|omesso)"
    r"|mensagem de voz (?:omitida|ocultada|oculta)"
    r"|voice (?:message|note) omitted"
    r"|mensaje de voz omitido"
    r"|nota de voz omitida"
    r"|messaggio vocale omesso"
    r")>?\.?$",
    re.I,
)
_ATTACHED_ANGLE_RE = re.compile(
    r"^<\s*(?:anexado|attached|adjunto|allegato)\s*:\s*(?P<name>[^>\r\n]+?)\s*>?\.?$",
    re.I,
)
_ATTACHED_PAREN_RE = re.compile(
    r"^(?P<name>[^\r\n]+?)\s*\((?:arquivo anexado|file attached|archivo adjunto|file allegato)\)\.?$",
    re.I,
)
_WA_VOICE_NAME_RE = re.compile(
    r"^(?:"
    r"(?:\d{8}|[A-Za-z0-9_.-]+)-AUDIO-[\w.-]+"
    r"|(?:PTT|AUD)-\d{8}-WA\d+[\w.-]*"
    r"|(?:PTT|AUD)-[\w.-]+"
    r"|WhatsApp (?:Audio|Ptt) .+"
    r"|(?:[AÁ]udio) do WhatsApp .+"
    r"|Audio de WhatsApp .+"
    r")\.[a-z0-9]{2,6}$",
    re.I,
)
# The placeholder that hides what the media was: an Android export without media writes it for a
# photo, a video and a voice message alike, unlike "image omitted" or "audio omitted".
_UNTYPED_MEDIA_RE = re.compile(
    r"^(?:"
    r"<(?:m[ií]dia (?:oculta|omitida)|media (?:omitted|omessi|omesso)|multimedia omitido)>"
    r"|(?:m[ií]dia|media|multimedia) (?:oculta|ocultada|omitida|omitido|omitted|omessi|omesso)"
    r")\.?$",
    re.I,
)
_MEDIA_OMITTED_RE = re.compile(
    r"^(?:"
    r"<(?:m[ií]dia (?:oculta|omitida)|media (?:omitted|omessi|omesso)|multimedia omitido)>"
    r"|(?:m[ií]dia|media|multimedia) (?:oculta|ocultada|omitida|omitido|omitted|omessi|omesso)"
    r"|(?:imagem|image|imagen|immagine) (?:ocultada|oculta|omitida|omitted|omessa)"
    r"|(?:v[ií]deo|video) (?:omitido|ocultado|oculto|omitted|omesso)"
    r"|(?:documento|document) (?:omitido|ocultado|oculto|omitted|omesso)"
    r"|.+ • \d+ [^\r\n]+ (?:documento (?:omitido|ocultado|omesso)|document omitted)"
    r"|gif (?:omitido|ocultado|oculto|omitted|omesso)"
    r"|<(?:\s*(?:anexado|attached|adjunto|allegato)\s*:\s*[^>\r\n]+)>"
    r"|[^\r\n]+\((?:arquivo anexado|file attached|archivo adjunto|file allegato)\)"
    r")\.?$",
    re.I,
)


def strip_bidi(text: str) -> str:
    """Remove BOM and invisible Unicode directional control marks."""
    return _BIDI_RE.sub("", text or "")


def wa_key(name: str | None) -> str:
    """Normalized name key matching `sources_facebook.fb_key`: lowercase, accent-free,
    dots and commas treated as spaces, bidi marks removed, whitespace collapsed."""
    cleaned = strip_bidi(name or "").replace("\u00a0", " ").replace("\u202f", " ")
    s = unicodedata.normalize("NFKD", cleaned)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[.,]", " ", s).split())


def split_tilde(sender: str) -> tuple[str, bool]:
    """Separate WhatsApp's `~ Nickname` prefix (which may be followed by U+202F or U+00A0)
    used for group members outside the phone's address book -> `(clean_text, is_tilde)`."""
    cleaned = strip_bidi(sender)
    stripped = cleaned.lstrip(" \t\u00a0\u202f")
    if stripped.startswith("~"):
        nick = re.sub(r"^~[\s\u00a0\u202f]*", "", stripped).strip(" \t\u00a0\u202f")
        nick = " ".join(nick.replace("\u00a0", " ").replace("\u202f", " ").split())
        return nick, True
    norm = " ".join(stripped.replace("\u00a0", " ").replace("\u202f", " ").split())
    return norm, False


def is_phone_sender(sender: str, region: str = "BR") -> str | None:
    """Return canonical E.164 when `sender` is a phone number written as the sender name,
    else `None` (never treats names containing letters as keypad vanity numbers)."""
    cleaned, is_tilde = split_tilde(sender)
    if is_tilde or not cleaned or any(c.isalpha() for c in cleaned):
        return None
    return normalize_phone(cleaned, region)


def title_from_filename(raw_name: str | None) -> str | None:
    """Extract the conversation title from a WhatsApp export filename when present."""
    if not raw_name:
        return None
    leaf = re.split(r"[/\\]", str(raw_name).replace("\x00", ""))[-1]
    leaf = strip_bidi(leaf).strip()
    if not leaf:
        return None
    stem = re.sub(r"\.(?:txt|zip)$", "", leaf, flags=re.I).strip()
    if not stem or stem.lower() == "_chat":
        return None
    m = _TITLE_PREFIX_RE.match(stem)
    if not m:
        return None
    title = " ".join(m.group(1).replace("\u00a0", " ").replace("\u202f", " ").split())
    return title or None


def is_whatsapp_media_member(member_name: str) -> bool:
    """True when a zip member filename matches WhatsApp's attachment naming conventions."""
    leaf = strip_bidi(Path(member_name.replace("\\", "/")).name).strip()
    return bool(_WA_MEDIA_NAME_RE.match(leaf))


def has_media_extension(member_name: str) -> bool:
    return Path(member_name.replace("\\", "/")).suffix.lower() in _MEDIA_EXTS


def _is_macos_junk(member_name: str) -> bool:
    norm = member_name.replace("\\", "/")
    return norm.startswith("__MACOSX/") or Path(norm).name.startswith("._")


def _match_header(line: str) -> tuple[str, re.Match] | None:
    cleaned = line.lstrip("\ufeff\u200e\u200f")
    m = _IOS_LINE_RE.match(cleaned)
    if m is not None:
        return "ios", m
    m = _ANDROID_LINE_RE.match(cleaned)
    if m is not None:
        return "android", m
    return None


def _split_sender_and_body(rest: str) -> tuple[str, str] | None:
    """Split `<Sender>: <body>` after the timestamp, or return `None` for system notices.

    System notices lack a `Sender:` prefix, or contain a colon only inside a quoted group
    subject (`Você criou o grupo "Projeto: Fase 2"`) or a URL (`https://...`).
    """
    payload = rest.lstrip("\ufeff\u200e\u200f")
    pos = 0
    while True:
        idx = payload.find(":", pos)
        if idx <= 0 or idx > 100:
            return None
        after = payload[idx + 1 : idx + 2]
        if after == "" or after in (" ", "\u00a0", "\u202f"):
            candidate = payload[:idx]
            # Balanced quotes allow nicknames like `João "Joca" Silva` while rejecting
            # system notices whose first colon sits inside `"Group: Subject"`.
            if candidate.count('"') % 2 == 0:
                sender = strip_bidi(candidate).replace("\u00a0", " ").replace("\u202f", " ").strip()
                # Preserve `~` prefix cleanly while normalizing internal whitespace.
                raw_tilde = strip_bidi(candidate).lstrip(" \t\u00a0\u202f")
                if raw_tilde.startswith("~"):
                    nick, _ = split_tilde(raw_tilde)
                    sender = f"~ {nick}" if nick else ""
                else:
                    sender = " ".join(sender.split())
                if not sender:
                    return None
                body = payload[idx + 1 :]
                if body[:1] in (" ", "\u00a0", "\u202f"):
                    body = body[1:]
                return sender, body
        pos = idx + 1


def is_whatsapp_voice_filename(raw_name: str | None) -> str | None:
    """Return canonical basename when `raw_name` is a WhatsApp voice/recorded-audio attachment
    with an extension in `voice.ALLOWED_EXTS` (music/files sent as documents return `None`)."""
    if not raw_name:
        return None
    leaf = strip_bidi(Path(str(raw_name).replace("\\", "/")).name).strip()
    if not leaf or not _WA_VOICE_NAME_RE.match(leaf):
        return None
    return leaf if voice.ext_for(name=leaf) is not None else None


def is_untyped_media(raw_body: str) -> bool:
    """True when the body is the placeholder that does not say what the media was (it may have
    been a voice message)."""
    probe = strip_bidi(raw_body).replace("\u00a0", " ").replace("\u202f", " ").strip()
    return bool(probe) and "\n" not in probe and _UNTYPED_MEDIA_RE.match(probe) is not None


def classify_body_with_attachment(raw_body: str) -> tuple[str, str | None, str | None]:
    """Classify a message body into `(kind, text, voice_filename)`."""
    probe = strip_bidi(raw_body).replace("\u00a0", " ").replace("\u202f", " ").strip()
    if probe and "\n" not in probe:
        if _STICKER_RE.match(probe):
            return "sticker", None, None
        if _DELETED_RE.match(probe):
            return "deleted", None, None
        if _VOICE_OMITTED_RE.match(probe):
            return "voice", None, None
        m_att = _ATTACHED_ANGLE_RE.match(probe) or _ATTACHED_PAREN_RE.match(probe)
        if m_att is not None:
            vleaf = is_whatsapp_voice_filename(m_att.group("name"))
            if vleaf is not None:
                return "voice", None, vleaf
            return "media", None, None
        if _MEDIA_OMITTED_RE.match(probe):
            return "media", None, None
    cleaned = strip_bidi(raw_body)
    return "text", cleaned, None


def classify_body(raw_body: str) -> tuple[str, str | None]:
    """Classify a message body into `(kind, text)` where non-text markers store `text=None`."""
    kind, text, _ = classify_body_with_attachment(raw_body)
    return kind, text


def _hour_24(hour: int, ampm_raw: str | None) -> int | None:
    if ampm_raw:
        tag = re.sub(r"[^aApPmM]", "", ampm_raw).lower()
        if tag not in ("am", "pm") or not (1 <= hour <= 12):
            return None
        if tag == "am":
            return 0 if hour == 12 else hour
        return 12 if hour == 12 else hour + 12
    return hour if 0 <= hour <= 23 else None


def _expand_year(raw_year: int) -> int:
    return 2000 + raw_year if raw_year < 100 else raw_year


def _local_to_utc_ts(year: int, month: int, day: int, hour: int, minute: int, second: int) -> int | None:
    try:
        dt = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None
    return int(dt.timestamp())


def _decide_day_first(stamps: list[tuple[int, int, int, int, int, int]], region: str) -> bool:
    """Decide whether timestamps in one file are DD/MM (`True`) or MM/DD (`False`):
    1. any first number > 12 -> day first; any second number > 12 -> month first;
    2. otherwise, whichever order yields chronological order (fewer inversions);
    3. otherwise, `region == 'US'` -> month first, everything else -> day first.
    """
    n1_gt_12 = sum(1 for n1, n2, *_ in stamps if n1 > 12 and n2 <= 12)
    n2_gt_12 = sum(1 for n1, n2, *_ in stamps if n2 > 12 and n1 <= 12)
    if n1_gt_12 and not n2_gt_12:
        return True
    if n2_gt_12 and not n1_gt_12:
        return False
    if n1_gt_12 != n2_gt_12:
        return n1_gt_12 > n2_gt_12

    dmy_ts = [_local_to_utc_ts(y, n2, n1, h, mi, s) for n1, n2, y, h, mi, s in stamps]
    mdy_ts = [_local_to_utc_ts(y, n1, n2, h, mi, s) for n1, n2, y, h, mi, s in stamps]
    dmy_valid = all(t is not None for t in dmy_ts)
    mdy_valid = all(t is not None for t in mdy_ts)
    if dmy_valid and not mdy_valid:
        return True
    if mdy_valid and not dmy_valid:
        return False
    if dmy_valid and mdy_valid and len(stamps) >= 2:
        inv_dmy = sum(1 for a, b in zip(dmy_ts, dmy_ts[1:]) if a > b)  # type: ignore[operator]
        inv_mdy = sum(1 for a, b in zip(mdy_ts, mdy_ts[1:]) if a > b)  # type: ignore[operator]
        if inv_dmy != inv_mdy:
            return inv_dmy < inv_mdy

    return (region or "").strip().upper() != "US"


def looks_like_export(lines_or_text: str | bytes | Iterable[str], *, max_non_empty: int = 5) -> str | None:
    """Quick header check: returns `'ios'` or `'android'` when at least 2 of the first 5
    non-empty lines (or 1 when the file only has 1 non-empty line) match WhatsApp's line
    pattern, else `None`. Bytes may be just the start of the file, cut inside a letter."""
    if isinstance(lines_or_text, (bytes, bytearray)):
        if b"\x00" in lines_or_text[:8192]:
            return None
        try:
            text = codecs.getincrementaldecoder("utf-8-sig")().decode(bytes(lines_or_text))
        except UnicodeDecodeError:
            return None
        iterator: Iterable[str] = text.splitlines()
    elif isinstance(lines_or_text, str):
        iterator = lines_or_text.splitlines()
    else:
        iterator = lines_or_text

    non_empty = 0
    matched: Counter[str] = Counter()
    for raw_line in iterator:
        if not raw_line or not strip_bidi(raw_line).strip():
            continue
        non_empty += 1
        hit = _match_header(raw_line.rstrip("\r\n"))
        if hit is not None:
            fmt, m = hit
            h24 = _hour_24(int(m["h"]), m["ampm"])
            n1, n2 = int(m["n1"]), int(m["n2"])
            mi, sec = int(m["mi"]), int(m["s"] or 0)
            if h24 is not None and 1 <= n1 <= 31 and 1 <= n2 <= 31 and (n1 <= 12 or n2 <= 12) and mi < 60 and sec < 60:
                matched[fmt] += 1
        if non_empty >= max_non_empty:
            break

    if non_empty == 0:
        return None
    total_hits = sum(matched.values())
    needed = 1 if non_empty == 1 else 2
    if total_hits < needed:
        return None
    return matched.most_common(1)[0][0]


def _read_lines_and_names(
    source,
    *,
    name: str | None = None,
) -> tuple[list[str], str | None, str | None]:
    """Read `(lines, outer_name, inner_name)` from a path (.txt or .zip), text, bytes, or iterable."""
    outer_name = name
    inner_name: str | None = None

    path_obj: Path | None = None
    if isinstance(source, os.PathLike):
        path_obj = Path(source)
    elif isinstance(source, str) and "\n" not in source and "\r" not in source and len(source) < 1024:
        if _match_header(source) is None:
            cand = Path(source)
            with contextlib.suppress(OSError):
                if cand.is_file():
                    path_obj = cand

    if path_obj is not None:
        if outer_name is None:
            outer_name = path_obj.name
        with open(path_obj, "rb") as fp:
            head = fp.read(4)
        if head.startswith(b"PK\x03\x04") or zipfile.is_zipfile(path_obj):
            with zipfile.ZipFile(path_obj) as z:
                txt_members: list[tuple[str, bytes]] = []
                for info in z.infolist():
                    if info.filename.endswith("/") or _is_macos_junk(info.filename):
                        continue
                    norm = info.filename.replace("\\", "/")
                    if not norm.lower().endswith(".txt"):
                        continue
                    if info.file_size > 64 * 1024 * 1024:
                        continue
                    with z.open(info) as zf:
                        raw = zf.read()
                    if looks_like_export(raw) is not None:
                        txt_members.append((Path(norm).name, raw))
                if len(txt_members) != 1:
                    raise ValueError("expected exactly one WhatsApp chat .txt inside zip")
                inner_name, raw_bytes = txt_members[0]
            return raw_bytes.decode("utf-8-sig", "replace").splitlines(), outer_name, inner_name
        raw_bytes = path_obj.read_bytes()
        return raw_bytes.decode("utf-8-sig", "replace").splitlines(), outer_name, None

    if isinstance(source, (bytes, bytearray)):
        return bytes(source).decode("utf-8-sig", "replace").splitlines(), outer_name, None
    if isinstance(source, str):
        text = source[1:] if source.startswith("\ufeff") else source
        return text.splitlines(), outer_name, None
    if hasattr(source, "read"):
        content = source.read()
        if isinstance(content, (bytes, bytearray)):
            return bytes(content).decode("utf-8-sig", "replace").splitlines(), outer_name, None
        text = content[1:] if isinstance(content, str) and content.startswith("\ufeff") else str(content)
        return text.splitlines(), outer_name, None

    lines = [str(line).rstrip("\r\n") for line in source]
    if lines and lines[0].startswith("\ufeff"):
        lines[0] = lines[0][1:]
    return lines, outer_name, None


def parse(
    lines_or_file,
    *,
    name: str | None = None,
    title: str | None = None,
    default_region: str | None = None,
) -> dict:
    """Parse an exported WhatsApp chat into:
    `{"title": str | None, "format": "ios" | "android" | None, "day_first": bool,
      "messages": [(ts, sender, kind, text), ...], "senders": [sender, ...]}`."""
    lines, outer_name, inner_name = _read_lines_and_names(lines_or_file, name=name)
    resolved_title = (
        title
        if title is not None
        else (title_from_filename(outer_name) or title_from_filename(inner_name))
    )
    region = default_region if default_region is not None else settings.get("default_region")

    # Pass 1: collect timestamped entries (both user messages and system notices) and continuation lines.
    # Each entry is `(stamp_tuple, sender_or_None, body_lines)` where `sender_or_None is None` for a system notice.
    raw_entries: list[tuple[tuple[int, int, int, int, int, int], str | None, list[str]]] = []
    formats: Counter[str] = Counter()

    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        hit = _match_header(line)
        if hit is not None:
            fmt, m = hit
            h24 = _hour_24(int(m["h"]), m["ampm"])
            n1, n2 = int(m["n1"]), int(m["n2"])
            year = _expand_year(int(m["y"]))
            mi, sec = int(m["mi"]), int(m["s"] or 0)
            if h24 is not None and 1 <= n1 <= 31 and 1 <= n2 <= 31 and (n1 <= 12 or n2 <= 12) and mi < 60 and sec < 60:
                formats[fmt] += 1
                stamp = (n1, n2, year, h24, mi, sec)
                split = _split_sender_and_body(m["rest"])
                if split is None:
                    raw_entries.append((stamp, None, []))
                else:
                    sender, first_body = split
                    raw_entries.append((stamp, sender, [first_body]))
                continue
        # Continuation line: attach only when the preceding entry was a real sender message
        # (never attach continuation lines of a multiline system notice to an older message).
        if raw_entries and raw_entries[-1][1] is not None:
            raw_entries[-1][2].append(line)

    stamps = [entry[0] for entry in raw_entries]
    day_first = _decide_day_first(stamps, region) if stamps else ((region or "").strip().upper() != "US")
    fmt_choice = formats.most_common(1)[0][0] if formats else None

    messages: list[tuple[int, str, str, str | None]] = []
    voice_attachments: dict[int, str] = {}
    untyped_media: set[int] = set()  # positions in `messages`
    seen_senders: dict[str, None] = {}
    for (n1, n2, year, h24, mi, sec), sender, body_lines in raw_entries:
        if sender is None:
            continue
        day, month = (n1, n2) if day_first else (n2, n1)
        ts = _local_to_utc_ts(year, month, day, h24, mi, sec)
        if ts is None:
            # Fallback if a single anomalous line only parses the other way
            ts = _local_to_utc_ts(year, n1, n2, h24, mi, sec)
            if ts is None:
                continue
        full_body = "\n".join(body_lines)
        kind, text, vleaf = classify_body_with_attachment(full_body)
        if vleaf is not None:
            voice_attachments[len(messages)] = vleaf
        if kind == "media" and is_untyped_media(full_body):
            untyped_media.add(len(messages))
        messages.append((ts, sender, kind, text))
        seen_senders.setdefault(sender, None)

    return {
        "title": resolved_title,
        "format": fmt_choice,
        "day_first": day_first,
        "messages": messages,
        "voice_attachments": voice_attachments,
        "untyped_media": untyped_media,
        "senders": list(seen_senders),
    }


def resolve_owner(
    exports: list[dict],
    *,
    configured_names: list[str] | None = None,
    default_region: str | None = None,
) -> tuple[set[str] | None, list[str]]:
    """Determine which normalized sender key(s) belong to the archive owner across `exports`:
    1. `settings.get('whatsapp_my_names')` when non-empty;
    2. otherwise, the single sender present in **every** exported chat when there are 2 or more;
    3. otherwise, in a two-person chat whose title matches one of the two senders, the other one;
    4. otherwise, do not guess: return `(None, candidate_display_names)`.
    """
    if not exports:
        return set(), []
    names_cfg = configured_names if configured_names is not None else (settings.get("whatsapp_my_names") or [])
    configured = {k for raw in names_cfg if (k := wa_key(raw))}
    if configured:
        return configured, []

    per_chat_keys: list[dict[str, str]] = []
    for chat in exports:
        mapping: dict[str, str] = {}
        for s in chat.get("senders") or ():
            if k := wa_key(s):
                mapping.setdefault(k, s)
        per_chat_keys.append(mapping)

    if len(per_chat_keys) >= 2 and all(per_chat_keys):
        common = set(per_chat_keys[0]).intersection(*(set(m) for m in per_chat_keys[1:]))
        if len(common) == 1:
            return common, []

    inferred: set[str] = set()
    for chat, mapping in zip(exports, per_chat_keys):
        if len(mapping) != 2:
            continue
        t_key = wa_key(chat.get("title") or "")
        if t_key and t_key in mapping:
            other = next(k for k in mapping if k != t_key)
            inferred.add(other)
    if len(inferred) == 1:
        return inferred, []

    # Ambiguous: build candidate display names for the user to pick from (most chats first).
    region = default_region if default_region is not None else settings.get("default_region")
    chat_freq: Counter[str] = Counter()
    display_of: dict[str, str] = {}
    human_keys: list[str] = []
    all_keys: list[str] = []
    for chat, mapping in zip(exports, per_chat_keys):
        for k, disp in mapping.items():
            chat_freq[k] += 1
            display_of.setdefault(k, disp)
            if k not in all_keys:
                all_keys.append(k)
        for s in chat.get("senders") or ():
            k = wa_key(s)
            if not k:
                continue
            _, is_tilde = split_tilde(s)
            if not is_tilde and is_phone_sender(s, region) is None and k not in human_keys:
                human_keys.append(k)

    chosen_keys = human_keys or all_keys
    chosen_keys.sort(key=lambda k: -chat_freq[k])
    return None, [display_of[k] for k in chosen_keys]


# ---------------------------------------------------------------- exports folder helpers

EXPORTS_INDEX = "index.json"


def load_exports_index(exports_dir: Path) -> dict[str, dict]:
    path = exports_dir / EXPORTS_INDEX
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)}


def save_exports_index(exports_dir: Path, index: dict[str, dict]) -> None:
    exports_dir.mkdir(parents=True, exist_ok=True)
    target = exports_dir / EXPORTS_INDEX
    tmp = exports_dir / f".index.{secrets.token_hex(4)}.tmp"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            json.dump(index, out, ensure_ascii=False, indent=2)
            out.write("\n")
        os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def export_files(exports_dir: Path) -> list[Path]:
    """Export files (`.txt` and `.zip`) present under `sources/whatsapp/exports/`."""
    if not exports_dir.is_dir():
        return []
    return sorted(
        p for p in exports_dir.iterdir()
        if p.is_file()
        and not p.name.startswith(".")
        and p.name != EXPORTS_INDEX
        and p.suffix.lower() in (".txt", ".zip")
    )


def read_exports_dir(exports_dir: Path, *, default_region: str | None = None) -> tuple[list[tuple[Path, dict]], bool]:
    """Parse all export files in `exports_dir` -> `([(path, parsed_chat), ...], any_corrupt)`."""
    files = export_files(exports_dir)
    if not files:
        return [], False
    index = load_exports_index(exports_dir)
    parsed: list[tuple[Path, dict]] = []
    any_corrupt = False
    for path in files:
        meta = index.get(path.name) or {}
        stored_title = meta.get("title") if isinstance(meta.get("title"), str) and meta.get("title") else None
        try:
            chat = parse(path, name=meta.get("raw_name") or path.name, title=stored_title, default_region=default_region)
        except (OSError, zipfile.BadZipFile, ValueError):
            any_corrupt = True
            continue
        if not chat["messages"]:
            any_corrupt = True
            continue
        parsed.append((path, chat))
    return parsed, any_corrupt
