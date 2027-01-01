"""Routes of "Perguntar": a question to the owner's archive, answered with the passages cited.

Everything goes through `contacts.memoria`; this file only turns it into routes. An answer
may take the local model a minute, so it runs as a background job (the shared JOBS: one
model job at a time) and the page polls /api/jobs/<id>. The answer and the passages are the
owner's own content, shown only on his local page.
"""

from __future__ import annotations

from collections import OrderedDict
import re
import threading

from .. import demo_mode, intake, ollama, pipeline
from ..i18n import fmt_num, t
from . import actions, data
from .server import ASK_JOBS, DEEP_JOBS, JOBS, _public_job, route

UID = re.compile(r"[\w-]{1,40}")
JOB_ID_RE = re.compile(r"[0-9a-f]{12}")
MAX_QUESTION = 20_000   # memoria.MAX_QUESTION (memoria loads only when asked)
_MAX_ANSWER_CACHE = 256
_ANSWERS_LOCK = threading.Lock()
_ANSWERS: OrderedDict[str, dict] = OrderedDict()


def _remember_answer(job_id: str, record: dict) -> None:
    with _ANSWERS_LOCK:
        _ANSWERS[job_id] = record
        _ANSWERS.move_to_end(job_id)
        while len(_ANSWERS) > _MAX_ANSWER_CACHE:
            _ANSWERS.popitem(last=False)


def _lookup_answer(job_id: str) -> dict | None:
    with _ANSWERS_LOCK:
        found = _ANSWERS.get(job_id)
    if found is not None:
        return dict(found)
    get_fn = getattr(JOBS, "get", None)
    job = ASK_JOBS.get(job_id) or DEEP_JOBS.get(job_id) or (get_fn(job_id) if callable(get_fn) else None)
    if job and job.get("status") == "done" and isinstance((job.get("meta") or {}).get("_answer"), dict):
        record = dict(job["meta"]["_answer"])
        _remember_answer(job_id, record)
        return record
    return None


def _module():
    return actions.need("memoria", "ask", "status")


def _probe_vector_models(models: list[str]) -> tuple[bool, dict[str, tuple[bool, int | None]]]:
    """Check in one Ollama tags request whether Ollama responds and which of `models` are installed."""
    targets = {m: pipeline._tag(m) for m in models if m}
    try:
        listed = intake._fetch_ollama_tags(pipeline.OLLAMA_TAGS, timeout=1.5)
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, GeneratorExit)):
            raise
        return False, {}
    by_tag: dict[str, int | None] = {}
    for entry in listed:
        if not isinstance(entry, dict):
            continue
        raw_sz = entry.get("size")
        sz = int(raw_sz) if isinstance(raw_sz, (int, float)) and not isinstance(raw_sz, bool) and raw_sz > 0 else None
        for k in ("name", "model"):
            if entry.get(k):
                by_tag.setdefault(pipeline._tag(str(entry[k])), sz)
    found: dict[str, tuple[bool, int | None]] = {}
    for m, tag in targets.items():
        if tag in by_tag:
            found[m] = (True, by_tag[tag])
        else:
            found[m] = (False, None)
    return True, found


def _active_memory_job(con, vector_models: tuple[str, ...]) -> dict | None:
    running = JOBS.running()
    if running is None:
        return None
    meta = running.get("meta") or {}
    kind = meta.get("kind")
    if kind == "memoria_index":
        return _public_job(con, running)
    wanted_tags = {pipeline._tag(m) for m in vector_models if m}
    if kind == "ai_pull" and pipeline._tag(str(meta.get("model") or "")) in wanted_tags:
        return _public_job(con, running)
    return None


