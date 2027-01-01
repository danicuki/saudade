"""Content-addressed voice message storage, transcript persistence, and local transcription job.

Audio files extracted from messenger and social archives live under
`<sources>/voice/<aa>/<sha256>.<ext>`, where `<aa>` is the first two hex digits of
`<sha256>` and `<ext>` comes strictly from a closed allowlist (`ALLOWED_EXTS`). Archive
member names never become filesystem paths. Transcription runs locally through
`voice_engine` (incremental by `sha256`, newest messages first, counts only).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import threading
import time
from typing import Any, BinaryIO, Callable
import zipfile
import zlib

from . import db, i18n, paths
from .i18n import N_, t

ALLOWED_EXTS = ("opus", "ogg", "oga", "m4a", "mp4", "aac", "mp3", "amr", "wav", "caf")
MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB ceiling per audio file
_CHUNK_BYTES = 65536
AUTO_BUDGET_SECONDS = 10 * 60  # 10-minute wall-clock budget per automatic update run

_RUN_STATE_LOCK = threading.Lock()
_SCREEN_TRANSCRIBE_ACTIVE = 0
_AUTO_TRANSCRIBE_ACTIVE = 0
_DISK_EPOCH = 0
_UNSAVED = 0  # audio files an import could not read or write (a full disk, no permission)


def bump_disk_epoch() -> None:
    """Signal that stored voice files or imported voice rows changed on disk/DB."""
    global _DISK_EPOCH
    with _RUN_STATE_LOCK:
        _DISK_EPOCH += 1


def disk_epoch() -> int:
    with _RUN_STATE_LOCK:
        return _DISK_EPOCH


def unsaved_files() -> int:
    """How many audio files could not be kept so far for a reason that may pass: worth another try."""
    return _UNSAVED


@contextlib.contextmanager
def claim_screen_transcription():
    """Mark an interactive screen transcription run active so `auto_transcribe` will not start a second one."""
    global _SCREEN_TRANSCRIBE_ACTIVE
    with _RUN_STATE_LOCK:
        _SCREEN_TRANSCRIBE_ACTIVE += 1
    try:
        yield
    finally:
        with _RUN_STATE_LOCK:
            _SCREEN_TRANSCRIBE_ACTIVE = max(0, _SCREEN_TRANSCRIBE_ACTIVE - 1)


@contextlib.contextmanager
def _claim_auto_transcription():
    global _AUTO_TRANSCRIBE_ACTIVE
    with _RUN_STATE_LOCK:
        _AUTO_TRANSCRIBE_ACTIVE += 1
    try:
        yield
    finally:
        with _RUN_STATE_LOCK:
            _AUTO_TRANSCRIBE_ACTIVE = max(0, _AUTO_TRANSCRIBE_ACTIVE - 1)


def screen_transcription_running() -> bool:
    """True when a screen voice job (`VOICE_JOBS` or `claim_screen_transcription`) is currently running."""
    with _RUN_STATE_LOCK:
        if _SCREEN_TRANSCRIBE_ACTIVE > 0:
            return True
    vapi = sys.modules.get("contacts.web.voice_api")
    if vapi is not None:
        vjobs = getattr(vapi, "VOICE_JOBS", None)
        if vjobs is not None and callable(getattr(vjobs, "running", None)) and vjobs.running() is not None:
            return True
    return False


def auto_transcription_running() -> bool:
    with _RUN_STATE_LOCK:
        return _AUTO_TRANSCRIBE_ACTIVE > 0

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
    folded TEXT,
    language TEXT,
    engine TEXT,
    model TEXT,
    seconds INTEGER,
    created_ts INTEGER
);
"""


