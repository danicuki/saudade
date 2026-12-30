"""HTTP routes for local voice transcription and opt-in Whisper model downloads.

All responses from `/api/voice/*` return **codes, booleans, and numbers only** — never
translated prose and never transcript text. Background voice work runs in its own dedicated
CPU slot (`server.VOICE_JOBS`), so long transcriptions or model downloads never block GPU,
Ask, campaign, update, or preference jobs (while transcription and model download remain
mutually exclusive with each other).
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
from typing import Any, Callable

from .. import demo_mode, settings, voice, voice_engine, voice_models
from ..i18n import t
from . import actions, data
from .server import JOBS, VOICE_JOBS, route

# Test seam: monkeypatched in unit/browser tests so no real Whisper runtime or audio decoding runs.
_ENGINE: Any = None

_LOCK = threading.Lock()
_CONTROLS: dict[str, dict[str, Any]] = {}
_LAST_JOB_BY_DB: dict[str, str] = {}
_AUTO_JOBS_BY_DB: dict[str, dict[str, Any]] = {}


def _db_key(con: sqlite3.Connection | None) -> str:
    if con is not None:
        try:
            row = con.execute("PRAGMA database_list").fetchone()
            if row and row[2]:
                return str(row[2])
        except sqlite3.Error:
            pass
    from .. import db

    return str(db.DB)


def _disk_file_counts(con: sqlite3.Connection, eng_status: dict) -> dict[str, Any]:
    """Count distinct voice files on disk: total, pending, failed, and known pending duration."""
    have = data.tables(con)
    if "chat_media" not in have:
        return {
            "files": 0,
            "pending": 0,
            "failed": 0,
            "pending_seconds": 0,
            "pending_hours": 0.0,
            "pending_known_files": 0,
        }
    has_vt = "voice_transcripts" in have
    vt_select = (
        "vt.sha256 IS NOT NULL, vt.text, COALESCE(vt.engine, ''), COALESCE(vt.model, '')"
        if has_vt
        else "0, NULL, '', ''"
    )
    vt_join = "LEFT JOIN voice_transcripts vt ON vt.sha256 = cm.sha256" if has_vt else ""
    rows = con.execute(
        f"""
        SELECT cm.sha256, MIN(cm.ext), MAX(cm.seconds), {vt_select}
        FROM chat_media cm
        {vt_join}
        WHERE cm.kind = 'voice' AND cm.sha256 IS NOT NULL AND cm.sha256 != ''
        GROUP BY cm.sha256
        """
    ).fetchall()

    root = voice.voice_dir().resolve()
    eng_ok = bool(eng_status.get("ok"))
    eng_pair = (
        str(eng_status.get("engine") or "").strip(),
        str(eng_status.get("model") or "").strip(),
    )

    n_files = 0
    n_pending = 0
    n_failed = 0
    known_secs: list[int] = []

    for sha, ext, seconds, has_row, txt, vt_eng, vt_mod in rows:
        if not voice.is_sha256(sha) or not isinstance(ext, str) or ext not in voice.MIME_BY_EXT:
            continue
        try:
            fpath = voice.path(sha, ext).resolve()
            if root not in fpath.parents or not fpath.is_file():
                continue
        except (OSError, ValueError):
            continue

        n_files += 1
        row_present = bool(has_row)
        is_failed_row = row_present and txt is None

        if eng_ok:
            same_engine = (str(vt_eng or "").strip(), str(vt_mod or "").strip()) == eng_pair
            is_pending = (not row_present) or (is_failed_row and not same_engine)
            is_failed = is_failed_row and same_engine
        else:
            is_pending = not row_present
            is_failed = is_failed_row

        if is_pending:
            n_pending += 1
            if seconds is not None and int(seconds) > 0:
                known_secs.append(int(seconds))
        elif is_failed:
            n_failed += 1

    if n_pending == 0:
        pend_sec: int | None = 0
        pend_hrs: float | None = 0.0
    elif known_secs:
        pend_sec = sum(known_secs)
        pend_hrs = round(pend_sec / 3600.0, 2)
    else:
        pend_sec = None
        pend_hrs = None

    return {
        "files": n_files,
        "pending": n_pending,
        "failed": n_failed,
        "pending_seconds": pend_sec,
        "pending_hours": pend_hrs,
        "pending_known_files": len(known_secs),
    }


def _voice_job_snapshot(con: sqlite3.Connection) -> tuple[dict[str, Any] | None, bool]:
    """Return `(voice_job_codes_or_None, other_job_running)` without any translated text."""
    other_running = JOBS.running() is not None
    db_k = _db_key(con)
    chosen: dict[str, Any] | None = VOICE_JOBS.running()

    if chosen is None:
        with _LOCK:
            auto_cur = _AUTO_JOBS_BY_DB.get(db_k)
            if auto_cur is not None and auto_cur.get("status") in ("running", "stopping"):
                return {
                    k: v for k, v in auto_cur.items() if not k.startswith("_")
                }, other_running
            last_id = _LAST_JOB_BY_DB.get(db_k)
            auto_done = dict(auto_cur) if auto_cur is not None else None
        if last_id:
            cand = VOICE_JOBS.get(last_id)
            if cand is not None and (cand.get("meta") or {}).get("kind") in ("voice_transcribe", "voice_download"):
                chosen = cand
        elif auto_done is not None:
            return {k: v for k, v in auto_done.items() if not k.startswith("_")}, other_running

    if chosen is None:
        return None, other_running

    jid = chosen["id"]
    meta = chosen.get("meta") or {}
    kind = str(meta.get("kind") or "")
    raw_status = str(chosen.get("status") or "")
    with _LOCK:
        ctl = _CONTROLS.get(jid)
        stop_asked = bool(ctl and ctl["stop"].is_set())

    res = chosen.get("result") if raw_status == "done" and isinstance(chosen.get("result"), dict) else None
    if raw_status == "running":
        status_code = "stopping" if stop_asked else "running"
    elif raw_status == "done":
        if res and (res.get("stopped") or res.get("cancelled")):
            status_code = "stopped"
        elif res and res.get("why") in ("engine_failing", "model_load_failed", "no_engine", "no_model"):
            status_code = "error"
        else:
            status_code = "done"
    else:
        status_code = "error"

    why_code = meta.get("why")
    if not why_code and res:
        why_code = res.get("why")
    if not why_code and status_code == "error":
        why_code = meta.get("error_code") or "job_failed"

    return {
        "id": jid,
        "kind": kind,
        "status": status_code,
        "done": int(chosen.get("done") or 0),
        "total": int(chosen["total"]) if chosen.get("total") is not None else None,
        "model": meta.get("model"),
        "retry_failed": bool(meta.get("retry_failed")),
        "why": why_code,
        "result": res,
    }, other_running


def voice_status(con: sqlite3.Connection) -> dict[str, Any]:
    """Full voice status payload containing strictly codes, booleans, and numbers."""
    # Read job snapshot FIRST so a job transitioning to `done` mid-request never pairs `status='done'`
    # with pre-completion SQLite counts.
    vjob, other_busy = _voice_job_snapshot(con)

    st_by_source = voice.stats(con)
    total_msgs = sum(s["messages"] for s in st_by_source.values())
    with_file = sum(s["with_file"] for s in st_by_source.values())
    without_file = max(0, total_msgs - with_file)
    transcribed = sum(s["transcribed"] for s in st_by_source.values())

    cfg_raw = str(settings.get("voice_model") or "auto").strip() or "auto"
    installed = voice_engine.installed_models(engine=_ENGINE)
    eng_st = voice_engine.status(engine=_ENGINE)
    disk = _disk_file_counts(con, eng_st)
    dl = voice_models.catalog_status(installed=installed)

    engine_payload: dict[str, Any] = {
        "name": str(eng_st.get("engine") or voice_engine.DEFAULT_ENGINE),
        "ok": bool(eng_st.get("ok")),
        "why": str(eng_st.get("why") or "no_engine"),
        "installed_models": installed,
        "configured_model": cfg_raw,
        "active_model": eng_st.get("model"),
    }
    if eng_st.get("reason"):
        engine_payload["reason"] = str(eng_st["reason"])

    return {
        "messages": total_msgs,
        "with_file": with_file,
        "without_file": without_file,
        "transcribed": transcribed,
        "files": disk["files"],
        "pending": disk["pending"],
        "failed": disk["failed"],
        "pending_seconds": disk["pending_seconds"],
        "pending_hours": disk["pending_hours"],
        "pending_known_files": disk["pending_known_files"],
        "engine": engine_payload,
        "download": dl,
        "job": vjob,
        "other_job_running": other_busy,
    }


@route("GET", "/api/voice/status")
def get_voice_status(con, query, body):
    return voice_status(con)


@route("POST", "/api/voice/transcribe")
def post_voice_transcribe(con, query, body):
    retry_failed = body.get("retry_failed", False)
    if not isinstance(retry_failed, bool):
        raise actions.BadRequest(t("refazer falhas: sim ou não"), code="invalid_retry_failed")

    raw_limit = body.get("limit")
    limit: int | None = None
    if raw_limit is not None:
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or raw_limit <= 0:
            raise actions.BadRequest(t("limite inválido"), code="invalid_limit")
        limit = int(raw_limit)

    eng = _ENGINE
    eng_st = voice_engine.status(engine=eng)
    if not eng_st["ok"]:
        why = str(eng_st.get("why") or "no_engine")
        if why == "no_engine":
            raise actions.BadRequest(t("motor de transcrição ausente"), code="no_engine")
        raise actions.BadRequest(t("nenhum modelo Whisper instalado neste computador"), code="no_model")

    busy = VOICE_JOBS.running()
    if busy is not None:
        raise actions.BadRequest(t("já há um trabalho rodando: {label}", label=busy["label"]), code="busy")
    if voice.auto_transcription_running():
        raise actions.BadRequest(
            t("já há um trabalho rodando: {label}", label=t("transcrever mensagens de voz")),
            code="busy",
        )

    retry_key = ("", "") if retry_failed else (eng_st["engine"], eng_st["model"])
    initial_todo = voice.pending(con, retry=retry_key, newest_first=True)
    if limit is not None:
        initial_todo = initial_todo[:limit]
    initial_total = len(initial_todo)

    stop_event = threading.Event()
    active_model = eng_st["model"]
    db_k = _db_key(con)
    job_meta: dict[str, Any] = {
        "kind": "voice_transcribe",
        "model": active_model,
        "retry_failed": retry_failed,
        "why": None,
    }

    job_id_holder: list[str] = []

    def _count_saved_transcripts(c: sqlite3.Connection) -> int:
        if "voice_transcripts" not in data.tables(c):
            return 0
        row = c.execute(
            "SELECT COUNT(*) FROM voice_transcripts WHERE text IS NOT NULL AND text != ''"
        ).fetchone()
        return int(row[0] or 0) if row else 0

    def work(job_con, progress):
        from .. import memoria

        job_meta["error_code"] = None
        job_meta["why"] = None
        before_saved = _count_saved_transcripts(job_con)
        progress(0, initial_total, t("Transcrevendo mensagens de voz…"))
        try:
            with voice.claim_screen_transcription():
                res = voice.transcribe_pending(
                    job_con,
                    engine=eng,
                    model=active_model,
                    limit=limit,
                    progress=lambda d, tot: progress(d, tot, t("Transcrevendo mensagens de voz…")),
                    should_stop=stop_event.is_set,
                    retry_failed=retry_failed,
                )
            refreshed = False
            if res.get("done", 0) > 0 or _count_saved_transcripts(job_con) > before_saved:
                memoria.refresh(con=job_con, quiet=True)
                refreshed = True
            why_code = str(res.get("why") or "ok")
            was_stopped = bool(stop_event.is_set() and res.get("pending", 0) > 0 and why_code == "ok")
            job_meta["why"] = "stopped" if was_stopped else why_code
            return {
                "done": int(res.get("done", 0)),
                "empty": int(res.get("empty", 0)),
                "failed": int(res.get("failed", 0)),
                "pending": int(res.get("pending", 0)),
                "audio_seconds": int(res.get("audio_seconds", 0)),
                "run_seconds": float(res.get("run_seconds", 0.0)),
                "stopped": was_stopped,
                "why": why_code,
                "refreshed_ask": refreshed,
            }
        except BaseException as exc:
            if isinstance(exc, voice_engine.EngineUnavailableError):
                err_code = str(exc.why or "no_engine")
            elif isinstance(exc, sqlite3.OperationalError) and (
                "locked" in str(exc).lower() or "busy" in str(exc).lower()
            ):
                err_code = "db_locked"
            else:
                err_code = "transcribe_failed"
            job_meta["error_code"] = err_code
            job_meta["why"] = err_code
            if job_con.in_transaction:
                import contextlib as _ctx

                with _ctx.suppress(Exception):
                    job_con.rollback()
            try:
                if _count_saved_transcripts(job_con) > before_saved:
                    memoria.refresh(con=job_con, quiet=True)
            except Exception:
                pass
            raise
        finally:
            if job_id_holder:
                with _LOCK:
                    _CONTROLS.pop(job_id_holder[0], None)

    job = VOICE_JOBS.start(t("transcrever mensagens de voz"), work, meta=job_meta)
    job_id_holder.append(job["id"])
    job["total"] = initial_total
    with _LOCK:
        _CONTROLS[job["id"]] = {"kind": "voice_transcribe", "stop": stop_event}
        _LAST_JOB_BY_DB[db_k] = job["id"]
        _AUTO_JOBS_BY_DB.pop(db_k, None)
    return {"job": job["id"], "total": initial_total, "model": active_model}


def run_auto_for_update(
    con: sqlite3.Connection,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> dict | None:
    """Run `voice.auto_transcribe` inside a web update, publishing live progress and any non-ok `why`
    to `/api/voice/status` so Sources's voice card always reflects what happened."""
    if not settings.get("voice_auto"):
        return None
    if VOICE_JOBS.running() is not None or voice.screen_transcription_running():
        return {"why": "already_running", "skipped": True, "done": 0, "empty": 0, "failed": 0, "pending": 0}

    db_k = _db_key(con)
    eng_st = voice_engine.status(engine=_ENGINE)
    auto_id = secrets.token_hex(6)
    auto_stop = threading.Event()
    auto_entry: dict[str, Any] = {
        "id": auto_id,
        "kind": "voice_transcribe",
        "auto": True,
        "status": "running",
        "done": 0,
        "total": None,
        "model": eng_st.get("model"),
        "retry_failed": False,
        "why": None,
        "result": None,
        "_stop": auto_stop,
    }
    with _LOCK:
        _AUTO_JOBS_BY_DB[db_k] = auto_entry

    def _combined_stop() -> bool:
        if auto_stop.is_set():
            return True
        return bool(should_stop is not None and should_stop())

    def _auto_prog(done_n: int, total_n: int) -> None:
        with _LOCK:
            auto_entry["done"] = int(done_n)
            auto_entry["total"] = int(total_n)
            if auto_stop.is_set() or (should_stop is not None and should_stop()):
                auto_entry["status"] = "stopping"
        if on_progress is not None:
            on_progress(done_n, total_n)

    res = voice.auto_transcribe(
        con,
        engine=_ENGINE,
        quiet=True,
        progress=_auto_prog,
        should_stop=_combined_stop,
    )
    if not isinstance(res, dict):
        with _LOCK:
            if _AUTO_JOBS_BY_DB.get(db_k) is auto_entry:
                _AUTO_JOBS_BY_DB.pop(db_k, None)
        return res

    why_code = str(res.get("why") or "ok")
    if why_code == "already_running":
        with _LOCK:
            if _AUTO_JOBS_BY_DB.get(db_k) is auto_entry:
                _AUTO_JOBS_BY_DB.pop(db_k, None)
        return res

    if why_code == "stopped" or res.get("stopped"):
        final_status = "stopped"
        final_why: str | None = "stopped"
    elif why_code in ("engine_failing", "transcribe_failed", "model_load_failed", "db_locked"):
        final_status = "error"
        final_why = why_code
    elif why_code in ("no_engine", "no_model"):
        final_status = "error"
        final_why = why_code
    else:
        final_status = "done"
        final_why = why_code

    with _LOCK:
        auto_entry.update({
            "status": final_status,
            "why": final_why,
            "result": {k: v for k, v in res.items() if k != "error"},
        })
        # Clear manual pointer so `_voice_job_snapshot` surfaces this latest automatic outcome on Sources.
        _LAST_JOB_BY_DB.pop(db_k, None)
    return res


