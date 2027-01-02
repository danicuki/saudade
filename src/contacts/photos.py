"""Local contact photos: address-book vCards, per-identity folders, and WhatsApp profiles.

Builds the recomputable `photos(identity_id, source, file, sha256, bytes, updated_at)` table and
stores validated image bytes content-addressed under `data/fotos/<sha256[:2]>/<sha256>.<ext>`.
Nothing is fetched over the network (vCard HTTP URIs are ignored), no face comparison runs, and
a rebuild with no changes neither rewrites image files nor rewrites the SQLite table.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import quopri
import re
import secrets
import sqlite3
import threading
from collections import Counter
from pathlib import Path
from urllib.parse import unquote_to_bytes

from . import db, i18n, settings
from .i18n import t
from .phones import normalize_phone
from .vcard import _CARD, _is_qp, _unescape, read_text

MAX_BYTES = 2 * 1024 * 1024  # 2 MB ceiling per image
APPLE_EPOCH = 978307200  # Core Data epoch (2001-01-01 UTC)
PHOTO_SOURCES = ("agenda", "whatsapp", "linkedin", "twitter", "pasta")
FOLDER_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
WA_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".thumb")

PHOTOS_TABLES = ("photos",)
PHOTOS_SCHEMA = """
CREATE TABLE photos (
    identity_id INTEGER NOT NULL,
    source TEXT NOT NULL,        -- agenda | whatsapp | linkedin | twitter | pasta
    file TEXT NOT NULL,          -- relative to fotos_dir(): <sha256[:2]>/<sha256>.<ext>
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX idx_photos_identity ON photos(identity_id);
"""

_DATA_IMAGE_RE = re.compile(r"^data:image/[a-z0-9.+-]+((?:;[a-z0-9.+-]+(?:=[^;,]*)?)*),(.*)$", re.I | re.S)
_WA_NAME_RE = re.compile(r"^(\d+)-(\d+)\.(thumb|jpe?g|png|webp)$", re.I)


def fotos_dir(db_path: Path | str | None = None) -> Path:
    """Content-addressed photo folder for `db_path` (default: `db.DB`): `data/fotos/` for
    `contacts.db`, and `<stem>.fotos/` beside any other database (demo, scratch tests), so a
    non-default database never reads, writes or prunes the owner's `data/fotos/`."""
    base = Path(db.DB if db_path is None else db_path)
    if str(base) == ":memory:":
        return Path(db.DATA) / "fotos"
    return base.with_name("fotos" if base.name == "contacts.db" else f"{base.stem}.fotos")


def detect_image(raw: bytes | bytearray) -> tuple[str, str] | None:
    """Validate magic header and <= 2 MB ceiling -> (ext, content_type) or None."""
    if not isinstance(raw, (bytes, bytearray)) or not (0 < len(raw) <= MAX_BYTES):
        return None
    head = bytes(raw[:12])
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if head.startswith(b"\x89PNG"):
        return "png", "image/png"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def _read_valid_file(path: Path) -> tuple[bytes, int] | None:
    """Read `path` if it is a regular file <= 2 MB with a valid JPEG/PNG/WEBP header."""
    try:
        st = path.stat()
        if not (0 < st.st_size <= MAX_BYTES):
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if detect_image(raw) is None:
        return None
    return raw, int(st.st_mtime)


def store_bytes(raw: bytes, root: Path | None = None) -> tuple[str, str, int, str] | None:
    """Store validated image bytes under `<root>/<sha[:2]>/<sha>.<ext>` without rewriting an
    existing file. Returns `(rel_path, sha256, n_bytes, content_type)`, or None if invalid."""
    info = detect_image(raw)
    if info is None:
        return None
    ext, ctype = info
    sha = hashlib.sha256(raw).hexdigest()
    rel = f"{sha[:2]}/{sha}.{ext}"
    folder = fotos_dir() if root is None else Path(root)
    dest = folder / sha[:2] / f"{sha}.{ext}"
    try:
        if dest.is_file() and dest.stat().st_size == len(raw):
            return rel, sha, len(raw), ctype
    except OSError:
        pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            out.write(raw)
        os.replace(tmp, dest)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
    return rel, sha, len(raw), ctype


def _email(value: str) -> str | None:
    value = value.strip().strip("<>").lower()
    local, at, domain = value.partition("@")
    return value if at and local and "." in domain and " " not in value else None


# ---------------------------------------------------------------- vCard (address book)


def _is_b64(params: list[str]) -> bool:
    for p in params:
        u = p.strip().upper()
        if u in ("BASE64", "B", "ENCODING=BASE64", "ENCODING=B"):
            return True
    return False


def _vcard_lines(text: str) -> list[str]:
    """Unfold physical vCard lines, handling RFC space/tab folding, vCard 2.1 quoted-printable
    soft breaks, and vCard 2.1 unindented multiline BASE64 blocks (which end on a blank line
    or at the next `NAME:VALUE` property)."""
    out: list[str] = []
    parts: list[str] = []
    qp: bool | None = None
    b64: bool | None = None
    soft = False
    for line in text.splitlines():
        if parts and soft:
            parts[-1] = parts[-1][:-1]
            parts.append(line)
        elif parts and line[:1] in (" ", "\t"):
            parts.append(line[1:])
        elif parts and b64 and not line.strip():
            # Blank line terminates a vCard 2.1 multiline BASE64 value.
            out.append("".join(parts))
            parts, qp, b64 = [], None, None
            soft = False
            continue
        elif parts and b64 and ":" not in line:
            # Unindented vCard 2.1 base64 continuation line (base64 alphabet has no ':').
            parts.append(line.strip())
        else:
            if parts:
                out.append("".join(parts))
            if not line.strip():
                parts, qp, b64 = [], None, None
                soft = False
                continue
            parts, qp, b64 = [line], None, None
        if qp is None and parts and ":" in parts[0]:
            _name, *params = "".join(parts).split(":", 1)[0].split(";")
            qp = _is_qp(params)
            b64 = _is_b64(params)
        soft = bool(qp) and bool(parts) and parts[-1].endswith("=")
    if parts:
        out.append("".join(parts))
    return out


def _decode_data_uri(value: str) -> bytes | None:
    m = _DATA_IMAGE_RE.match(value.strip())
    if not m:
        return None
    meta, payload = m.group(1), m.group(2)
    is_base64 = any(part.strip().lower() == "base64" for part in meta.split(";") if part)
    if is_base64:
        compact = re.sub(r"\s+", "", payload)
        if not compact or len(compact) > (MAX_BYTES * 4 // 3) + 4096:
            return None
        try:
            return base64.b64decode(compact, validate=False)
        except (binascii.Error, ValueError):
            return None
    raw = unquote_to_bytes(payload)
    return raw if len(raw) <= MAX_BYTES else None


def _decode_vcard_photo(params: list[str], value: str) -> bytes | None:
    val = value.strip()
    if not val:
        return None
    low = val.lower()
    if low.startswith("data:image/"):
        raw = _decode_data_uri(val)
        return raw if raw and detect_image(raw) else None
    if low.startswith(("http://", "https://", "ftp://", "file:")):
        return None
    for p in params:
        u = p.strip().upper()
        if u in ("VALUE=URI", "VALUE=URL"):
            return None
    compact = re.sub(r"\s+", "", val)
    if not compact or len(compact) > (MAX_BYTES * 4 // 3) + 4096:
        return None
    # Pad missing '=' if an exporter stripped trailing padding.
    rem = len(compact) % 4
    if rem:
        compact += "=" * (4 - rem)
    try:
        raw = base64.b64decode(compact, validate=False)
    except (binascii.Error, ValueError):
        return None
    return raw if detect_image(raw) else None


def _parse_vcard_photos(text: str, region: str) -> list[tuple[list[tuple[str, str]], bytes]]:
    """Extract `([(kind, canonical_value), ...], image_bytes)` for every vCard with a valid photo."""
    unfolded = "\n".join(_vcard_lines(text))
    found: list[tuple[list[tuple[str, str]], bytes]] = []
    for block in _CARD.findall(unfolded):
        phones: list[str] = []
        emails: list[str] = []
        photo_raw: bytes | None = None
        for line in block.splitlines():
            head, sep, value = line.partition(":")
            if not sep:
                continue
            name, *params = head.split(";")
            _group, _, prop = name.rpartition(".")
            prop = prop.upper()
            if _is_qp(params) and prop != "PHOTO":
                value = quopri.decodestring(value.encode()).decode("utf-8", "replace")
            if prop == "TEL":
                if phone := normalize_phone(_unescape(value), region):
                    phones.append(phone)
            elif prop == "EMAIL":
                if email := _email(_unescape(value)):
                    emails.append(email)
            elif prop == "PHOTO" and photo_raw is None:
                photo_raw = _decode_vcard_photo(params, value)
        if photo_raw is None:
            continue
        idents = list(dict.fromkeys([*(("phone", p) for p in phones), *(("email", e) for e in emails)]))
        if idents:
            found.append((idents, photo_raw))
    return found


def _put_candidate(candidates: dict[tuple[int, str], tuple[int, bytes]],
                   iid: int, source: str, updated_at: int, raw: bytes) -> None:
    prev = candidates.get((iid, source))
    if prev is None or updated_at >= prev[0]:
        candidates[(iid, source)] = (updated_at, raw)


def _collect_agenda(con: sqlite3.Connection, src_root: Path, region: str,
                    candidates: dict[tuple[int, str], tuple[int, bytes]]) -> None:
    folder = src_root / "contacts"
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.vcf")):
        try:
            mtime = int(path.stat().st_mtime)
            text = read_text(path.read_bytes())
        except OSError:
            continue
        for idents, raw in _parse_vcard_photos(text, region):
            for kind, val in idents:
                iid = db.identity_id(con, kind, val)
                _put_candidate(candidates, iid, "agenda", mtime, raw)


# ---------------------------------------------------------------- sources/fotos/<kind>/<name>.<ext>


def safe_identity_filename(value: str) -> str:
    """How external photo downloaders name an identity file under `sources/fotos/<kind>/`."""
    return re.sub(r"[^\w.-]", "_", value)


def _collect_folders(con: sqlite3.Connection, src_root: Path, region: str,
                     candidates: dict[tuple[int, str], tuple[int, bytes]]) -> None:
    base = src_root / "fotos"
    if not base.is_dir():
        return
    for kind_dir in sorted(base.iterdir()):
        if not kind_dir.is_dir():
            continue
        kind = kind_dir.name.strip().lower()
        if not kind:
            continue
        photo_source = kind if kind in ("linkedin", "twitter") else "pasta"
        by_safe: dict[str, list[int]] = {}
        by_safe_low: dict[str, list[int]] = {}
        for iid, val in con.execute("SELECT id, value FROM identities WHERE kind = ? ORDER BY id", (kind,)):
            safe = safe_identity_filename(val)
            by_safe.setdefault(safe, []).append(iid)
            by_safe_low.setdefault(safe.lower(), []).append(iid)

        for file in sorted(kind_dir.iterdir()):
            if not file.is_file() or file.suffix.lower() not in FOLDER_EXTS:
                continue
            loaded = _read_valid_file(file)
            if loaded is None:
                continue
            raw, mtime = loaded
            stem = file.stem
            iids = by_safe.get(stem) or by_safe_low.get(stem.lower())
            if not iids:
                if kind == "phone":
                    norm = normalize_phone(stem, region) or normalize_phone("+" + stem.lstrip("_+"), region)
                    iids = [db.identity_id(con, "phone", norm)] if norm else []
                elif kind == "email":
                    em = _email(stem)
                    iids = [db.identity_id(con, "email", em)] if em else []
                else:
                    canonical = stem.lower() if kind == "linkedin" else stem
                    iids = [db.identity_id(con, kind, canonical)] if canonical else []
            for iid in iids:
                _put_candidate(candidates, iid, photo_source, mtime, raw)


# ---------------------------------------------------------------- WhatsApp


def _wa_ts(raw_ts, fallback_mtime: int) -> int:
    """Convert Core Data / Unix / filename stamp to a comparable epoch integer."""
    if raw_ts is not None:
        try:
            val = int(float(raw_ts))
            if val > 0:
                return val + APPLE_EPOCH if val < APPLE_EPOCH else val
        except (TypeError, ValueError):
            pass
    return fallback_mtime


def _strip_wa_ext(name: str) -> tuple[str, int]:
    """`(stem_without_known_ext, quality_rank)` where full `.jpg/.png/.webp` ranks above `.thumb`."""
    low = name.lower()
    for rank, ext in enumerate(WA_EXTS):
        if low.endswith(ext):
            return name[: len(name) - len(ext)], len(WA_EXTS) - rank
    return name, 0


def _index_wa_files(folder: Path) -> tuple[list[Path], dict[str, Path], dict[str, Path], dict[str, Path], dict[str, Path]]:
    """Index image candidates under `folder/Profile` (and `folder/Media/Profile` if present)."""
    root = folder.resolve()
    profile_files: list[Path] = []
    by_rel: dict[str, Path] = {}
    by_rel_stem: dict[str, tuple[int, int, Path]] = {}
    by_name: dict[str, Path] = {}
    by_stem: dict[str, tuple[int, int, Path]] = {}

    for sub in (folder / "Profile", folder / "Media" / "Profile"):
        if not sub.is_dir():
            continue
        is_primary_profile = sub.name == "Profile" and sub.parent == folder
        for entry in sorted(sub.rglob("*")):
            try:
                resolved = entry.resolve()
                if root not in resolved.parents or not resolved.is_file():
                    continue
                mtime = int(resolved.stat().st_mtime)
            except OSError:
                continue
            if is_primary_profile and entry.parent == sub:
                profile_files.append(resolved)
            rel = resolved.relative_to(root).as_posix()
            by_rel[rel] = resolved
            rel_stem, q = _strip_wa_ext(rel)
            prev_rel = by_rel_stem.get(rel_stem)
            if prev_rel is None or (q, mtime) >= (prev_rel[0], prev_rel[1]):
                by_rel_stem[rel_stem] = (q, mtime, resolved)
            by_name.setdefault(entry.name, resolved)
            stem, sq = _strip_wa_ext(entry.name)
            prev_stem = by_stem.get(stem)
            if prev_stem is None or (sq, mtime) >= (prev_stem[0], prev_stem[1]):
                by_stem[stem] = (sq, mtime, resolved)

    return (
        profile_files,
        by_rel,
        {k: v[2] for k, v in by_rel_stem.items()},
        by_name,
        {k: v[2] for k, v in by_stem.items()},
    )


def _resolve_wa_zpath(folder: Path, zpath: str,
                      by_rel: dict[str, Path], by_rel_stem: dict[str, Path],
                      by_name: dict[str, Path], by_stem: dict[str, Path]) -> Path | None:
    clean = zpath.strip().lstrip("/\\").replace("\\", "/")
    if not clean or "\x00" in clean:
        return None
    if hit := by_rel.get(clean) or by_rel_stem.get(_strip_wa_ext(clean)[0]):
        return hit
    base_name = clean.rsplit("/", 1)[-1]
    base_stem = _strip_wa_ext(base_name)[0]
    if hit := by_name.get(base_name) or by_stem.get(base_stem):
        return hit
    # Fallback: arbitrary relative path inside `folder` (with or without extension). Many ZPATH
    # values are not paths at all (an opaque picture id, hundreds of characters long): only a
    # name the file system could hold is tried, and any error on the way means "not here".
    if not by_rel or len(clean) > 255 or any(len(part) > 255 for part in clean.split("/")):
        return None
    root = folder.resolve()
    for suffix in ("", *WA_EXTS):
        try:
            cand = (folder / (clean + suffix)).resolve()
            if root in cand.parents and cand.is_file():
                return cand
        except (OSError, ValueError):
            continue
    return None


def _collect_whatsapp(con: sqlite3.Connection, src_root: Path,
                      candidates: dict[tuple[int, str], tuple[int, bytes]]) -> None:
    folders = [
        f for f in (src_root / "whatsapp", src_root / "relay" / "whatsapp")
        if (f / "ChatStorage.sqlite").is_file() or (f / "Profile").is_dir()
    ]
    if not folders:
        return

    # Build lid -> phone JID map across both copies' ContactsV2.sqlite (newest copy wins).
    lid_phone: dict[str, str] = {}
    for folder in folders:
        cv2 = folder / "ContactsV2.sqlite"
        if not cv2.is_file():
            continue
        try:
            csrc = db.read_only(cv2)
        except sqlite3.Error:
            continue
        try:
            tables = {r[0] for r in csrc.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "ZWAADDRESSBOOKCONTACT" in tables:
                cols = {r[1] for r in csrc.execute("PRAGMA table_info(ZWAADDRESSBOOKCONTACT)")}
                if {"ZWHATSAPPID", "ZLID"} <= cols:
                    for jid, lid in csrc.execute("SELECT ZWHATSAPPID, ZLID FROM ZWAADDRESSBOOKCONTACT"):
                        if jid and jid.endswith("@s.whatsapp.net") and lid:
                            lid_s = str(lid).strip()
                            if lid_s:
                                lid_phone[lid_s] = jid
                                lid_phone[lid_s if "@" in lid_s else f"{lid_s}@lid"] = jid
        finally:
            csrc.close()

    known_lids = {
        val.removeprefix("lid:")
        for (val,) in con.execute("SELECT value FROM identities WHERE kind = 'whatsapp' AND value LIKE 'lid:%'")
    }
    known_phones = {
        val for (val,) in con.execute("SELECT value FROM identities WHERE kind = 'phone'")
    }

    best_by_jid: dict[str, tuple[int, bytes]] = {}

    def record_jid(raw_jid: str, ts: int, raw: bytes) -> None:
        jid = lid_phone.get(raw_jid, raw_jid)
        user, _, server = jid.partition("@")
        user = user.split(":")[0].strip()
        if not user or server not in ("s.whatsapp.net", "lid"):
            return
        canonical = f"{user}@{server}"
        canonical = lid_phone.get(canonical, canonical)
        prev = best_by_jid.get(canonical)
        if prev is None or ts >= prev[0]:
            best_by_jid[canonical] = (ts, raw)

    for folder in folders:
        profile_files, by_rel, by_rel_stem, by_name, by_stem = _index_wa_files(folder)
        matched_files: set[Path] = set()
        excluded_users: set[str] = set()

        chat_db = folder / "ChatStorage.sqlite"
        if chat_db.is_file():
            try:
                src = db.read_only(chat_db)
            except sqlite3.Error:
                src = None
            if src is not None:
                try:
                    tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                    if "ZWACHATSESSION" in tables:
                        cols = {r[1] for r in src.execute("PRAGMA table_info(ZWACHATSESSION)")}
                        if "ZCONTACTJID" in cols:
                            for (jid,) in src.execute("SELECT ZCONTACTJID FROM ZWACHATSESSION WHERE ZCONTACTJID IS NOT NULL"):
                                user, _, server = str(jid).partition("@")
                                if server and server not in ("s.whatsapp.net", "lid"):
                                    excluded_users.add(user.split(":")[0])
                    if "ZWAPROFILEPICTUREITEM" in tables:
                        cols = {r[1] for r in src.execute("PRAGMA table_info(ZWAPROFILEPICTUREITEM)")}
                        sel_date = "ZREQUESTDATE" if "ZREQUESTDATE" in cols else "NULL"
                        sel_path = "ZPATH" if "ZPATH" in cols else "NULL"
                        if "ZJID" in cols:
                            for jid, zpath, req_date in src.execute(
                                f"SELECT ZJID, {sel_path}, {sel_date} FROM ZWAPROFILEPICTUREITEM WHERE ZJID IS NOT NULL"
                            ):
                                jid_s = str(jid).strip()
                                user, _, server = jid_s.partition("@")
                                file = (
                                    _resolve_wa_zpath(folder, str(zpath), by_rel, by_rel_stem, by_name, by_stem)
                                    if zpath else None
                                )
                                if server not in ("s.whatsapp.net", "lid"):
                                    if user:
                                        excluded_users.add(user.split(":")[0])
                                    if file is not None:
                                        matched_files.add(file)
                                    continue
                                if file is None:
                                    continue
                                matched_files.add(file)
                                loaded = _read_valid_file(file)
                                if loaded is None:
                                    continue
                                raw, mtime = loaded
                                record_jid(jid_s, _wa_ts(req_date, mtime), raw)
                finally:
                    src.close()

        # Fallback (2): files in Profile/ with no matching ZWAPROFILEPICTUREITEM row.
        for file in profile_files:
            if file in matched_files:
                continue
            m = _WA_NAME_RE.match(file.name)
            if not m:
                continue
            digits, stamp = m.group(1), int(m.group(2))
            if digits in excluded_users:
                continue
            loaded = _read_valid_file(file)
            if loaded is None:
                continue
            raw, mtime = loaded
            ts = _wa_ts(stamp, mtime)
            if f"{digits}@lid" in lid_phone:
                jid = lid_phone[f"{digits}@lid"]
            elif digits in known_lids:
                jid = f"{digits}@lid"
            elif (phone := normalize_phone("+" + digits)) and phone in known_phones:
                jid = f"{digits}@s.whatsapp.net"
            elif normalize_phone("+" + digits):
                jid = f"{digits}@s.whatsapp.net"
            else:
                jid = f"{digits}@lid"
            record_jid(jid, ts, raw)

    for jid, (ts, raw) in best_by_jid.items():
        user, _, server = jid.partition("@")
        user = user.split(":")[0]
        if server == "s.whatsapp.net":
            phone = normalize_phone("+" + user)
            iid = db.identity_id(con, *([("phone", phone)] if phone else [("whatsapp", user)])[0])
        elif server == "lid":
            iid = db.identity_id(con, "whatsapp", "lid:" + user)
        else:
            continue
        _put_candidate(candidates, iid, "whatsapp", ts, raw)


# ---------------------------------------------------------------- build & orphan cleanup


def _prune_orphans(root: Path, used_files: set[str]) -> int:
    """Remove any file under `root` not referenced by `used_files`, and empty shard folders."""
    if not root.is_dir():
        return 0
    removed = 0
    base = root.resolve()
    for entry in sorted(base.rglob("*"), reverse=True):
        try:
            if entry.is_symlink() or entry.is_file():
                rel = entry.relative_to(base).as_posix()
                if rel not in used_files:
                    entry.unlink()
                    removed += 1
            elif entry.is_dir() and entry != base:
                with contextlib.suppress(OSError):
                    entry.rmdir()
        except OSError:
            continue
    return removed


def build(con: sqlite3.Connection | None = None, *,
          sources_dir: Path | None = None,
          out_dir: Path | None = None,
          quiet: bool = False) -> dict[str, int]:
    """Rebuild the `photos` table and `data/fotos/` from local sources. Idempotent: when
    nothing changed on disk, neither the image files nor the SQLite table are rewritten."""
    own_con = con is None
    if own_con:
        con = db.connect()
    try:
        src_root = Path(db.SOURCES if sources_dir is None else sources_dir)
        dest_root = fotos_dir() if out_dir is None else Path(out_dir)
        region = settings.get("default_region")

        candidates: dict[tuple[int, str], tuple[int, bytes]] = {}
        _collect_agenda(con, src_root, region, candidates)
        _collect_folders(con, src_root, region, candidates)
        _collect_whatsapp(con, src_root, candidates)

        # Store distinct image blobs once by content sha256.
        stored_cache: dict[bytes, tuple[str, str, int]] = {}
        rows: list[tuple[int, str, str, str, int, int]] = []
        by_source: Counter[str] = Counter()
        for (iid, source), (updated_at, raw) in sorted(candidates.items()):
            cached = stored_cache.get(raw)
            if cached is None:
                res = store_bytes(raw, dest_root)
                if res is None:
                    continue
                rel, sha, size, _ctype = res
                cached = (rel, sha, size)
                stored_cache[raw] = cached
            rel, sha, size = cached
            rows.append((iid, source, rel, sha, size, int(updated_at)))
            by_source[source] += 1

        rows.sort()
        existing_tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        same_rows = False
        if "photos" in existing_tables:
            current = con.execute(
                "SELECT identity_id, source, file, sha256, bytes, updated_at FROM photos"
                " ORDER BY identity_id, source, file, sha256, bytes, updated_at"
            ).fetchall()
            same_rows = current == rows

        if not same_rows:
            db.reset(con, PHOTOS_TABLES, PHOTOS_SCHEMA)
            if rows:
                con.executemany(
                    "INSERT INTO photos(identity_id, source, file, sha256, bytes, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    rows,
                )
        con.commit()  # always: looking an identity up opens a transaction, which would hold what follows

        used_files = {r[2] for r in rows}
        pruned = _prune_orphans(dest_root, used_files)

        counts = {s: by_source.get(s, 0) for s in PHOTO_SOURCES}
        counts["total"] = len(rows)
        counts["files"] = len(used_files)
        counts["pruned"] = pruned
        if not quiet:
            parts = [f"{s} {i18n.fmt_num(counts[s])}" for s in PHOTO_SOURCES if counts[s]]
            if parts:
                print(t("Fotos: {links} vínculos ({files} arquivos) — {parts}.",
                        links=i18n.fmt_num(len(rows)), files=i18n.fmt_num(len(used_files)),
                        parts=", ".join(parts)))
            else:
                print(t("Fotos: nenhuma foto encontrada nas fontes locais."))
        return counts
    finally:
        if own_con and con is not None:
            con.close()


def import_photos(con: sqlite3.Connection, sources_dir: Path | None = None) -> dict[str, int] | None:
    """Fault-isolated entry point for `sources.import_all`: logs error type only on failure."""
    try:
        return build(con, sources_dir=sources_dir)
    except Exception as exc:
        with contextlib.suppress(sqlite3.Error):
            con.rollback()
        print(t("Fotos: falhou ({error}); mantendo o que já foi importado", error=type(exc).__name__))
        return None


# ---------------------------------------------------------------- query & serving helpers


def active_sources() -> list[str]:
    """Enabled photo sources in preference order; empty when `show_photos` is off."""
    if not settings.get("show_photos"):
        return []
    return [s for s in settings.get("photo_sources") if isinstance(s, str) and s in PHOTO_SOURCES]


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}


def pick_for_people(con: sqlite3.Connection, pids) -> dict[int, dict]:
    """Batch-pick the winning `photos` row per person in ONE SQL query, honouring `show_photos`,
    the order of `photo_sources`, and `updated_at DESC` within the same source."""
    ids = sorted({int(p) for p in pids if p is not None})
    sources = active_sources()
    if not ids or not sources:
        return {}
    have = _tables(con)
    if not {"photos", "person_identities"} <= have:
        return {}
    rank = {s: idx for idx, s in enumerate(sources)}
    best: dict[int, tuple[tuple[int, int, str], dict]] = {}
    for pid, source, file_rel, sha, size, updated_at in con.execute(
        "SELECT pi.person_id, ph.source, ph.file, ph.sha256, ph.bytes, ph.updated_at"
        " FROM person_identities pi JOIN photos ph ON ph.identity_id = pi.identity_id"
        " WHERE pi.person_id IN (SELECT value FROM json_each(?))"
        "   AND ph.source IN (SELECT value FROM json_each(?))",
        (json.dumps(ids), json.dumps(sources)),
    ):
        s_rank = rank.get(source)
        if s_rank is None:
            continue
        key = (s_rank, -(int(updated_at or 0)), str(sha or ""))
        prev = best.get(pid)
        if prev is None or key < prev[0]:
            best[pid] = (
                key,
                {"source": source, "file": file_rel, "sha256": sha, "bytes": size, "updated_at": updated_at},
            )
    return {pid: entry for pid, (_key, entry) in best.items()}


def pick_for_person(con: sqlite3.Connection, pid: int) -> dict | None:
    return pick_for_people(con, (pid,)).get(int(pid))


def _inline_photo_people(con: sqlite3.Connection, pids: list[int], have: set[str]) -> set[int]:
    """Fallback batch check for legacy `data:image/...` photos in `cards.photo` or `person_enrichment`."""
    if not pids:
        return set()
    found: set[int] = set()
    packed = json.dumps(pids)
    if {"cards", "person_cards"} <= have and any(r[1] == "photo" for r in con.execute("PRAGMA table_info(cards)")):
        found |= {
            r[0] for r in con.execute(
                "SELECT DISTINCT pc.person_id FROM person_cards pc JOIN cards k ON k.id = pc.card_id"
                " WHERE pc.person_id IN (SELECT value FROM json_each(?)) AND k.photo LIKE 'data:image/%'",
                (packed,),
            )
        }
    rest = [p for p in pids if p not in found]
    if rest and {"person_enrichment", "people"} <= have:
        found |= {
            r[0] for r in con.execute(
                "SELECT DISTINCT p.id FROM people p JOIN person_enrichment e ON e.uid = p.uid"
                " WHERE p.id IN (SELECT value FROM json_each(?)) AND e.field = 'photo' AND e.value LIKE 'data:image/%'",
                (json.dumps(rest),),
            )
        }
    return found


def people_with_photo(con: sqlite3.Connection, pids) -> set[int]:
    """Of `pids`, those who currently have a local photo to display (batch, no per-person queries)."""
    ids = sorted({int(p) for p in pids if p is not None})
    if not ids or not settings.get("show_photos"):
        return set()
    found = set(pick_for_people(con, ids))
    rest = [p for p in ids if p not in found]
    if rest:
        found |= _inline_photo_people(con, rest, _tables(con))
    return found


def uids_with_photo(con: sqlite3.Connection, uids) -> set[str]:
    """Of `uids`, those who currently have a local photo to display (batch, 1-2 queries total)."""
    clean = sorted({str(u) for u in uids if isinstance(u, str) and u})
    if not clean or not settings.get("show_photos") or "people" not in _tables(con):
        return set()
    rows = con.execute(
        "SELECT id, uid FROM people WHERE uid IN (SELECT value FROM json_each(?))",
        (json.dumps(clean),),
    ).fetchall()
    if not rows:
        return set()
    with_photo = people_with_photo(con, [pid for pid, _ in rows])
    return {uid for pid, uid in rows if pid in with_photo}


def read_person_photo(con: sqlite3.Connection, pid: int, *, root: Path | None = None) -> tuple[bytes, str, str] | None:
    """Read `(bytes, content_type, sha256)` for `pid`, enforcing that the resolved file path
    lives inside `fotos_dir()`. Never writes to the database."""
    if not settings.get("show_photos"):
        return None
    chosen = pick_for_person(con, pid)
    if chosen is not None:
        file_rel = chosen.get("file")
        if not isinstance(file_rel, str) or not file_rel or "\x00" in file_rel:
            return None
        base = (fotos_dir() if root is None else Path(root)).resolve()
        try:
            target = (base / file_rel).resolve()
        except (OSError, ValueError):
            return None
        if base not in target.parents or not target.is_file():
            return None
        try:
            raw = target.read_bytes()
        except OSError:
            return None
        info = detect_image(raw)
        if info is None:
            return None
        sha = chosen.get("sha256") or hashlib.sha256(raw).hexdigest()
        return raw, info[1], str(sha)

    # Fallback: inline `data:image/...` on `cards.photo` or `person_enrichment`.
    have = _tables(con)
    inline: str | None = None
    if {"cards", "person_cards"} <= have and any(r[1] == "photo" for r in con.execute("PRAGMA table_info(cards)")):
        row = con.execute(
            "SELECT k.photo FROM person_cards pc JOIN cards k ON k.id = pc.card_id"
            " WHERE pc.person_id = ? AND k.photo LIKE 'data:image/%' LIMIT 1",
            (pid,),
        ).fetchone()
        if row:
            inline = row[0]
    if inline is None and {"person_enrichment", "people"} <= have:
        row = con.execute(
            "SELECT e.value FROM people p JOIN person_enrichment e ON e.uid = p.uid"
            " WHERE p.id = ? AND e.field = 'photo' AND e.value LIKE 'data:image/%' LIMIT 1",
            (pid,),
        ).fetchone()
        if row:
            inline = row[0]
    if inline:
        raw = _decode_data_uri(inline)
        if raw and (info := detect_image(raw)):
            return raw, info[1], hashlib.sha256(raw).hexdigest()
    return None
