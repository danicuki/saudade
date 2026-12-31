"""Whisper model catalog, hardware recommendation, cache inspection, and anonymous downloader.

This module implements the single opt-in network path for downloading a CTranslate2 Whisper
model into the standard Hugging Face Hub cache (`~/.cache/huggingface/hub` or `HF_HOME`):
- Only runs after explicit user consent (`accept=True`), never in demo/disguised mode.
- Uses fixed public Hugging Face repositories hardcoded in `MODEL_CATALOG` (never from config or UI).
- Logs every download beforehand in `outbound_log` (`provider='whisper_model'`, `person_uid=None`).
- Strictly anonymous: `token=False`, `HF_HUB_DISABLE_TELEMETRY=1`, `HF_HUB_DISABLE_IMPLICIT_TOKEN=1`,
  no cookies, no auth headers, and no user data in URL, headers, or body.
- Supports live byte progress, cancellation, and HTTP `Range` resumption of interrupted downloads
  (`blobs/<oid>.incomplete`), writing `refs/main` only after `model.bin` is complete and verified.
- Never flips `voice_engine`'s offline transcription mode (`HF_HUB_OFFLINE=1` stays untouched).
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import threading
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from . import db, demo_mode, enrich, intake, voice_engine

OUTBOUND_PROVIDER = "whisper_model"
HF_ENDPOINT = "https://huggingface.co"
USER_AGENT = "saudade/0.1"
CHUNK_BYTES = 65536
HTTP_TIMEOUT = 30.0
MAX_REDIRECTS = 5
REDIRECT_CODES = (301, 302, 303, 307, 308)
DISK_HEADROOM_BYTES = 100_000_000

MODEL_CATALOG: tuple[dict[str, Any], ...] = (
    {"name": "tiny", "repo": "Systran/faster-whisper-tiny", "approx_bytes": 75_000_000},
    {"name": "base", "repo": "Systran/faster-whisper-base", "approx_bytes": 145_000_000},
    {"name": "small", "repo": "Systran/faster-whisper-small", "approx_bytes": 480_000_000},
    {"name": "large-v3-turbo", "repo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "approx_bytes": 1_600_000_000},
)
MODEL_BY_NAME: dict[str, dict[str, Any]] = {m["name"]: m for m in MODEL_CATALOG}

_ALLOW_FILE_RE = re.compile(
    r"^(?:config\.json|preprocessor_config\.json|model\.bin|tokenizer\.json|vocabulary\.[^/\\]+)$"
)
_HEX_40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_RANGE_RE = re.compile(r"^\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*$", re.I)

# Test seams (monkeypatched in unit and browser tests so no test ever touches the network).
_TRANSPORT: Callable[[str, str, dict[str, str]], "StreamResponse"] | None = None
_DOWNLOADER: Callable[..., dict] | None = None


class DownloadCancelled(Exception):
    """Raised internally when `should_stop()` requests cancellation mid-download."""


class ModelDownloadError(RuntimeError):
    """Structured model download error carrying a stable `code` and optional numeric `extra`."""

    def __init__(self, code: str, message: str = "", *, extra: dict[str, Any] | None = None) -> None:
        self.code = code
        self.extra: dict[str, Any] = dict(extra) if extra else {}
        super().__init__(message or code)


@dataclass
class StreamResponse:
    status: int
    headers: dict[str, str]
    stream: Any

    def read_all(self, max_bytes: int = 2_000_000) -> bytes:
        chunks: list[bytes] = []
        total = 0
        try:
            while True:
                piece = self.stream.read(min(CHUNK_BYTES, max_bytes - total + 1))
                if not piece:
                    break
                total += len(piece)
                if total > max_bytes:
                    raise ModelDownloadError("response_too_large", "metadata response exceeded limit")
                chunks.append(bytes(piece))
        finally:
            close_fn = getattr(self.stream, "close", None)
            if callable(close_fn):
                with contextlib.suppress(Exception):
                    close_fn()
        return b"".join(chunks)


def recommend_model(*, ram_bytes: int | None = None, cpu_cores: int | None = None) -> dict[str, Any]:
    """Recommend one of `MODEL_CATALOG` based on machine RAM and logical CPU cores.

    Returns codes and numbers only: `{"ram_gb", "cpu_cores", "recommended", "reason"}`.
    """
    raw_ram = intake.system_ram_bytes() if ram_bytes is None else ram_bytes
    ram_gb = (
        round(float(raw_ram) / (1024 ** 3), 1)
        if isinstance(raw_ram, (int, float)) and not isinstance(raw_ram, bool) and raw_ram > 0
        else None
    )
    raw_cores = os.cpu_count() if cpu_cores is None else cpu_cores
    cores = max(1, int(raw_cores or 2))

    if ram_gb is not None and ram_gb >= 12.0 and cores >= 6:
        return {"ram_gb": ram_gb, "cpu_cores": cores, "recommended": "large-v3-turbo", "reason": "strong_machine"}
    if (ram_gb is None or ram_gb >= 6.0) and cores >= 4:
        reason = "medium_machine" if ram_gb is not None else "unknown_ram"
        return {"ram_gb": ram_gb, "cpu_cores": cores, "recommended": "small", "reason": reason}
    if ram_gb is None or ram_gb >= 3.5:
        reason = "modest_machine" if ram_gb is not None else "unknown_ram_few_cores"
        return {"ram_gb": ram_gb, "cpu_cores": cores, "recommended": "base", "reason": reason}
    return {"ram_gb": ram_gb, "cpu_cores": cores, "recommended": "tiny", "reason": "low_memory"}


def repo_cache_folder(repo_id: str, *, cache_dir: Path | str | None = None) -> Path:
    """Standard `huggingface_hub` repository cache folder (`models--<org>--<name>`)."""
    base = Path(cache_dir) if cache_dir is not None else voice_engine.hf_cache_dir()
    safe_repo = repo_id.strip().strip("/").replace("/", "--")
    return base / f"models--{safe_repo}"


def partial_download_bytes(name: str, *, cache_dir: Path | str | None = None) -> int:
    """Bytes currently held in `blobs/*.incomplete` for `name` (resumable partial download)."""
    spec = MODEL_BY_NAME.get(name)
    if spec is None:
        return 0
    blobs_dir = repo_cache_folder(spec["repo"], cache_dir=cache_dir) / "blobs"
    try:
        if not blobs_dir.is_dir():
            return 0
        total = 0
        for entry in blobs_dir.iterdir():
            if entry.name.endswith(".incomplete") and entry.is_file():
                total += int(entry.stat().st_size)
        return total
    except OSError:
        return 0


def is_cached_complete(name: str, *, cache_dir: Path | str | None = None) -> bool:
    """True when `name` has a complete snapshot with a non-empty `model.bin` in `cache_dir`."""
    spec = MODEL_BY_NAME.get(name)
    if spec is None:
        return False
    repo_dir = repo_cache_folder(spec["repo"], cache_dir=cache_dir)
    ref_main = repo_dir / "refs" / "main"
    try:
        if not ref_main.is_file():
            return False
        commit = ref_main.read_text(encoding="utf-8").strip()
        if not _HEX_40_RE.fullmatch(commit):
            return False
        snap_dir = repo_dir / "snapshots" / commit
        mbin = snap_dir / "model.bin"
        return snap_dir.is_dir() and mbin.is_file() and mbin.stat().st_size > 0
    except OSError:
        return False


def cache_free_bytes(cache_dir: Path | str | None = None) -> int | None:
    """Available free bytes on the filesystem that holds (or will hold) `cache_dir`."""
    raw = Path(cache_dir) if cache_dir is not None else voice_engine.hf_cache_dir()
    cur = Path(os.path.abspath(os.path.expanduser(str(raw))))
    while True:
        try:
            if cur.exists():
                return int(shutil.disk_usage(cur).free)
        except OSError:
            pass
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return None


def check_cache_space(
    model: str,
    *,
    cache_dir: Path | str | None = None,
    remaining_bytes: int | None = None,
    headroom_bytes: int = DISK_HEADROOM_BYTES,
) -> dict[str, int | None]:
    """Ensure the cache volume has at least `remaining_bytes + headroom_bytes` free; else raise `no_space`."""
    clean_name = str(model or "").strip()
    spec = MODEL_BY_NAME.get(clean_name)
    if spec is None:
        raise ModelDownloadError("invalid_model", f"unknown Whisper model: {clean_name!r}")
    target_cache = Path(cache_dir) if cache_dir is not None else voice_engine.hf_cache_dir()
    already_complete = remaining_bytes is None and is_cached_complete(clean_name, cache_dir=target_cache)
    if remaining_bytes is None:
        if already_complete:
            rem = 0
        else:
            approx = int(spec["approx_bytes"])
            partial = partial_download_bytes(clean_name, cache_dir=target_cache)
            rem = max(0, approx - min(approx, partial))
    else:
        rem = max(0, int(remaining_bytes))
    margin = max(0, int(headroom_bytes))
    needed = 0 if (already_complete and rem == 0) else (rem + margin)
    free = cache_free_bytes(target_cache)
    if free is not None and needed > 0 and free < needed:
        missing = int(needed - free)
        raise ModelDownloadError(
            "no_space",
            f"insufficient disk space for {clean_name}: need {needed} bytes, {free} free ({missing} missing)",
            extra={
                "free_bytes": int(free),
                "needed_bytes": int(needed),
                "remaining_bytes": int(rem),
                "headroom_bytes": margin,
                "missing_bytes": missing,
            },
        )
    return {
        "free_bytes": free,
        "needed_bytes": needed,
        "remaining_bytes": rem,
        "headroom_bytes": margin,
        "missing_bytes": 0,
    }


def catalog_status(
    *,
    installed: list[str] | tuple[str, ...] | set[str] | None = None,
    cache_dir: Path | str | None = None,
    ram_bytes: int | None = None,
    cpu_cores: int | None = None,
) -> dict[str, Any]:
    """Full download section payload (strictly codes, booleans, and numbers)."""
    machine = recommend_model(ram_bytes=ram_bytes, cpu_cores=cpu_cores)
    rec_name = machine["recommended"]
    inst_set = set(installed) if installed is not None else set(voice_engine.installed_models())
    models_out: list[dict[str, Any]] = []
    for spec in MODEL_CATALOG:
        name = spec["name"]
        is_inst = (name in inst_set) or is_cached_complete(name, cache_dir=cache_dir)
        models_out.append({
            "name": name,
            "repo": spec["repo"],
            "approx_bytes": int(spec["approx_bytes"]),
            "installed": bool(is_inst),
            "partial_bytes": 0 if is_inst else partial_download_bytes(name, cache_dir=cache_dir),
            "recommended": name == rec_name,
        })
    return {
        "available": not demo_mode.active(),
        "machine": machine,
        "models": models_out,
    }


# ---------------------------------------------------------------- anonymous HTTP transport


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _check_https_public(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not enrich.public_host(host) or not enrich._resolves_public(host):
        raise ModelDownloadError("non_public_url", "non-public or non-HTTPS download URL refused")


def _anonymous_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Construct strictly anonymous HTTP headers (`token=False`, no cookies, no telemetry)."""
    out = {
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "identity",
    }
    for k, v in (extra or {}).items():
        low = k.lower()
        if low in ("authorization", "cookie", "x-amzn-trace-id"):
            raise ModelDownloadError("forbidden_header", f"refused non-anonymous header: {k}")
        out[k] = v
    return out