@route("GET", "/api/memory/status")
def get_status(con, query, body):
    """Counts only: index size, vector progress, measured speed, Ollama model state, and running job."""
    memoria = _module()
    out = memoria.status()
    uid = query.get("uid")
    if uid and UID.fullmatch(uid) and (pid := data.person_id(con, uid)) is not None:
        live, name = con.execute("SELECT uid, name FROM people WHERE id = ?", (pid,)).fetchone()
        out["person"] = {"uid": live, "name": name or ""}
    out["verdict_counts"] = memoria.verdict_counts(con)
    out["demo"] = demo_mode.active()
    out["ollama_host"] = ollama.address()
    v_model = out.get("vector_model") or getattr(memoria, "VECTOR_MODEL", "")
    def_model = out.get("default_vector_model") or getattr(memoria, "VECTOR_MODEL", "")
    active_job = _active_memory_job(con, (v_model, def_model))
    out["job"] = active_job
    if out["demo"]:
        out["ollama_running"] = False
        out["vector_model_installed"] = None
        out["vector_model_size"] = None
        out["default_vector_model_installed"] = None
        out["default_vector_model_size"] = None
    elif active_job is not None:
        out["ollama_running"] = True
        is_idx = active_job.get("meta", {}).get("kind") == "memoria_index"
        out["vector_model_installed"] = True if is_idx else None
        out["vector_model_size"] = None
        out["default_vector_model_installed"] = True if is_idx else None
        out["default_vector_model_size"] = None
    elif query.get("ollama") == "0":
        out["ollama_running"] = None
        out["vector_model_installed"] = None
        out["vector_model_size"] = None
        out["default_vector_model_installed"] = None
        out["default_vector_model_size"] = None
    else:
        models_to_check = [m for m in dict.fromkeys((v_model, def_model)) if m]
        running_ok, found = _probe_vector_models(models_to_check) if models_to_check else (False, {})
        out["ollama_running"] = running_ok
        out["vector_model_installed"] = found[v_model][0] if running_ok and v_model in found else None
        out["vector_model_size"] = found[v_model][1] if running_ok and v_model in found else None
        out["default_vector_model_installed"] = found[def_model][0] if running_ok and def_model in found else None
        out["default_vector_model_size"] = found[def_model][1] if running_ok and def_model in found else None
    return out


@route("POST", "/api/memory/index")
def post_index(con, query, body):
    """Build or refresh the search index from the screen, as `contacts memory index` does in a
    terminal. The words index needs no model. With `"vectors": true` it then adds or updates the
    active search-by-meaning setting (or switches to the current default when `"upgrade": true`)."""
    memoria = actions.need("memoria", "index", "build_vectors", "status", "make_space")
    vectors = body.get("vectors", False)
    if not isinstance(vectors, bool):
        raise actions.BadRequest(t("vetores: sim ou não"), code="invalid_vectors")
    upgrade = body.get("upgrade", False)
    if not isinstance(upgrade, bool):
        raise actions.BadRequest(t("troca de modelo: sim ou não"), code="invalid_upgrade")

    stop_event = threading.Event()
    job_meta: dict = {
        "kind": "memoria_index",
        "vectors": vectors,
        "upgrade": upgrade,
        "vector_space": None,
        "vector_model": None,
        "phase": "index",
        "passages_total": None,
        "vectors_ready": 0,
        "vectors_missing": None,
        "vectors_rate": None,
        "eta_seconds": None,
        "stopping": False,
    }

    def work(job_con, progress):
        out = memoria.index(con=job_con, quiet=True, progress=progress)
        if vectors and out["passages"] and not stop_event.is_set():
            requested_space = memoria.make_space() if upgrade else None
            st = memoria.status(space=requested_space)
            target_space = st.get("vector_space") or memoria.make_space()
            total_p = int(st.get("passages") or out["passages"])
            base_ready = int(st.get("vectors_ready") or 0)
            base_missing = int(st.get("vectors_missing") or max(0, total_p - base_ready))
            v_model = st.get("vector_model") or memoria.VECTOR_MODEL
            job_meta.update({
                "vector_space": target_space,
                "vector_model": v_model,
                "phase": "vectors",
                "passages_total": total_p,
                "vectors_ready": base_ready,
                "vectors_missing": base_missing,
                "vectors_rate": st.get("vectors_rate"),
                "eta_seconds": st.get("eta_seconds"),
                "stopping": stop_event.is_set(),
            })
            progress(
                base_ready,
                total_p,
                t("{done} de {total} trechos com vetor…", done=fmt_num(base_ready), total=fmt_num(total_p)),
            )

            def _on_batch(batch_done: int, batch_todo: int, rate: float) -> None:
                now_ready = min(total_p, base_ready + batch_done)
                now_missing = max(0, batch_todo - batch_done)
                eta = max(1, round(now_missing / rate)) if now_missing > 0 and rate > 0 else 0
                job_meta.update({
                    "vectors_ready": now_ready,
                    "vectors_missing": now_missing,
                    "vectors_rate": round(rate, 2),
                    "eta_seconds": eta,
                    "stopping": stop_event.is_set(),
                })
                progress(
                    now_ready,
                    total_p,
                    t("{done} de {total} trechos com vetor…", done=fmt_num(now_ready), total=fmt_num(total_p)),
                )

            try:
                vres = memoria.build_vectors(
                    space=target_space,
                    quiet=True,
                    should_stop=stop_event.is_set,
                    on_batch=_on_batch,
                )
                out["vectors"] = vres["done"]
                out["stopped"] = bool(vres.get("stopped"))
                out["vectors_ready"] = min(total_p, base_ready + vres["done"])
                out["passages"] = total_p
            except OSError as exc:   # no Ollama, or it lacks the model: the words index stays
                raise SystemExit(t(
                    "O índice por palavras ficou pronto, mas o modelo local não respondeu ({error}). "
                    "A busca por significado precisa do Ollama com o modelo {model}.",
                    error=type(exc).__name__, model=v_model,
                )) from exc
        elif vectors and stop_event.is_set():
            out["vectors"] = 0
            out["stopped"] = True
        return out

    label = t("índice de busca com significado") if vectors else t("índice de busca")
    job = JOBS.start(label, work, meta=job_meta, stop_event=stop_event)
    return {"job": job["id"]}


