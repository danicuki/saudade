"""The local web server: a JSON API and a single-page app, on 127.0.0.1 only.

Standard library only (ThreadingHTTPServer). Each request opens its own SQLite
connection, so slow pages never block each other and other jobs can keep
writing to the same database. Privacy and safety:
- it binds to 127.0.0.1 and answers only requests addressed to 127.0.0.1 or
  localhost on its own port (a foreign Host header is refused: DNS rebinding);
- every /api/ request needs the server's key (secrets.token_urlsafe), so
  another account or a container on this machine cannot read or change anything
  over loopback: the terminal shows the address with `?t=<key>` once, the first
  visit trades it for an HttpOnly SameSite=Strict cookie (named after the port,
  since cookies are not port-scoped) and the page carries no key in its URL;
  scripts may send the `X-Contatos-Key` header instead. The page itself and its
  static files hold no data and need no key. `contacts web` keeps the key in a
  file next to the database it serves (data/contacts.db.web.key, readable by the
  owner only), so a restart does not lock out an open page; a demo or scratch
  database gets its own file, so a key shown in a demo run never opens the real
  base; deleting the file makes a new key at the next start;
- POSTs must come from the page itself (Origin check) and carry JSON, which a
  cross-site form cannot send;
- the page loads nothing from outside (strict Content-Security-Policy) and
  sends no referrer when the owner follows a link;
- request logs carry no query strings (a search is a name).
Long model jobs (drafting messages) run in a background thread, one at a time,
and the page polls /api/jobs/<id>.

Each request speaks one language (contacts.i18n): the page's `X-Contatos-Lang` header, else
the preference, else `Accept-Language`, else Portuguese; the answer says which in
`Content-Language`, and a job keeps the language of the request that started it. The
catalogs (`GET /api/i18n?lang=en`) hold no data and need no key: the page without its key
says how to get in, in the owner's language too.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import json
import os
import re
import secrets
import socket
import socketserver
import sqlite3
import threading
import time
import traceback
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .. import db, demo_mode, i18n, settings, surface
from ..i18n import t
from . import actions, data, warm

STATIC = Path(__file__).parent / "static"
HOST = "127.0.0.1"
WINDOWS = os.name == "nt"
MAX_BODY = 1 << 20
KEY_HEADER = "X-Contatos-Key"
LANG_HEADER = "X-Contatos-Lang"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json",
         ".woff2": "font/woff2"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "media-src 'self'; connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")


# ---------------------------------------------------------------- background jobs

RETRY_BASE_SECONDS = 5.0
FINISHED_KEPT = 50       # finished jobs a page may still ask about


class Jobs:
    """Background work with progress, one model job at a time (the GPU is shared)."""

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.lock = threading.Lock()

    def running(self) -> dict | None:
        # a copy: screens ask this without the lock, while another request adds its job
        return next((j for j in list(self.items.values()) if j["status"] == "running"), None)

    def start(self, label: str, work, poll=None, meta: dict | None = None,
              *, total: int | None = None, stop_event: threading.Event | None = None,
              before_start=None, on_finish=None) -> dict:
        """Run `work(con, progress)` in a thread. Progress comes from progress(done, total)
        or, when given, from `poll(con) -> (done, total)`, called whenever the page asks."""
        with self.lock:
            busy = self.running()
            if busy:
                raise actions.BadRequest(t("já há um trabalho rodando: {label}", label=busy["label"]), code="busy")
            ev = stop_event if stop_event is not None else threading.Event()
            job = {"id": secrets.token_hex(6), "label": label, "detail": None, "status": "running", "done": 0,
                   "total": total, "started": time.time(), "finished": None, "error": None, "result": None,
                   "poll": poll, "meta": meta or {}, "_stop": ev}
            for old in [i for i, j in self.items.items() if j["status"] != "running"][:-FINISHED_KEPT]:
                del self.items[old]
            self.items[job["id"]] = job
            if before_start is not None:
                before_start(job)

        def progress(done: int, total: int | None = None, detail: str | None = None) -> None:
            job["done"] = done
            if total is not None:
                job["total"] = total
            if detail is not None:
                job["detail"] = detail

        def target() -> None:
            con = None
            try:
                con = db.connect()
                # While `contacts atualizar` writes, a job that read first and writes later can
                # find its snapshot stale ("database is locked" at once, no waiting): start over.
                for attempt in range(8):
                    began = time.monotonic()
                    try:
                        with settings.held():
                            job["result"] = work(con, progress)
                        break
                    except sqlite3.OperationalError as exc:
                        # Only the instant stale-snapshot conflict is worth a new try; a lock held
                        # past the 300 s busy timeout means a long write (an ingest): give up.
                        if "locked" not in str(exc) or attempt == 7 or time.monotonic() - began > 60:
                            raise
                        con.rollback()
                        job["label"] = t("{label} (base ocupada pela atualização; tentando de novo)", label=label)
                        ev.wait(RETRY_BASE_SECONDS + RETRY_BASE_SECONDS * attempt)
                job["label"] = label
                job["status"] = "done"
            except BaseException as exc:  # SystemExit too (e.g. "rode contacts identify"): never a job stuck "running"
                job["status"] = "error"
                job["error"] = str(exc) if isinstance(exc, SystemExit) else type(exc).__name__
                data.log(t("trabalho '{label}' falhou ({error})", label=label, error=type(exc).__name__))
                traceback.print_exc()
            finally:
                job["finished"] = time.time()
                if con is not None:
                    with contextlib.suppress(Exception):
                        from .. import pipeline

                        con.rollback()   # what the job did not commit is not kept, as when closing
                        pipeline.shrink_log(con, data.log)
                    con.close()
                if on_finish is not None:
                    with contextlib.suppress(Exception):
                        on_finish(job)

        # The job speaks the language of the request that started it (threads do not inherit it).
        threading.Thread(target=contextvars.copy_context().run, args=(target,), daemon=True,
                         name=f"job-{job['id']}").start()
        return job

    def get(self, job_id: str) -> dict | None:
        return self.items.get(job_id)

    def stop(self, job_id: str | None = None) -> dict | None:
        """Request cooperative cancellation of the running job (or `job_id`)."""
        with self.lock:
            cand = self.items.get(job_id) if job_id else self.running()
            if cand is None or cand["status"] != "running":
                return None
            ev = cand.get("_stop")
            if isinstance(ev, threading.Event):
                ev.set()
            return cand


JOBS = Jobs()
VOICE_JOBS = Jobs()
ASK_JOBS = Jobs()
DEEP_JOBS = Jobs()            # research in depth: minutes long, beside everything else
JOBS.any_running = lambda: JOBS.running() or VOICE_JOBS.running() or ASK_JOBS.running() or DEEP_JOBS.running()  # type: ignore[attr-defined]
_ACTIVE_SERVER: contextvars.ContextVar[Server | None] = contextvars.ContextVar("_ACTIVE_SERVER", default=None)


def current_server() -> Server | None:
    return _ACTIVE_SERVER.get()


def current_port() -> int | None:
    srv = _ACTIVE_SERVER.get()
    return int(srv.server_address[1]) if srv is not None else None


def request_switch(target: str) -> bool:
    """Ask a `serve()`-managed HTTP server to shut down and `execv` into `target` ('demo'|'real')."""
    srv = _ACTIVE_SERVER.get()
    if srv is None or os.name == "nt":
        return False
    if not getattr(srv, "_can_exec_switch", False):
        return False
    srv.switch_to = target
    if getattr(srv, "_shutdown_on_switch", True):
        threading.Timer(0.15, srv.shutdown).start()
    return True

@dataclass(frozen=True)
class RawResponse:
    """A binary HTTP response (e.g. a person's local photo) returned from an API route."""
    payload: bytes
    content_type: str
    cache: str = "no-store"
    headers: dict[str, str] = field(default_factory=dict)
    status: int = HTTPStatus.OK


@dataclass(frozen=True)
class FileResponse:
    """A streamed local file response supporting HTTP byte-range requests (e.g. voice audio)."""
    path: Path
    content_type: str
    cache: str = "no-store"
    headers: dict[str, str] = field(default_factory=dict)


_RANGE_NUMBER = re.compile(r"[0-9]{1,18}")


def _range_number(text: str) -> int | None:
    """A byte position of a `Range` header, or `None` when it is not a plain number (`str.isdigit`
    also accepts signs such as "²", and a number thousands of digits long cannot be converted)."""
    return int(text) if _RANGE_NUMBER.fullmatch(text) else None


def _parse_byte_range(raw: str | None, total: int) -> tuple[int, int] | str | None:
    """Parse a single `Range: bytes=...` header against a file of `total` bytes.

    Returns `(start, end)` inclusive for satisfiable single ranges, `'unsatisfiable'` when a
    `bytes=` range is invalid or out of bounds (HTTP 416), or `None` when no single byte range
    applies (serve full HTTP 200).
    """
    if not raw:
        return None
    s = raw.strip()
    if not s.lower().startswith("bytes="):
        return None
    spec = s[6:].strip()
    if "," in spec:
        return None
    if "-" not in spec or total <= 0:
        return "unsatisfiable"
    left, right = spec.split("-", 1)
    left, right = left.strip(), right.strip()
    if not left and not right:
        return "unsatisfiable"
    if not left:
        suffix = _range_number(right)
        if suffix is None or suffix <= 0:
            return "unsatisfiable"
        return (max(0, total - suffix), total - 1)
    start = _range_number(left)
    if start is None or start >= total:
        return "unsatisfiable"
    if not right:
        return (start, total - 1)
    end = _range_number(right)
    if end is None or end < start:
        return "unsatisfiable"
    return (start, min(end, total - 1))


# ---------------------------------------------------------------- routes

ROUTES: list[tuple[str, re.Pattern, object]] = []


def route(method: str, pattern: str, *, kept: bool = False):
    """Register a handler. `kept`: its answer comes only from the database and the preferences,
    and is expensive: the same question gets the same answer until one of them changes (memo)."""
    def register(fn):
        ROUTES.append((method, re.compile(f"^{pattern}$"), _keeping(pattern, fn) if kept else fn))
        return fn
    return register


def _keeping(pattern: str, fn):
    from . import memo

    @functools.wraps(fn)
    def handler(con, query, body, **groups):
        def work() -> bytes:
            result = fn(con, query, body, **groups)
            _mark_uid_photos(con, pattern, result)
            return _encoded(result)

        asked = (tuple(sorted(query.items())), tuple(sorted(groups.items())))
        return RawResponse(memo.value(con, pattern, asked, work), JSON_TYPE)
    return handler


JSON_TYPE = "application/json; charset=utf-8"


def _encoded(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str).encode()


def _int(query: dict, key: str, default: int, low: int = 0, high: int = 10_000) -> int:
    try:
        return max(low, min(high, int(query.get(key, default))))
    except ValueError:
        return default


@route("GET", "/api/home", kept=True)
def get_home(con, query, body):
    out = data.home(con)
    out["matches"] = _optional_count(lambda: actions.match_count(con))
    out["campaigns"] = _optional(lambda: campaigns_list(con))
    return out


@route("GET", "/api/home/reconnect", kept=True)
def get_home_reconnect(con, query, body):
    """Home's "who to reconnect with". It weighs every person with the campaign rules, so the
    screen asks for it after the rest of Home has drawn instead of waiting for it."""
    return _optional(lambda: reconnect_home(con))


def _optional_count(fn) -> dict:
    try:
        return {"available": True, "n": fn()}
    except actions.Unavailable:
        return {"available": False, "n": 0}
    except Exception as exc:
        data.log(t("contagem falhou ({error})", error=type(exc).__name__))
        return {"available": False, "n": 0}


def _optional(fn) -> dict:
    try:
        return fn()
    except actions.Unavailable:
        return {"available": False}
    except Exception as exc:
        data.log(t("recurso opcional falhou ({error})", error=type(exc).__name__))
        return {"available": False}


@route("GET", "/api/meta")
def get_meta(con, query, body):
    from .. import intake

    topics, _ = data.person_topics(con)
    modules = {name: data.optional(name) is not None
               for name in ("dossier", "resolve", "campaigns", "deliverability", "topics", "story", "interactions")}
    close_band, present_band, past_peak = data.closeness.thresholds()
    return {"roles": [{"tag": r, "label": data.LABELS[r]} for r in data.ROLES], "labels": data.LABELS,
            "channels": list(data.CHANNELS), "topics": topics, "modules": modules,
            "circles": {"close": close_band, "present": present_band, "past_peak": past_peak},
            "layers": [{"key": k, "label": label, "hint": hint} for k, label, hint in data.kinds.LAYERS],
            "demo": demo_mode.meta_state(in_desktop=desktop_api.SHELL is not None),
            "lang": i18n.current(), "langs": _langs(),
            "desktop": desktop_api.state(),
            "gender_enabled": bool(settings.get("estimate_gender")),
            "people_list_everyone": bool(settings.get("people_list_everyone")),
            "person_langs": data.person_langs(con), "setup": {"first_run": intake.first_run(con)}}


def _langs() -> list[dict]:
    """The languages the interface can be switched to, each by its own name."""
    return [{"code": code, "name": i18n.AUTONYM[code]} for code in i18n.offered()]


@route("GET", "/api/people", kept=True)
def get_people(con, query, body):
    size = _int(query, "size", 50, 1, 500)
    page = _int(query, "page", 1, 1, 100_000)
    list_out = query.get("list_out", "") in ("1", "true")
    total, rows, genders, scope_info = data.people_list_page(
        con, q=query.get("q", ""), role=query.get("role", ""), channel=query.get("channel", ""),
        circle_key=query.get("circle", ""), email=query.get("email", ""), sort=query.get("sort", "rank"),
        desc=query.get("dir", "desc") != "asc", limit=size, offset=(page - 1) * size, layer=query.get("layer", ""),
        view=query.get("view", ""), lang=query.get("lang", ""), word=query.get("word", "")[:80],
        lst=query.get("list", ""), list_out=list_out, gender=query.get("gender", ""),
        country=query.get("country", ""), city=query.get("city", ""), place_sure=query.get("place_sure", ""),
        scope=query.get("scope", "known"))
    out = {"total": total, "page": page, "size": size, "rows": rows}
    if scope_info is not None:
        out.update(scope_info)
    if genders is not None:
        out["genders"] = genders
    return out


@route("GET", "/api/map", kept=True)
def get_map(con, query, body):
    return data.map_points(con)


@route("GET", "/api/places", kept=True)
def get_places(con, query, body):
    from . import places_api

    return places_api.summary(
        con,
        scope=query.get("scope", "known"),
        circle_key=query.get("circle", ""),
        role=query.get("role", ""),
    )


@route("GET", "/api/places/filters", kept=True)
def get_places_filters(con, query, body):
    from . import places_api

    return places_api.filters(con, scope=query.get("scope", "known"))


@route("GET", "/api/places/world")
def get_places_world(con, query, body):
    from . import places_api

    return places_api.world()


@route("GET", "/api/places/suggest")
def get_places_suggest(con, query, body):
    from . import places_api

    return places_api.suggest(query.get("q", ""))


def _with_roles(con, people: list[dict]) -> list[dict]:
    """Each person's main role (the colour of their avatar), photo flag and DNC/block flags, by the
    one rule of every screen; the build-local person id goes away."""
    pids = [p["pid"] for p in people]
    roles = data.roles_by_person(con, pids)
    owner_dnc, shut_map = data.kept_out_details(con, pids)
    with_photo = data.photos_of(con, pids)
    for p in people:
        pid = p.pop("pid")
        reason = shut_map.get(pid)
        p["main_role"] = data.main_role(roles.get(pid))
        p["dnc"] = pid in owner_dnc or reason is not None
        p["dnc_owner"] = pid in owner_dnc
        p["shut"] = reason is not None
        p["shut_reason"] = reason
        p["has_photo"] = pid in with_photo
        p.pop("circle_id", None)
    return people


@route("GET", "/api/circles", kept=True)
def get_circles(con, query, body):
    out = actions.need("circles", "listing").listing(con, include_hidden=query.get("hidden") == "1")
    _with_roles(con, [face for c in out["circles"] for face in c["faces"]])
    return out


@route("POST", "/api/circles/rewrite")
def post_circles_rewrite(con, query, body):
    """Name circles in the active interface language with the local model (preserving any
    previously stored names in other languages inside `circle_names`)."""
    circles_mod = actions.need("circles", "build", "listing")
    if "people" not in data.tables(con):
        raise actions.BadRequest(t("as pessoas ainda não foram reunidas"))
    target_lang = circles_mod._output_lang(i18n.current())

    def work(job_con, progress):
        progress(0, 1, t("Renomeando círculos…"))
        out = circles_mod.build(
            job_con,
            thread_weight=circles_mod.OWNER_THREAD_WEIGHT,
            name_with_model=True,
            lang=target_lang,
            on_progress=lambda d, tot: progress(d, tot, t("Renomeando círculos…")),
        )
        left = circles_mod.listing(job_con, lang=target_lang).get("n_other_language", 0)
        return {
            "lang": target_lang,
            "model_down": bool(out.get("model_down")),
            "other_language": left,
        }

    job = JOBS.start(t("reescrever nomes dos círculos"), work, meta={"kind": "circles_rewrite"})
    return {"job": job["id"]}


@route("POST", "/api/topics/rewrite")
def post_topics_rewrite(con, query, body):
    """Name topic clusters in the active interface language with the local model (reusing
    stored noise judgements and keeping previous language labels in `topic_labels`)."""
    topics_mod = actions.need("topics", "build", "other_language_count")
    have = data.tables(con)
    if "units" not in have or not con.execute("SELECT 1 FROM units WHERE vector IS NOT NULL LIMIT 1").fetchone():
        raise actions.BadRequest(t("os vetores dos temas ainda não foram calculados"))
    target_lang = topics_mod._output_lang(i18n.current())

    def work(job_con, progress):
        progress(0, 1, t("Renomeando temas…"))
        out = topics_mod.build(
            job_con,
            labels=True,
            lang=target_lang,
            on_progress=lambda d, tot: progress(d, tot, t("Renomeando temas…")),
        ) or {}
        return {
            "lang": target_lang,
            "labelled": out.get("labelled", 0),
            "reused": out.get("reused", 0),
            "failed": out.get("failed", 0),
            "other_language": out.get("other_language", 0),
        }

    job = JOBS.start(t("reescrever temas"), work, meta={"kind": "topics_rewrite"})
    return {"job": job["id"]}


@route("GET", r"/api/circles/(?P<key>[\w-]{1,40})", kept=True)
def get_circle(con, query, body, key):
    found = actions.need("circles", "detail").detail(con, key)
    if found is None:
        raise actions.NotFound(key)
    _with_roles(con, found["members"] + found["nearby"] + found.get("taken_out", []))
    return found


@route("GET", r"/api/circles/(?P<key>[\w-]{1,40})/emails")
def get_circle_emails(con, query, body, key):
    found = actions.need("circles", "member_emails").member_emails(con, key)
    if found is None:
        raise actions.NotFound(key)
    return {"emails": found}


@route("POST", r"/api/circles/(?P<key>[\w-]{1,40})/member")
def post_circle_member(con, query, body, key):
    """The owner on one person of a circle: {"uid", "member": true | false | null (take it back)}."""
    member = body.get("member")
    if member not in (True, False, None) or not isinstance(body.get("uid"), str):
        raise actions.BadRequest(t("uid e member (sim, não ou nulo)"))
    found = actions.need("circles", "set_member").set_member(con, key, body["uid"], member)
    if found is None:
        raise actions.NotFound(key)
    return found


@route("POST", r"/api/circles/(?P<key>[\w-]{1,40})")
def post_circle(con, query, body, key):
    """The owner's name for a circle ("" or null: the automatic one) and whether it is hidden."""
    module = actions.need("circles", "set_override")
    try:
        found = module.set_override(con, key, **{k: body[k] for k in ("name", "hidden") if k in body})
    except ValueError as exc:
        raise actions.BadRequest(str(exc))
    if found is None:
        raise actions.NotFound(key)
    return found


@route("GET", "/api/sources")
def get_sources(con, query, body):
    from . import updates_api

    out = data.sources(con)
    out["steps"] = updates_api.steps_status(con, out["sources"])
    out["fast_chain"] = updates_api.fast_chain_info()
    out["running_job"] = _public_job(con, JOBS.running())
    return out


@route("GET", "/api/messages/threads", kept=True)
def get_messages_threads(con, query, body):
    from . import messages_api

    return messages_api.list_threads(
        con,
        fonte=query.get("source"),
        pessoa=query.get("person"),
        q=query.get("q"),
        de=query.get("from"),
        ate=query.get("to"),
        dir=query.get("dir"),
        grupos=query.get("groups"),
        voz=query.get("voice"),
        page=query.get("page", 1),
        size=query.get("size", 50),
    )


@route("GET", "/api/messages/thread")
def get_messages_thread(con, query, body):
    from . import messages_api

    return messages_api.get_thread(
        con,
        query.get("id", ""),
        limit=query.get("limit", 100),
        before=query.get("before"),
        after=query.get("after"),
        around=query.get("around"),
        month=query.get("month"),
        q=query.get("q"),
        person=query.get("person"),
        all=query.get("all"),
        voz=query.get("voice"),
    )


@route("GET", r"/api/person/(?P<uid>[\w-]{1,40})", kept=True)
def get_person(con, query, body, uid):
    return actions.dossier(con, uid)


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/roles")
def post_roles(con, query, body, uid):
    if body.get("reset") is True:
        return actions.reset_roles(con, uid)
    return actions.set_roles(con, uid, body.get("roles"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/split")
def post_split(con, query, body, uid):
    return actions.split_identities(con, uid, body.get("identities"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/note")
def post_note(con, query, body, uid):
    return actions.set_note(con, uid, body.get("note", ""))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/not-person")
def post_not_person(con, query, body, uid):
    return actions.set_not_person(con, uid, bool(body.get("value")))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/gender")
def post_gender(con, query, body, uid):
    if "gender" not in body:
        raise actions.BadRequest(t("gênero deve ser f, m, none ou nulo"), code="invalid_gender")
    return actions.set_gender(con, uid, body.get("gender"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/name")
def post_person_name(con, query, body, uid):
    if "name" not in body:
        raise actions.BadRequest(t("nome inválido"), code="invalid_name")
    return actions.set_name(con, uid, body.get("name"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/place")
def post_place(con, query, body, uid):
    return actions.set_place(con, uid, body)


@route("GET", r"/api/person/(?P<uid>[\w-]{1,40})/life-fact")
def get_life_fact(con, query, body, uid):
    return actions.life_proof(con, uid, query.get("key"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/life-fact")
def post_life_fact(con, query, body, uid):
    return actions.set_life_fact(con, uid, body)


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/join")
def post_join(con, query, body, uid):
    return actions.join_people(con, uid, body.get("other"))


@route("GET", "/api/people/mini")
def get_minis(con, query, body):
    """Small dossiers (names, identities, entries and their source, period, volume) for the
    people found when the owner searches someone to join: enough to tell them apart."""
    found_pids: list[tuple[str, int]] = []
    for uid in (query.get("uids") or "").split(",")[:12]:
        if uid and (pid := data.person_id(con, uid)) is not None:
            found_pids.append((uid, pid))
    picked = actions._picked_photos(con, [pid for _, pid in found_pids])
    return {"people": [{"uid": uid, **actions.mini(con, pid, picked_photo=picked.get(pid))} for uid, pid in found_pids]}


@route("GET", r"/api/people/(?P<uid>[\w-]{1,40})/photo")
def get_person_photo(con, query, body, uid):
    """Serve the person's chosen local photo (authenticated, read-only, strictly inside data/fotos/)."""
    con.execute("PRAGMA query_only = ON")
    pid = data.person_id(con, uid)
    if pid is None:
        raise actions.NotFound(uid)
    photos_mod = data.optional("photos")
    if photos_mod is None:
        raise actions.NotFound(uid)
    found = photos_mod.read_person_photo(con, pid)
    if found is None:
        raise actions.NotFound(uid)
    raw, ctype, sha = found
    return RawResponse(payload=raw, content_type=ctype, cache="private, max-age=86400", headers={"ETag": f'"{sha}"'})


@route("GET", r"/api/voice/(?!status$)(?P<sha256>.+)")
def get_voice(con, query, body, sha256):
    """Serve a stored voice audio file by SHA-256 (authenticated, read-only, Range-capable).

    Only serves hashes recorded in `chat_media` (`kind = 'voice'`) of the active database,
    never using the request parameter as a filesystem path.
    """
    from .. import voice

    con.execute("PRAGMA query_only = ON")
    if not isinstance(sha256, str) or not voice.is_sha256(sha256) or sha256 != sha256.lower():
        raise actions.NotFound(sha256)
    if "chat_media" not in data.tables(con):
        raise actions.NotFound(sha256)
    row = con.execute(
        "SELECT ext, mime FROM chat_media WHERE sha256 = ? AND kind = 'voice' LIMIT 1",
        (sha256,),
    ).fetchone()
    if row is None:
        raise actions.NotFound(sha256)
    ext, mime = row
    if not isinstance(ext, str) or ext not in voice.ALLOWED_EXTS:
        raise actions.NotFound(sha256)
    try:
        root = voice.voice_dir().resolve()
        audio_path = voice.path(sha256, ext).resolve()
        if root not in audio_path.parents or not audio_path.is_file():
            raise actions.NotFound(sha256)
    except (OSError, ValueError) as exc:
        raise actions.NotFound(sha256) from exc
    ctype = mime or voice.MIME_BY_EXT.get(ext, "application/octet-stream")
    return FileResponse(
        path=audio_path,
        content_type=ctype,
        cache="private, max-age=86400",
        headers={"ETag": f'"{sha256}"'},
    )


@route("POST", "/api/people/batch")
def post_people_batch(con, query, body):
    """Quick/batch action on one or more people, returning previous states for Undo."""
    return actions.batch_people(con, body)


@route("POST", "/api/people/batch-undo")
def post_people_batch_undo(con, query, body):
    """Undo a previous quick/batch action."""
    return actions.batch_undo(con, body.get("undo"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/confirm-joins")
def post_confirm_joins(con, query, body, uid):
    return actions.confirm_joins(con, uid)


@route("GET", r"/api/person/(?P<uid>[\w-]{1,40})/preview")
def get_preview(con, query, body, uid):
    return actions.messages_preview(con, uid, _int(query, "n", 8, 1, 20))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/email")
def post_email_verdict(con, query, body, uid):
    return actions.email_verdict(con, uid, body.get("email"), body.get("verdict"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/add-email")
def post_add_email(con, query, body, uid):
    return actions.add_email(con, uid, body.get("email"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/remove-email")
def post_remove_email(con, query, body, uid):
    return actions.remove_email(con, uid, body.get("email"))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/story")
def post_person_story(con, query, body, uid):
    """Write or rewrite this person's relationship story in the active interface language."""
    story_mod = actions.need("story", "write_stories", "story_of", "output_language")
    pid = actions._pid(con, uid)
    row = con.execute("SELECT uid, is_me FROM people WHERE id = ?", (pid,)).fetchone()
    if not row or row[1]:
        raise actions.BadRequest(t("esta pessoa é você"))
    live_uid = row[0]
    target_lang, _ = story_mod.output_language(i18n.current())

    def work(job_con, progress):
        from .. import people as people_mod

        cur = people_mod.live_uid(job_con, live_uid) or live_uid
        progress(0, 1, t("Escrevendo a história…"))
        counts = story_mod.write_stories(uids=[cur], lang=target_lang) or {}
        progress(1, 1, t("Pronto"))
        st = story_mod.story_of(job_con, cur, target_lang=target_lang)
        ok = bool(st and not st.get("other_language")) and not counts.get("failed")
        return {
            "uid": cur,
            "lang": target_lang,
            "written": counts.get("written", 0),
            "current": counts.get("current", 0),
            "failed": counts.get("failed", 0),
            "other_language": bool(st and st.get("other_language")),
            "stories": int(ok),
        }

    job = JOBS.start(t("reescrever história"), work, meta={"kind": "story", "uid": live_uid})
    return {"job": job["id"]}


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/this-is-me")
def post_this_is_me(con, query, body, uid):
    return actions.this_is_me(con, uid)


def _me_needs_identify(con) -> bool:
    """True when what `me` says is not yet reflected in `message_flags`/`address_stats`: an
    address of the owner whose messages do not count as his yet, or an address he said is
    not his whose messages still do."""
    from . import memo

    return memo.value(con, "needs identify", (), lambda: _mine_not_counted(con))


def _mine_not_counted(con) -> bool:
    tables = data.tables(con)
    if not {"messages", "addresses", "message_addresses", "me"} <= tables:
        return False
    if "message_flags" not in tables or "address_stats" not in tables:
        return True
    from .. import identity

    if con.execute(
        "SELECT 1 FROM addresses ad JOIN me ON me.email = ad.email"
        f" WHERE {identity.MINE} AND ("
        "   EXISTS (SELECT 1 FROM address_stats s WHERE s.address_id = ad.id)"
        "   OR EXISTS (SELECT 1 FROM message_addresses ma JOIN message_flags f ON f.message_id = ma.message_id"
        "              WHERE ma.address_id = ad.id AND ma.role = 'from' AND f.from_me = 0)"
        " ) LIMIT 1"
    ).fetchone():
        return True
    # A message with two senders stays his while the other sender is one of his addresses.
    other_is_mine = identity.MINE.replace("me.", "om.")
    return bool(con.execute(
        "SELECT 1 FROM me JOIN addresses ad ON ad.email = me.email"
        " JOIN message_addresses ma ON ma.address_id = ad.id AND ma.role = 'from'"
        " JOIN message_flags f ON f.message_id = ma.message_id AND f.from_me = 1"
        " WHERE (me.confirmed = 0 OR (me.confirmed IS NULL AND me.source = 'name'))"
        " AND NOT EXISTS (SELECT 1 FROM message_addresses o JOIN addresses oa ON oa.id = o.address_id"
        "                 JOIN me om ON om.email = oa.email"
        f"                 WHERE o.message_id = ma.message_id AND o.role = 'from' AND {other_is_mine})"
        " LIMIT 1"
    ).fetchone())


@route("POST", "/api/people/rebuild")
def post_rebuild(con, query, body):
    """Apply the owner's identity decisions now: rebuild people, with their timeline and
    closeness (about a minute, as `contacts people`), then, for the person he was looking at
    (`uid`, followed through the merge), redo the story and the roles with the local model.
    One job at a time, like every other job. The result says whether the circles and ties were
    computed too (`circles_built`): their failure is logged and does not fail the rebuild."""
    raw_uids = body.get("uids")
    if raw_uids is not None:
        if not isinstance(raw_uids, list) or not all(isinstance(u, str) for u in raw_uids):
            raise actions.BadRequest(t("uids inválidos"))
        uids = [u for u in raw_uids if u]
    else:
        raw_uid = body.get("uid")
        if raw_uid is not None and not isinstance(raw_uid, str):
            raise actions.BadRequest(t("uid inválido"))
        uids = [raw_uid] if raw_uid else []
    run_identify = body.get("identify", False)
    if not isinstance(run_identify, bool):
        raise actions.BadRequest(t("identify inválido"))

    def work(job_con, progress):
        from .. import cli, people, story, tags
        from . import updates_api
        progress(0, 4, t("reconstruindo as pessoas…"))
        tables = data.tables(job_con)
        if "messages" in tables and (run_identify or _me_needs_identify(job_con)):
            updates_api._run_identify(job_con)
        cli.main(["people"])
        try:
            from .. import resolve

            resolve.apply_calibration(job_con)
        except (Exception, SystemExit) as exc:
            data.log(t("calibração depois da reconstrução falhou ({error})", error=type(exc).__name__))
        progress(1, 4, t("calculando laços e círculos…"))
        done = []
        circles_built = False   # the empty Circles and Ties screens wait for this, not just "done"
        try:   # the circles follow: new people, his word on who is of which circle (no model names)
            from .. import circles

            circles.build(job_con, thread_weight=circles.OWNER_THREAD_WEIGHT, name_with_model=False)
            circles_built = True
            done.append(t("laços e círculos"))
        except (Exception, SystemExit) as exc:
            data.log(t("círculos depois da reconstrução falharam ({error})", error=type(exc).__name__))
        progress(2, 4, t("atualizando papéis…") if uids else t("finalizando…"))
        live = list(dict.fromkeys(people.live_uid(job_con, u) or u for u in uids))
        if live:
            try:
                if "uids" in tags.tag_people.__code__.co_varnames:
                    tags.tag_people(uids=live)
                    done.append(t("papéis"))
            except (Exception, SystemExit) as exc:  # the model may be off: the rebuild still counts
                data.log(t("papéis depois da junção falharam ({error})", error=type(exc).__name__))
            progress(3, 4, t("reescrevendo a história…"))
            counts = {}
            try:
                counts = story.write_stories(uids=live) or {}
            except (Exception, SystemExit) as exc:
                data.log(t("história depois da junção falhou ({error})", error=type(exc).__name__))
            # Each failure is skipped inside (the local model off, say): only say "refeita" when it was.
            if counts.get("written") or counts.get("current"):
                done.append(t("história"))
            elif counts.get("failed"):
                data.log(t("história depois da junção não escrita: o modelo local falhou ({n})", n=counts["failed"]))
        progress(4, 4, t("pronto"))
        # "a e b e c", one pair at a time, as the message always said it.
        what = functools.reduce(lambda a, b: t("{a} e {b}", a=a, b=b), done) if done else ""
        message = t("Pronto: pessoas reconstruídas; {what} refeitos.", what=what) if done else t("Pronto: pessoas reconstruídas.")
        result = {"uids": live, "circles_built": circles_built, "message": message}
        if live:   # how many of them have a story now, whatever happened above
            result["stories"] = sum(1 for u in live if story.story_of(job_con, u))
        return result
    job = JOBS.start(t("aplicar suas decisões"), work, meta={"kind": "rebuild"})
    return {"job": job["id"]}


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/feedback")
def post_feedback(con, query, body, uid):
    return actions.feedback_on(con, uid, body.get("area"), body.get("ref"), body.get("verdict"))


@route("GET", "/api/decisions/pending")
def get_decisions_pending(con, query, body):
    """How many of the owner's identity decisions wait for the next rebuild of people."""
    return {"waiting": actions.decisions_waiting(con)}


@route("GET", "/api/review/matches", kept=True)
def get_matches(con, query, body):
    par = _int(query, "pair", 0, 0, 1_000_000_000) or None
    return actions.matches(con, _int(query, "limit", 20, 1, 200), par=par)


@route("GET", "/api/review/likely", kept=True)
def get_likely(con, query, body):
    return actions.likely(con, _int(query, "limit", 30, 1, 100))


@route("POST", "/api/review/matches/batch")
def post_matches_batch(con, query, body):
    return actions.decide_matches(con, body.get("decisions"))


@route("POST", r"/api/review/matches/(?P<cid>\d{1,12})")
def post_match(con, query, body, cid):
    return actions.decide_match(con, int(cid), body.get("same"), body.get("idents"))


@route("GET", "/api/review/stars", kept=True)
def get_stars(con, query, body):
    return actions.stars(con, _int(query, "limit", 20, 1, 100))


@route("POST", "/api/review/stars")
def post_star(con, query, body):
    return actions.decide_star(con, body.get("pairs"), body.get("chosen"))


@route("GET", "/api/review/homonyms", kept=True)
def get_homonyms(con, query, body):
    return actions.homonyms(con, _int(query, "limit", 20, 1, 100))


@route("POST", "/api/review/homonyms")
def post_homonyms(con, query, body):
    return actions.decide_homonyms(con, body.get("piles"))


@route("POST", "/api/review/undo")
def post_undo(con, query, body):
    return actions.undo_decisions(con, body.get("pairs"))


@route("GET", "/api/review/merged", kept=True)
def get_merged(con, query, body):
    return actions.merged_for_review(con, _int(query, "limit", 30, 1, 200), query.get("evidence") or None)


@route("POST", r"/api/review/merged/(?P<a>\d{1,12})-(?P<b>\d{1,12})")
def post_merged(con, query, body, a, b):
    return actions.decide_merged(con, int(a), int(b), body.get("same"))


@route("GET", "/api/review/counts", kept=True)
def get_review_counts(con, query, body):
    matches = _optional_count(lambda: actions.match_count(con))
    merged = _optional_count(lambda: actions.merged_count(con))
    return {"matches": matches["n"] if matches["available"] else None,
            "roles": len(data.uncertain_roles(con, limit=1000)),
            "merged": merged["n"] if merged["available"] else None}


@route("GET", "/api/review/roles", kept=True)
def get_review_roles(con, query, body):
    return {"items": data.uncertain_roles(con, limit=_int(query, "limit", 30, 1, 200))}


def _public_job(con, job: dict | None) -> dict | None:
    if job is None:
        return None
    if job["poll"]:
        job["done"], job["total"] = job["poll"](con)
    snap = job.copy()
    out = {k: v for k, v in snap.items() if k not in ("poll", "result") and not k.startswith("_")}
    if isinstance(out.get("meta"), dict):
        out["meta"] = {mk: mv for mk, mv in out["meta"].copy().items() if not str(mk).startswith("_")}
    out["result"] = snap.get("result") if snap.get("status") == "done" and isinstance(snap.get("result"), dict) else None
    return out


@route("GET", "/api/jobs/current")
def get_current_job(con, query, body):
    return {"job": _public_job(con, JOBS.running())}


@route("POST", "/api/jobs/stop")
def post_stop_job(con, query, body):
    raw_id = body.get("job")
    job_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else None
    stopped = JOBS.stop(job_id) or ((ASK_JOBS.stop(job_id) or DEEP_JOBS.stop(job_id)) if job_id else None)
    if stopped is None:
        return {"ok": True, "stopping": False, "job": None}
    return {"ok": True, "stopping": True, "job": stopped["id"]}


@route("GET", r"/api/jobs/(?P<job_id>[0-9a-f]{12})")
def get_job(con, query, body, job_id):
    job = JOBS.get(job_id) or VOICE_JOBS.get(job_id) or ASK_JOBS.get(job_id) or DEEP_JOBS.get(job_id)
    if job is None:
        raise actions.NotFound(job_id)
    return _public_job(con, job)


@route("GET", "/api/feedback/stats")
def get_feedback_stats(con, query, body):
    """Counts only: the owner's verdicts per area, his comments per kind and status, his decisions."""
    from .. import feedback

    return feedback.stats(con)


@route("POST", "/api/feedback/comment")
def post_comment(con, query, body):
    """A comment from the "Comentar" button: the screen, the person on it (optional), a kind, his words."""
    from .. import feedback

    screen, uid = _comment_place(body)
    if not isinstance(body.get("text"), str):
        raise actions.BadRequest(t("escreva o comentário"))
    try:
        cid = feedback.add_comment(con, body.get("kind"), body["text"], screen=screen, uid=uid)
    except ValueError as exc:
        raise actions.BadRequest(str(exc))
    return {"ok": True, "id": cid}


def _comment_place(body: dict) -> tuple:
    """The screen and the person a comment is about, checked."""
    screen, uid = body.get("screen"), body.get("uid")
    if screen is not None and (not isinstance(screen, str) or len(screen) > 40):
        raise actions.BadRequest(t("tela inválida"))
    if uid is not None and (not isinstance(uid, str) or not re.fullmatch(r"[\w-]{1,40}", uid)):
        raise actions.BadRequest(t("pessoa inválida"))
    return screen, uid


@route("GET", "/api/feedback/comments")
def get_comments(con, query, body):
    """The owner's own comments, newest first, for the screen where he reads them again."""
    from .. import feedback

    return {"items": feedback.comments(con, limit=_int(query, "limit", 500, 1, 2000))}


@route("POST", "/api/feedback/comment/restore")
def post_comment_restore(con, query, body):
    """Undo of an erased comment: the page sends back what the erase returned."""
    from .. import feedback

    _comment_place(body)
    try:
        return {"ok": True, "id": feedback.restore_comment(con, body)}
    except ValueError as exc:
        raise actions.BadRequest(str(exc))


@route("POST", r"/api/feedback/comment/(?P<cid>\d{1,15})")
def post_comment_change(con, query, body, cid):
    """Erase one comment (`{"delete": true}`) or mark it (`{"status": "resolvido"}`)."""
    from .. import feedback

    try:
        if body.get("delete") is True:
            return {"ok": True, "removed": feedback.delete_comment(con, int(cid))}
        feedback.set_comment_status(con, int(cid), body.get("status"))
    except KeyError:
        raise actions.NotFound(t("comentário não encontrado"))
    except ValueError as exc:
        raise actions.BadRequest(str(exc))
    return {"ok": True}


@route("POST", "/api/client-log")
def post_client_log(con, query, body):
    """Errors from the page itself (an in-page reporter), so a broken screen shows up in the terminal."""
    message = str(body.get("message", ""))[:300]
    where = str(body.get("where", ""))[:200]
    data.log(t("erro na página: {message} @ {where}", message=message, where=where))
    return {"ok": True}


# Campaign routes live in campaigns_api.py (imported at the bottom to register them).
def campaigns_list(con) -> dict:
    from . import campaigns_api

    return campaigns_api.list_campaigns(con)


def reconnect_home(con, limit: int = 5) -> dict:
    campaigns = actions.need("campaigns", "reconnect_suggestions")
    items = campaigns.reconnect_suggestions(con, limit=limit)
    pids = [p["pid"] for p in items]
    roles_map = data.roles_by_person(con, pids) if pids else {}
    for p in items:
        p["roles"] = roles_map.get(p["pid"], [])
    _with_roles(con, items)
    return {"available": True, "items": items}


def _mark_uid_photos(con, path: str, result) -> None:
    """Attach `has_photo` in one batch query for routes whose items identify people by `uid`."""
    if not isinstance(result, dict):
        return
    targets: list[dict] = []
    if path in ("/api/review/relations", "/api/relations/deductions", "/api/relations/deduce"):
        for it in result.get("items") or ():
            if isinstance(it, dict):
                for side in ("a", "b"):
                    s = it.get(side)
                    if isinstance(s, dict) and isinstance(s.get("uid"), str):
                        targets.append(s)
    elif path.startswith("/api/campaigns/"):
        if isinstance(result.get("people"), list):
            for e in result["people"]:
                if isinstance(e, dict) and isinstance(e.get("uid"), str):
                    targets.append(e)
            for grp in result.get("left_out") or ():
                if isinstance(grp, dict):
                    for p in grp.get("people") or ():
                        if isinstance(p, dict) and isinstance(p.get("uid"), str):
                            targets.append(p)
        elif isinstance(result.get("uid"), str) and "tier" in result:
            targets.append(result)
    if not targets:
        return
    photos_mod = data.optional("photos")
    with_photo = photos_mod.uids_with_photo(con, [entry["uid"] for entry in targets]) if photos_mod is not None else set()
    for entry in targets:
        entry["has_photo"] = entry["uid"] in with_photo


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "contatos"
    sys_version = ""
    verbose = False
    lang = i18n.DEFAULT
    _body_read = False      # the body of the request in hand was taken off the connection

    # -- plumbing

    def _allowed_hosts(self) -> set[str]:
        """127.0.0.1 and localhost on this port, plus the names the owner listed (`web_hosts`):
        his own machine seen from his other devices, through a private network's proxy.
        In demo mode, only loopback on this machine is ever allowed."""
        port = self.server.server_address[1]
        if getattr(self.server, "demo_mode", False) or demo_mode.active():
            extra: set[str] = set()
        else:
            try:
                extra = {h.strip().lower() for h in settings.get("web_hosts") or () if isinstance(h, str) and h.strip()}
            except Exception:  # unreadable preferences: this machine only
                extra = set()
        return {f"127.0.0.1:{port}", f"localhost:{port}", *extra}

    def _allowed_origins(self) -> set[str]:
        local = {f"127.0.0.1:{self.server.server_address[1]}", f"localhost:{self.server.server_address[1]}"}
        return {f"http://{h}" for h in local} | {f"{s}://{h}" for h in self._allowed_hosts() - local
                                                    for s in ("http", "https")}

    def _head(self, status: int, ctype: str, length: int, cache: str, headers: dict[str, str] | None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Content-Language", i18n.TAG.get(self.lang, self.lang))
        self.send_header("Cache-Control", cache)
        for hk, hv in (headers or {}).items():
            self.send_header(hk, hv)
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()

    def _send(self, status: int, payload: bytes, ctype: str, cache: str = "no-store",
              headers: dict[str, str] | None = None) -> None:
        try:
            self._head(status, ctype, len(payload), cache, headers)
            if self.command != "HEAD":
                self.wfile.write(payload)
        except ConnectionError:  # the page left before its answer (Windows: ConnectionAbortedError)
            self.close_connection = True

    def _send_file(self, result: FileResponse) -> None:
        try:
            fh = result.path.open("rb")
        except OSError:
            self._error(HTTPStatus.NOT_FOUND, "not_found", t("não encontrado"))
            return
        with fh:
            total = os.fstat(fh.fileno()).st_size
            base_headers = {"Accept-Ranges": "bytes", **result.headers}
            etag = result.headers.get("ETag")
            inm = self.headers.get("If-None-Match")
            range_raw = self.headers.get("Range")
            if etag and inm and not range_raw and any(
                tok.strip() in (etag, "*", etag.strip('"')) for tok in inm.split(",")
            ):
                self._send(HTTPStatus.NOT_MODIFIED, b"", result.content_type, result.cache, base_headers)
                return
            if range_raw and etag:
                if_range = (self.headers.get("If-Range") or "").strip()
                if if_range and if_range not in (etag, etag.strip('"')):
                    range_raw = None
            parsed = _parse_byte_range(range_raw, total)
            if parsed == "unsatisfiable":
                err_headers = {**base_headers, "Content-Range": f"bytes */{total}"}
                self._send(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", result.content_type, "no-store", err_headers)
                return
            if parsed is None:
                status = HTTPStatus.OK
                start, end = 0, total - 1
                out_headers = base_headers
            else:
                status = HTTPStatus.PARTIAL_CONTENT
                start, end = parsed
                out_headers = {**base_headers, "Content-Range": f"bytes {start}-{end}/{total}"}
            length = max(0, end - start + 1) if total > 0 else 0
            try:
                self._head(status, result.content_type, length, result.cache, out_headers)
                if self.command == "HEAD" or length <= 0:
                    return
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except ConnectionError:  # the client went away (Windows: ConnectionAbortedError)
                self.close_connection = True

    def _json(self, status: int, obj) -> None:
        self._send(status, _encoded(obj), JSON_TYPE)

    def _error(self, status: int, code: str, text: str, **extra) -> None:
        """An error the page shows (`error`, in the request's language) and may act on (`code`)."""
        self._json(status, {"error": text, "code": code, **extra})

    def _negotiate(self) -> str:
        """This request's language: the page's choice, the preference, the browser's, Portuguese.
        The preference counts only when the request carries the key: without it, nothing about
        the owner is told, not even his language."""
        mine = i18n.preferred() if self._authed() else None
        self.lang = i18n.negotiate(self.headers.get(LANG_HEADER), mine, self.headers.get("Accept-Language"))
        return self.lang

    def log_message(self, fmt, *args) -> None:  # never log query strings: a search is a name
        if self.verbose:
            data.log(f"{self.command} {urlsplit(self.path).path} {args[1] if len(args) > 1 else ''}")

    def _host_ok(self) -> bool:
        if self.headers.get("Host", "") in self._allowed_hosts():
            return True
        self._error(HTTPStatus.FORBIDDEN, "host", t("host não permitido"))
        return False

    def _cookie_name(self) -> str:
        port = self.server.server_address[1]
        if getattr(self.server, "demo_mode", False) or demo_mode.active():
            return f"contatos_demo_{port}"
        return f"contatos_{port}"

    def _key_ok(self, given: str | None) -> bool:
        key = getattr(self.server, "key", None)
        return bool(key and given) and secrets.compare_digest(given.encode(), key.encode())

    def _authed(self) -> bool:
        """The request carries this server's key: the cookie the first visit set, or the header."""
        if self._key_ok(self.headers.get(KEY_HEADER)):
            return True
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        morsel = jar.get(self._cookie_name())
        return morsel is not None and self._key_ok(morsel.value)

    def _need_key(self) -> bool:
        if self._authed():
            return True
        self._error(HTTPStatus.UNAUTHORIZED, "key", t("abra o endereço com a chave que o terminal mostrou"), key=False)
        return False

    def _trade_key(self, given: str) -> None:
        """First visit, `/?t=<key>`: the key becomes a cookie and leaves the address bar."""
        if not self._key_ok(given):
            return self._error(HTTPStatus.FORBIDDEN, "key", t("chave errada: use o endereço que o terminal mostrou"))
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Set-Cookie", f"{self._cookie_name()}={self.server.key}; HttpOnly; SameSite=Strict; Path=/")
        self.send_header("Location", "/")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -- verbs

    def _dispatch(self, fn) -> None:
        warm.touch()
        with settings.held(), surface.screen(), i18n.using(self._negotiate()):
            fn()

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        self._dispatch(self._get)

    def do_POST(self) -> None:
        self._dispatch(self._post)

    def do_PUT(self) -> None:
        self._dispatch(self._put)

    def _get(self) -> None:
        if not self._host_ok():
            return
        url = urlsplit(self.path)
        path = url.path
        if path == "/api/i18n":   # catalogs only, no data: the page without its key needs them too
            return self._catalog(parse_qs(url.query).get("lang", [""])[-1])
        if path.startswith("/api/"):
            if self._need_key():
                self._api("GET", path, None)
            return
        given = parse_qs(url.query).get("t")
        if path in ("/", "/index.html") and given:
            return self._trade_key(given[-1])
        self._static(path)

    def _catalog(self, wanted: str) -> None:
        """The merged catalog of a language the interface offers (Portuguese: none, the
        identity) and the languages offered. Nothing from the database; `lang` missing: the
        request's language (with the key, the preference)."""
        self.lang = i18n.negotiate(wanted) if wanted else self.lang
        self._json(HTTPStatus.OK, {"lang": self.lang, "tag": i18n.TAG[self.lang], "langs": _langs(),
                                   "catalog": i18n.catalog(self.lang)})

    def _origin_ok(self) -> bool:
        """What changes something must come from the page itself."""
        if self.headers.get("Origin") in self._allowed_origins():
            return True
        self._error(HTTPStatus.FORBIDDEN, "origin", t("origem não permitida"))
        return False

    def _read_json(self) -> dict | None:
        """The JSON object of this request, or None once the refusal was answered."""
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "json", t("envie JSON"))
            return None
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or raw_len == "":
            length = 0
        else:
            try:
                length = int(raw_len)
            except ValueError:
                self._error(HTTPStatus.BAD_REQUEST, "size", t("tamanho inválido"))
                return None
            if length < 0:
                self._error(HTTPStatus.BAD_REQUEST, "size", t("tamanho inválido"))
                return None
        if length > MAX_BODY:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "size", t("grande demais"))
            return None
        try:
            raw = self.rfile.read(length)
            self._body_read = True
            body = json.loads(raw or b"{}")
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "json", t("JSON inválido"))
            return None
        if not isinstance(body, dict):
            self._error(HTTPStatus.BAD_REQUEST, "json", t("esperava um objeto"))
            return None
        return body

    def _post(self) -> None:
        if not self._host_ok() or not self._need_key() or not self._origin_ok():
            return
        body = self._read_json()
        if body is None:
            return
        self._api("POST", urlsplit(self.path).path, body)

    def _put(self) -> None:
        if not self._host_ok() or not self._need_key():
            self.close_connection = True
            return
        if not self._origin_ok():
            self.close_connection = True
            return
        url = urlsplit(self.path)
        if url.path != "/api/intake/upload":
            self.close_connection = True
            return self._error(HTTPStatus.NOT_FOUND, "unknown_route", t("rota desconhecida"))
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            result = intake_api.handle_upload(self, query)
            self._json(HTTPStatus.OK, result)
        except actions.BadRequest as exc:
            with contextlib.suppress(ConnectionError):
                self._error(
                    HTTPStatus.BAD_REQUEST,
                    getattr(exc, "code", None) or "bad_request",
                    str(exc),
                    **(getattr(exc, "extra", None) or {}),
                )
        except ConnectionError:  # the client went away (Windows: ConnectionAbortedError)
            self.close_connection = True
        except Exception as exc:
            self.close_connection = True
            data.log(t("{method} {path} falhou ({error})", method="PUT", path=url.path, error=type(exc).__name__))
            traceback.print_exc()
            with contextlib.suppress(ConnectionError):
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal", type(exc).__name__)

    def _api(self, method: str, path: str, body) -> None:
        query = {k: v[-1] for k, v in parse_qs(urlsplit(self.path).query).items()}
        for verb, pattern, fn in ROUTES:
            m = pattern.match(path)
            if m and verb == method:
                break
        else:
            return self._error(HTTPStatus.NOT_FOUND, "unknown_route", t("rota desconhecida"))
        con = db.connect(web=True)
        tok = _ACTIVE_SERVER.set(self.server)
        try:
            if method == "POST":
                con.isolation_level = "IMMEDIATE"
                result = self._run_post(con, fn, query, body or {}, m.groupdict())
            else:
                result = fn(con, query, body or {}, **m.groupdict())
            if isinstance(result, FileResponse):
                con.close()
                self._send_file(result)
                return
            if isinstance(result, RawResponse):
                etag = result.headers.get("ETag")
                inm = self.headers.get("If-None-Match")
                if etag and inm and any(tok.strip() in (etag, "*", etag.strip('"')) for tok in inm.split(",")):
                    self._send(HTTPStatus.NOT_MODIFIED, b"", result.content_type, result.cache, result.headers)
                else:
                    self._send(result.status, result.payload, result.content_type, result.cache, result.headers)
                return
            _mark_uid_photos(con, path, result)
            self._json(HTTPStatus.OK, result)
        except actions.Unavailable:
            self._json(HTTPStatus.OK, {"available": False})
        except actions.NotFound:
            self._error(HTTPStatus.NOT_FOUND, "not_found", t("não encontrado"))
        except actions.BadRequest as exc:
            self._error(
                HTTPStatus.BAD_REQUEST,
                getattr(exc, "code", None) or "bad_request",
                str(exc),
                **(getattr(exc, "extra", None) or {}),
            )
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "locked" in msg or "busy" in msg:
                data.log(t("{method} {path} base ocupada ({error})", method=method, path=path, error=exc))
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, "busy", t("base ocupada no momento; tente novamente"))
            else:
                data.log(t("{method} {path} falhou ({error})", method=method, path=path, error=type(exc).__name__))
                traceback.print_exc()
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal", type(exc).__name__)
        except Exception as exc:
            data.log(t("{method} {path} falhou ({error})", method=method, path=path, error=type(exc).__name__))
            traceback.print_exc()
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal", type(exc).__name__)
        finally:
            _ACTIVE_SERVER.reset(tok)
            con.close()

    @staticmethod
    def _run_post(con: sqlite3.Connection, fn, query: dict, body: dict, params: dict):
        """Retry a POST on transient SQLite lock/busy conflicts (e.g. SQLITE_BUSY_SNAPSHOT)."""
        delays = (0.05, 0.15, 0.35, 0.75)
        for attempt in range(len(delays) + 1):
            try:
                return fn(con, query, body, **params)
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" not in msg and "busy" not in msg) or attempt == len(delays):
                    raise
                with contextlib.suppress(sqlite3.Error):
                    con.rollback()
                time.sleep(delays[attempt])

    def _static(self, path: str) -> None:
        if "\x00" in path:
            return self._error(HTTPStatus.NOT_FOUND, "not_found", t("não encontrado"))
        try:
            if path in ("/", "/index.html"):
                file = STATIC / "index.html"
            elif path.startswith("/static/"):
                file = (STATIC / path.removeprefix("/static/")).resolve()
                if STATIC.resolve() not in file.parents:
                    return self._error(HTTPStatus.NOT_FOUND, "not_found", t("não encontrado"))
            elif path == "/favicon.ico":
                file = STATIC / "icon.svg"
            else:
                return self._error(HTTPStatus.NOT_FOUND, "not_found", t("não encontrado"))
            if not file.is_file():
                return self._error(HTTPStatus.NOT_FOUND, "not_found", t("não encontrado"))
        except (ValueError, OSError):
            return self._error(HTTPStatus.NOT_FOUND, "not_found", t("não encontrado"))
        self._send(HTTPStatus.OK, file.read_bytes(), TYPES.get(file.suffix, "application/octet-stream"), "no-cache")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Unix: the port can be taken again at once after a restart. On Windows the same option
    # means something else (a second program may take a port already in use), so there the
    # port is asked for exclusively instead.
    allow_reuse_address = not WINDOWS
    key: str = ""
    demo_mode: bool = False
    switch_to: str | None = None
    _can_exec_switch: bool = False
    _shutdown_on_switch: bool = True

    def server_bind(self) -> None:
        if WINDOWS:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Not `HTTPServer.server_bind`: it looks up the name of the address (`socket.getfqdn`),
        # a question to the system's name service. On macOS that question makes the system ask
        # the user to let the program "find devices on local networks", and the start waits
        # for the answer. The address is this computer's own; its name is never needed.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        warm.touch()
        super().serve_forever(poll_interval)

    def server_close(self) -> None:
        from . import memo

        super().server_close()
        warm.stop()    # both let go of the database file (Windows cannot replace an open one)
        memo.clear()

    def address(self) -> str:
        """The address to open, with the key (shown once, in the terminal)."""
        return f"http://{HOST}:{self.server_address[1]}/?t={self.key}"


def make_server(port: int = 8765) -> Server:
    """Bound to 127.0.0.1 only; port 0 picks a free one (tests). A new key every start."""
    from .. import intake

    if not demo_mode.active():
        intake.cleanup_staging()
    server = Server((HOST, port), Handler)
    server.demo_mode = demo_mode.active()
    server.key = secrets.token_urlsafe(32)
    return server


def stored_key(path: Path) -> str:
    """The key kept between starts, so restarting the server does not lock out a page the
    owner is typing in. Reused only when the file is his and nobody else can read it (0600);
    otherwise, or when missing, a new one is written that way. If it cannot be written, the
    key lasts this run only."""
    try:
        info = path.stat()
        # Windows has no owner id or permission bits to check: the file sits in the user's own
        # profile, which other accounts cannot read.
        if WINDOWS or (info.st_uid == os.getuid() and not info.st_mode & 0o077):
            key = path.read_text().strip()
            if len(key) >= 40:
                return key
    except OSError:
        pass
    key = secrets.token_urlsafe(32)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(key)
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
    return key


def key_file(db_path) -> Path:
    """Where the key for the database at `db_path` is kept: next to it, one key per base."""
    db_path = Path(db_path)
    return db_path.with_name(db_path.name + ".web.key")


def _exec_switched_server(target: str, port: int) -> None:
    """Replace this terminal server process with the same `contacts web` command on `target`."""
    import sys

    from .. import paths

    real_root = Path(paths.REAL_ROOT).resolve()
    own = [f"CONTACTS_{name}" for name in paths.OWN_BASE_NAMES]
    kept = [f"CONTACTS_REAL_{name}" for name in paths.OWN_BASE_NAMES]
    env = {k: v for k, v in os.environ.items() if k not in ("CONTACTS_DEMO", "CONTACTS_REAL_ROOT", *own, *kept)}
    env["CONTACTS_ROOT"] = str(real_root)
    # The person's own base may live somewhere they chose (CONTACTS_DB and the like): the way to
    # the examples carries that place along, and the way back returns to it.
    for mine, remembered in zip(own, kept):
        place = os.environ.get(remembered) if paths.DEMO_MODE else os.environ.get(mine)
        if place:
            env[remembered if target == "demo" else mine] = place
    cmd = [sys.executable, "-m", "contacts.cli", "web", "--port", str(port)]
    if target == "demo":
        cmd.append("--demo")
    os.execve(sys.executable, cmd, env)


def serve(port: int = 8765) -> None:
    try:
        server = make_server(port)
    except OSError:
        raise SystemExit(t("A porta {port} já está em uso. Use --port com outro número.", port=port))
    server._can_exec_switch = not WINDOWS
    server.key = stored_key(key_file(db.DB))
    actual_port = server.server_address[1]
    phone_api.DOOR.start()
    print(t("Saudade em {address}", address=server.address()) + "\n  "
          + t("(só nesta máquina; abra este endereço, com a chave, no navegador; Ctrl+C para sair)"), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n" + t("Até logo."))
    finally:
        phone_api.DOOR.stop()
        server.server_close()
    if server.switch_to in ("demo", "real") and not WINDOWS:
        _exec_switched_server(server.switch_to, actual_port)


from . import campaigns_api  # noqa: E402,F401  (registers the campaign routes)
from . import demo_api  # noqa: E402,F401  (registers the demonstration mode routes)
from . import desktop_api  # noqa: E402,F401  (registers what the pages ask of the desktop app)
from . import memoria_api  # noqa: E402,F401  (registers the Ask routes)
from . import lists_api  # noqa: E402,F401  (registers the Lists routes)
from . import news_api  # noqa: E402,F401  (registers the What's new routes)
from . import phone_api  # noqa: E402,F401  (registers the iPhone card's routes; opens its door)
from . import orgs_api  # noqa: E402,F401  (registers the routes of the organisations' screen)
from . import relations_api  # noqa: E402,F401  (registers the routes of the relations between people)
from . import rewind_api  # noqa: E402,F401  (registers the Rewind routes)
from . import settings_api  # noqa: E402,F401  (registers the preferences routes)
from . import ties_api  # noqa: E402,F401  (registers the routes of the ties between people)
from . import updates_api  # noqa: E402,F401  (registers the Sources update panel routes)
from . import intake_api  # noqa: E402,F401  (registers the first-run intake routes)
from . import voice_api  # noqa: E402,F401  (registers the voice transcription and model routes)