@route("POST", "/api/voice/stop")
def post_voice_stop(con, query, body):
    running = VOICE_JOBS.running()
    if running is None or (running.get("meta") or {}).get("kind") != "voice_transcribe":
        db_k = _db_key(con)
        with _LOCK:
            auto_cur = _AUTO_JOBS_BY_DB.get(db_k)
            if auto_cur is not None and auto_cur.get("status") in ("running", "stopping"):
                ev = auto_cur.get("_stop")
                if isinstance(ev, threading.Event):
                    ev.set()
                auto_cur["status"] = "stopping"
                return {"ok": True, "stopping": True, "job": auto_cur["id"]}
        return {"ok": True, "stopping": False, "job": None}
    jid = running["id"]
    with _LOCK:
        ctl = _CONTROLS.get(jid)
        if ctl is not None:
            ctl["stop"].set()
            return {"ok": True, "stopping": True, "job": jid}
    return {"ok": True, "stopping": False, "job": jid}


@route("POST", "/api/voice/models/download")
def post_voice_model_download(con, query, body):
    if demo_mode.active():
        raise actions.BadRequest(demo_mode.outbound_error(), code="demo_mode")
    if body.get("accept") is not True:
        raise actions.BadRequest(
            t("confirme o download do modelo antes de iniciar"),
            code="consent_required",
        )
    raw_model = body.get("model")
    if not isinstance(raw_model, str) or raw_model.strip() not in voice_models.MODEL_BY_NAME:
        raise actions.BadRequest(t("modelo Whisper inválido"), code="invalid_model")
    model_name = raw_model.strip()

    busy = VOICE_JOBS.running()
    if busy is not None:
        raise actions.BadRequest(t("já há um trabalho rodando: {label}", label=busy["label"]), code="busy")
    if voice.auto_transcription_running():
        raise actions.BadRequest(
            t("já há um trabalho rodando: {label}", label=t("transcrever mensagens de voz")),
            code="busy",
        )

    stop_event = threading.Event()
    db_k = _db_key(con)
    spec = voice_models.MODEL_BY_NAME[model_name]
    approx = int(spec["approx_bytes"])
    job_meta: dict[str, Any] = {
        "kind": "voice_download",
        "model": model_name,
        "why": None,
    }

    dl_id_holder: list[str] = []

    def work(job_con, progress):
        progress(0, approx, t("Baixando modelo Whisper {model}…", model=model_name))
        try:
            res = voice_models.download_model(
                model_name,
                accept=True,
                con=job_con,
                on_progress=lambda d, tot: progress(
                    int(d),
                    int(tot) if tot is not None else approx,
                    t("Baixando modelo Whisper {model}…", model=model_name),
                ),
                should_stop=stop_event.is_set,
            )
            cancelled = bool(isinstance(res, dict) and res.get("cancelled"))
            job_meta["why"] = "cancelled" if cancelled else "ok"
            return {
                "model": model_name,
                "cancelled": cancelled,
                "bytes": int(res.get("bytes") or 0) if isinstance(res, dict) else 0,
                "partial_bytes": int(res.get("partial_bytes") or 0) if isinstance(res, dict) else 0,
                "why": "cancelled" if cancelled else "ok",
            }
        except voice_models.ModelDownloadError as exc:
            job_meta["error_code"] = exc.code
            job_meta["why"] = exc.code
            raise
        finally:
            if dl_id_holder:
                with _LOCK:
                    _CONTROLS.pop(dl_id_holder[0], None)

    job = VOICE_JOBS.start(t("baixar modelo Whisper {model}", model=model_name), work, meta=job_meta)
    dl_id_holder.append(job["id"])
    job["total"] = approx
    with _LOCK:
        _CONTROLS[job["id"]] = {"kind": "voice_download", "stop": stop_event}
        _LAST_JOB_BY_DB[db_k] = job["id"]
        _AUTO_JOBS_BY_DB.pop(db_k, None)
    return {"job": job["id"], "model": model_name, "approx_bytes": approx}


@route("POST", "/api/voice/models/cancel")
def post_voice_model_cancel(con, query, body):
    running = VOICE_JOBS.running()
    if running is None or (running.get("meta") or {}).get("kind") != "voice_download":
        return {"ok": True, "cancelling": False, "job": None}
    jid = running["id"]
    with _LOCK:
        ctl = _CONTROLS.get(jid)
        if ctl is not None:
            ctl["stop"].set()
            return {"ok": True, "cancelling": True, "job": jid}
    return {"ok": True, "cancelling": False, "job": jid}
