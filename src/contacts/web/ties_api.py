"""Ties: routes of the graph of the people of the owner's life and how tied they are to each
other, as his archive shows them (contacts.ties). Everything is read; nothing is changed here.

- GET /api/ties?circle=<key> | uid=<uid> &n=  -> nodes and ties to draw
- GET /api/ties/person/<uid>                  -> a person's strongest ties, and the owner among them
- GET /api/ties/path?a=<uid>&b=<uid>       -> the direct tie of two people and the strongest chain
"""

from __future__ import annotations

import re

from .. import db
from ..i18n import t
from . import actions, data
from .server import _int, route

UID = re.compile(r"[\w-]{1,40}")


def _module(*functions: str):
    return actions.need("ties", "built", *functions)


def _uid(value, kind: str = "person") -> str:
    if not isinstance(value, str) or not UID.fullmatch(value):
        if kind == "circle":
            raise actions.BadRequest(t("círculo inválido"), code="invalid_circle")
        raise actions.BadRequest(t("pessoa inválida"), code="invalid_person")
    return value


def _live(con, uid: str) -> tuple[str, str]:
    """(uid, name) of the person today: an old link to someone since merged opens the merged one."""
    pid = data.person_id(con, _uid(uid))
    if pid is None:
        raise actions.NotFound(uid)
    found, name = con.execute("SELECT uid, name FROM people WHERE id = ?", (pid,)).fetchone()
    return found, name or ""


def _labels() -> dict[str, str]:
    relations = data.optional("relations")
    return dict(getattr(relations, "LABEL", {}) or {})


def _named(tie: dict | None, labels: dict[str, str]) -> dict | None:
    if tie is not None and tie.get("relation"):
        from . import relations_api

        code = tie["relation"]
        fallback = labels.get(code, code.replace("_", " "))
        tie["relation_label"] = relations_api.relation_label(code, fallback)
    return tie


@route("GET", "/api/ties", kept=True)
def get_graph(con, query, body):
    """The people to draw and their ties: the `n` closest to the owner, a circle's members
    (`circle`), or a person with their strongest ties (`uid`)."""
    ties = _module("graph")
    circle = query.get("circle") or None
    uid = query.get("uid") or None
    if circle is not None:
        _uid(circle, "circle")
    focus = None
    if uid is not None:
        uid, name = _live(con, uid)
        focus = {"uid": uid, "name": name}
    n = _int(query, "n", 150, 10, 400)
    out = ties.graph(con, circle_key=circle, uid=uid, limit=n)
    built_at = db.get_meta(con, "ties_built_at") if out.get("built") else None
    return {**out, "circle": circle, "focus": focus, "n": n, "built_at": int(built_at) if built_at else None}


@route("GET", r"/api/ties/person/(?P<uid>[\w-]{1,40})")
def get_person(con, query, body, uid):
    """A person's strongest ties (what they share, each one's closeness to the owner) and where
    the owner stands among them."""
    ties = _module("neighbours")
    found = ties.neighbours(con, _live(con, uid)[0], _int(query, "n", 15, 1, 60))
    if found is None:
        raise actions.NotFound(uid)
    labels = _labels()
    for tie in found["ties"]:
        _named(tie, labels)
    return {**found, "built": ties.built(con)}


@route("GET", "/api/ties/path", kept=True)
def get_path(con, query, body):
    """How two people are tied: {found, direct, chain, links}, each link with what they share."""
    ties = _module("path")
    a, b = _live(con, query.get("a"))[0], _live(con, query.get("b"))[0]
    if a == b:
        raise actions.BadRequest(t("escolha duas pessoas diferentes"), code="same_person")
    found = ties.path(con, a, b)
    if found is None:
        if not ties.built(con):
            return {"built": False, "found": False, "direct": None, "chain": [], "links": []}
        raise actions.NotFound(f"{a} {b}")
    labels = _labels()
    _named(found.get("direct"), labels)
    for link in found.get("links") or []:
        _named(link, labels)
    return {**found, "built": True}