def ensure_folded(con: sqlite3.Connection, *, commit: bool = True) -> bool:
    """Migrate existing `voice_transcripts` tables to add and backfill `folded` without losing rows."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'voice_transcripts'").fetchone():
        return False
    own_tx = commit and not con.in_transaction
    changed = False
    cols = {r[1] for r in con.execute("PRAGMA table_info(voice_transcripts)")}
    if "folded" not in cols:
        try:
            con.execute("ALTER TABLE voice_transcripts ADD COLUMN folded TEXT")
            changed = True
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    db.ddl(
        con,
        "CREATE INDEX IF NOT EXISTS idx_voice_transcripts_unfolded"
        " ON voice_transcripts(sha256) WHERE text IS NOT NULL AND folded IS NULL;",
    )
    missing = con.execute(
        "SELECT sha256, text FROM voice_transcripts WHERE text IS NOT NULL AND folded IS NULL"
    ).fetchall()
    if missing:
        from . import text_index

        con.executemany(
            "UPDATE voice_transcripts SET folded = ? WHERE sha256 = ?",
            [(text_index.fold_text(txt), sha) for sha, txt in missing],
        )
        changed = True
    if own_tx and con.in_transaction:
        con.commit()
    return changed


def ensure_schema(con: sqlite3.Connection) -> None:
    """Ensure `chat_media` and `voice_transcripts` exist without committing open transactions."""
    db.ddl(con, VOICE_SCHEMA)
    ensure_folded(con, commit=False)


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
        bump_disk_epoch()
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
    global _UNSAVED
    try:
        clean_ext = normalize_ext(ext)
        sha, size = store(source, clean_ext, sources_dir=sources_dir, max_bytes=max_bytes)
    except UNREADABLE as exc:
        _UNSAVED += isinstance(exc, OSError)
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
        bump_disk_epoch()


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


_WRITE_RETRY_DELAYS = (0.05, 0.15, 0.4, 1.0, 2.5, 5.0)


def _run_voice_write(con: sqlite3.Connection, own_tx: bool, fn: Callable[[], None]) -> None:
    """Execute one incremental voice write, retrying transient SQLite lock/snapshot conflicts
    when we own the transaction so a concurrent update never drops a finished transcription."""
    for attempt in range(len(_WRITE_RETRY_DELAYS) + 1):
        try:
            fn()
            if own_tx and con.in_transaction:
                con.commit()
            return
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            is_lock = "locked" in msg or "busy" in msg
            if not own_tx or not is_lock or attempt == len(_WRITE_RETRY_DELAYS):
                raise
            with contextlib.suppress(sqlite3.Error):
                con.rollback()
            time.sleep(_WRITE_RETRY_DELAYS[attempt])


def store_transcript(
    con: sqlite3.Connection,
    sha256: str,
    *,
    text: str | None,
    language: str | None = None,
    engine: str | None = None,
    model: str | None = None,
    seconds: int | float | None = None,
) -> None:
    """Insert or update a `voice_transcripts` row (`created_ts` = now) with its accent-folded copy."""
    from . import text_index

    clean_sha = normalize_sha256(sha256)
    own_tx = not con.in_transaction
    if text is None:
        clean_text = None
        folded = None
    else:
        clean_text = " ".join(str(text).split())
        folded = text_index.fold_text(clean_text)
    clean_lang = (str(language).strip() or None) if isinstance(language, str) else None
    clean_eng = (str(engine).strip() or None) if isinstance(engine, str) else None
    clean_mod = (str(model).strip() or None) if isinstance(model, str) else None
    clean_sec = clean_seconds(seconds)
    now_ts = int(time.time())
    sql = (
        "INSERT OR REPLACE INTO voice_transcripts"
        "(sha256, text, folded, language, engine, model, seconds, created_ts)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    )
    params = (clean_sha, clean_text, folded, clean_lang, clean_eng, clean_mod, clean_sec, now_ts)

    def _write_one() -> None:
        try:
            con.execute(sql, params)
        except sqlite3.OperationalError as exc:
            low = str(exc).lower()
            if "no such table" in low or "no column named folded" in low:
                ensure_schema(con)
                con.execute(sql, params)
            else:
                raise

    _run_voice_write(con, own_tx, _write_one)


def pending(
    con: sqlite3.Connection,
    *,
    sources_dir: Path | str | None = None,
    retry: tuple[str | None, str | None] | None = None,
    newest_first: bool = False,
) -> list[dict]:
    """Distinct voice files present on disk that need transcription.

    Without `retry`, returns files lacking any row in `voice_transcripts`.
    With `retry=(engine, model)`, also includes previously failed files (`text IS NULL`)
    recorded under a different engine or model.
    """
    have = _tables(con)
    if "chat_media" not in have:
        return []
    has_vt = "voice_transcripts" in have
    has_cm_msgs = "chat_messages" in have
    vt_join = "LEFT JOIN voice_transcripts vt ON vt.sha256 = cm.sha256" if has_vt else ""
    msg_join = "LEFT JOIN chat_messages m ON m.id = cm.message_id" if (newest_first and has_cm_msgs) else ""
    args: list[str] = []
    if not has_vt:
        vt_where = ""
    elif retry is None:
        vt_where = " AND vt.sha256 IS NULL"
    else:
        eng_s = str(retry[0] or "").strip()
        mod_s = str(retry[1] or "").strip()
        vt_where = (
            " AND (vt.sha256 IS NULL OR (vt.text IS NULL"
            " AND (COALESCE(vt.engine, '') != ? OR COALESCE(vt.model, '') != ?)))"
        )
        args.extend([eng_s, mod_s])
    if newest_first:
        order_sql = (
            "ORDER BY COALESCE(MAX(m.ts), 0) DESC, MAX(cm.message_id) DESC"
            if has_cm_msgs
            else "ORDER BY MAX(cm.message_id) DESC"
        )
    else:
        order_sql = "ORDER BY MIN(cm.message_id)"
    vt_flag = "MAX(CASE WHEN vt.sha256 IS NOT NULL THEN 1 ELSE 0 END)" if has_vt else "0"
    rows = con.execute(
        f"""
        SELECT cm.sha256, MIN(cm.ext), MIN(cm.mime), MAX(cm.bytes), MAX(cm.seconds), COUNT(*), {vt_flag}
        FROM chat_media cm
        {msg_join}
        {vt_join}
        WHERE cm.kind = 'voice' AND cm.sha256 IS NOT NULL AND cm.sha256 != ''{vt_where}
        GROUP BY cm.sha256
        {order_sql}
        """,
        args,
    ).fetchall()
    out: list[dict] = []
    root = voice_dir(sources_dir).resolve()
    for sha, ext, mime, n_bytes, seconds, n_msgs, had_vt in rows:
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
            "had_row": bool(had_vt),
            "path": file_path,
        })
    return out


def _has_valid_header(file_path: Path) -> bool:
    try:
        with open(file_path, "rb") as fp:
            head = fp.read(16)
    except OSError:
        return False
    return is_readable_audio_header(head)


# After this many files in a row that the engine could not read, the run asks whether the
# fault is in the files or in the engine (`_engine_answers`).
FAIL_STREAK = 8


def _engine_answers(eng: Any) -> bool:
    """Whether the engine still reads a sound file that is certainly good (one second of
    silence made here). Tells "these files are damaged" from "the engine is broken"."""
    import tempfile
    import wave

    folder = Path(tempfile.mkdtemp(prefix="voice-probe-"))
    probe = folder / "probe.wav"
    try:
        with wave.open(str(probe), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(b"\x00\x00" * 16000)
        try:
            return isinstance(eng.transcribe(probe), dict)
        except Exception:
            return False
    finally:
        try:
            probe.unlink(missing_ok=True)
            folder.rmdir()
        except OSError:
            pass


def transcribe_pending(
    con: sqlite3.Connection,
    *,
    engine: str | Any | None = None,
    model: str | None = None,
    limit: int | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_item: Callable[[dict, str, list[dict] | None], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    sources_dir: Path | str | None = None,
    retry_failed: bool = False,
) -> dict:
    """Transcribe pending voice files newest-first, committing each result incrementally.

    Returns aggregate counts only: `{"pending", "done", "empty", "failed", "audio_seconds", "run_seconds"}`,
    plus `"why"`: `"no_engine"` or `"no_model"` when the local engine or model is absent, and
    `"engine_failing"` when the run stopped because the engine itself stopped working.
    Never calls `memoria` directly.

    A file the engine cannot read is marked as failed and not tried again with the same engine
    and model, unless `retry_failed` asks for it. So that a broken engine does not mark the
    whole archive as failed, after `FAIL_STREAK` failures in a row the engine is given a sound
    file that is certainly good: if it fails that too, the run stops and those marks are taken
    back; if it reads it, the files are the damaged ones and the run goes on.
    """
    from . import voice_engine

    started = time.monotonic()
    own_tx = not con.in_transaction
    ensure_schema(con)
    if own_tx and con.in_transaction:
        con.commit()

    st = voice_engine.status(model=model, engine=engine)
    if not st["ok"]:
        rem = pending(con, sources_dir=sources_dir, newest_first=True)
        return {
            "why": st["why"],
            "pending": len(rem),
            "done": 0,
            "empty": 0,
            "failed": 0,
            "audio_seconds": 0,
            "run_seconds": round(time.monotonic() - started, 3),
        }

    retry_key = ("", "") if retry_failed else (st["engine"], st["model"])
    all_todo = pending(con, sources_dir=sources_dir, retry=retry_key, newest_first=True)
    todo = all_todo[: max(0, int(limit))] if limit is not None else all_todo
    if not todo:
        return {
            "pending": len(all_todo),
            "done": 0,
            "empty": 0,
            "failed": 0,
            "audio_seconds": 0,
            "run_seconds": round(time.monotonic() - started, 3),
        }

    try:
        eng = voice_engine.open_engine(model=st["model"], engine=engine)
    except voice_engine.EngineUnavailableError as exc:
        return {
            "why": exc.why,
            "pending": len(all_todo),
            "done": 0,
            "empty": 0,
            "failed": 0,
            "audio_seconds": 0,
            "run_seconds": round(time.monotonic() - started, 3),
        }
    except Exception:
        return {
            "why": "model_load_failed",
            "pending": len(all_todo),
            "done": 0,
            "empty": 0,
            "failed": 0,
            "audio_seconds": 0,
            "run_seconds": round(time.monotonic() - started, 3),
        }

    done = empty = failed = audio_seconds = processed = 0
    streak: list[str] = []      # files in a row that the engine could not read
    streak_items: list[dict] = []
    engine_failing = False
    try:
        actual_key = (eng.name, eng.model)
        if not retry_failed and actual_key != retry_key:
            retry_key = actual_key
            all_todo = pending(con, sources_dir=sources_dir, retry=retry_key, newest_first=True)
            todo = all_todo[: max(0, int(limit))] if limit is not None else all_todo
        total = len(todo)
        for item in todo:
            if should_stop is not None and should_stop():
                break
            file_path: Path = item["path"]
            if not _has_valid_header(file_path):
                store_transcript(
                    con,
                    item["sha256"],
                    text=None,
                    language=None,
                    engine=eng.name,
                    model=eng.model,
                    seconds=item.get("seconds"),
                )
                failed += 1
                if on_item is not None:
                    on_item(item, "failed", None)
            else:
                try:
                    res = eng.transcribe(file_path)
                    raw_txt = res.get("text") if isinstance(res, dict) else None
                    if raw_txt is None:
                        raise ValueError("engine returned None text")
                    txt = " ".join(str(raw_txt).split())
                    lang = res.get("language") if isinstance(res, dict) else None
                    secs = clean_seconds(res.get("seconds") if isinstance(res, dict) else None) or item.get("seconds")
                except Exception:
                    store_transcript(
                        con,
                        item["sha256"],
                        text=None,
                        language=None,
                        engine=eng.name,
                        model=eng.model,
                        seconds=item.get("seconds"),
                    )
                    failed += 1
                    streak.append(item["sha256"])
                    streak_items.append(item)
                    if on_item is not None:
                        on_item(item, "failed", None)
                    if len(streak) >= FAIL_STREAK:
                        if _engine_answers(eng):
                            streak = []         # the engine is fine: those files are the damaged ones
                            streak_items = []
                        else:
                            own = not con.in_transaction
                            streak_json = json.dumps(streak)
                            _run_voice_write(
                                con,
                                own,
                                lambda: con.execute(
                                    "DELETE FROM voice_transcripts WHERE text IS NULL"
                                    " AND sha256 IN (SELECT value FROM json_each(?))",
                                    (streak_json,),
                                ),
                            )
                            failed -= len(streak)
                            processed -= len(streak) - 1
                            if on_item is not None:
                                on_item(item, "undo_streak", list(streak_items))
                            engine_failing = True
                else:
                    streak = []
                    streak_items = []
                    store_transcript(
                        con,
                        item["sha256"],
                        text=txt,
                        language=lang if txt else None,
                        engine=eng.name,
                        model=eng.model,
                        seconds=secs,
                    )
                    if secs:
                        audio_seconds += int(secs)
                    if txt:
                        done += 1
                        if on_item is not None:
                            on_item(item, "speech", None)
                    else:
                        empty += 1
                        if on_item is not None:
                            on_item(item, "empty", None)
            if engine_failing:
                break
            processed += 1
            if progress is not None:
                progress(processed, total)
    finally:
        eng.close()

    out = {
        "pending": max(0, len(all_todo) - processed),
        "done": done,
        "empty": empty,
        "failed": failed,
        "audio_seconds": audio_seconds,
        "run_seconds": round(time.monotonic() - started, 3),
    }
    if engine_failing:
        out["why"] = "engine_failing"
    return out


def auto_transcribe(
    con: sqlite3.Connection | None = None,
    *,
    engine: Any = None,
    quiet: bool = False,
    progress: Callable[[int, int], None] | None = None,
    on_item: Callable[[dict, str, list[dict] | None], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    budget_seconds: float | None = None,
) -> dict | None:
    """When `voice_auto` is enabled, transcribe newest pending voice messages within `AUTO_BUDGET_SECONDS`
    (10 minutes by default), reporting progress and stopping cooperatively if the update is cancelled,
    without ever failing an update or starting a second transcription alongside a running screen job.
    """
    from . import settings, voice_engine

    if not settings.get("voice_auto"):
        return None
    if screen_transcription_running():
        if not quiet:
            print(t("Transcrição automática de voz adiada: já há uma transcrição rodando."), flush=True)
        return {"why": "already_running", "skipped": True, "done": 0, "empty": 0, "failed": 0, "pending": 0}

    if engine is None:
        vapi = sys.modules.get("contacts.web.voice_api")
        if vapi is not None and getattr(vapi, "_ENGINE", None) is not None:
            engine = vapi._ENGINE

    own_con = con is None
    if own_con:
        if str(db.DB) != ":memory:" and not Path(db.DB).is_file():
            return None
        try:
            con = db.connect()
        except (Exception, SystemExit) as exc:
            if not quiet:
                print(
                    t("Transcrição automática de voz adiada ({error}).", error=type(exc).__name__),
                    flush=True,
                )
            return {"why": "transcribe_failed", "error": type(exc).__name__, "done": 0, "empty": 0, "failed": 0}
    try:
        if screen_transcription_running():
            rem = len(pending(con, newest_first=True))
            if not quiet:
                print(t("Transcrição automática de voz adiada: já há uma transcrição rodando."), flush=True)
            return {"why": "already_running", "skipped": True, "pending": rem, "done": 0, "empty": 0, "failed": 0}

        st = voice_engine.status(engine=engine)
        if not st["ok"]:
            if not quiet:
                print(
                    t("Transcrição automática de voz adiada ({why}).", why=st["why"]),
                    flush=True,
                )
            return {
                "why": st["why"],
                "pending": len(pending(con, newest_first=True)),
                "done": 0,
                "empty": 0,
                "failed": 0,
            }
        todo = pending(con, retry=(st["engine"], st["model"]), newest_first=True)
        if not todo:
            return {"pending": 0, "done": 0, "empty": 0, "failed": 0}
        if should_stop is not None and should_stop():
            return {"why": "stopped", "stopped": True, "pending": len(todo), "done": 0, "empty": 0, "failed": 0}

        budget = AUTO_BUDGET_SECONDS if budget_seconds is None else max(0.0, float(budget_seconds))
        started = time.monotonic()
        deadline = started + budget
        stop_reason: str | None = None

        def _auto_should_stop() -> bool:
            nonlocal stop_reason
            if should_stop is not None and should_stop():
                stop_reason = "stopped"
                return True
            if time.monotonic() >= deadline:
                stop_reason = "time_budget"
                return True
            return False

        def _on_progress(done_n: int, total_n: int) -> None:
            if progress is not None:
                progress(done_n, total_n)
            if not quiet:
                step = 1 if total_n <= 20 else max(10, total_n // 20)
                if done_n == total_n or done_n % step == 0:
                    print(
                        "  "
                        + t(
                            "{done} de {total} áudios processados ({secs} s)…",
                            done=i18n.fmt_num(done_n),
                            total=i18n.fmt_num(total_n),
                            secs=i18n.fmt_num(time.monotonic() - started, 1),
                        ),
                        flush=True,
                    )

        if not quiet:
            label = t("mensagens de voz novas (voice_auto)")
            print(f"\n=== {label}", flush=True)
        if progress is not None:
            progress(0, len(todo))
        with _claim_auto_transcription():
            res = transcribe_pending(
                con,
                engine=engine,
                model=st["model"],
                progress=_on_progress,
                on_item=on_item,
                should_stop=_auto_should_stop,
            )
        if not res.get("why") and res.get("pending", 0) > 0:
            if stop_reason == "stopped":
                res["stopped"] = True
                res["why"] = "stopped"
            elif stop_reason == "time_budget":
                res["budget_reached"] = True
                res["why"] = "time_budget"
        if not quiet:
            print(
                t(
                    "Transcrição concluída ({engine}, {model}): {done} com fala, {empty} sem fala, "
                    "{failed} falhas, {pending} pendentes ({audio_s} s de áudio em {run_s} s).",
                    engine=st["engine"],
                    model=st["model"],
                    done=i18n.fmt_num(res["done"]),
                    empty=i18n.fmt_num(res["empty"]),
                    failed=i18n.fmt_num(res["failed"]),
                    pending=i18n.fmt_num(res["pending"]),
                    audio_s=i18n.fmt_num(res["audio_seconds"]),
                    run_s=i18n.fmt_num(res["run_seconds"], 1),
                ),
                flush=True,
            )
            if res.get("why") == "time_budget":
                print(
                    t(
                        "Orçamento de tempo da transcrição automática atingido ({mins} min): {pending} áudios ficam para a próxima atualização.",
                        mins=i18n.fmt_num(max(1, round(budget / 60))),
                        pending=i18n.fmt_num(res["pending"]),
                    ),
                    flush=True,
                )
        return res
    except KeyboardInterrupt:
        if con is not None and con.in_transaction:
            with contextlib.suppress(Exception):
                con.rollback()
        raise
    except (Exception, SystemExit) as exc:
        if con is not None and con.in_transaction:
            with contextlib.suppress(Exception):
                con.rollback()
        if not quiet:
            print(
                t("Transcrição automática de voz adiada ({error}).", error=type(exc).__name__),
                flush=True,
            )
        return {"why": "transcribe_failed", "error": type(exc).__name__, "done": 0, "empty": 0, "failed": 0}
    finally:
        if own_con and con is not None:
            with contextlib.suppress(Exception):
                con.close()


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


# --- command line ------------------------------------------------------------------


def _engine_status_line(eng_status: dict, requested_model: str | None) -> str:
    if eng_status["ok"]:
        if eng_status.get("why") == "fallback_model" and eng_status.get("missing_model"):
            return t(
                "Motor de transcrição neste computador: {engine} (usando {model}; o modelo preferido {missing} não está no disco).",
                engine=eng_status["engine"],
                model=eng_status["model"],
                missing=eng_status["missing_model"],
            )
        return t(
            "Motor de transcrição neste computador: {engine} (modelo {model}).",
            engine=eng_status["engine"],
            model=eng_status["model"],
        )
    if eng_status["why"] == "no_engine":
        return t(
            "Falta o motor de transcrição neste computador ({engine} não está instalado).",
            engine=eng_status["engine"],
        )
    if requested_model:
        return t(
            "Falta o modelo {model} no disco deste computador (motor {engine}).",
            model=requested_model,
            engine=eng_status["engine"],
        )
    return t(
        "Falta um modelo Whisper no disco deste computador (motor {engine}).",
        engine=eng_status["engine"],
    )


def print_status(con: sqlite3.Connection, *, model: str | None = None, engine: Any = None) -> dict:
    """Print aggregate voice message counts and local transcription engine availability."""
    from . import voice_engine

    st_map = stats(con)
    total_msgs = sum(s["messages"] for s in st_map.values())
    with_file = sum(s["with_file"] for s in st_map.values())
    transcribed = sum(s["transcribed"] for s in st_map.values())
    eng_status = voice_engine.status(model=model, engine=engine)
    retry_key = (eng_status["engine"], eng_status["model"]) if eng_status["ok"] else None
    pend = pending(con, retry=retry_key)
    n_pending = len(pend)
    pending_hours = sum(p["seconds"] or 0 for p in pend) / 3600.0
    print(
        t(
            "Mensagens de voz: {messages} ({with_file} com arquivo, {transcribed} transcritas); "
            "pendentes: {pending} ({hours} h de áudio).",
            messages=i18n.fmt_num(total_msgs),
            with_file=i18n.fmt_num(with_file),
            transcribed=i18n.fmt_num(transcribed),
            pending=i18n.fmt_num(n_pending),
            hours=i18n.fmt_num(pending_hours, 1),
        )
    )
    print(_engine_status_line(eng_status, model))
    return {
        "messages": total_msgs,
        "with_file": with_file,
        "transcribed": transcribed,
        "pending": n_pending,
        "pending_hours": pending_hours,
        "engine": eng_status,
    }


def register(sub) -> list[str]:
    p = sub.add_parser(
        "voz",
        help=N_("estado das mensagens de voz e transcrição neste computador (só números)"),
    )
    p.add_argument(
        "--transcrever",
        action="store_true",
        help=N_("transcreve os áudios pendentes neste computador e atualiza a busca do Perguntar"),
    )
    p.add_argument(
        "--limite",
        type=int,
        default=None,
        metavar="N",
        help=N_("no máximo N áudios nesta rodada (os mais recentes primeiro)"),
    )
    p.add_argument(
        "--modelo",
        default=None,
        metavar="NOME",
        help=N_("modelo Whisper local a usar (padrão: o melhor já instalado neste computador)"),
    )
    p.add_argument(
        "--refazer-falhas",
        action="store_true",
        help=N_("tenta de novo também os áudios que já falharam com este motor e modelo"),
    )
    return ["voz"]


def run(args, *, engine: Any = None) -> dict:
    from . import memoria, voice_engine

    req_model = getattr(args, "modelo", None)
    limit = getattr(args, "limite", None)
    retry_failed = bool(getattr(args, "refazer_falhas", False))
    do_transcribe = bool(getattr(args, "transcrever", False)) or retry_failed

    con = db.connect()
    try:
        if not do_transcribe:
            return print_status(con, model=req_model, engine=engine)

        eng_status = voice_engine.status(model=req_model, engine=engine)
        if not eng_status["ok"]:
            res = transcribe_pending(con, engine=engine, model=req_model, limit=limit)
            print_status(con, model=req_model, engine=engine)
            return res

        ensure_schema(con)
        if con.in_transaction:
            con.commit()
        before_done = int(
            con.execute(
                "SELECT COUNT(*) FROM voice_transcripts WHERE text IS NOT NULL AND text != ''"
            ).fetchone()[0]
        )
        started = time.monotonic()

        def on_progress(done_n: int, total_n: int) -> None:
            step = 1 if total_n <= 20 else max(10, total_n // 20)
            if done_n == total_n or done_n % step == 0:
                print(
                    "  "
                    + t(
                        "{done} de {total} áudios processados ({secs} s)…",
                        done=i18n.fmt_num(done_n),
                        total=i18n.fmt_num(total_n),
                        secs=i18n.fmt_num(time.monotonic() - started, 1),
                    ),
                    flush=True,
                )

        try:
            res = transcribe_pending(
                con,
                engine=engine,
                model=req_model,
                limit=limit,
                progress=on_progress,
                retry_failed=retry_failed,
            )
        except KeyboardInterrupt:
            if con.in_transaction:
                con.rollback()
            after_done = int(
                con.execute(
                    "SELECT COUNT(*) FROM voice_transcripts WHERE text IS NOT NULL AND text != ''"
                ).fetchone()[0]
            )
            saved_now = max(0, after_done - before_done)
            rem_now = len(pending(con, retry=(eng_status["engine"], eng_status["model"])))
            print(
                t(
                    "Transcrição interrompida: {done} com fala gravadas; {pending} pendentes.",
                    done=i18n.fmt_num(saved_now),
                    pending=i18n.fmt_num(rem_now),
                ),
                flush=True,
            )
            if saved_now > 0:
                memoria.refresh(con=con, quiet=False)
            return {"interrupted": True, "done": saved_now, "pending": rem_now}
        except BaseException:
            if con.in_transaction:
                with contextlib.suppress(Exception):
                    con.rollback()
            with contextlib.suppress(Exception):
                after_err = int(
                    con.execute(
                        "SELECT COUNT(*) FROM voice_transcripts WHERE text IS NOT NULL AND text != ''"
                    ).fetchone()[0]
                )
                if after_err > before_done:
                    memoria.refresh(con=con, quiet=True)
            raise

        print(
            t(
                "Transcrição concluída ({engine}, {model}): {done} com fala, {empty} sem fala, "
                "{failed} falhas, {pending} pendentes ({audio_s} s de áudio em {run_s} s).",
                engine=eng_status["engine"],
                model=eng_status["model"],
                done=i18n.fmt_num(res["done"]),
                empty=i18n.fmt_num(res["empty"]),
                failed=i18n.fmt_num(res["failed"]),
                pending=i18n.fmt_num(res["pending"]),
                audio_s=i18n.fmt_num(res["audio_seconds"]),
                run_s=i18n.fmt_num(res["run_seconds"], 1),
            )
        )
        if res.get("why") == "engine_failing":
            print(
                t(
                    "A transcrição parou: o motor deixou de funcionar ({n} áudios seguidos sem conseguir ler). "
                    "Esses áudios continuam na fila, nada foi marcado como falha.",
                    n=i18n.fmt_num(FAIL_STREAK),
                )
            )
        if res.get("done", 0) > 0:
            memoria.refresh(con=con, quiet=False)
        return res
    finally:
        con.close()
