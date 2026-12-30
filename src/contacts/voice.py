"""Content-addressed voice message storage, schema helpers, and per-source statistics.

Audio files extracted from messenger and social archives live under
`<sources>/voice/<aa>/<sha256>.<ext>`, where `<aa>` is the first two hex digits of
`<sha256>` and `<ext>` comes strictly from a closed allowlist (`ALLOWED_EXTS`). Archive
member names never become filesystem paths. No audio decoding or model calls happen here.
"""

from __future__ import annotations

import contextlib
import hashlib
import lzma
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from typing import BinaryIO
import zipfile
import zlib

from . import db, paths

ALLOWED_EXTS = ("opus", "ogg", "oga", "m4a", "mp4", "aac", "mp3", "amr", "wav", "caf")
MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB ceiling per audio file
_CHUNK_BYTES = 65536

MIME_BY_EXT: dict[str, str] = {
    "opus": "audio/ogg",
    "ogg": "audio/ogg",
    "oga": "audio/ogg",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "aac": "audio/aac",
    "mp3": "audio/mpeg",
    "amr": "audio/amr",
    "wav": "audio/wav",
    "caf": "audio/x-caf",
}

_EXT_BY_MIME: dict[str, str] = {
    "audio/opus": "opus",
    "audio/ogg": "ogg",
    "application/ogg": "ogg",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/m4a": "m4a",
    "video/mp4": "mp4",
    "audio/aac": "aac",
    "audio/aacp": "aac",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/amr": "amr",
    "audio/3gpp": "amr",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/x-caf": "caf",
    "audio/caf": "caf",
}

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