def _words_only_embedder(_texts, _model, _dim):
    raise OSError("vectors_building")


@route("POST", "/api/memory/ask")
def post_ask(con, query, body):
    memoria = _module()
    question = body.get("question")
    if not isinstance(question, str) or len(question.strip()) < 3:
        raise actions.BadRequest(t("escreva a pergunta"), code="empty_question")
    if len(question) > MAX_QUESTION:
        raise actions.BadRequest(t("pergunta longa demais (até {max} caracteres)", max=fmt_num(MAX_QUESTION)),
                                 code="question_too_long")
    uid = body.get("uid") or None
    if uid is not None and (not isinstance(uid, str) or not UID.fullmatch(uid)):
        raise actions.BadRequest(t("pessoa inválida"), code="invalid_person")
    if uid is not None and (pid := data.person_id(con, uid)) is not None:
        uid = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]
    groups = body.get("groups", True)
    if not isinstance(groups, bool):
        raise actions.BadRequest(t("grupos: sim ou não"), code="invalid_groups")
    deep = body.get("deep") is True
    stop_event = threading.Event()

    clean_q = " ".join(question.split())[:MAX_QUESTION]
    running_fn = getattr(JOBS, "running", None)
    other_job = running_fn() if callable(running_fn) else None
    index_running = bool(other_job and (other_job.get("meta") or {}).get("kind") == "memoria_index")
    job_meta: dict = {
        "kind": "memoria",
        "_job_id": None,
        "_answer": None,
    }

    research = {"deep": True, "should_stop": stop_event.is_set} if deep else {}

    def work(job_con, progress):
        cur_idx = running_fn() if callable(running_fn) else None
        building_vectors = bool(
            cur_idx
            and cur_idx.get("status") == "running"
            and (cur_idx.get("meta") or {}).get("kind") == "memoria_index"
            and (cur_idx.get("meta") or {}).get("vectors")
        )
        if building_vectors:
            class _WordsOnlyMemoria(memoria.Memoria):
                @property
                def has_vectors(self) -> bool:
                    return False

            mem_ctx = _WordsOnlyMemoria(con=job_con, embedder=_words_only_embedder)
            try:
                res = memoria.ask(question, uid=uid, groups=groups, memoria=mem_ctx, progress=progress, **research)
            finally:
                mem_ctx.close()
        else:
            res = memoria.ask(question, uid=uid, groups=groups, con=job_con, progress=progress, **research)
        mode = {"deep": True} if res.get("route") == "pesquisa" else {}
        vid = memoria.verdict_id(clean_q, uid, groups, **mode)
        record = {
            "id": vid,
            "question": clean_q,
            "uid": uid,
            "groups": groups,
            "route": str(res.get("route") or "busca"),
            "answer": str(res.get("answer") or ""),
            "citations": [c["key"] for c in (res.get("citations") or ()) if isinstance(c, dict) and c.get("key")],
        }
        job_meta["_answer"] = record
        if jid := job_meta.get("_job_id"):
            _remember_answer(jid, record)
        find_fn = getattr(memoria, "find_verdict", None)
        existing = find_fn(job_con, clean_q, uid, groups, **mode) if callable(find_fn) else memoria.get_verdict(job_con, vid)
        res["verdict_id"] = existing["id"] if existing else vid
        if existing and existing["answer"] == record["answer"]:
            res["verdict"] = {"id": existing["id"], "verdict": existing["verdict"], "expected": existing["expected"]}
        else:
            res["verdict"] = None
        return res

    runner = DEEP_JOBS if deep else ASK_JOBS if index_running else JOBS     # minutes of searching hold nothing else
    job = runner.start(t("pergunta ao seu passado"), work, meta=job_meta, **({"stop_event": stop_event} if deep else {}))
    if isinstance(job, dict) and isinstance(job.get("id"), str):
        job_meta["_job_id"] = job["id"]
        if isinstance(job_meta.get("_answer"), dict):
            _remember_answer(job["id"], job_meta["_answer"])
    return {"job": job["id"]}


