"""Routes of "Suas listas" (lists.py): the lists, one list with its people and its suggestions,
and the owner's word on who is in. Names and addresses: the owner's own page only."""

from __future__ import annotations

import re

from .. import kinds
from ..i18n import t
from . import actions, data
from .server import _with_roles, route

ID = r"(?P<list_id>\d{1,9})"


def _module():
    return actions.need(
        "lists", "listing", "get", "create", "update", "delete", "set_member", "member_ids", "suggestions",
        "import_addresses", "unmatched", "address_row", "set_aside",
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
    -> {"read", "new", "already_there", "people_matched", "unmatched", "n_addresses", "n_matched",
    "n_unmatched", "n_aside", "n"}."""
    from .. import demo_mode

    if demo_mode.active():
        raise actions.BadRequest(demo_mode.import_error(), code="demo_mode")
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


@route("GET", rf"/api/lists/{ID}/unmatched")
def get_list_unmatched(con, query, body, list_id):
    """The imported addresses nobody here has (lists.unmatched), each with the people it may
    belong to; ?aside=1 lists the ones set aside, ?limit= asks for more at a time."""
    limit = query.get("limit", "")
    if limit and not re.fullmatch(r"[0-9]{1,3}", limit):
        raise actions.BadRequest(t("parâmetro inválido"), code="invalid_param")
    mod = _module()
    found = mod.unmatched(con, int(list_id), aside=query.get("aside") == "1", **({"limit": int(limit)} if limit else {}))
    if found is None:
        raise actions.NotFound(list_id)
    for item in found["items"]:
        _with_roles(con, item["candidates"])
        item["linkable"] = actions.clean_email(item["written"]) is not None   # what add_email takes
    return found


def _counts(found: dict) -> dict:
    return {key: found[key] for key in ("n", "n_addresses", "n_matched", "n_unmatched", "n_aside")}


@route("POST", rf"/api/lists/{ID}/link")
def post_list_link(con, query, body, list_id):
    """One imported address is this person's: {"address", "uid"}. The address joins the person
    (actions.add_email, as written in the imported text), so they are in the list from now on.
    -> {"email", "uid", "name", "in_list", ...the list's counts}; "email" is what
    /api/person/<uid>/remove-email takes to undo it."""
    address, uid = body.get("address"), body.get("uid")
    if not isinstance(address, str) or not isinstance(uid, str):
        raise actions.BadRequest(t("parâmetro inválido"), code="invalid_link")
    mod = _module()
    if not mod.get(con, int(list_id)):
        raise actions.NotFound(list_id)
    row = mod.address_row(con, int(list_id), address)
    if row is None:
        raise actions.BadRequest(t("Este e-mail não está na lista."), code="address_not_in_list")
    pid = data.person_id(con, uid)
    if pid is None:
        raise actions.NotFound(uid)
    if not con.execute(f"SELECT 1 FROM people p WHERE p.id = ? AND (p.is_me = 1 OR {kinds.PERSON_ONLY})", (pid,)).fetchone():
        raise actions.BadRequest(t("Só dá para vincular um e-mail a uma pessoa."), code="not_a_person")
    added = actions.add_email(con, uid, row["written"])   # the owner's own entry is refused there
    live, name = con.execute("SELECT uid, name FROM people WHERE id = ?", (pid,)).fetchone()
    return {"email": added["email"], "uid": live, "name": name or "",
            "in_list": pid in mod.member_ids(con, int(list_id)), **_counts(_one(con, list_id))}


@route("POST", rf"/api/lists/{ID}/aside")
def post_list_aside(con, query, body, list_id):
    """An imported address is nobody kept here: {"address", "aside": true | false (bring it
    back)} -> {"address", "aside", "before", ...the list's counts}."""
    address, aside = body.get("address"), body.get("aside")
    if not isinstance(address, str) or aside not in (True, False):
        raise actions.BadRequest(t("parâmetro inválido"), code="invalid_aside")
    mod = _module()
    if not mod.get(con, int(list_id)):
        raise actions.NotFound(list_id)
    found = mod.set_aside(con, int(list_id), address, aside)
    if found is None:
        raise actions.BadRequest(t("Este e-mail não está na lista."), code="address_not_in_list")
    return {**found, **_counts(_one(con, list_id))}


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