VOICE_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_media (
    message_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    sha256 TEXT,
    ext TEXT,
    mime TEXT,
    bytes INTEGER,
    seconds INTEGER,
    PRIMARY KEY (message_id, kind)
);
CREATE INDEX IF NOT EXISTS idx_chat_media_sha256 ON chat_media(sha256) WHERE sha256 IS NOT NULL;
CREATE TABLE IF NOT EXISTS voice_transcripts (
    sha256 TEXT PRIMARY KEY,
    text TEXT,
    language TEXT,
    engine TEXT,
    model TEXT,
    seconds INTEGER,
    created_ts INTEGER
);
"""


def ensure_schema(con: sqlite3.Connection) -> None:
    """Ensure `chat_media` and `voice_transcripts` exist without committing open transactions."""
    db.ddl(con, VOICE_SCHEMA)


def voice_dir(sources_dir: Path | str | None = None) -> Path:
    """Root folder for stored voice audio blobs (`<sources>/voice`)."""
    base = Path(paths.SOURCES) if sources_dir is None else Path(sources_dir)
    return base / "voice"


def normalize_ext(ext: str | None) -> str:
    """Validate and normalize an extension against `ALLOWED_EXTS` (closed allowlist)."""
    if not isinstance(ext, str):
        raise ValueError("invalid voice extension")
    clean = ext.strip().lstrip(".").lower()
    if clean not in MIME_BY_EXT:
        raise ValueError(f"unsupported voice extension: {ext!r}")
    return clean


def mime_for(ext: str | None) -> str | None:
    """Canonical MIME type for an allowed extension, or `None`."""
    if not isinstance(ext, str):
        return None
    clean = ext.strip().lstrip(".").lower()
    return MIME_BY_EXT.get(clean)


def ext_for(name: str | None = None, mime: str | None = None) -> str | None:
    """Resolve a closed-list extension from a filename and/or MIME type, or `None`."""
    if isinstance(name, str) and name.strip():
        leaf = name.replace("\\", "/").rsplit("/", 1)[-1].split("?", 1)[0].strip()
        if "." in leaf:
            cand = leaf.rsplit(".", 1)[-1].lower()
            if cand in MIME_BY_EXT:
                return cand
    if isinstance(mime, str) and mime.strip():
        low = mime.strip().lower()
        base_mime = low.split(";", 1)[0].strip()
        if base_mime in ("audio/ogg", "application/ogg") and "opus" in low:
            return "opus"
        if base_mime in _EXT_BY_MIME:
            return _EXT_BY_MIME[base_mime]
    return None


def is_sha256(value: object) -> bool:
    """True when `value` is a 64-character lowercase hex SHA-256 digest."""
    return isinstance(value, str) and bool(_SHA256_RE.match(value))


def is_readable_audio_header(head: bytes | bytearray) -> bool:
    """True when `head` (at least the first 12-16 bytes) matches a known unencrypted audio container.

    Used to distinguish readable Signal Desktop voice attachments from encrypted ciphertext blobs.
    """
    b = bytes(head)
    if len(b) < 4:
        return False
    if b.startswith((b"OggS", b"ID3", b"ADIF", b"#!AMR", b"caff")):
        return True
    if len(b) >= 8 and b[4:8] == b"ftyp":
        return True
    if len(b) >= 12 and b[:4] == b"RIFF" and b[8:12] == b"WAVE":
        return True
    # MPEG audio or AAC ADTS frame sync word (11 leading 1-bits: 0xFFE0..0xFFFE, layer != 00 for MP3 or == 00 for ADTS)
    if b[0] == 0xFF and (b[1] & 0xE0) == 0xE0 and (b[1] & 0x18) != 0x08 and b[1] != 0xFF:
        return True
    return False


def normalize_sha256(sha256: str) -> str:
    if not isinstance(sha256, str):
        raise ValueError("invalid sha256")
    clean = sha256.strip().lower()
    if not _SHA256_RE.match(clean):
        raise ValueError("invalid sha256")
    return clean


def path(sha256: str, ext: str, *, sources_dir: Path | str | None = None) -> Path:
    """Content-addressed path `<sources>/voice/<aa>/<sha256>.<ext>`."""
    clean_sha = normalize_sha256(sha256)
    clean_ext = normalize_ext(ext)
    root = voice_dir(sources_dir)
    target = root / clean_sha[:2] / f"{clean_sha}.{clean_ext}"
    return target


def _read_bounded(source: BinaryIO | Path | str | bytes | bytearray, max_bytes: int) -> tuple[str, list[bytes], int]:
    """Read `source` in bounded chunks, rejecting empty or `> max_bytes` inputs."""
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")

    if isinstance(source, (bytes, bytearray)):
        total = len(source)
        if total == 0:
            raise ValueError("voice file is empty")
        if total > max_bytes:
            raise ValueError("voice file exceeds size limit")
        raw = bytes(source)
        return hashlib.sha256(raw).hexdigest(), [raw], total

    if isinstance(source, (str, os.PathLike)):
        file_path = Path(source)
        st = file_path.stat()
        if not os.path.isfile(file_path):
            raise FileNotFoundError(str(file_path))
        if st.st_size == 0:
            raise ValueError("voice file is empty")
        if st.st_size > max_bytes:
            raise ValueError("voice file exceeds size limit")
        with open(file_path, "rb") as fp:
            return _read_stream_bounded(fp, max_bytes)

    if hasattr(source, "read"):
        return _read_stream_bounded(source, max_bytes)  # type: ignore[arg-type]

    raise TypeError(f"unsupported voice source type: {type(source).__name__}")


def _read_stream_bounded(fp: BinaryIO, max_bytes: int) -> tuple[str, list[bytes], int]:
    hasher = hashlib.sha256()
    chunks: list[bytes] = []
    total = 0
    max_iters = (max_bytes // _CHUNK_BYTES) + 4
    for _ in range(max_iters):
        to_read = min(_CHUNK_BYTES, max_bytes - total + 1)
        chunk = fp.read(to_read)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise TypeError("voice stream must yield bytes")
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("voice file exceeds size limit")
        b = bytes(chunk)
        hasher.update(b)
        chunks.append(b)
    else:
        # Fallback if a custom reader returned tiny slices (< _CHUNK_BYTES) without reaching EOF:
        # continue with a strict per-iteration progress guarantee up to max_bytes + 1.
        while total <= max_bytes:
            chunk = fp.read(min(_CHUNK_BYTES, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("voice file exceeds size limit")
            b = bytes(chunk)
            hasher.update(b)
            chunks.append(b)
    if total == 0:
        raise ValueError("voice file is empty")
    return hasher.hexdigest(), chunks, total


def store(
    source: BinaryIO | Path | str | bytes | bytearray,
    ext: str,
    *,
    sources_dir: Path | str | None = None,
    max_bytes: int = MAX_FILE_BYTES,
) -> tuple[str, int]:
    """Store audio bytes content-addressed under `<sources>/voice/<aa>/<sha256>.<ext>`.

    Writes to a temporary file in the destination shard directory with `0600` permissions
    and atomically renames it into place. Idempotent: existing complete files are kept intact.
    Returns `(sha256, n_bytes)`.
    """
    clean_ext = normalize_ext(ext)
    sha, chunks, total = _read_bounded(source, max_bytes)
    dest = path(sha, clean_ext, sources_dir=sources_dir)
    try:
        if dest.is_file() and dest.stat().st_size == total:
            return sha, total
    except OSError:
        pass

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            for chunk in chunks:
                out.write(chunk)
        os.replace(tmp, dest)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
    return sha, total


# What reading an audio file can raise, most of all from inside an archive: damaged compressed data
# (`zlib.error`, `lzma.LZMAError`, `EOFError`, `BadZipFile`), a member protected by a password
# (`RuntimeError`), a compression this Python does not read (`NotImplementedError`).
UNREADABLE = (
    OSError, ValueError, TypeError, EOFError, RuntimeError,
    zipfile.BadZipFile, zlib.error, lzma.LZMAError,
)


def try_store(
    source: BinaryIO | Path | str | bytes | bytearray,
    ext: str | None,
    *,
    sources_dir: Path | str | None = None,
    max_bytes: int = MAX_FILE_BYTES,
) -> tuple[str, str, str, int] | None:
    """Tolerant helper for importers -> `(sha256, ext, mime, bytes)` or `None` if unreadable/rejected."""
    if not ext:
        return None
    try:
        clean_ext = normalize_ext(ext)
        sha, size = store(source, clean_ext, sources_dir=sources_dir, max_bytes=max_bytes)
    except UNREADABLE:
        return None
    return sha, clean_ext, MIME_BY_EXT[clean_ext], size


def try_store_member(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    ext: str | None,
    *,
    sources_dir: Path | str | None = None,
) -> tuple[str, str, str, int] | None:
    """Store one audio member of an open zip -> `(sha256, ext, mime, bytes)`, or `None` when it is
    empty, too big, damaged, protected by a password or otherwise unreadable. The message is then
    kept as a voice message without its audio: one bad file never stops an import."""
    if not ext or not (0 < info.file_size <= MAX_FILE_BYTES):
        return None
    try:
        with archive.open(info) as member:
            return try_store(member, ext, sources_dir=sources_dir)
    except UNREADABLE:
        return None


def clean_seconds(raw: object) -> int | None:
    """Normalize a raw duration in seconds to a non-negative integer, or `None` when absent/invalid."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not (0.0 <= val < 86400 * 7):
        return None
    if val == 0.0:
        return None
    return max(1, int(round(val)))