def _default_transport(method: str, url: str, headers: dict[str, str]) -> StreamResponse:
    """Open an anonymous HTTPS stream, validating every redirect hop against public HTTPS hosts."""
    if demo_mode.active():
        raise ModelDownloadError("demo_mode", demo_mode.outbound_error())
    opener = urllib.request.build_opener(_NoRedirects)
    current_url = url
    req_headers = _anonymous_headers(headers)

    for _hop in range(MAX_REDIRECTS + 1):
        _check_https_public(current_url)
        req = urllib.request.Request(current_url, method=method, headers=dict(req_headers))
        try:
            resp = opener.open(req, timeout=HTTP_TIMEOUT)
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return StreamResponse(status=int(resp.status), headers=resp_headers, stream=resp)
        except urllib.error.HTTPError as exc:
            resp_headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
            if exc.code in REDIRECT_CODES and "location" in resp_headers:
                loc = resp_headers["location"].strip()
                if exc.fp is not None:
                    with contextlib.suppress(Exception):
                        exc.fp.close()
                next_url = urllib.parse.urljoin(current_url, loc).split("#", 1)[0]
                _check_https_public(next_url)
                current_url = next_url
                continue
            if exc.code == 416:
                if exc.fp is not None:
                    with contextlib.suppress(Exception):
                        exc.fp.close()
                import io

                return StreamResponse(status=416, headers=resp_headers, stream=io.BytesIO(b""))
            if exc.fp is not None:
                with contextlib.suppress(Exception):
                    exc.fp.close()
            raise ModelDownloadError("http_error", f"HTTP {exc.code}") from None
        except OSError as exc:
            raise ModelDownloadError("network_error", type(exc).__name__) from None
    raise ModelDownloadError("too_many_redirects", "too many redirects")