@route("GET", "/api/memory/verdicts")
def get_verdicts(con, query, body):
    """Owner-marked questions from contacts.db (codes, counts, and stored question fields)."""
    memoria = actions.need("memoria", "list_verdicts", "verdict_counts")
    return {
        "verdicts": memoria.list_verdicts(con),
        "counts": memoria.verdict_counts(con),
    }


@route("POST", "/api/memory/verdict")
def post_verdict(con, query, body):
    """Save, update, or clear (`verdict: null`) the owner's verdict on an Ask answer.

    Never trusts answer text from the client: looks up the completed server job (`job`) or an
    existing row in `ask_verdict` (`id`). Returns codes and counts only.
    """
    memoria = actions.need(
        "memoria", "ASK_VERDICTS", "save_verdict", "clear_verdict", "get_verdict", "is_verdict_id", "verdict_counts"
    )
    verdict = body.get("verdict")
    if verdict is not None and (not isinstance(verdict, str) or verdict not in memoria.ASK_VERDICTS):
        raise actions.BadRequest(t("veredito inválido"), code="invalid_verdict")
    has_expected = "expected" in body
    expected = body.get("expected")
    if expected is not None and not isinstance(expected, str):
        raise actions.BadRequest(t("texto inválido"), code="invalid_expected")
    expected_kw = {"expected": expected} if has_expected else {}

    raw_job = body.get("job")
    raw_id = body.get("id")
    if raw_job is not None:
        if not isinstance(raw_job, str) or not JOB_ID_RE.fullmatch(raw_job):
            raise actions.BadRequest(t("resposta não encontrada"), code="unknown_job")
        record = _lookup_answer(raw_job)
        if record is None:
            raise actions.BadRequest(t("resposta não encontrada"), code="unknown_job")
        out = memoria.save_verdict(
            con,
            question=record["question"],
            uid=record["uid"],
            groups=record["groups"],
            route=record["route"],
            answer=record["answer"],
            citations=record["citations"],
            verdict=verdict,
            **expected_kw,
        )
    elif raw_id is not None:
        if not memoria.is_verdict_id(raw_id):
            raise actions.BadRequest(t("identificador inválido"), code="invalid_id")
        if verdict is None:
            out = memoria.clear_verdict(con, raw_id)
        else:
            existing = memoria.get_verdict(con, raw_id)
            if existing is None:
                raise actions.BadRequest(t("resposta não encontrada"), code="unknown_answer")
            out = memoria.save_verdict(
                con,
                question=existing["question"],
                uid=existing["uid"],
                groups=existing["groups"],
                route=existing["route"],
                answer=existing["answer"],
                citations=existing["citations"],
                verdict=verdict,
                **expected_kw,
            )
    else:
        raise actions.BadRequest(t("informe a resposta a marcar"), code="missing_job")

    return {
        **out,
        "counts": memoria.verdict_counts(con),
    }