def format_duration(seconds: int | float | None) -> str:
    """Format duration as `M:SS` (or `H:MM:SS` when >= 1 hour); empty string when unknown."""
    if seconds is None or isinstance(seconds, bool):
        return ""
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ""
    if total < 0:
        return ""
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def resolve_wa_voice_file(folder: Path | str, local_path: str | None) -> tuple[Path, str] | None:
    """Resolve `ZWAMEDIAITEM.ZMEDIALOCALPATH` strictly inside `<folder>/Message/`.

    Refuses any path or symlink target escaping `<folder>/Message/`, non-regular files,
    and extensions outside `ALLOWED_EXTS` (so photos and videos are never touched).
    Returns `(resolved_file, relative_posix_inside_Message)` or `None`.
    """
    if not isinstance(local_path, str) or not local_path.strip() or "\x00" in local_path:
        return None
    msg_dir = Path(folder) / "Message"
    try:
        if not msg_dir.is_dir():
            return None
        msg_root = msg_dir.resolve()
    except OSError:
        return None

    rel_raw = local_path.strip().replace("\\", "/").lstrip("/")
    if not rel_raw:
        return None
    candidates = [rel_raw]
    if rel_raw.startswith("Message/"):
        stripped = rel_raw.removeprefix("Message/").lstrip("/")
        if stripped:
            candidates.append(stripped)

    for rel in candidates:
        try:
            cand = (msg_dir / rel).resolve()
            if msg_root not in cand.parents or not cand.is_file():
                continue
        except (OSError, ValueError):
            continue
        if ext_for(name=cand.name) is None:
            continue
        rel_clean = cand.relative_to(msg_root).as_posix()
        return cand, rel_clean
    return None