# ---------------------------------------------------------------- Hugging Face Hub cache writer


def _link_or_copy_blob(blob_path: Path, dst_path: Path) -> None:
    """Point `snapshots/<commit>/<filename>` at `../../blobs/<oid>`, falling back to hard link (`os.link`)
    on Windows without symlink privileges, and only copying when hard links are unavailable too."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        if dst_path.is_symlink() or dst_path.exists():
            dst_path.unlink()
    try:
        rel = os.path.relpath(str(blob_path), str(dst_path.parent))
        os.symlink(rel, str(dst_path))
        return
    except OSError:
        pass
    try:
        os.link(str(blob_path), str(dst_path))
        return
    except OSError:
        pass
    tmp = dst_path.with_name(f".{dst_path.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp")
    try:
        shutil.copyfile(blob_path, tmp)
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        os.replace(tmp, dst_path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        while True:
            chunk = fp.read(CHUNK_BYTES)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _git_blob_sha1_file(path: Path, size: int) -> str:
    h = hashlib.sha1(f"blob {size}\0".encode("ascii"))
    with open(path, "rb") as fp:
        while True:
            chunk = fp.read(CHUNK_BYTES)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _content_range_starts_at(headers: dict[str, str] | None, start: int, expected_total: int) -> bool:
    raw = ""
    for k, v in (headers or {}).items():
        if str(k).lower() == "content-range":
            raw = str(v)
            break
    m = _CONTENT_RANGE_RE.match(raw)
    if m is None:
        return False
    got_start = int(m.group(1))
    got_end = int(m.group(2))
    got_total = m.group(3)
    if got_start != start or got_end < start or got_end >= expected_total:
        return False
    if got_total != "*" and int(got_total) != expected_total:
        return False
    return True


def _write_atomic_text(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as out:
            with contextlib.suppress(OSError):
                os.chmod(tmp, 0o600)
            out.write(text)
            out.flush()
        os.replace(tmp, dest)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _fetch_repo_manifest(
    repo: str,
    send: Callable[[str, str, dict[str, str]], StreamResponse],
) -> tuple[str, list[dict[str, Any]]]:
    """Fetch `(commit_hash, files)` for `repo` at `main` via fixed Hugging Face Hub REST endpoints."""
    tree_url = f"{HF_ENDPOINT}/api/models/{repo}/tree/main"
    resp = send("GET", tree_url, _anonymous_headers({"Accept": "application/json"}))
    raw_tree = resp.read_all()
    if resp.status != 200:
        raise ModelDownloadError("http_error", f"HTTP {resp.status}")
    commit = (resp.headers.get("x-repo-commit") or "").strip().lower()
    if not _HEX_40_RE.fullmatch(commit):
        rev_url = f"{HF_ENDPOINT}/api/models/{repo}/revision/main"
        rev_resp = send("GET", rev_url, _anonymous_headers({"Accept": "application/json"}))
        raw_rev = rev_resp.read_all()
        if rev_resp.status != 200:
            raise ModelDownloadError("http_error", f"HTTP {rev_resp.status}")
        try:
            rev_obj = json.loads(raw_rev.decode("utf-8"))
        except ValueError as exc:
            raise ModelDownloadError("invalid_manifest", "invalid revision JSON") from exc
        commit = str((rev_obj or {}).get("sha") or "").strip().lower()
        if not _HEX_40_RE.fullmatch(commit):
            raise ModelDownloadError("invalid_manifest", "missing 40-hex commit sha")

    try:
        entries = json.loads(raw_tree.decode("utf-8"))
    except ValueError as exc:
        raise ModelDownloadError("invalid_manifest", "invalid tree JSON") from exc
    if not isinstance(entries, list):
        raise ModelDownloadError("invalid_manifest", "expected tree list")

    files: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict) or item.get("type") != "file":
            continue
        rel_path = str(item.get("path") or "").strip()
        if not _ALLOW_FILE_RE.fullmatch(rel_path):
            continue
        lfs = item.get("lfs") if isinstance(item.get("lfs"), dict) else None
        lfs_sha = str(lfs.get("oid") or "").strip().lower() if lfs else ""
        if lfs_sha and lfs_sha.startswith("sha256:"):
            lfs_sha = lfs_sha.removeprefix("sha256:")
        if lfs_sha:
            if not _HEX_64_RE.fullmatch(lfs_sha):
                raise ModelDownloadError("invalid_manifest", f"invalid LFS sha256 for {rel_path}")
            raw_oid = lfs_sha
            git_sha1: str | None = None
            sha256_val: str | None = lfs_sha
        else:
            raw_oid = str(item.get("oid") or "").strip().lower()
            if not _HEX_40_RE.fullmatch(raw_oid):
                raise ModelDownloadError("invalid_manifest", f"invalid git blob sha1 for {rel_path}")
            git_sha1 = raw_oid
            sha256_val = None
        raw_size = lfs.get("size") if (lfs and lfs.get("size") is not None) else item.get("size")
        try:
            size = int(raw_size)
        except (TypeError, ValueError) as exc:
            raise ModelDownloadError("invalid_manifest", f"invalid size for {rel_path}") from exc
        if size <= 0:
            raise ModelDownloadError("invalid_manifest", f"empty file in manifest: {rel_path}")
        files.append({
            "filename": rel_path,
            "blob_id": raw_oid,
            "size": size,
            "sha256": sha256_val,
            "git_sha1": git_sha1,
        })

    if not any(f["filename"] == "model.bin" for f in files):
        raise ModelDownloadError("invalid_manifest", "model.bin missing from repository")

    # Download small metadata files first and `model.bin` last so progress reflects the large weight file cleanly.
    files.sort(key=lambda f: (f["filename"] == "model.bin", f["filename"]))
    return commit, files


def _download_snapshot(
    spec: dict[str, Any],
    *,
    cache_dir: Path,
    send: Callable[[str, str, dict[str, str]], StreamResponse],
    on_progress: Callable[[int, int | None], None] | None,
    should_stop: Callable[[], bool] | None,
) -> dict[str, Any]:
    if should_stop is not None and should_stop():
        raise DownloadCancelled()

    repo = spec["repo"]
    commit, files = _fetch_repo_manifest(repo, send)
    total_bytes = sum(int(f["size"]) for f in files)

    repo_dir = repo_cache_folder(repo, cache_dir=cache_dir)
    blobs_dir = repo_dir / "blobs"
    snap_dir = repo_dir / "snapshots" / commit
    refs_dir = repo_dir / "refs"

    # Initial progress accounting for already-complete or partially-downloaded blobs,
    # verified against available disk space BEFORE creating snapshot folders or writing blobs.
    completed_before = 0
    if blobs_dir.is_dir():
        for f in files:
            bp = blobs_dir / f["blob_id"]
            inc = blobs_dir / f"{f['blob_id']}.incomplete"
            if bp.is_file() and bp.stat().st_size == f["size"]:
                completed_before += f["size"]
            elif inc.is_file():
                sz = inc.stat().st_size
                if 0 < sz <= f["size"]:
                    completed_before += sz

    exact_remaining = max(0, total_bytes - min(total_bytes, completed_before))
    if exact_remaining > 0 or not is_cached_complete(spec["name"], cache_dir=cache_dir):
        check_cache_space(spec["name"], cache_dir=cache_dir, remaining_bytes=exact_remaining)

    blobs_dir.mkdir(parents=True, exist_ok=True)
    snap_dir.mkdir(parents=True, exist_ok=True)
    refs_dir.mkdir(parents=True, exist_ok=True)
    if on_progress is not None:
        on_progress(min(completed_before, total_bytes), total_bytes)

    done_prior_files = 0
    for f in files:
        if should_stop is not None and should_stop():
            raise DownloadCancelled()

        fname = f["filename"]
        blob_id = f["blob_id"]
        expected = int(f["size"])
        want_sha256 = f["sha256"]
        want_git_sha1 = f.get("git_sha1")
        blob_path = blobs_dir / blob_id
        inc_path = blobs_dir / f"{blob_id}.incomplete"

        if not (blob_path.is_file() and blob_path.stat().st_size == expected):
            have = inc_path.stat().st_size if inc_path.is_file() else 0
            if have < 0 or have > expected:
                with contextlib.suppress(OSError):
                    inc_path.unlink(missing_ok=True)
                have = 0

            if have < expected:
                file_url = f"{HF_ENDPOINT}/{repo}/resolve/{commit}/{urllib.parse.quote(fname)}"
                req_hdr = _anonymous_headers({"Range": f"bytes={have}-"} if have > 0 else None)
                resp = send("GET", file_url, req_hdr)
                if resp.status == 416 and have > 0:
                    close_fn = getattr(resp.stream, "close", None)
                    if callable(close_fn):
                        with contextlib.suppress(Exception):
                            close_fn()
                    with contextlib.suppress(OSError):
                        inc_path.unlink(missing_ok=True)
                    have = 0
                    resp = send("GET", file_url, _anonymous_headers())
                elif resp.status == 206 and have > 0 and not _content_range_starts_at(resp.headers, have, expected):
                    close_fn = getattr(resp.stream, "close", None)
                    if callable(close_fn):
                        with contextlib.suppress(Exception):
                            close_fn()
                    with contextlib.suppress(OSError):
                        inc_path.unlink(missing_ok=True)
                    have = 0
                    resp = send("GET", file_url, _anonymous_headers())

                if resp.status == 206 and have > 0:
                    mode = "ab"
                elif resp.status == 200:
                    have = 0
                    mode = "wb"
                else:
                    close_fn = getattr(resp.stream, "close", None)
                    if callable(close_fn):
                        with contextlib.suppress(Exception):
                            close_fn()
                    raise ModelDownloadError("http_error", f"HTTP {resp.status}")

                stream = resp.stream
                oversized = False
                try:
                    with open(inc_path, mode) as out:
                        with contextlib.suppress(OSError):
                            os.chmod(inc_path, 0o600)
                        written = have
                        while True:
                            if should_stop is not None and should_stop():
                                out.flush()
                                raise DownloadCancelled()
                            chunk = stream.read(CHUNK_BYTES)
                            if not chunk:
                                break
                            b = bytes(chunk)
                            written += len(b)
                            if written > expected:
                                oversized = True
                                raise ModelDownloadError("size_mismatch", f"{fname} exceeded expected size")
                            out.write(b)
                            if on_progress is not None:
                                on_progress(done_prior_files + written, total_bytes)
                            if should_stop is not None and should_stop():
                                out.flush()
                                raise DownloadCancelled()
                        out.flush()
                finally:
                    close_fn = getattr(stream, "close", None)
                    if callable(close_fn):
                        with contextlib.suppress(Exception):
                            close_fn()
                    if oversized:
                        with contextlib.suppress(OSError):
                            inc_path.unlink(missing_ok=True)

            actual_size = inc_path.stat().st_size if inc_path.is_file() else -1
            if actual_size != expected:
                raise ModelDownloadError("incomplete_stream", f"{fname}: got {actual_size} of {expected} bytes")
            if want_sha256 is not None:
                got_sha = _sha256_file(inc_path)
                if got_sha != want_sha256:
                    with contextlib.suppress(OSError):
                        inc_path.unlink(missing_ok=True)
                    raise ModelDownloadError("checksum_mismatch", f"{fname}: sha256 mismatch")
            elif want_git_sha1 is not None:
                got_git = _git_blob_sha1_file(inc_path, expected)
                if got_git != want_git_sha1:
                    with contextlib.suppress(OSError):
                        inc_path.unlink(missing_ok=True)
                    raise ModelDownloadError("checksum_mismatch", f"{fname}: git blob sha1 mismatch")
            os.replace(inc_path, blob_path)

        # Do NOT expose `model.bin` inside `snapshots/<commit>/` until every check passed (already verified above).
        _link_or_copy_blob(blob_path, snap_dir / fname)
        done_prior_files += expected
        if on_progress is not None:
            on_progress(done_prior_files, total_bytes)

    mbin = snap_dir / "model.bin"
    if not (mbin.is_file() and mbin.stat().st_size > 0):
        raise ModelDownloadError("missing_model_bin", "model.bin missing after download")

    # Point `refs/main` at `commit` LAST so an interrupted download is never mistaken for a ready model.
    _write_atomic_text(refs_dir / "main", commit)
    return {
        "model": spec["name"],
        "repo": repo,
        "commit": commit,
        "bytes": total_bytes,
    }


def download_model(
    model: str,
    *,
    accept: bool = False,
    con: sqlite3.Connection | None = None,
    cache_dir: Path | str | None = None,
    on_progress: Callable[[int, int | None], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    transport: Callable[[str, str, dict[str, str]], StreamResponse] | None = None,
    downloader: Callable[..., dict] | None = None,
) -> dict[str, Any]:
    """Download Whisper model `model` into the standard Hugging Face cache after explicit consent.

    Enforces:
    1. Refuses in demo/disguised mode (`ModelDownloadError('demo_mode')`) before any log or network call.
    2. Refuses without `accept is True` (`ModelDownloadError('consent_required')`) before any log or network call.
    3. Validates `model` against the closed `MODEL_BY_NAME` catalog (`ModelDownloadError('invalid_model')`).
    4. Forces `HF_HUB_DISABLE_TELEMETRY=1` and `HF_HUB_DISABLE_IMPLICIT_TOKEN=1` (`token=False`).
    5. Logs the request in `outbound_log` (`provider='whisper_model'`, `person_uid=None`) BEFORE starting.
    """
    if demo_mode.active():
        raise ModelDownloadError("demo_mode", demo_mode.outbound_error())
    if accept is not True:
        raise ModelDownloadError("consent_required", "explicit user consent required before downloading a model")
    clean_name = str(model or "").strip()
    spec = MODEL_BY_NAME.get(clean_name)
    if spec is None:
        raise ModelDownloadError("invalid_model", f"unknown Whisper model: {clean_name!r}")

    target_cache = Path(cache_dir) if cache_dir is not None else voice_engine.hf_cache_dir()
    check_cache_space(clean_name, cache_dir=target_cache)

    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"

    own_con = False
    if con is None and str(db.DB) != ":memory:" and Path(db.DB).is_file():
        con = db.connect()
        own_con = True

    log_row: int | None = None
    try:
        if con is not None:
            enrich.ensure_schema(con)
            what = f"modelo Whisper {spec['name']} (huggingface.co/{spec['repo']})"
            log_row = enrich.log_outbound(con, OUTBOUND_PROVIDER, what, uid=None)

        chosen_downloader = downloader if downloader is not None else _DOWNLOADER
        if chosen_downloader is not None:
            res = chosen_downloader(
                spec["name"],
                repo=spec["repo"],
                cache_dir=target_cache,
                token=False,
                on_progress=on_progress,
                should_stop=should_stop,
            )
        else:
            chosen_transport = transport if transport is not None else (_TRANSPORT or _default_transport)
            res = _download_snapshot(
                spec,
                cache_dir=target_cache,
                send=chosen_transport,
                on_progress=on_progress,
                should_stop=should_stop,
            )

        if con is not None and log_row is not None:
            status_str = "cancelado" if (isinstance(res, dict) and res.get("cancelled")) else "200"
            enrich.log_status(con, log_row, status_str)
        return res
    except DownloadCancelled:
        if con is not None and log_row is not None:
            enrich.log_status(con, log_row, "cancelado")
        return {
            "model": spec["name"],
            "repo": spec["repo"],
            "cancelled": True,
            "partial_bytes": partial_download_bytes(spec["name"], cache_dir=cache_dir),
        }
    except BaseException as exc:
        if con is not None and log_row is not None:
            with contextlib.suppress(Exception):
                enrich.log_status(con, log_row, f"erro: {type(exc).__name__}")
        raise
    finally:
        if own_con and con is not None:
            with contextlib.suppress(Exception):
                con.close()
