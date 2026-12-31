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

from ..i18n import fmt_num, t
from . import actions, data
from .server import JOBS, route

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
    job = JOBS.get(job_id)
    if job and job.get("status") == "done" and isinstance((job.get("meta") or {}).get("_answer"), dict):
        return dict(job["meta"]["_answer"])
    return None


def _module():
    return actions.need("memoria", "ask", "status")


@route("GET", "/api/memory/status")
def get_status(con, query, body):
    """Counts only: is there an index and how big; with ?uid=, that person's name for the page."""
    out = _module().status()
    uid = query.get("uid")
    if uid and UID.fullmatch(uid) and (pid := data.person_id(con, uid)) is not None:
        live, name = con.execute("SELECT uid, name FROM people WHERE id = ?", (pid,)).fetchone()
        out["person"] = {"uid": live, "name": name or ""}
    return out


@route("POST", "/api/memory/index")
def post_index(con, query, body):
    """Build or refresh the search index from the screen, as `contacts memory index` does in a
    terminal. The words index needs no model. With `"vectors": true` it then adds the search by
    meaning, which asks the local embedding model for every passage that has no vector yet."""
    memoria = actions.need("memoria", "index", "build_vectors", "status")
    vectors = body.get("vectors", False)
    if not isinstance(vectors, bool):
        raise actions.BadRequest(t("vetores: sim ou não"), code="invalid_vectors")

    def work(job_con, progress):
        out = memoria.index(con=job_con, quiet=True, progress=progress)
        if vectors and out["passages"]:
            try:
                out["vectors"] = memoria.build_vectors(quiet=True, progress=progress)["done"]
            except OSError as exc:   # no Ollama, or it lacks the model: the words index stays
                raise SystemExit(t(
                    "O índice por palavras ficou pronto, mas o modelo local não respondeu ({error}). "
                    "A busca por significado precisa do Ollama com o modelo {model}.",
                    error=type(exc).__name__, model=memoria.VECTOR_MODEL,
                )) from exc
        return out

    label = t("índice de busca com significado") if vectors else t("índice de busca")
    job = JOBS.start(label, work, meta={"kind": "memoria_index"})
    return {"job": job["id"]}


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

    clean_q = " ".join(question.split())[:MAX_QUESTION]
    job_meta: dict = {"kind": "memoria"}

    def work(job_con, progress):
        res = memoria.ask(question, uid=uid, groups=groups, con=job_con, progress=progress)
        vid = memoria.verdict_id(clean_q, uid, groups)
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
        res["verdict_id"] = vid
        existing = memoria.get_verdict(job_con, vid)
        if existing and existing["answer"] == record["answer"]:
            res["verdict"] = {"id": vid, "verdict": existing["verdict"], "expected": existing["expected"]}
        else:
            res["verdict"] = None
        return res

    def _on_start(j):
        job_meta["_job_id"] = j["id"]

    def _on_finish(j):
        if isinstance(job_meta.get("_answer"), dict):
            _remember_answer(j["id"], job_meta["_answer"])

    job = JOBS.start(t("pergunta ao seu passado"), work, meta=job_meta, before_start=_on_start, on_finish=_on_finish)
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
    expected = body.get("expected")
    if expected is not None and not isinstance(expected, str):
        raise actions.BadRequest(t("texto inválido"), code="invalid_expected")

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
            expected=expected,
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
                expected=expected if "expected" in body else existing["expected"],
            )
    else:
        raise actions.BadRequest(t("informe a resposta a marcar"), code="missing_job")

    return {
        **out,
        "counts": memoria.verdict_counts(con),
    }
