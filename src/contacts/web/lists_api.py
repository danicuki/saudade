"""Routes of "Suas listas" (lists.py): the lists, one list with its people and its suggestions,
and the owner's word on who is in. Names and addresses: the owner's own page only."""

from __future__ import annotations

from ..i18n import t
from . import actions, data
from .server import _with_roles, route

ID = r"(?P<list_id>\d{1,9})"


def _module():
    return actions.need(
        "lists", "listing", "get", "create", "update", "delete", "set_member", "member_ids", "suggestions", "import_addresses"
    )


def _one(con, list_id: str) -> dict:
    found = _module().get(con, int(list_id))
    if found is None:
        raise actions.NotFound(list_id)
    return found


@route("GET", "/api/lists")
def get_lists(con, query, body):
    return {"lists": _module().listing(con)}


@route("POST", "/api/lists")
def post_list(con, query, body):
    """A new list: {"name", "words" (optional: a list or a text with commas)}."""
    try:
        return _module().create(con, body.get("name"), body.get("words"))
    except ValueError as exc:
        raise actions.BadRequest(str(exc), code="invalid_list") from None


@route("GET", rf"/api/lists/{ID}")
def get_list(con, query, body, list_id):
    """The list and its people (as the People table shows them)."""
    found = _one(con, list_id)
    total, rows = data.people_list(con, lst=list_id, sort=query.get("sort", "rank"), limit=500)
    return {**found, "total": total, "rows": rows}


@route("POST", rf"/api/lists/{ID}")
def post_list_change(con, query, body, list_id):
    """A new name and/or words: {"name"?, "words"?}."""
    try:
        found = _module().update(con, int(list_id), name=body.get("name"), words=body.get("words"))
    except ValueError as exc:
        raise actions.BadRequest(str(exc), code="invalid_list") from None
    if found is None:
        raise actions.NotFound(list_id)
    return found


@route("POST", rf"/api/lists/{ID}/delete")
def post_list_delete(con, query, body, list_id):
    if not _module().delete(con, int(list_id)):
        raise actions.NotFound(list_id)
    return {"ok": True}


@route("POST", rf"/api/lists/{ID}/member")
def post_list_member(con, query, body, list_id):
    """The owner on one person: {"uid", "member": true | false | null (take the word back)}
    -> {"list_id", "uid", "member", "before"} ("before" is what "Desfazer" puts back)."""
    member = body.get("member")
    uid = body.get("uid")
    if member not in (True, False, None) or not isinstance(uid, str):
        raise actions.BadRequest(t("uid e member (sim, não ou nulo)"), code="invalid_member")
    pid = data.person_id(con, uid)
    if pid is None:
        raise actions.NotFound(uid)
    mod = _module()
    found = mod.set_member(con, int(list_id), pid, member)
    if found is None:
        raise actions.NotFound(list_id)
    live = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]
    return {**found, "uid": live, "in_list": pid in mod.member_ids(con, int(list_id))}


@route("POST", rf"/api/lists/{ID}/addresses")
def post_list_addresses(con, query, body, list_id):
    """Import email addresses from free text into a list: {"text", "mode"?: "add"|"replace"}
    -> {"read", "new", "already_there", "people_matched", "unmatched", "n_addresses", "n_matched", "n"}."""
    text = body.get("text")
    mode = body.get("mode", "add")
    if not isinstance(text, str):
        raise actions.BadRequest(t("Envie o texto com os e-mails."), code="invalid_addresses")
    try:
        found = _module().import_addresses(con, int(list_id), text, mode=mode)
    except ValueError as exc:
        raise actions.BadRequest(str(exc), code="invalid_mode") from None
    if found is None:
        raise actions.NotFound(list_id)
    return found


@route("GET", rf"/api/lists/{ID}/suggestions")
def get_list_suggestions(con, query, body, list_id):
    """Who may belong to the list, closest first (lists.suggestions), with their roles."""
    found = _module().suggestions(con, int(list_id))
    if found is None:
        raise actions.NotFound(list_id)
    _with_roles(con, found["items"])
    return found


@route("GET", rf"/api/lists/{ID}/evidence")
def get_list_evidence(con, query, body, list_id):
    """The messages behind one suggestion (?uid=): the words around the list's word, newest
    first; an e-mail of the first account opens in Gmail."""
    uid = query.get("uid", "")
    pid = data.person_id(con, uid) if uid else None
    if pid is None:
        raise actions.NotFound(uid)
    found = actions.need("lists", "evidence").evidence(con, int(list_id), pid)
    if found is None:
        raise actions.NotFound(list_id)
    from .context import gmail_url
    for item in found["items"]:
        item["url"] = gmail_url(item.pop("message_id")) if item["channel"] == "email" and not item.pop("account") else None
        item.pop("message_id", None)
        item.pop("account", None)
    return found
