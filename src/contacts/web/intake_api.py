"""HTTP API for the first-run onboarding assistant (#/welcome and #/sources/add).

Handles streaming multi-gigabyte uploads directly to `data/intake/<token>.part`
without loading files into RAM, content-based recognition, placement into
`sources/` and `data/takeout/`, one-click full map building (extract -> ingest ->
identify -> fast chain), owner email confirmation, and local AI readiness info.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import re
import secrets
import time
from datetime import date

from .. import db, demo_mode, identity, intake, ollama, settings
from ..i18n import t, tn
from . import actions, data, updates_api
from .server import JOBS, Handler, _public_job, route

UPLOAD_CHUNK = 2 * 1024 * 1024  # 2 MB streaming chunks
TOKEN_RE = re.compile(r"^[0-9a-f]{24}$")


def _require_main_base() -> None:
    if demo_mode.active():
        raise actions.BadRequest(demo_mode.import_error(), code="demo_mode")
    if not updates_api._main_base():
        raise actions.BadRequest(
            t("esta base é de demonstração: para trazer seus arquivos, abra o Saudade na sua base principal"),
            code="not_main_base",
        )


@route("GET", "/api/intake")
def get_intake(con, query, body):
    running = JOBS.running()
    out = intake.state(con, job_running=running is not None)
    out["running_job"] = _public_job(con, running)
    return out


@route("GET", "/api/intake/ai")
def get_intake_ai(con, query, body):
    return intake.ai_status(con)


@route("POST", "/api/intake/ai-host")
def post_intake_ai_host(con, query, body):
    if demo_mode.active():
        raise actions.BadRequest(demo_mode.network_settings_error(), code="demo_mode")
    raw_host = body.get("host")
    if not isinstance(raw_host, str):
        raise actions.BadRequest(t("informe o endereço do Ollama"), code="invalid_host")
    try:
        intake.save_ai_host(con, raw_host)
    except intake.IntakeError as exc:
        raise actions.BadRequest(str(exc), code=exc.code, **exc.extra) from None
    return {"ok": True, "ai": intake.ai_status(con)}


@route("POST", "/api/intake/ai-pull")
def post_intake_ai_pull(con, query, body):
    if demo_mode.active():
        raise actions.BadRequest(demo_mode.outbound_error(), code="demo_mode")
    try:
        model = intake.validate_pull_model(body.get("model"))
    except intake.IntakeError as exc:
        raise actions.BadRequest(str(exc), code=exc.code, **exc.extra) from None
    busy = JOBS.running()
    if busy:
        raise actions.BadRequest(t("já há um trabalho rodando: {label}", label=busy["label"]), code="busy")

    job_meta: dict = {"kind": "ai_pull", "model": model, "host": ollama.base()}

    def work(_job_con, progress):
        try:
            return intake.pull_ollama_model(model, on_progress=progress)
        except intake.IntakeError as exc:
            job_meta["error_code"] = exc.code
            if "error_type" in exc.extra:
                job_meta["error_type"] = exc.extra["error_type"]
            raise SystemExit(str(exc)) from None

    job = JOBS.start(t("baixar modelo {model}", model=model), work, meta=job_meta)
    return {"job": job["id"], "model": model}


def handle_upload(handler: Handler, query: dict) -> dict:
    """Stream raw body of `PUT /api/intake/upload?name=<name>&hint=<kind>` to disk, then recognize."""
    try:
        _require_main_base()
    except actions.BadRequest:
        handler.close_connection = True
        raise

    raw_len = handler.headers.get("Content-Length")
    if raw_len is None or raw_len == "":
        handler.close_connection = True
        raise actions.BadRequest(t("tamanho inválido"), code="size")
    try:
        length = int(raw_len)
    except ValueError:
        handler.close_connection = True
        raise actions.BadRequest(t("tamanho inválido"), code="size") from None
    if length <= 0:
        handler.close_connection = True
        raise actions.BadRequest(t("arquivo vazio"), code="empty")

    raw_name = query.get("name") or "arquivo"
    display_name = intake.sanitize_filename(raw_name)
    hint = query.get("hint") or ""

    try:
        intake.check_disk_space(length, kind_hint=hint, name=raw_name)
    except intake.IntakeError as exc:
        handler.close_connection = True
        raise actions.BadRequest(str(exc), code=exc.code, **exc.extra) from None

    staging = intake.intake_dir()
    staging.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(12)
    part_path = staging / f"{token}.part"
    written = 0
    completed = False
    try:
        with os.fdopen(os.open(part_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            while written < length:
                want = min(UPLOAD_CHUNK, length - written)
                chunk = handler.rfile.read(want)
                if not chunk:
                    break
                out.write(chunk)
                written += len(chunk)
            out.flush()

        if written != length:
            handler.close_connection = True
            raise actions.BadRequest(
                t("o envio foi interrompido antes do fim ({written} de {total} bytes)",
                  written=written, total=length),
                code="size_mismatch",
            )

        # Refuse a request that sent extra trailing bytes past Content-Length.
        extra = b""
        with contextlib.suppress(OSError, AttributeError):
            handler.connection.setblocking(False)
            try:
                extra = handler.rfile.read(1)
            except BlockingIOError:
                extra = b""
            finally:
                handler.connection.setblocking(True)
        if extra:
            handler.close_connection = True
            raise actions.BadRequest(t("tamanho do envio não confere com Content-Length"), code="size_mismatch")

        info = intake.recognize(part_path, name=raw_name)
        if info["ok"] and info["kind"] == "gmail" and info["detail"].get("format") != "mbox":
            try:
                intake.check_disk_space(length, kind_hint="gmail", name=raw_name, already_written=True)
            except intake.IntakeError as exc:
                raise actions.BadRequest(str(exc), code=exc.code, **exc.extra) from None

        if not info["ok"]:
            return {
                "ok": False,
                "id": None,
                "name": display_name,
                "size": length,
                "kind": None,
                "files": info["files"],
                "reason": info["reason"],
                "detail": info["detail"],
            }

        ready_path = staging / f"{token}.ready"
        meta_path = staging / f"{token}.json"
        os.replace(part_path, ready_path)
        completed = True
        meta = {
            "id": token,
            "name": display_name,
            "raw_name": raw_name[:200],
            "size": length,
            "kind": info["kind"],
            "files": info["files"],
            "detail": info["detail"],
            "created_at": int(time.time()),
        }
        with os.fdopen(os.open(meta_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as mf:
            json.dump(meta, mf, ensure_ascii=False)
        return {
            "ok": True,
            "id": token,
            "name": display_name,
            "size": length,
            "kind": info["kind"],
            "files": info["files"],
            "detail": info["detail"],
            "reason": None,
        }
    finally:
        if not completed:
            with contextlib.suppress(OSError):
                part_path.unlink(missing_ok=True)


@route("POST", "/api/intake/accept")
def post_intake_accept(con, query, body):
    _require_main_base()
    token = body.get("id")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise actions.BadRequest(t("identificador de envio inválido"), code="invalid_id")
    staging = intake.intake_dir()
    ready_path = staging / f"{token}.ready"
    meta_path = staging / f"{token}.json"
    if not ready_path.is_file() or not meta_path.is_file():
        raise actions.NotFound(token)

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise actions.BadRequest(t("metadados de envio inválidos"), code="invalid_id") from exc

    kind = body.get("kind") or meta.get("kind")
    if not isinstance(kind, str):
        raise actions.BadRequest(t("fonte inválida"), code="unknown_kind")

    try:
        placed = intake.place(
            ready_path,
            kind,
            name=meta.get("raw_name") or meta.get("name"),
            account=body.get("account"),
            key=body.get("key"),
        )
    except intake.IntakeError as exc:
        raise actions.BadRequest(str(exc), code=exc.code, **exc.extra) from None

    with contextlib.suppress(OSError):
        ready_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)

    con.execute("DELETE FROM meta WHERE key = ?", (f"intake_waiting:{placed['kind']}",))
    con.commit()
    running = JOBS.running()
    return {
        "ok": True,
        "placed": placed,
        "state": intake.state(con, job_running=running is not None),
    }


@route("POST", "/api/intake/discard")
def post_intake_discard(con, query, body):
    _require_main_base()
    token = body.get("id")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise actions.BadRequest(t("identificador de envio inválido"), code="invalid_id")
    staging = intake.intake_dir()
    for suffix in (".ready", ".json", ".part"):
        with contextlib.suppress(OSError):
            (staging / f"{token}{suffix}").unlink(missing_ok=True)
    return {"ok": True}


@route("POST", "/api/intake/whatsapp-me")
def post_intake_whatsapp_me(con, query, body):
    _require_main_base()
    raw_name = body.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise actions.BadRequest(t("informe qual nome é o seu"), code="invalid_name")
    try:
        intake.save_whatsapp_me(raw_name)
    except intake.IntakeError as exc:
        raise actions.BadRequest(str(exc), code=exc.code, **exc.extra) from None
    running = JOBS.running()
    return {"ok": True, "state": intake.state(con, job_running=running is not None)}


@route("GET", "/api/intake/whatsapp-local")
def get_intake_whatsapp_local(con, query, body):
    _require_main_base()
    if not intake.whatsapp_local_available():
        return {"available": False, "voice_files": None, "voice_bytes": None}
    try:
        counts = intake.inspect_whatsapp_desktop()
    except intake.IntakeError:
        return {"available": True, "voice_files": None, "voice_bytes": None}
    return {"available": True, **counts}


@route("POST", "/api/intake/whatsapp-local")
def post_intake_whatsapp_local(con, query, body):
    _require_main_base()
    if not intake.whatsapp_local_available():
        raise actions.BadRequest(
            t("a leitura direta do WhatsApp local só está disponível no aplicativo para Mac"),
            code="not_available",
        )
    busy = JOBS.running()
    if busy:
        raise actions.BadRequest(t("já há um trabalho rodando: {label}", label=busy["label"]), code="busy")

    # Audio is copied only when the screen asks for it, which it does after showing how many voice
    # messages there are and how big they are.
    include_voice = body.get("include_voice") is True
    job_meta: dict = {"kind": "whatsapp_local", "include_voice": include_voice}

    def work(_job_con, progress):
        try:
            return intake.copy_whatsapp_desktop(on_progress=progress, include_voice=include_voice)
        except intake.IntakeError as exc:
            job_meta["error_code"] = exc.code
            raise SystemExit(exc.code) from None

    job = JOBS.start(t("trazer do WhatsApp deste Mac"), work, meta=job_meta)
    return {"job": job["id"]}


@route("POST", "/api/intake/waiting")
def post_intake_waiting(con, query, body):
    _require_main_base()
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in intake.CATALOG_BY_KEY:
        raise actions.BadRequest(t("fonte inválida"), code="unknown_kind")
    waiting = bool(body.get("waiting", True))
    if waiting:
        db.set_meta(con, f"intake_waiting:{kind}", date.today().isoformat())
    else:
        con.execute("DELETE FROM meta WHERE key = ?", (f"intake_waiting:{kind}",))
    con.commit()
    running = JOBS.running()
    return {"ok": True, "state": intake.state(con, job_running=running is not None)}


@route("POST", "/api/intake/dismiss")
def post_intake_dismiss(con, query, body):
    dismissed = bool(body.get("dismissed", True))
    if dismissed:
        db.set_meta(con, "intake_dismissed", "1")
    else:
        con.execute("DELETE FROM meta WHERE key = 'intake_dismissed'")
    con.commit()
    return {"ok": True, "first_run": intake.first_run(con)}


@route("POST", "/api/intake/signal-key")
def post_intake_signal_key(con, query, body):
    _require_main_base()
    raw_key = body.get("key")
    if not isinstance(raw_key, str):
        raise actions.BadRequest(t("informe a chave de recuperação do backup do Signal"), code="empty_key")
    try:
        intake.save_signal_key(raw_key)
    except intake.IntakeError as exc:
        raise actions.BadRequest(str(exc), code=exc.code, **exc.extra) from None
    running = JOBS.running()
    return {"ok": True, "state": intake.state(con, job_running=running is not None)}


def _split_email_tokens(raw) -> list[str]:
    if isinstance(raw, str):
        return [tok for tok in re.split(r"[\s,;]+", raw) if tok]
    if isinstance(raw, list):
        tokens: list[str] = []
        for entry in raw:
            if not isinstance(entry, str):
                raise actions.BadRequest(t("informe um endereço de e-mail válido"), code="invalid_email", invalid=[str(entry)])
            tokens.extend(tok for tok in re.split(r"[\s,;]+", entry) if tok)
        return tokens
    raise actions.BadRequest(t("informe um endereço de e-mail válido"), code="invalid_email", invalid=[])


def _save_owner_seed_emails(con, raw_inputs) -> list[str]:
    tokens = _split_email_tokens(raw_inputs)
    if not tokens:
        raise actions.BadRequest(t("informe um endereço de e-mail válido"), code="invalid_email", invalid=[])
    valid: list[str] = []
    invalid: list[str] = []
    for tok in tokens:
        try:
            checked = settings.validate("me", [tok])
        except ValueError:
            if tok not in invalid:
                invalid.append(tok)
            continue
        if not checked:
            if tok not in invalid:
                invalid.append(tok)
            continue
        norm = checked[0]
        if norm not in valid:
            valid.append(norm)
    if invalid:
        raise actions.BadRequest(
            tn(
                len(invalid),
                "Endereço de e-mail inválido: {emails}",
                "Endereços de e-mail inválidos: {emails}",
                emails=", ".join(invalid),
            ),
            code="invalid_email",
            invalid=invalid,
        )
    current = list(settings.get("me") or [])
    changed = False
    for email in valid:
        if email not in current:
            current.append(email)
            changed = True
    if changed:
        settings.save({"me": current})
    identity.curate_me(con, add=valid)
    return valid


def _save_owner_seed_email(con, raw_email: str) -> str:
    return _save_owner_seed_emails(con, raw_email)[0]


@route("POST", "/api/intake/me")
def post_intake_me(con, query, body):
    _require_main_base()
    raw_email = body.get("email")
    action = body.get("action")
    if not isinstance(raw_email, str) or not raw_email.strip():
        raise actions.BadRequest(t("informe um endereço de e-mail válido"), code="invalid_email")
    if action == "add":
        _save_owner_seed_email(con, raw_email)
    elif action == "confirm":
        norm = raw_email.strip().lower()
        identity.curate_me(con, confirm=[norm])
    elif action == "reject":
        norm = raw_email.strip().lower()
        identity.curate_me(con, reject=[norm])
    else:
        raise actions.BadRequest(t("ação inválida"), code="invalid_action")
    running = JOBS.running()
    return {"ok": True, "state": intake.state(con, job_running=running is not None)}


@route("POST", "/api/intake/build")
def post_intake_build(con, query, body):
    """Run one background job (with backup beforehand) executing whatever is needed in order:
    extract -> ingest -> identify (when there is new mail) -> FAST_CHAIN."""
    _require_main_base()
    busy = JOBS.running()
    if busy:
        raise actions.BadRequest(t("já há um trabalho rodando: {label}", label=busy["label"]), code="busy")

    raw_emails = body.get("emails")
    raw_email = body.get("email")
    collected: list[str] = []
    if raw_emails is not None:
        collected.extend(_split_email_tokens(raw_emails))
    if raw_email is not None:
        if not isinstance(raw_email, str):
            raise actions.BadRequest(t("informe um endereço de e-mail válido"), code="invalid_email", invalid=[])
        collected.extend(_split_email_tokens(raw_email))
    if collected:
        _save_owner_seed_emails(con, collected)

    st = intake.state(con, job_running=False)
    need_extract = intake.gmail_needs_extract()
    need_ingest = need_extract or st["ingest_interrupted"] or intake.gmail_needs_ingest(con)
    need_identify = need_ingest or st["me_needs_identify"]

    if (need_ingest or need_identify) and st["needs_owner_email"]:
        raise actions.BadRequest(
            t("informe o seu endereço de e-mail principal antes de montar o mapa"),
            code="needs_owner_email",
        )

    has_any_source = (
        need_extract
        or need_ingest
        or any(s["status"] in ("received", "imported") for s in st["sources"])
    )
    if not has_any_source:
        raise actions.BadRequest(
            t("adicione pelo menos um arquivo antes de montar o mapa"),
            code="nothing_to_build",
        )

    ordered: list[str] = []
    if need_extract:
        ordered.append("extrair")
    if need_ingest:
        ordered.append("indexar")
    if need_identify:
        ordered.append("identificar")
    ordered.extend(updates_api.FAST_CHAIN)

    import threading

    from .. import i18n
    from . import desktop_api

    stop_event = threading.Event()

    def _build_should_stop() -> bool:
        if stop_event.is_set():
            return True
        return bool(desktop_api.SHELL is not None and desktop_api.SHELL.leaving.is_set())

    def work(job_con, progress):
        total = len(ordered) + 1
        progress(0, total, t("Cópia de segurança…"))
        try:
            updates_api.run_backup()
        except SystemExit as exc:
            if exc.code not in (0, None):
                reason = exc.code if isinstance(exc.code, str) else t("código {code}", code=exc.code)
                raise SystemExit(t("A cópia de segurança falhou ({reason}); nada foi mudado.", reason=reason)) from None
        except Exception as exc:
            raise SystemExit(
                t("A cópia de segurança falhou ({reason}); nada foi mudado.", reason=type(exc).__name__)
            ) from None

        done_labels: list[str] = []
        warnings: list[str] = []
        takes_progress = "on_progress" in inspect.signature(updates_api.run_step).parameters
        for idx, key in enumerate(ordered):
            if _build_should_stop():
                break
            step_label = t(updates_api.STEP_INFO[key][0])
            progress(idx, total, t("Etapa {step}/{total}: {label}…", step=idx + 1, total=total, label=step_label))

            def _sub(frac: float, detail_text: str, base_idx: int = idx) -> None:
                clamped = max(0.0, min(0.99, float(frac)))
                progress(round(base_idx + clamped, 3), total, detail_text)

            call_kw = {"on_progress": _sub} if takes_progress else {}
            if key == "importar":
                try:
                    updates_api.run_step(job_con, key, **call_kw)
                except SystemExit as exc:
                    warnings.append(str(exc))
                    continue
            else:
                updates_api.run_step(job_con, key, **call_kw)
            if key == "extrair":
                intake.prune_extracted_zips()
            done_labels.append(step_label)

        intake.mark_imported_fingerprints(job_con)
        job_con.commit()
        if settings.get("voice_auto") and not _build_should_stop():
            progress(len(ordered), total, t("Transcrevendo mensagens de voz novas…"))

            def _voice_prog(done_n: int, total_n: int) -> None:
                progress(
                    len(ordered),
                    total,
                    t(
                        "Transcrevendo mensagens de voz novas ({done} de {total})…",
                        done=i18n.fmt_num(done_n),
                        total=i18n.fmt_num(total_n),
                    ),
                )

            updates_api._auto_transcribe_voice(job_con, on_progress=_voice_prog, should_stop=_build_should_stop)
        idx_step = len(ordered)
        index_label = t("Índice de busca")
        progress(
            idx_step,
            total,
            t("Etapa {step}/{total}: {label}…", step=idx_step + 1, total=total, label=index_label),
        )
        try:
            from .. import memoria

            def _idx_prog(_n_passages: int, _tot=None, detail_text: str | None = None) -> None:
                if detail_text:
                    progress(
                        idx_step,
                        total,
                        t(
                            "Etapa {step}/{total}: {label} ({detail})",
                            step=idx_step + 1,
                            total=total,
                            label=index_label,
                            detail=detail_text,
                        ),
                    )

            memoria.index(con=job_con, quiet=True, progress=_idx_prog)
            done_labels.append(index_label)
        except (Exception, SystemExit) as exc:
            data.log(t("índice de busca ao fim da montagem falhou ({error})", error=type(exc).__name__))

        progress(total, total, t("Pronto."))
        done_text = ", ".join(done_labels) if done_labels else t("concluído")
        if warnings:
            summary = t("Pronto: {done}. Aviso na importação ({warning}).", done=done_text, warning=warnings[0])
        else:
            summary = t("Pronto: {done}.", done=done_text)
        return {"steps": ordered, "message": summary, "warnings": warnings}

    job = JOBS.start(t("montar meu mapa"), work, meta={"kind": "intake_build", "steps": ordered}, stop_event=stop_event)
    return {"job": job["id"], "steps": ordered}