def insert_chat_messages_with_media(con: sqlite3.Connection, rows: list[tuple]) -> None:
    """Bulk-insert `(thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions[, voice_meta])`
    rows into `chat_messages` and any `kind == 'voice'` rows into `chat_media` in one transaction."""
    ensure_schema(con)
    if not rows:
        return
    base_id = int(con.execute("SELECT COALESCE(MAX(id), 0) FROM chat_messages").fetchone()[0] or 0)
    msg_rows: list[tuple] = []
    media_rows: list[tuple] = []
    for idx, row in enumerate(rows, start=1):
        mid = base_id + idx
        msg_rows.append((mid, *row[:8]))
        kind = row[4]
        vmeta = row[8] if len(row) > 8 else None
        if kind == "voice" or vmeta is not None:
            sha, ext, mime, n_bytes, secs = vmeta if vmeta is not None else (None, None, None, None, None)
            media_rows.append((mid, "voice", sha, ext, mime, n_bytes, secs))
    con.executemany(
        "INSERT INTO chat_messages(id, thread_id, ts, sender_id, from_me, kind, text, n_att, n_reactions)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        msg_rows,
    )
    if media_rows:
        con.executemany(
            "INSERT INTO chat_media(message_id, kind, sha256, ext, mime, bytes, seconds)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            media_rows,
        )


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def pending(con: sqlite3.Connection, *, sources_dir: Path | str | None = None) -> list[dict]:
    """Distinct voice files present on disk that have no row in `voice_transcripts` yet."""
    have = _tables(con)
    if "chat_media" not in have:
        return []
    has_vt = "voice_transcripts" in have
    vt_join = "LEFT JOIN voice_transcripts vt ON vt.sha256 = cm.sha256" if has_vt else ""
    vt_where = " AND vt.sha256 IS NULL" if has_vt else ""
    rows = con.execute(
        f"""
        SELECT cm.sha256, MIN(cm.ext), MIN(cm.mime), MAX(cm.bytes), MAX(cm.seconds), COUNT(*)
        FROM chat_media cm
        {vt_join}
        WHERE cm.kind = 'voice' AND cm.sha256 IS NOT NULL AND cm.sha256 != ''{vt_where}
        GROUP BY cm.sha256
        ORDER BY MIN(cm.message_id)
        """
    ).fetchall()
    out: list[dict] = []
    root = voice_dir(sources_dir).resolve()
    for sha, ext, mime, n_bytes, seconds, n_msgs in rows:
        if not is_sha256(sha) or not isinstance(ext, str) or ext not in MIME_BY_EXT:
            continue
        try:
            file_path = path(sha, ext, sources_dir=sources_dir).resolve()
            if root not in file_path.parents or not file_path.is_file():
                continue
        except (OSError, ValueError):
            continue
        out.append({
            "sha256": sha,
            "ext": ext,
            "mime": mime or MIME_BY_EXT[ext],
            "bytes": int(n_bytes) if n_bytes is not None else file_path.stat().st_size,
            "seconds": int(seconds) if seconds is not None else None,
            "messages": int(n_msgs),
            "path": file_path,
        })
    return out


def stats(con: sqlite3.Connection) -> dict[str, dict]:
    """Per-source voice message counts: `{source: {messages, with_file, without_file, seconds, transcribed}}`."""
    have = _tables(con)
    if not {"chat_threads", "chat_messages"} <= have:
        return {}
    has_cm = "chat_media" in have
    has_vt = has_cm and "voice_transcripts" in have
    cm_join = "LEFT JOIN chat_media cm ON cm.message_id = m.id AND cm.kind = 'voice'" if has_cm else ""
    vt_join = "LEFT JOIN voice_transcripts vt ON vt.sha256 = cm.sha256" if has_vt else ""
    with_expr = "SUM(CASE WHEN cm.sha256 IS NOT NULL AND cm.sha256 != '' THEN 1 ELSE 0 END)" if has_cm else "0"
    sec_expr = "SUM(CASE WHEN cm.seconds IS NOT NULL AND cm.seconds > 0 THEN cm.seconds ELSE 0 END)" if has_cm else "0"
    tr_expr = (
        "SUM(CASE WHEN vt.sha256 IS NOT NULL AND vt.text IS NOT NULL AND vt.text != '' THEN 1 ELSE 0 END)"
        if has_vt
        else "0"
    )
    out: dict[str, dict] = {}
    for source, n_msgs, n_with, total_sec, n_tr in con.execute(
        f"""
        SELECT t.source,
               COUNT(*),
               COALESCE({with_expr}, 0),
               COALESCE({sec_expr}, 0),
               COALESCE({tr_expr}, 0)
        FROM chat_messages m
        JOIN chat_threads t ON t.id = m.thread_id
        {cm_join}
        {vt_join}
        WHERE m.kind = 'voice'
        GROUP BY t.source
        ORDER BY COUNT(*) DESC, t.source
        """
    ):
        total = int(n_msgs or 0)
        with_file = int(n_with or 0)
        out[str(source)] = {
            "messages": total,
            "with_file": with_file,
            "without_file": max(0, total - with_file),
            "seconds": int(total_sec or 0),
            "transcribed": int(n_tr or 0),
        }
    return out
