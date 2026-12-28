"""Routes of "Perguntar": a question to the owner's archive, answered with the passages cited.

Everything goes through `contacts.memoria`; this file only turns it into routes. An answer
may take the local model a minute, so it runs as a background job (the shared JOBS: one
model job at a time) and the page polls /api/jobs/<id>. The answer and the passages are the
owner's own content, shown only on his local page.
"""

from __future__ import annotations

import re

from ..i18n import fmt_num, t
from . import actions, data
from .server import JOBS, route

UID = re.compile(r"[\w-]{1,40}")
MAX_QUESTION = 20_000   # memoria.MAX_QUESTION (memoria loads only when asked)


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
    groups = body.get("groups", True)
    if not isinstance(groups, bool):
        raise actions.BadRequest(t("grupos: sim ou não"), code="invalid_groups")

    def work(job_con, progress):
        return memoria.ask(question, uid=uid, groups=groups, con=job_con, progress=progress)

    job = JOBS.start(t("pergunta ao seu passado"), work, meta={"kind": "memoria"})
    return {"job": job["id"]}
