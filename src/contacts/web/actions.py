"""What the owner does from the web page: say who someone is, and decide.

Roles, notes and "not a person" go to `profile_overrides`, the owner's own table
(see classify.py), keyed by an identity of the person so they survive every
rebuild of `people`: the person's own anchor, the smallest identity that this
person alone holds (the rule of resolve._anchor and tags). A row on an identity
another person also holds (a family landline) belongs to both and is never
changed from one of them. Roles are written as {role: "atual" | "passado"}, like
`contacts review`; roles the page does not know (from the older CLI vocabulary)
are kept untouched.

What the owner saves are the person's roles, exactly (tags.effective_roles): the
model's guesses drop. Saving no role at all is the owner's "none of these roles",
stored as the CLI's own word for it (`desconhecido`), so a guess the owner turned
down never comes back; "reset" takes the owner's word back and the model's
guesses return.

Matches, splits, campaigns and "do not contact" belong to `resolve` and
`campaigns`; these functions only call them and report {"available": false}
when they are missing. Identity decisions (same person, different people, split,
join) are stored at once but change `people` only at the next rebuild (`contacts
people`), which the page never starts itself: it says so, and offers to undo.
"""

from __future__ import annotations

import json
import re
import time

from .. import i18n, kinds, settings, sources_twitter, surface
from ..i18n import N_, t, tn
from . import basic, context, data

PENDING = N_("Gravado. Vale quando você aplicar suas decisões (ou na próxima atualização).")
MAX_UNDO = 5000

# ValueError messages raised by sibling modules (resolve, relations, deliverability) that bubble
# through actions as BadRequest: translated on read while keeping those modules untouched.
_VALUE_ERRORS = frozenset({
    N_("é a mesma pessoa"),
    N_("pessoa sem identidades"),
    N_("identidade compartilhada: separe antes"),
    N_("nome inválido"),
    N_("as duas pessoas dividem a mesma identidade: separe antes"),
    N_("pares inválidos"),
    N_("identidades iguais"),
    N_("nenhum par na estrela"),
    N_("candidato inválido"),
    N_("candidato escolhido não pertence à estrela"),
    N_("envie ao menos uma pilha"),
    N_("identidade inválida na pilha"),
    N_("uma ficha não pode estar em duas pilhas"),
    N_("escolha ao menos duas fichas"),
    N_("veredito inválido"),
})


def translate_value_error(exc: Exception) -> str:
    text = str(exc)
    return t(text) if text in _VALUE_ERRORS else text


class NotFound(Exception):
    pass


class BadRequest(Exception):
    def __init__(self, message: str = "", code: str = "bad_request", **extra):
        super().__init__(message)
        self.code = code
        self.extra = extra


class Unavailable(Exception):
    """The module behind this feature is not there (yet)."""


def need(name: str, *functions: str):
    module = data.optional(name)
    if module is None or not all(hasattr(module, f) for f in functions):
        raise Unavailable(name)
    return module


def _pid(con, uid: str) -> int:
    pid = data.person_id(con, uid)
    if pid is None:
        raise NotFound(uid)
    return pid


def own_identities(con, pid: int) -> list[int]:
    """The person's identities that no other person holds, smallest first."""
    return [r[0] for r in con.execute(
        "SELECT pi.identity_id FROM person_identities pi WHERE pi.person_id = ? AND NOT EXISTS"
        " (SELECT 1 FROM person_identities o WHERE o.identity_id = pi.identity_id AND o.person_id != pi.person_id)"
        " ORDER BY pi.identity_id", (pid,))]


def _parse_roles(roles_json) -> dict:
    try:
        parsed = json.loads(roles_json) if roles_json else {}
    except ValueError:
        parsed = {}
    if isinstance(parsed, list):
        parsed = {r: "atual" for r in parsed}
    return parsed if isinstance(parsed, dict) else {}


def _owner_rows(con, pid: int) -> tuple[int, list[int], dict]:
    """(the person's own anchor, where the owner's word is written; the person's other own
    identities that carry a row; the raw roles of the person's rows merged). After merges a
    person can carry several rows; tags.owner_said reads them all, so a save must speak for
    all of them. Rows on an identity someone else also holds are never changed: when they
    are all the person has, the person's own row starts as a copy of them (so what the
    owner does not change now stays as he saw it) and the shared row stays for the other."""
    if "profile_overrides" not in data.tables(con):  # first correction ever: classify owns the table
        from .. import classify

        classify.ensure_schema(con)
    if not con.execute("SELECT 1 FROM person_identities WHERE person_id = ?", (pid,)).fetchone():
        raise BadRequest(t("pessoa sem identidades"), code="no_identities")
    own = own_identities(con, pid)
    if not own:
        raise BadRequest(t("identidade compartilhada: separe antes"), code="shared_identity")
    anchor = own[0]
    columns = "SELECT anchor, relation, roles, closeness, note FROM profile_overrides WHERE anchor IN" \
              " (SELECT value FROM json_each(?)) ORDER BY anchor"
    rows = con.execute(columns, (json.dumps(own),)).fetchall()
    if not rows:
        shared = con.execute(columns.replace("(SELECT value FROM json_each(?))",
                                             "(SELECT identity_id FROM person_identities WHERE person_id = ?)"),
                             (pid,)).fetchall()
        if shared:
            roles: dict = {}
            for _, _, roles_json, _, _ in reversed(shared):   # the first row wins a role named twice
                roles.update(_parse_roles(roles_json))
            notes = list(dict.fromkeys(n for *_, n in shared if n))
            con.execute("INSERT INTO profile_overrides(anchor, relation, roles, closeness, note) VALUES (?, ?, ?, ?, ?)",
                        (anchor, next((r[1] for r in shared if r[1]), None),
                         json.dumps(roles, ensure_ascii=False) if roles else None,
                         next((r[3] for r in shared if r[3] is not None), None), " · ".join(notes) or None))
            rows = con.execute(columns, (json.dumps(own),)).fetchall()
    raw: dict = {}
    for _, _, roles_json, _, _ in reversed(rows):  # the first row wins a role named twice
        raw.update(_parse_roles(roles_json))
    return anchor, [r[0] for r in rows if r[0] != anchor], raw


def _relation(roles: dict[str, str]) -> str | None:
    """The main role: "not a person" wins (it takes them out of the ranking), then the
    first present role in the page's order, then the first past one. The owner's
    "none of these roles" is not a relation."""
    if "nao_pessoa" in roles:
        return "nao_pessoa"
    order = {r: i for i, r in enumerate(data.ROLES)}
    ranked = sorted((r for r in roles if r != data.NONE_SAID), key=lambda r: (roles[r] != "atual", order.get(r, 99)))
    return ranked[0] if ranked else None


def _write_roles(con, pid: int, roles: dict[str, str], said_none: bool = False) -> None:
    """Make `roles` the person's roles, exactly (with the older CLI roles the page does not
    edit kept). With no role left and `said_none`, store the owner's "none of these roles",
    so the model's guesses stay dropped; without it, the owner's word on roles is gone and
    the model's guesses return. The person's other rows lose their roles."""
    anchor, others, raw = _owner_rows(con, pid)
    kept = {r: w for r, w in raw.items() if data.role_name(r) not in data.ROLES and r != data.NONE_SAID}
    merged = {**roles, **kept}
    if not merged and said_none:
        merged = {data.NONE_SAID: "atual"}
    con.execute(
        "INSERT INTO profile_overrides(anchor, relation, roles) VALUES (?, ?, ?)"
        " ON CONFLICT(anchor) DO UPDATE SET relation = excluded.relation, roles = excluded.roles",
        (anchor, _relation(merged), json.dumps(merged, ensure_ascii=False) if merged else None),
    )
    con.execute("UPDATE profile_overrides SET relation = NULL, roles = NULL WHERE anchor IN (SELECT value FROM json_each(?))",
                (json.dumps(others),))
    # His newest word on what this is wins: a role contrary to an earlier "é uma pessoa" /
    # "é uma empresa" takes that back. The list and the counts follow at once (people.kind).
    named = {data.role_name(r) for r in merged if r != data.NONE_SAID}
    if named:
        kinds.forget_contrary(con, pid, kinds.ORGANIZACAO if "nao_pessoa" in named else kinds.PESSOA)
    kinds.apply(con, [pid])
    con.commit()


def current_roles(con, pid: int) -> dict[str, str]:
    """The roles the owner named that the page edits."""
    said = data.said_view(con, pid)
    return {r: w for r, w in (said or {}).get("roles", {}).items() if r in data.ROLES}


def set_roles(con, uid: str, roles) -> dict:
    """Replace the person's roles with exactly these: {role: "atual" | "passado"}. An empty
    object is the owner's "none of these roles": the model's guesses drop for good."""
    if not isinstance(roles, dict):
        raise BadRequest(t("roles deve ser um objeto"), code="invalid_roles")
    for role, when in roles.items():
        if role not in data.ROLES or when not in ("atual", "passado"):
            raise BadRequest(t("papel inválido: {role}={when}", role=role, when=when), code="invalid_role")
    pid = _pid(con, uid)
    _write_roles(con, pid, dict(roles), said_none=True)
    return owner_view(con, pid)


def reset_roles(con, uid: str) -> dict:
    """Take back everything the owner said about the person's roles: the model decides again."""
    pid = _pid(con, uid)
    anchor, others, _ = _owner_rows(con, pid)
    con.execute("UPDATE profile_overrides SET relation = NULL, roles = NULL WHERE anchor IN (SELECT value FROM json_each(?))",
                (json.dumps([anchor, *others]),))
    kinds.apply(con, [pid])
    con.commit()
    return owner_view(con, pid)


def set_not_person(con, uid: str, value: bool) -> dict:
    pid = _pid(con, uid)
    roles = current_roles(con, pid)
    if value:
        roles["nao_pessoa"] = "atual"
    else:
        roles.pop("nao_pessoa", None)
    _write_roles(con, pid, roles)
    if not value:
        kinds.forget_contrary(con, pid, kinds.PESSOA)
    kinds.apply(con, [pid])   # out of the people list and the counts at once, not at the next rebuild
    con.commit()
    return owner_view(con, pid)


def set_kind(con, uid: str, kind) -> dict:
    """The owner says what this is: 'pessoa' (back in the people list and the counts at once,
    in the closeness ranking at its next rebuild) or 'organizacao' (it goes to the Companies
    screen); None takes his word back. Kept by identity (kinds.owner_kind), so it
    survives every rebuild. Saying it is a person also drops his "não é pessoa" role."""
    if kind is not None and kind not in kinds.KINDS:
        raise BadRequest(t("tipo deve ser pessoa, organizacao, outro ou nulo"), code="invalid_kind")
    pid = _pid(con, uid)
    if con.execute("SELECT is_me FROM people WHERE id = ?", (pid,)).fetchone()[0]:
        raise BadRequest(t("esta é você"), code="is_owner")
    anchor, _others, _raw = _owner_rows(con, pid)
    if kind == kinds.PESSOA and "nao_pessoa" in current_roles(con, pid):
        roles = current_roles(con, pid)
        roles.pop("nao_pessoa")
        _write_roles(con, pid, roles)
    kinds.set_said(con, pid, anchor, kind)
    kinds.apply(con, [pid])
    con.commit()
    row = con.execute("SELECT kind, kind_by FROM people WHERE id = ?", (pid,)).fetchone()
    return {**owner_view(con, pid), "kind": row[0], "kind_by": row[1]}


def _gender_of(con, pid: int, *, is_me: bool, kind: str) -> dict | None:
    """Gender state for the person dossier (`None` for the owner, organisations, or when
    `estimate_gender` is switched off in Preferences)."""
    import contextlib
    import sqlite3

    if is_me or kind != kinds.PESSOA or not settings.get("estimate_gender"):
        return None
    gender_mod = data.optional("gender")
    if gender_mod is None:
        return None
    have = data.tables(con)
    if "person_gender" not in have and "people" in have and hasattr(gender_mod, "ensure"):
        with contextlib.suppress(sqlite3.OperationalError):
            gender_mod.ensure(con)
    cur = gender_mod.of_person(con, pid, likely=True)
    owner_said = gender_mod.said(con, pid)
    # Without a correction, what is shown is already what the rules say: the second, slower
    # computation is only needed to know what lies under the owner's word.
    has_auto = cur is not None if owner_said is None else gender_mod.automatic_of_person(con, pid) is not None
    return {
        "gender": cur["gender"] if cur else None,
        "sure": cur["sure"] if cur else None,
        "confidence": round(cur["confidence"], 2) if cur else None,
        "source": cur["source"] if cur else ("owner" if owner_said == "none" else None),
        "owner_said": owner_said,
        "has_auto": has_auto,
    }


def set_gender(con, uid: str, value) -> dict:
    """Record the owner's word on this person's gender: `'f'` (woman), `'m'` (man),
    `'none'` (clear / keep unidentified across rebuilds), or `None` (return to automatic)."""
    gender_mod = need("gender", "set_said", "said", "of_person", "automatic_of_person")
    if value is not None and value not in ("f", "m", "none"):
        raise BadRequest(t("gênero deve ser f, m, none ou nulo"), code="invalid_gender")
    pid = _pid(con, uid)
    row = con.execute("SELECT is_me, kind FROM people WHERE id = ?", (pid,)).fetchone()
    if row and row[0]:
        raise BadRequest(t("esta é você"), code="is_owner")
    if row and row[1] != kinds.PESSOA:
        raise BadRequest(t("empresas e outros não recebem gênero"), code="not_person")
    previous = gender_mod.said(con, pid)
    anchor, _others, _raw = _owner_rows(con, pid)
    gender_mod.set_said(con, pid, anchor, value)
    con.commit()
    return {"previous": previous, "gender": _gender_of(con, pid, is_me=False, kind=kinds.PESSOA)}


def _name_of(con, pid: int) -> dict:
    """Name state (`name`, `name_auto`, `source`, `owner_said`) for any entity in `people`."""
    names_mod = data.optional("names_owner")
    if names_mod is None:
        row = con.execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()
        cur = (row[0] or "") if row else ""
        return {"name": cur, "name_auto": cur, "source": "auto" if cur else None, "owner_said": None}
    owner_said = names_mod.said(con, pid)
    cur, auto = names_mod.current_and_auto(con, pid)
    return {
        "name": cur,
        "name_auto": auto,
        "source": "owner" if owner_said is not None else ("auto" if cur else None),
        "owner_said": owner_said,
    }


def _aliases_of(con, pid: int) -> list[str]:
    dossier_mod = data.optional("dossier")
    if dossier_mod is not None and hasattr(dossier_mod, "_Person"):
        row = con.execute("SELECT id, uid, name, is_me, merged_by FROM people WHERE id = ?", (pid,)).fetchone()
        if row is not None:
            return dossier_mod._Person(con, row, int(time.time())).aliases()
    return basic.build(con, pid).get("aliases") or []


def set_name(con, uid: str, value) -> dict:
    """Record the owner's chosen name for `uid` (person, company/other, or `is_me`), or clear
    it (`None` or empty string) to restore `name_auto` immediately. Returns structured codes
    and fields only."""
    names_mod = need("names_owner", "say", "said", "current_and_auto")
    if value is not None and not isinstance(value, str):
        raise BadRequest(t("nome inválido"), code="invalid_name")
    pid = _pid(con, uid)
    previous = names_mod.said(con, pid)
    try:
        names_mod.say(con, pid, value)
    except ValueError as exc:
        raise BadRequest(translate_value_error(exc), code=getattr(exc, "code", "invalid_name")) from exc
    p_cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    k_expr = "kind" if "kind" in p_cols else f"'{kinds.PESSOA}'"
    row = con.execute(f"SELECT is_me, {k_expr} FROM people WHERE id = ?", (pid,)).fetchone()
    is_me = bool(row[0]) if row else False
    kind = (row[1] if row else None) or kinds.PESSOA
    info = _name_of(con, pid)
    return {
        "previous": previous,
        "name": info["name"],
        "name_auto": info["name_auto"],
        "source": info["source"],
        "owner_said": info["owner_said"],
        "aliases": _aliases_of(con, pid),
        "gender": _gender_of(con, pid, is_me=is_me, kind=kind),
    }


def _place_of(con, pid: int, *, is_me: bool, kind: str) -> dict | None:
    """Place state and evidences for the person dossier (`None` for the owner and organisations)."""
    import contextlib
    import sqlite3

    if is_me or kind != kinds.PESSOA:
        return None
    places_mod = data.optional("places")
    if places_mod is None:
        return None
    have = data.tables(con)
    if "person_place" not in have and "people" in have and hasattr(places_mod, "ensure"):
        with contextlib.suppress(sqlite3.OperationalError):
            places_mod.ensure(con)
    cur = places_mod.of_person(con, pid, likely=True)
    owner_said = places_mod.said(con, pid)
    raw_evs = places_mod.evidences_of_person(con, pid)
    evidences = [
        {
            "source": ev["source"],
            "country": ev["country"],
            "country_name": places_mod.country_name(ev["country"]),
            "region": ev["region"],
            "city": ev["city"],
            "city_name": places_mod.city_name(ev["country"], ev["city"]) if ev["city"] else None,
            "label": places_mod.format_place(ev["country"], ev["region"], ev["city"]),
            "when": ev["when"],
            "confidence": ev["confidence"],
        }
        for ev in raw_evs
    ]
    has_auto = cur is not None if owner_said is None else places_mod.automatic_of_person(con, pid) is not None
    phone_countries = {ev["country"] for ev in raw_evs if ev["source"] == "phone"}
    return {
        "country": cur["country"] if cur else None,
        "country_name": places_mod.country_name(cur["country"]) if cur else None,
        "region": cur["region"] if cur else None,
        "city": cur["city"] if cur else None,
        "city_name": places_mod.city_name(cur["country"], cur["city"]) if (cur and cur["city"]) else None,
        "label": places_mod.format_place(cur["country"], cur["region"], cur["city"]) if cur else None,
        "lat": cur["lat"] if cur else None,
        "lon": cur["lon"] if cur else None,
        "sure": cur["sure"] if cur else None,
        "confidence": round(cur["confidence"], 2) if cur else None,
        "source": cur["source"] if cur else ("owner" if (owner_said and owner_said.get("mode") == "none") else None),
        "n_sources": cur["n_sources"] if cur else 0,
        "owner_said": (
            {
                "mode": owner_said["mode"],
                "text": owner_said.get("text"),
                "country": owner_said.get("country"),
                "region": owner_said.get("region"),
                "city": owner_said.get("city"),
                "label": places_mod.format_place(
                    owner_said["country"], owner_said.get("region"), owner_said.get("city")
                )
                if owner_said.get("country")
                else None,
                "created_at": owner_said.get("created_at"),
            }
            if owner_said
            else None
        ),
        "has_auto": has_auto,
        "two_country_phones": cur is None and owner_said is None and len(phone_countries) >= 2,
        "evidences": evidences,
    }


def set_place(con, uid: str, body: dict | None) -> dict:
    """Record the owner's decision on this person's place:
    - `{"restore": previous}`: restore a previous `said()` snapshot (Undo);
    - `{"clear": true}`: clear / mark unknown across rebuilds (`mode = 'none'`);
    - `{"place": null}`: drop override and return to automatic rules;
    - `{"place": "Lisboa, Portugal"}`: resolve text and store `mode = 'place'`."""
    places_mod = need("places", "set_said", "restore_said", "said", "of_person", "automatic_of_person")
    if not isinstance(body, dict):
        raise BadRequest(t("lugar inválido"), code="invalid_place")
    pid = _pid(con, uid)
    row = con.execute("SELECT is_me, kind FROM people WHERE id = ?", (pid,)).fetchone()
    if row and row[0]:
        raise BadRequest(t("esta é você"), code="is_owner")
    if row and row[1] != kinds.PESSOA:
        raise BadRequest(t("empresas e outros não recebem lugar"), code="not_person")
    previous = places_mod.said(con, pid)
    anchor, _others, _raw = _owner_rows(con, pid)
    try:
        if "restore" in body:
            snap = body["restore"]
            if snap is not None and not isinstance(snap, dict):
                raise BadRequest(t("lugar inválido"), code="invalid_place")
            places_mod.restore_said(con, pid, anchor, snap)
        elif body.get("clear") is True:
            places_mod.set_said(con, pid, anchor, None, clear=True)
        elif "place" in body:
            val = body["place"]
            if val is not None and not isinstance(val, str):
                raise BadRequest(t("lugar inválido"), code="invalid_place")
            places_mod.set_said(con, pid, anchor, val, clear=False)
        else:
            raise BadRequest(t("lugar inválido"), code="invalid_place")
    except ValueError as exc:
        raise BadRequest(translate_value_error(exc), code="invalid_place") from exc
    con.commit()
    return {"previous": previous, "place": _place_of(con, pid, is_me=False, kind=kinds.PESSOA)}


def life_of(con, pid: int) -> list[dict] | None:
    """The dated facts of a person as the page shows them (life_facts.of_person); None without the module."""
    life = data.optional("life_facts")
    if life is None or not hasattr(life, "of_person"):
        return None
    row = con.execute("SELECT name FROM people WHERE id = ?", (pid,)).fetchone()
    name = ((row[0] if row else "") or "").split(" ")[0]
    return [{**{k: f[k] for k in ("key", "about", "kind", "what", "place", "start", "end", "source", "right", "wrong")},
             "text": life.say(f, name), "when": life.say_when(f), "messages": len(f["keys"])} for f in life.of_person(con, pid)]


def set_life_fact(con, uid: str, body: dict | None) -> dict:
    """The owner's word on one dated fact: `{"key", "verdict": "right" | "wrong" | null}`, or
    `{"key" (null: a fact of their own), "verdict": "mine", "values": {...}}`."""
    life = need("life_facts", "set_said", "of_person")
    if not isinstance(body, dict):
        raise BadRequest(t("resposta inválida"), code="invalid_fact")
    key = body.get("key")
    if key is not None and (not isinstance(key, str) or len(key) > 40):
        raise BadRequest(t("esse fato já não existe"), code="invalid_fact")
    pid = _pid(con, uid)
    anchor, _others, _raw = _owner_rows(con, pid)
    values = body.get("values")
    if isinstance(values, dict):
        mine = con.execute("SELECT 1 FROM people WHERE id = ? AND is_me = 1", (pid,)).fetchone()
        values = {**values, "about": "me" if mine else "them"}
    try:
        key = life.set_said(con, pid, anchor, key, body.get("verdict"), values)
    except ValueError as exc:
        raise BadRequest(translate_value_error(exc), code="invalid_fact") from exc
    con.commit()
    return {"key": key, "life": life_of(con, pid)}


def life_proof(con, uid: str, key) -> dict:
    """The messages behind one dated fact, as Ask shows its sources."""
    life, memoria = need("life_facts", "of_person"), need("memoria", "connect", "Memoria")
    fact = next((f for f in life.of_person(con, _pid(con, uid)) if f["key"] == key), None)
    if fact is None:
        raise BadRequest(t("esse fato já não existe"), code="invalid_fact")
    if not fact["keys"] or not memoria.path().exists():
        return {"messages": []}
    mem = memoria.connect()
    try:
        ids = [r[0] for r in mem.execute("SELECT id FROM passages WHERE key IN (SELECT value FROM json_each(?)) ORDER BY ts", (json.dumps(fact["keys"]),))]
        ids = ids if len(ids) <= 6 else ids[:3] + ids[-3:]      # the beginning and the end
        return {"messages": memoria._passages(memoria.Memoria(con=con, mem=mem), ids)}
    finally:
        mem.close()


def set_note(con, uid: str, note) -> dict:
    """The person's note becomes exactly this text (other rows of the person lose theirs:
    the page showed them merged, and the owner just rewrote the whole). The story was
    written with the note in front of the model: when a note is changed or cleared, the
    story goes with it (the next `contacts story` writes it again), so what he took back
    cannot reach a draft through it. A first note keeps the story (it did not use one)."""
    if not isinstance(note, str) or len(note) > 5000:
        raise BadRequest(t("nota inválida"), code="invalid_note")
    pid = _pid(con, uid)
    before = (data.rule.owner_said(con, pid) or {}).get("note") or ""
    anchor, others, _ = _owner_rows(con, pid)
    text = note.strip() or None
    con.execute(
        "INSERT INTO profile_overrides(anchor, note) VALUES (?, ?)"
        " ON CONFLICT(anchor) DO UPDATE SET note = excluded.note",
        (anchor, text),
    )
    con.execute("UPDATE profile_overrides SET note = NULL WHERE anchor IN (SELECT value FROM json_each(?))",
                (json.dumps(others),))
    if before and (text or "") != before and "person_story" in data.tables(con):
        con.execute("DELETE FROM person_story WHERE uid IN (SELECT uid FROM people WHERE id = ?"
                    + (" UNION SELECT old_uid FROM uid_alias WHERE uid = (SELECT uid FROM people WHERE id = ?)"
                       if "uid_alias" in data.tables(con) else "") + ")",
                    (pid, pid) if "uid_alias" in data.tables(con) else (pid,))
    con.commit()
    return owner_view(con, pid)


def owner_view(con, pid: int) -> dict:
    """What the owner said and the roles that follow from it (tags.effective_roles)."""
    roles = data.rule.effective_roles(con, pid)
    return {"owner_said": data.said_view(con, pid), "roles": roles, "not_person": data.says_not_person(roles)}


# ---------------------------------------------------------------- do not contact

def do_not_contact(con, pid: int) -> bool | None:
    """The owner's own mark: True/False, or None when nobody keeps that list yet."""
    if "do_not_contact" not in data.tables(con):
        return None
    return bool(con.execute(
        "SELECT 1 FROM do_not_contact d JOIN person_identities pi ON pi.identity_id = d.identity_id"
        " WHERE pi.person_id = ? LIMIT 1", (pid,)).fetchone())


def shut_reason(con, pid: int) -> str | None:
    """Why the owner's rule keeps the person out of contact although he never marked them
    ("bloqueado no Twitter"), or None: the same rule the lists use (data.shut_reasons)."""
    return data.shut_reasons(con, [pid]).get(pid)


# ---------------------------------------------------------------- dossier

def dossier(con, uid: str) -> dict:
    """The dossier of the person behind `uid` (an old uid a merge absorbed is followed, so an
    old link opens the whole dossier), with what the page needs besides (`web`)."""
    pid = _pid(con, uid)
    module = data.optional("dossier")
    found, wrong = None, []
    if module is not None:
        try:
            found = module.build(con, pid, wrong=wrong)
        except Exception as exc:  # the full dossier failed: show the basic one rather than nothing
            data.log(t("dossier falhou ({error}); usando o básico", error=type(exc).__name__))
            wrong = []
    if found is None:
        found = basic.build(con, pid)
    view = owner_view(con, pid)
    found["roles"] = view["roles"]  # one rule on every screen, whatever the dossier module computed
    reason, dnc = shut_reason(con, pid), do_not_contact(con, pid)
    if reason or (dnc and found.get("partial")):   # the basic dossier does not know the owner's rules
        found["reach"] = []
    kind_row = con.execute("SELECT kind, kind_by FROM people WHERE id = ?", (pid,)).fetchone()
    kind, kind_by = (kind_row[0], kind_row[1]) if kind_row else (kinds.PESSOA, None)
    found.setdefault("kind", kind)
    pctx = _person_context(con, pid)
    has_photo = bool(pctx.get("photo") and pctx["photo"].get("local"))
    found["has_photo"] = has_photo
    found["web"] = {
        **view,
        "kind": kind,
        "kind_by": kind_by,
        "model": data.model_view(con, pid),
        "dnc": dnc,
        "shut": reason is not None,
        "shut_reason": reason,
        "circle": data.circle((found.get("closeness") or {}).get("today"), (found.get("closeness") or {}).get("peak")),
        "partial": bool(found.get("partial")),
        "can_split": can_split(),
        "can_join": True,
        **pending_decisions(con, pid),
        "wrong_facts": _with_verdicts(con, found, wrong),
        "topics_other_language": _person_topics_other_language(con, found),
        "circles": _circles_of(con, pid),
        "lists": _lists_of(con, pid),
        "relations": _relations_of(con, pid, found),
        "name": _name_of(con, pid),
        "gender": _gender_of(con, pid, is_me=bool(found.get("is_me")), kind=kind),
        "place": _place_of(con, pid, is_me=bool(found.get("is_me")), kind=kind),
        "life": life_of(con, pid) if kind == kinds.PESSOA else None,
        "context": pctx,
        "has_photo": has_photo,
    }
    return found


def _relations_of(con, pid: int, found: dict) -> dict:
    """How this person relates to others (relations.for_person): each person in common gets
    `relation` (the effective one, or None), and the page gets the owner's words and the
    likely ones to show under the name ("cônjuge de …"). {"available": False} when the
    relations module is missing or fails."""
    from . import relations_api

    module = data.optional("relations")
    if module is None or not hasattr(module, "for_person"):
        return {"available": False, "of": []}
    mutual = found.get("mutual") or []
    try:
        pids = {m["uid"]: data.person_id(con, m["uid"]) for m in mutual if m.get("uid")}
        rel = module.for_person(con, pid, [p for p in pids.values() if p is not None])
    except Exception as exc:
        data.log(t("relações da pessoa falharam ({error})", error=type(exc).__name__))
        return {"available": False, "of": []}
    for m in mutual:
        m["relation"] = relations_api.localize_relation(rel["by_pid"].get(pids.get(m.get("uid"))))
    out = {
        "available": True,
        "of": [relations_api.localize_relation(x) for x in rel["of"]],
        "choices": relations_api.localize_menu(module.menu()),
    }
    me = module.owner_person(con) if hasattr(module, "kin_view") else None
    if me is not None and me != pid:     # his own kinship to this person ("Quem é para você")
        try:
            out.update(
                kin=relations_api.localize_relation(module.kin_view(con, me, pid)),
                kin_choices=relations_api.localize_menu(module.kin_menu()),
            )
        except Exception as exc:
            data.log(t("parentesco com você falhou ({error})", error=type(exc).__name__))
    return out


def set_kin(con, uid: str, kind) -> dict:
    """The owner's own kinship to this person, precise (relations.KIN: "sogra", "meio-irmão"),
    "nenhuma" (no relation, without touching roles), or None to take it back. Stored as his
    word between his person and theirs (who holds the word: this person), and kept consistent
    with the roles every screen uses: a kinship means "família", `conjuge` "relacionamento"
    today, `ex_conjuge` "relacionamento" in the past (written through the same path as the role
    editor). Then the kinship logic runs again."""
    from . import relations_api

    relations = need("relations", "set_owner", "kin_view", "deduce", "owner_person")
    pid = _pid(con, uid)
    me = relations.owner_person(con)
    if me is None:
        raise BadRequest(
            surface.say(
                terminal=N_("não sei quem é você nesta base (rode contacts identify)"),
                screen=N_(
                    "não sei quem é você nesta base (abra a tela Fontes e atualize a etapa Identificar seus endereços)"
                ),
            ),
            code="owner_unknown",
        )
    if me == pid:
        raise BadRequest(t("esta pessoa é você"), code="is_owner")
    if kind is not None and kind != "nenhuma" and kind not in relations.KIN:
        raise BadRequest(t("parentesco inválido"), code="invalid_kin")
    try:
        relations.set_owner(con, me, pid, kind)
    except ValueError as exc:
        raise BadRequest(translate_value_error(exc), code="invalid_kin")
    if kind is not None and kind != "nenhuma":
        roles = current_roles(con, pid)
        cat = relations.category(kind)
        if cat == "conjuge":
            roles["romance"] = "atual"
        elif cat == "ex_conjuge":
            roles["romance"] = "passado"
        else:
            roles["familia"] = "atual"
        _write_roles(con, pid, roles)
    relations.deduce(con)
    if (gmod := data.optional("gender")) and hasattr(gmod, "refresh_people"):
        gmod.refresh_people(con, [pid])
        con.commit()
    return {**owner_view(con, pid), "kin": relations_api.localize_relation(relations.kin_view(con, me, pid))}


def _person_context(con, pid: int) -> dict:
    """Work/LinkedIn details, non-free email domains, profile links and local card photo."""
    try:
        return context.person_work(con, pid)
    except Exception as exc:
        data.log(t("contexto da pessoa falhou ({error})", error=type(exc).__name__))
        return {"work": [], "linkedin": None, "domains": [], "profiles": [], "photo": None}


def _person_topics_other_language(con, found: dict) -> int:
    """How many of this person's shown topics are labelled in another language."""
    if not (found.get("topics") or ()):
        return 0
    topics_mod = data.optional("topics")
    if topics_mod is None or not hasattr(topics_mod, "topics_of"):
        return 0
    try:
        items = topics_mod.topics_of(con, found.get("uid") or "", limit=12)
        return sum(1 for item in items if item.get("other_language"))
    except Exception:
        return 0


def _circles_of(con, pid: int) -> list[dict]:
    """The relationship circles the person is in (circles.of_person); none when not built."""
    module = data.optional("circles")
    if module is None or not hasattr(module, "of_person"):
        return []
    try:
        return module.of_person(con, pid)
    except Exception as exc:
        data.log(t("círculos da pessoa falharam ({error})", error=type(exc).__name__))
        return []


def _with_verdicts(con, found: dict, wrong: list[dict]) -> list[dict]:
    """Each fact, topic and the story get the `ref` the owner's verdict is kept under (a hash:
    see feedback) and his `verdict` ('ok', 'errado' or None). Returns the facts he marked
    wrong (out of the dossier), so the page can show them and take the mark back."""
    from .. import feedback

    told = feedback.verdicts(con, found.get("uid"))
    phone_pt_refs: dict[str, str] = {}
    if i18n.current() != i18n.DEFAULT:   # a phone's place is kept under its Portuguese name
        dossier_mod = data.optional("dossier")
        if dossier_mod is not None and hasattr(dossier_mod, "_phone_place"):
            for ident in found.get("identities") or []:
                if ident.get("kind") == "phone" and ident.get("value"):
                    loc = dossier_mod._phone_place(ident["value"])
                    pt_loc = dossier_mod._phone_place(ident["value"], i18n.DEFAULT)
                    if loc and pt_loc and loc != pt_loc:
                        phone_pt_refs[loc] = feedback.fact_ref({"field": "location", "source": "phone", "value": pt_loc})

    def resolve_fact_ref(f: dict) -> str:
        if f.get("field") == "location" and f.get("source") == "phone":
            alt = phone_pt_refs.get(f.get("value", ""))
            if alt:
                return alt
        return feedback.fact_ref(f)

    for f in found.get("facts") or []:
        f["ref"] = resolve_fact_ref(f)
        f["verdict"] = told.get(f["ref"])
    for topic in found.get("topics") or []:
        topic["ref"] = feedback.topic_ref(topic.get("label") or "")
        topic["verdict"] = told.get(topic["ref"])
    if found.get("story") and found["story"].get("text"):
        found["story"]["ref"] = feedback.story_ref(found["story"]["text"])
        found["story"]["verdict"] = told.get(found["story"]["ref"])
    return [{**f, "ref": resolve_fact_ref(f), "verdict": "errado"} for f in wrong]


def pending_decisions(con, pid: int) -> dict:
    """Identity decisions the owner made that the next rebuild will apply: identities of this
    person he kept apart from others of the same person (a split), and other people he said
    are this one (a join)."""
    apart = con.execute(
        "SELECT COUNT(*) FROM link_decisions d JOIN person_identities x ON x.identity_id = d.a AND x.person_id = ?"
        " JOIN person_identities y ON y.identity_id = d.b AND y.person_id = ? WHERE d.same = 0 AND d.a != d.b",
        (pid, pid)).fetchone()[0]
    joins = [{"uid": u, "name": n or ""} for u, n in con.execute(
        "SELECT DISTINCT p.uid, p.name FROM link_decisions d"
        " JOIN person_identities mine ON mine.person_id = ? AND mine.identity_id IN (d.a, d.b)"
        " JOIN person_identities other ON other.identity_id = (CASE WHEN d.a = mine.identity_id THEN d.b ELSE d.a END)"
        "   AND other.person_id != mine.person_id"
        " JOIN people p ON p.id = other.person_id WHERE d.same = 1 ORDER BY p.uid", (pid,))]
    return {"pending_apart": apart, "pending_join": joins}


def feedback_on(con, uid: str, area, ref, verdict) -> dict:
    """The owner's verdict on one item of the person's dossier: 'ok', 'errado', or None to
    take it back. `ref` is the item's hash as the dossier gave it."""
    from .. import feedback

    if area not in ("fact", "topic", "story") or not feedback.is_ref(ref):
        raise BadRequest(t("item inválido"), code="invalid_item")
    if verdict is not None and verdict not in feedback.VERDICTS:
        raise BadRequest(t("veredito deve ser ok, errado ou nulo"), code="invalid_verdict")
    pid = _pid(con, uid)
    live = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]
    feedback.set_verdict(con, live, area, ref, verdict)
    return {"ok": True, "verdict": verdict}


# ---------------------------------------------------------------- split and join

def can_split() -> bool:
    module = data.optional("resolve")
    return module is not None and hasattr(module, "split")


CANDIDATE_STATUSES = ("pending", "auto", "confirmed", "rejected")


def _decisions_before(con, pairs) -> list[list]:
    """[a, b, the owner's earlier word on the pair (1, 0 or None), the status the pair's
    candidate had (None when there was none)]: what an undo restores. A candidate that had
    merged by itself ('auto') goes back to 'auto', not to the owner's queue."""
    packed = json.dumps([list(p) for p in pairs])
    before = {(a, b): same for a, b, same in con.execute(
        "SELECT d.a, d.b, d.same FROM link_decisions d JOIN json_each(?) j"
        " ON d.a = json_extract(j.value, '$[0]') AND d.b = json_extract(j.value, '$[1]')", (packed,))}
    status = {}
    if "match_candidates" in data.tables(con):
        status = {(a, b): s for a, b, s in con.execute(
            "SELECT MIN(c.ident_a, c.ident_b), MAX(c.ident_a, c.ident_b), c.status FROM match_candidates c"
            " JOIN json_each(?) j ON MIN(c.ident_a, c.ident_b) = json_extract(j.value, '$[0]')"
            " AND MAX(c.ident_a, c.ident_b) = json_extract(j.value, '$[1]')", (packed,))}
    return [[a, b, before.get((a, b)), status.get((a, b))] for a, b in pairs]


def _undo(undo: list) -> list:
    """The undo the page may offer: all of it, or none when it is too big to send back."""
    return undo if len(undo) <= MAX_UNDO else []


def split_identities(con, uid: str, picked) -> dict:
    """The owner says these identities of the person are someone else: they are kept apart
    from the rest, durably and by identity (resolve.split). `picked`: [{kind, value}], as
    the dossier lists them; each must be the person's, and at least one must stay. The
    answer carries `undo`, the pairs written and what they were before."""
    resolve = need("resolve", "split")
    if not isinstance(picked, list) or not picked or len(picked) > 500:
        raise BadRequest(t("escolha as identidades a separar"), code="missing_identities")
    pid = _pid(con, uid)
    mine = {(kind, value): iid for iid, kind, value in con.execute(
        "SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id = ?", (pid,))}
    ids = set()
    for item in picked:
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str) or not isinstance(item.get("value"), str):
            raise BadRequest(t("identidade inválida"), code="invalid_identity")
        iid = mine.get((item["kind"], item["value"]))
        if iid is None:
            raise BadRequest(t("essa identidade não é desta pessoa"), code="identity_not_owned")
        ids.add(iid)
    if len(ids) >= len(mine):
        raise BadRequest(t("deixe ao menos uma identidade nesta pessoa"), code="must_keep_one_identity")
    keep = set(mine.values()) - ids
    undo = _decisions_before(con, sorted({(min(x, y), max(x, y)) for x in keep for y in ids}))
    try:
        live = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]
        result = resolve.split(con, live, sorted(ids))
    except (ValueError, LookupError) as exc:
        raise BadRequest(t("não deu para separar ({error})", error=type(exc).__name__), code="split_failed")
    con.commit()
    out = {"ok": True, "n": len(ids)}
    if isinstance(result, dict):
        out.update({k: v for k, v in result.items() if k != "person_id"})
    out.update({"message": t(PENDING), "undo": _undo(undo)})
    return out


def join_people(con, uid: str, other) -> dict:
    """The owner says two people the matcher kept apart are one (a contact saved by a nickname
    and the full name on e-mail). His newer word wins: earlier "different people" between
    the two are removed, and one identity of each, held by nobody else, is tied (same=1,
    as a confirmed match). Applies at the next rebuild; the answer carries `undo`."""
    if not isinstance(other, str) or not other.strip() or len(other) > 40:
        raise BadRequest(t("escolha a outra pessoa"), code="missing_other_person")
    pid, opid = _pid(con, uid), _pid(con, other.strip())
    if pid == opid:
        raise BadRequest(t("é a mesma pessoa"), code="same_person")
    if con.execute("SELECT 1 FROM people WHERE id IN (?, ?) AND is_me = 1", (pid, opid)).fetchone():
        raise BadRequest(t("você não pode ser juntado a outra pessoa por aqui"), code="cannot_join_owner")
    own_a, own_b = own_identities(con, pid), own_identities(con, opid)
    if not own_a or not own_b:
        raise BadRequest(t("identidade compartilhada: separe antes"), code="shared_identity")
    ids_a = [r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (pid,))]
    ids_b = [r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (opid,))]
    across = sorted({(min(x, y), max(x, y)) for x in ids_a for y in ids_b if x != y})
    tie = (min(own_a[0], own_b[0]), max(own_a[0], own_b[0]))
    known = _decisions_before(con, across)
    # What the join changes, so the undo can give it back: his "different people" between the
    # two, the tie, and every candidate across (they become 'confirmed').
    apart = [p for p in known if p[2] == 0]
    undo = {(p[0], p[1]): p for p in known if p[2] == 0 or p[3] is not None}
    undo[tie] = _decisions_before(con, [tie])[0]
    con.executemany("DELETE FROM link_decisions WHERE a = ? AND b = ? AND same = 0", [(a, b) for a, b, *_ in apart])
    con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ?", (tie[1], tie[0]))
    con.execute("INSERT OR REPLACE INTO link_decisions(a, b, same) VALUES (?, ?, 1)", tie)
    if "match_candidates" in data.tables(con):
        pairs = set(across)
        now = int(time.time())
        for cid, ia, ib in con.execute("SELECT id, ident_a, ident_b FROM match_candidates").fetchall():
            if (min(ia, ib), max(ia, ib)) in pairs:
                con.execute("UPDATE match_candidates SET status = 'confirmed', decided_at = ? WHERE id = ?", (now, cid))
    con.commit()
    return {"ok": True, "message": t(PENDING), "undo": _undo([undo[k] for k in sorted(undo)])}


def undo_decisions(con, pairs) -> dict:
    """Take back identity decisions just made: each [a, b, before, candidate] gets the owner's
    earlier word back (before = 1 or 0) or none at all (before = null), and the pair's
    candidate, if it had one, its earlier status (candidate = 'pending', 'auto', ...)."""
    if not isinstance(pairs, list) or not pairs or len(pairs) > MAX_UNDO:
        raise BadRequest(t("nada a desfazer"), code="nothing_to_undo")
    clean = []
    for item in pairs:
        if (not isinstance(item, list) or len(item) != 4
                or not all(isinstance(x, int) and not isinstance(x, bool) for x in item[:2]) or item[0] >= item[1]
                or item[2] not in (None, 0, 1) or isinstance(item[2], bool)
                or (item[3] is not None and item[3] not in CANDIDATE_STATUSES)):
            raise BadRequest(t("decisão inválida"), code="invalid_decision")
        clean.append(tuple(item))
    for a, b, before, _ in clean:
        if before is None:
            con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ?", (a, b))
        else:
            con.execute("INSERT OR REPLACE INTO link_decisions(a, b, same) VALUES (?, ?, ?)", (a, b, before))
    if "match_candidates" in data.tables(con):
        wanted = {(a, b): status for a, b, _, status in clean if status is not None}
        for cid, ia, ib, now in con.execute("SELECT id, ident_a, ident_b, status FROM match_candidates").fetchall():
            new = wanted.get((min(ia, ib), max(ia, ib)))
            if new and new != now:
                con.execute("UPDATE match_candidates SET status = ?, decided_at = NULL WHERE id = ?", (new, cid))
    con.commit()
    return {"ok": True, "n": len(clean), "pending": _pending_count(con), "waiting": decisions_waiting(con),
            "decided_today": _decided_today(con)}


def _pending_count(con) -> int | None:
    """How many pairs wait in "Mesma pessoa?" (the queue's own count: match_count)."""
    if "match_candidates" not in data.tables(con):
        return None
    try:
        return match_count(con)
    except Unavailable:
        return con.execute("SELECT COUNT(*) FROM match_candidates WHERE status = 'pending'").fetchone()[0]


# ---------------------------------------------------------------- weak merges

ORG_EVIDENCE = "org"


def _evidence(resolve, evidence) -> tuple | None:
    """One kind of evidence to review alone (resolve.REVIEWABLE), or None for all of them."""
    if not evidence:
        return None
    if evidence not in getattr(resolve, "REVIEWABLE", ()):
        raise BadRequest(t("evidência inválida"), code="invalid_evidence")
    return (evidence,)


def merged_for_review(con, limit: int = 30, evidence: str | None = None) -> dict:
    """People joined on weak evidence (same name, approximate, the judge), for the owner to
    confirm or undo (resolve.merged_pairs_for_review): each item shows both sides. With
    `evidence`, only links of that kind (or `'org'` for person+organisation merges left out
    of the main list); `bands` counts what waits in each, and `orgs_left_out` how many
    person+organisation links were left out."""
    resolve = need("resolve", "merged_pairs_for_review")
    if evidence == ORG_EVIDENCE:
        items = resolve.merged_pairs_for_review(con, limit, only_orgs=True)
    else:
        only = _evidence(resolve, evidence)
        items = resolve.merged_pairs_for_review(con, limit, *([only] if only else []))
    items = list(items or [])
    with_photo = data.photos_of(con, [it["person_id"] for it in items if isinstance(it, dict) and "person_id" in it])
    public_items = [{**_public(item), "has_photo": item.get("person_id") in with_photo} for item in items]
    out = {"available": True, "items": public_items, "evidence": evidence or None}
    if hasattr(resolve, "merged_orgs_count"):
        out["orgs_left_out"] = resolve.merged_orgs_count(con)
    if hasattr(resolve, "merged_pairs_count") and hasattr(resolve, "REVIEWABLE"):
        out["bands"] = {ev: resolve.merged_pairs_count(con, (ev,)) for ev in resolve.REVIEWABLE}
    return out


def merged_count(con) -> int:
    """How many weak merges wait for the owner (resolve.merged_pairs_count: no sides built)."""
    return need("resolve", "merged_pairs_count").merged_pairs_count(con)


def decide_merged(con, ident_a: int, ident_b: int, same) -> dict:
    """The owner on one weak merge: the two sides are one person (kept as if he joined them) or
    different people (kept apart). Applies at the next rebuild (resolve.decide_merge); the
    answer carries `undo`, the pairs it writes and what they were before."""
    resolve = need("resolve", "decide_merge")
    if not isinstance(same, bool):
        raise BadRequest(t("same deve ser true ou false"), code="invalid_same")
    ident_a, ident_b = int(ident_a), int(ident_b)
    row = con.execute(
        "SELECT side_a, side_b FROM person_merges WHERE (ident_a = ? AND ident_b = ?) OR (ident_a = ? AND ident_b = ?)"
        " LIMIT 1", (ident_a, ident_b, ident_b, ident_a)).fetchone() if "person_merges" in data.tables(con) else None
    if row is None:
        raise NotFound(f"{ident_a}-{ident_b}")
    if same:
        pairs = [(min(ident_a, ident_b), max(ident_a, ident_b))]
    else:   # every pair across the two sides is kept apart (resolve.separate)
        side_a, side_b = set(json.loads(row[0])), set(json.loads(row[1]))
        pairs = sorted({(min(x, y), max(x, y)) for x in side_a - side_b for y in side_b - side_a})
    undo = _decisions_before(con, pairs)
    try:
        resolve.decide_merge(con, ident_a, ident_b, same)
    except KeyError:
        raise NotFound(f"{ident_a}-{ident_b}")
    except ValueError:
        raise BadRequest(t("um dos lados não tem nada só dele para separar"), code="nothing_exclusive_to_split")
    con.commit()
    return {"ok": True, "message": t(PENDING), "merged": merged_count(con), "undo": _undo(undo),
            "waiting": decisions_waiting(con)}


def _public(value):
    """The page addresses people by uid: internal row ids stay on the server."""
    if isinstance(value, dict):
        return {k: _public(v) for k, v in value.items() if k != "person_id"}
    if isinstance(value, (list, tuple)):
        return [_public(v) for v in value]
    return value


# ---------------------------------------------------------------- identity matches

def decisions_waiting(con) -> int:
    """The owner's identity decisions the people do not follow yet (people.decisions_waiting):
    what "Aplicar minhas decisões agora" would apply."""
    from .. import people
    return people.decisions_waiting(con)


def match_count(con) -> int:
    resolve = need("resolve", "review_queue")
    if "match_candidates" not in data.tables(con):
        return 0
    if hasattr(resolve, "queue_count"):
        return resolve.queue_count(con)
    unlikely = getattr(resolve, "UNLIKELY_SQL", "0")  # pairs the queue hides: judge and names say two people
    persons = getattr(resolve, "PERSONS_ONLY_SQL", "1")  # and pairs with an organisation on a side
    # One question per pair of people, whichever identities each row names (review_queue).
    return con.execute(
        "SELECT COUNT(DISTINCT MIN(x.person_id, y.person_id) || '-' || MAX(x.person_id, y.person_id))"
        " FROM match_candidates c JOIN (SELECT identity_id, MIN(person_id) AS person_id FROM person_identities"
        " GROUP BY identity_id) x ON x.identity_id = c.ident_a JOIN (SELECT identity_id, MIN(person_id) AS person_id"
        " FROM person_identities GROUP BY identity_id) y ON y.identity_id = c.ident_b"
        f" WHERE c.status = 'pending' AND x.person_id != y.person_id AND NOT ({unlikely}) AND {persons}").fetchone()[0]


def _decided_today(con) -> int:
    """How many match candidates the owner decided since local midnight today."""
    if "match_candidates" not in data.tables(con):
        return 0
    now = time.localtime()
    midnight = int(time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, now.tm_wday, now.tm_yday, now.tm_isdst)))
    return con.execute(
        "SELECT COUNT(*) FROM match_candidates WHERE status IN ('confirmed', 'rejected') AND decided_at >= ?",
        (midnight,),
    ).fetchone()[0]


def _picked_photos(con, pids) -> dict[int, dict]:
    mod = data.optional("photos")
    return mod.pick_for_people(con, pids) if mod is not None and pids else {}


def matches(con, limit: int = 20, par: int | None = None) -> dict:
    """The most uncertain pending pairs, each side as a small dossier, with the evidence in words.
    When `par` (a candidate id) is given, that pair is placed first if still pending."""
    resolve = need("resolve", "review_queue", "decide")
    items = resolve.review_queue(con, limit)
    if par is not None:
        idx = next((k for k, it in enumerate(items) if it.get("id") == par), None)
        if idx is not None:
            items.insert(0, items.pop(idx))
        else:
            found = next((it for it in resolve.review_queue(con, 10_000) if it.get("id") == par), None)
            if found is not None:
                items = [found, *items[: max(0, limit - 1)]]
    picked = _picked_photos(con, [item[s]["person_id"] for item in items for s in ("a", "b")])
    for item in items:
        feats = item.get("features") or {}
        for side in ("a", "b"):
            spid = item[side]["person_id"]
            item[side] = {**item[side], **mini(con, spid, picked_photo=picked.get(spid))}
            item[side].pop("person_id", None)
        if hasattr(resolve, "pair_fact_msgs"):
            item["facts"] = resolve.pair_fact_msgs(feats, side_a=item["a"], side_b=item["b"])
        elif hasattr(resolve, "pair_facts"):
            item["facts"] = resolve.pair_facts(feats)
        else:
            item["facts"] = []
        item.pop("features", None)
    stars_list = resolve.star_questions(con, limit=500) if hasattr(resolve, "star_questions") else []
    hom_list = resolve.homonym_groups(con, limit=500) if hasattr(resolve, "homonym_groups") else []
    return {
        "available": True, "items": items, "pending": match_count(con),
        "waiting": decisions_waiting(con), "decided_today": _decided_today(con),
        "likely": resolve.likely_pairs(con, 0)[1] if hasattr(resolve, "likely_pairs") else 0,
        "stars": {"groups": len(stars_list), "pairs": sum(s["n_pairs"] for s in stars_list)},
        "homonyms": {"groups": len(hom_list), "pairs": sum(g["n_pairs"] for g in hom_list)},
    }


def likely(con, limit: int = 30) -> dict:
    """The surest pending pairs (very likely or very unlikely), as a list to decide many at
    once, each side small and each row with the answer it starts with (`start`)."""
    resolve = need("resolve", "likely_pairs", "decide")
    items, total = resolve.likely_pairs(con, limit)
    picked = _picked_photos(con, [item[s]["person_id"] for item in items for s in ("a", "b")])
    for item in items:
        for side in ("a", "b"):
            spid = item[side]["person_id"]
            item[side] = {**item[side], **mini(con, spid, picked_photo=picked.get(spid))}
            item[side].pop("person_id", None)
        item.pop("features", None)
    return {"available": True, "items": items, "total": total, "pending": match_count(con),
            "waiting": decisions_waiting(con), "decided_today": _decided_today(con)}


MAX_MATCH_BATCH = 200   # pair decisions saved in one request


def decide_matches(con, decisions) -> dict:
    """The owner on many candidate pairs at once ("Em lote"): [{id, same}]. Stored at once and
    applied at the next rebuild, like one pair; the answer carries `undo` for all of them."""
    resolve = need("resolve", "review_queue", "decide")
    if not isinstance(decisions, list) or not decisions or len(decisions) > MAX_MATCH_BATCH:
        raise BadRequest(t("nenhuma decisão"), code="no_decisions")
    clean = []
    for item in decisions:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), int) or isinstance(item.get("id"), bool)
                or not isinstance(item.get("same"), bool)):
            raise BadRequest(t("decisão inválida"), code="invalid_decision")
        idents = item.get("idents")
        pair = (tuple(idents) if isinstance(idents, list) and len(idents) == 2
                and all(isinstance(i, int) and not isinstance(i, bool) for i in idents) and idents[0] != idents[1] else None)
        clean.append((item["id"], item["same"], pair))
    rows = {}
    if "match_candidates" in data.tables(con):
        rows = {cid: (ia, ib) for cid, ia, ib in con.execute(
            "SELECT c.id, c.ident_a, c.ident_b FROM match_candidates c JOIN json_each(?) j ON c.id = j.value",
            (json.dumps([cid for cid, _, pair in clean if pair is None]),))}
    pairs = {}
    for cid, _, pair in clean:
        row = pair or rows.get(cid)
        if row is None:
            raise NotFound(cid)
        pairs[cid] = row
    undo = _decisions_before(con, sorted({(min(row), max(row)) for row in pairs.values()}))
    for cid, same, pair in clean:
        resolve.decide(con, cid, same, pair)
    con.commit()
    clean = [(cid, same) for cid, same, _ in clean]
    n_same = sum(1 for _, same in clean if same)
    return {"ok": True, "same": n_same, "different": len(clean) - n_same, "pending": match_count(con),
            "message": t(PENDING), "undo": _undo(undo), "waiting": decisions_waiting(con),
            "decided_today": _decided_today(con)}


def stars(con, limit: int = 20) -> dict:
    """Single-name profiles with multiple pending candidates ("Quem é esta?"), enriched."""
    resolve = need("resolve", "star_questions", "decide_star")
    items = resolve.star_questions(con, limit=limit)
    picked = _picked_photos(
        con,
        [item["hub"]["person_id"] for item in items]
        + [cand["person_id"] for item in items for cand in item["candidates"]],
    )
    for item in items:
        hpid = item["hub"]["person_id"]
        item["hub"] = {**item["hub"], **mini(con, hpid, picked_photo=picked.get(hpid))}
        item["hub"].pop("person_id", None)
        enriched = []
        for cand in item["candidates"]:
            cpid = cand["person_id"]
            c = {**cand, **mini(con, cpid, picked_photo=picked.get(cpid))}
            c.pop("person_id", None)
            enriched.append(c)
        item["candidates"] = enriched
    return {
        "available": True, "items": items, "pending": match_count(con),
        "waiting": decisions_waiting(con), "decided_today": _decided_today(con),
    }


def decide_star(con, pairs, chosen) -> dict:
    """Record the owner's pick(s) for a single-name star (None for 'nenhum', one candidate
    identity_id, or a list of candidate identity_ids when multiple cards are the same person)."""
    from itertools import combinations

    resolve = need("resolve", "decide_star")
    if not isinstance(pairs, list) or not pairs or len(pairs) > 200:
        raise BadRequest(t("pares inválidos"), code="invalid_pairs")
    clean: list[tuple[int, int]] = []
    for p in pairs:
        if not isinstance(p, (list, tuple)) or len(p) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in p) or p[0] == p[1]:
            raise BadRequest(t("par inválido"), code="invalid_pair")
        clean.append((min(p[0], p[1]), max(p[0], p[1])))
    if chosen is None:
        chosen_list: list[int] = []
        chosen_arg = None
    elif isinstance(chosen, int) and not isinstance(chosen, bool):
        chosen_list = [chosen]
        chosen_arg = chosen
    elif isinstance(chosen, list) and len(chosen) <= 50 and all(isinstance(x, int) and not isinstance(x, bool) for x in chosen):
        chosen_list = list(dict.fromkeys(chosen))
        chosen_arg = chosen_list or None
    else:
        raise BadRequest(t("candidato inválido"), code="invalid_candidate")
    affected = set(clean)
    for c1, c2 in combinations(chosen_list, 2):
        affected.add((min(c1, c2), max(c1, c2)))
    undo = _undo(_decisions_before(con, sorted(affected)))
    try:
        res = resolve.decide_star(con, clean, chosen_arg)
    except ValueError as exc:
        raise BadRequest(translate_value_error(exc), code="invalid_star")
    con.commit()
    return {
        "ok": True, **res, "pending": match_count(con), "waiting": decisions_waiting(con),
        "decided_today": _decided_today(con), "undo": undo, "message": t(PENDING),
    }


def homonyms(con, limit: int = 20) -> dict:
    """Groups of >= 3 pending profiles sharing the same full name, enriched for pile sorting."""
    resolve = need("resolve", "homonym_groups", "decide_homonyms")
    items = resolve.homonym_groups(con, limit=limit)
    picked = _picked_photos(con, [prof["person_id"] for item in items for prof in item["profiles"]])
    for item in items:
        enriched = []
        for prof in item["profiles"]:
            ppid = prof["person_id"]
            p = {**prof, **mini(con, ppid, picked_photo=picked.get(ppid))}
            p.pop("person_id", None)
            enriched.append(p)
        item["profiles"] = enriched
    return {
        "available": True, "items": items, "pending": match_count(con),
        "waiting": decisions_waiting(con), "decided_today": _decided_today(con),
    }


def decide_homonyms(con, piles) -> dict:
    """Save the owner's piles for a homonym group (same within a pile, different across piles)."""
    from itertools import combinations

    resolve = need("resolve", "decide_homonyms")
    if not isinstance(piles, list) or not piles or len(piles) > 100:
        raise BadRequest(t("pilhas inválidas"), code="invalid_piles")
    all_ids: list[int] = []
    for pile in piles:
        if not isinstance(pile, list):
            raise BadRequest(t("pilha inválida"), code="invalid_pile")
        for x in pile:
            if isinstance(x, bool) or not isinstance(x, int):
                raise BadRequest(t("identidade inválida"), code="invalid_identity")
            all_ids.append(x)
    if len(set(all_ids)) != len(all_ids) or len(all_ids) < 2 or len(all_ids) > 100:
        raise BadRequest(t("pilhas inválidas"), code="invalid_piles")
    all_pairs = sorted({(min(a, b), max(a, b)) for a, b in combinations(all_ids, 2)})
    undo = _undo(_decisions_before(con, all_pairs))
    try:
        res = resolve.decide_homonyms(con, piles)
    except ValueError as exc:
        raise BadRequest(translate_value_error(exc), code="invalid_piles")
    con.commit()
    return {
        "ok": True, **res, "pending": match_count(con), "waiting": decisions_waiting(con),
        "decided_today": _decided_today(con), "undo": undo, "message": t(PENDING),
    }


def mini(con, pid: int, *, picked_photo=context._UNSET) -> dict:
    """What tells two people apart at a glance: names, work/LinkedIn, domains, photo,
    ways of reaching, where, when, how close."""
    from . import context as ctx

    row = con.execute("SELECT name, first_ts, last_ts, chat_first_ts, chat_last_ts, n_in_personal + n_out,"
                      " chat_in + chat_out, n_groups FROM people WHERE id = ?", (pid,)).fetchone()
    name, first, last, chat_first, chat_last, n_mail, n_chat, n_groups = row
    rows = con.execute(
        "SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id = ? ORDER BY i.kind, i.value LIMIT 12", (pid,)).fetchall()
    at = sources_twitter.handles(con, [i for i, k, _ in rows if k == "twitter"])
    idents = [{"kind": k, "value": v, **({"handle": at[i]} if i in at else {})} for i, k, v in rows]
    cards = []
    if "cards" in data.tables(con):
        cards = [{"origin": o, "name": n or "", "org": org or "", "title": title or "", "city": c or ""}
                 for o, n, org, title, c in con.execute(
                     "SELECT k.origin, k.name, k.org, k.title, k.city FROM person_cards pc JOIN cards k ON k.id = pc.card_id"
                     " WHERE pc.person_id = ? LIMIT 8", (pid,))]
    close = None
    if "closeness" in data.tables(con):
        close = con.execute("SELECT today, peak FROM closeness WHERE person_id = ?", (pid,)).fetchone()
    years = [y for y in (first, last, chat_first, chat_last) if y]
    work_ctx = ctx.person_work(con, pid, picked_photo=picked_photo)
    has_photo = bool(work_ctx.get("photo") and work_ctx["photo"].get("local"))
    return {"name": name or "", "identities": idents, "cards": cards,
            **work_ctx, "has_photo": has_photo,
            "today": close[0] if close else None, "peak": close[1] if close else None,
            "first": data.day(min(years)) if years else None, "last": data.day(max(years)) if years else None,
            "n_mail": n_mail or 0, "n_chat": n_chat or 0, "n_groups": n_groups or 0}


def decide_match(con, candidate_id: int, same, idents=None) -> dict:
    """The owner on one candidate pair. Stored at once, applied at the next rebuild; the
    answer carries `undo` (the pair and the word it had before)."""
    resolve = need("resolve", "review_queue", "decide")
    if not isinstance(same, bool):
        raise BadRequest(t("same deve ser true ou false"), code="invalid_same")
    pair = tuple(idents) if isinstance(idents, (list, tuple)) and len(idents) == 2 and all(isinstance(i, int) for i in idents) else None
    row = pair or (con.execute("SELECT ident_a, ident_b FROM match_candidates WHERE id = ?", (candidate_id,)).fetchone()
                   if "match_candidates" in data.tables(con) else None)
    undo = _undo(_decisions_before(con, [(min(row), max(row))])) if row and row[0] != row[1] else []
    try:
        resolve.decide(con, candidate_id, same, pair)
    except KeyError:
        raise NotFound(candidate_id)
    con.commit()
    return {"ok": True, "pending": match_count(con), "message": t(PENDING), "undo": undo,
            "waiting": decisions_waiting(con), "decided_today": _decided_today(con)}


def confirm_joins(con, uid: str) -> dict:
    """The owner says the weak joins of this person (same name, near name, the calibration's or the model's guess)
    are right: each becomes his own word, as if he had joined them himself."""
    resolve = need("resolve", "person_links", "decide_merge")
    pid = _pid(con, uid)
    weak = [l for l in resolve.person_links(con, pid) if l["evidence"] in ("name", "approx", "calib", "judge")]
    for link in weak:
        resolve.decide_merge(con, link["ident_a"], link["ident_b"], True)
    return {"confirmed": len(weak), "message": t("Confirmado: é uma pessoa só") if weak else t("Nada a confirmar")}


PREVIEW_GROUPS = 12   # groups sent with a preview; the count says how many more there are


def messages_preview(con, uid: str, n: int = 8) -> dict:
    """The latest messages exchanged with the person, short, and the group chats, e-mail
    lists, work/LinkedIn details, profile links and recent email subjects for the owner to
    recognise who this is (shown only on his local page; nothing leaves the machine)."""
    pid = _pid(con, uid)
    return context.preview(con, pid, n)


_EMAIL_LOCAL = re.compile(r"^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")


def clean_email(raw) -> str | None:
    """Canonical email address (lowercase, trimmed, no 'mailto:'), or None if invalid."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().strip("<>\"'").strip()
    if s[:7].lower() == "mailto:":
        s = s[7:].strip()
        if "?" in s:
            s = s.split("?", 1)[0].strip()
    s = s.lower()
    if not s or len(s) > 254 or any(c.isspace() for c in s) or s.count("@") != 1:
        return None
    local, domain = s.split("@", 1)
    if not local or len(local) > 64 or not _EMAIL_LOCAL.fullmatch(local):
        return None
    if domain.startswith(".") or domain.endswith("."):
        return None
    from .. import deliverability

    if not deliverability.ascii_domain(domain):
        return None
    return f"{local}@{domain}"


def add_email(con, uid: str, raw_email) -> dict:
    """Associate a hand-typed email address with this person: stored durably in
    `owner_identities` (anchored to an existing identity, preferring an exclusive one) and
    linked right away in `person_identities` so the profile, search, lists and campaigns see it
    without waiting for a rebuild."""
    from .. import db, deliverability, identity

    pid = _pid(con, uid)
    if con.execute("SELECT is_me FROM people WHERE id = ?", (pid,)).fetchone()[0]:
        raise BadRequest(t("os seus próprios e-mails ficam em Preferências"), code="is_owner")
    email = clean_email(raw_email)
    if not email:
        raise BadRequest(t("este endereço não parece um e-mail"), code="invalid_email")
    have = data.tables(con)
    is_owner_email = (
        ("me" in have and bool(con.execute(
            f"SELECT 1 FROM me WHERE lower(email) = ? AND ({identity.MINE}) LIMIT 1", (email,)
        ).fetchone()))
        or ("me_identities" in have and bool(con.execute(
            "SELECT 1 FROM me_identities m JOIN identities i ON i.id = m.identity_id"
            " WHERE i.kind = 'email' AND lower(i.value) = ? LIMIT 1", (email,)
        ).fetchone()))
        or bool(con.execute(
            "SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " JOIN people p ON p.id = pi.person_id"
            " WHERE p.is_me = 1 AND i.kind = 'email' AND lower(i.value) = ? LIMIT 1", (email,)
        ).fetchone())
    )
    if is_owner_email:
        raise BadRequest(t("este e-mail é seu"), code="owner_email")
    if "email_lists" in have and con.execute(
        "SELECT 1 FROM email_lists WHERE lower(email) = ? LIMIT 1", (email,)
    ).fetchone():
        raise BadRequest(t("este endereço é uma lista de e-mails, não uma pessoa"), code="email_list")
    if con.execute(
        "SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id = ? AND i.kind = 'email' AND lower(i.value) = ? LIMIT 1",
        (pid, email),
    ).fetchone():
        raise BadRequest(t("este e-mail já está nesta pessoa"), code="already_on_person")
    other = con.execute(
        "SELECT p.uid, p.name FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " JOIN people p ON p.id = pi.person_id"
        " WHERE i.kind = 'email' AND lower(i.value) = ? AND pi.person_id != ? ORDER BY p.id LIMIT 1",
        (email, pid),
    ).fetchone()
    if other:
        other_uid, other_name = other[0], other[1] or ""
        raise BadRequest(
            t("este e-mail já está em outra ficha ({name})", name=other_name or t("(sem nome)")),
            code="email_on_other_person",
            other={"uid": other_uid, "name": other_name},
        )
    owner_added_ids: set[int] = set()
    if "owner_identities" in have:
        owner_added_ids = {r[0] for r in con.execute(
            "SELECT i.id FROM owner_identities o JOIN identities i ON i.kind = o.kind AND i.value = o.value"
        )}
    own = own_identities(con, pid)
    all_ids = [r[0] for r in con.execute(
        "SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY identity_id", (pid,)
    )]
    if not all_ids:
        raise BadRequest(t("pessoa sem identidades"), code="no_identities")
    anchor = (
        next((i for i in own if i not in owner_added_ids), None)
        or (own[0] if own else None)
        or next((i for i in all_ids if i not in owner_added_ids), None)
        or all_ids[0]
    )
    db.ddl(
        con,
        "CREATE TABLE IF NOT EXISTS owner_identities ("
        "kind TEXT NOT NULL, value TEXT NOT NULL, anchor INTEGER NOT NULL, created_at INTEGER NOT NULL,"
        " PRIMARY KEY (kind, value));",
    )
    now = int(time.time())
    iid = db.identity_id(con, "email", email)
    con.execute(
        "INSERT OR REPLACE INTO owner_identities(kind, value, anchor, created_at) VALUES ('email', ?, ?, ?)",
        (email, anchor, now),
    )
    if not con.execute(
        "SELECT 1 FROM person_identities WHERE person_id = ? AND identity_id = ?", (pid, iid)
    ).fetchone():
        con.execute("INSERT INTO person_identities(person_id, identity_id) VALUES (?, ?)", (pid, iid))
    con.execute(
        "UPDATE people SET n_emails = (SELECT COUNT(DISTINCT pi.identity_id) FROM person_identities pi"
        " JOIN identities i ON i.id = pi.identity_id WHERE pi.person_id = people.id AND i.kind = 'email')"
        " WHERE id = ?",
        (pid,),
    )
    recomputed = deliverability._recompute_one(con, email, create=True)
    con.commit()
    return {"ok": True, "email": email, "status": recomputed[0] if recomputed else "unknown"}


def remove_email(con, uid: str, raw_email) -> dict:
    """Remove an email address the owner added by hand to this person (both the durable
    `owner_identities` row and the live `person_identities` link). Addresses that came from
    the archive or address book stay under `split_identities`."""
    pid = _pid(con, uid)
    email = clean_email(raw_email)
    if not email:
        raise BadRequest(t("este endereço não parece um e-mail"), code="invalid_email")
    row = con.execute(
        "SELECT i.id FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id = ? AND i.kind = 'email' AND lower(i.value) = ? LIMIT 1",
        (pid, email),
    ).fetchone()
    if not row:
        raise BadRequest(t("esse e-mail não é desta pessoa"), code="email_not_owned")
    iid = row[0]
    have = data.tables(con)
    if "owner_identities" not in have or not con.execute(
        "SELECT 1 FROM owner_identities WHERE kind = 'email' AND value = ?", (email,)
    ).fetchone():
        raise BadRequest(
            t("só é possível remover um e-mail que você adicionou; para os outros, use Separar"),
            code="not_owner_added",
        )
    con.execute("DELETE FROM owner_identities WHERE kind = 'email' AND value = ?", (email,))
    con.execute("DELETE FROM person_identities WHERE person_id = ? AND identity_id = ?", (pid, iid))
    remaining = own_identities(con, pid) or [r[0] for r in con.execute(
        "SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY identity_id", (pid,)
    )]
    if remaining:
        con.execute("UPDATE owner_identities SET anchor = ? WHERE anchor = ?", (remaining[0], iid))
    con.execute(
        "UPDATE people SET n_emails = (SELECT COUNT(DISTINCT pi.identity_id) FROM person_identities pi"
        " JOIN identities i ON i.id = pi.identity_id WHERE pi.person_id = people.id AND i.kind = 'email')"
        " WHERE id = ?",
        (pid,),
    )
    if "email_status" in have:
        con.execute("DELETE FROM email_status WHERE email = ? AND rule = 'owner_added'", (email,))
    con.commit()
    return {"ok": True, "email": email}


def email_verdict(con, uid: str, email: str, verdict) -> dict:
    """The owner says one of this person's addresses is right and works ('ok'), no longer works
    ('morto'), or takes his word back (None). Only an address of this person."""
    from .. import deliverability
    pid = _pid(con, uid)
    email = (email or "").strip().lower()
    if not con.execute("SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                       " WHERE pi.person_id = ? AND i.kind = 'email' AND lower(i.value) = ?", (pid, email)).fetchone():
        raise BadRequest(t("esse e-mail não é desta pessoa"), code="email_not_owned")
    try:
        return deliverability.set_owner_verdict(con, email, verdict)
    except ValueError as exc:
        raise BadRequest(translate_value_error(exc), code="invalid_verdict")


def this_is_me(con, uid: str) -> dict:
    """The owner says this person is himself: every e-mail of it becomes one of his addresses
    (`me`, confirmed), and every other identity (a phone, an account) is recorded in
    `me_identities` so it joins him on every rebuild. Applies at the next rebuild of people
    (the page starts one)."""
    pid = _pid(con, uid)
    if con.execute("SELECT is_me FROM people WHERE id = ?", (pid,)).fetchone()[0]:
        raise BadRequest(t("esta já é você"), code="is_owner")
    con.execute("CREATE TABLE IF NOT EXISTS me_identities (identity_id INTEGER PRIMARY KEY, created_at INTEGER)")
    owner_ids = [r[0] for r in con.execute(
        "SELECT pi.identity_id FROM people p JOIN person_identities pi ON pi.person_id = p.id WHERE p.is_me = 1")]
    idents = con.execute("SELECT i.id, i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                         " WHERE pi.person_id = ?", (pid,)).fetchall()
    now = int(time.time())
    n_mail = n_other = 0
    for iid, kind, value in idents:
        if kind == "email":
            con.execute("INSERT INTO me(email, source, confirmed) VALUES (?, 'owner', 1)"
                        " ON CONFLICT(email) DO UPDATE SET confirmed = 1", (value.lower(),))
            n_mail += 1
        else:
            con.execute("INSERT OR IGNORE INTO me_identities(identity_id, created_at) VALUES (?, ?)", (iid, now))
            n_other += 1
        for oid in owner_ids:
            if iid != oid:
                con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ? AND same = 0", (min(iid, oid), max(iid, oid)))
    con.commit()
    return {
        "emails": n_mail, "others": n_other,
        "message": t(
            "Gravado: {emails} e {others} passam a ser suas.",
            emails=tn(n_mail, "{n} e-mail", "{n} e-mails"),
            others=tn(n_other, "{n} outra identidade", "{n} outras identidades"),
        ),
    }


# ---------------------------------------------------------------- batch quick actions & undo (F2)

MAX_BATCH = 500


def _row_summary(con, pid: int, uid: str) -> dict:
    view = owner_view(con, pid)
    kind_row = con.execute("SELECT kind FROM people WHERE id = ?", (pid,)).fetchone()
    kind = kind_row[0] if kind_row else kinds.PESSOA
    owner_dnc = bool(do_not_contact(con, pid))
    reason = shut_reason(con, pid)
    return {
        "uid": uid, "roles": view["roles"], "main_role": data.main_role(view["roles"]),
        "not_person": view["not_person"], "dnc": owner_dnc or bool(reason),
        "dnc_owner": owner_dnc, "shut": reason is not None, "shut_reason": reason,
        "kind": kind, "has_photo": pid in data.photos_of(con, [pid]),
    }


def _lists_of(con, pid: int) -> list[dict]:
    """The owner's lists, with this person's place in each (lists.py)."""
    module = data.optional("lists")
    return module.lists_of(con, pid) if module is not None else []


def batch_people(con, body: dict) -> dict:
    """Apply a quick or batch action (role, dnc, kind, circle_remove, list) to one or more people,
    capturing each person's exact previous state so "Desfazer" restores it cleanly."""
    raw_uids = body.get("uids")
    if not isinstance(raw_uids, list) or not raw_uids or len(raw_uids) > MAX_BATCH or not all(isinstance(u, str) and u for u in raw_uids):
        raise BadRequest(t("escolha ao menos uma pessoa"), code="missing_people")
    action = body.get("action")
    if action not in ("role", "dnc", "kind", "circle_remove", "list"):
        raise BadRequest(t("ação inválida"), code="invalid_action")
    uids = list(dict.fromkeys(raw_uids))

    value = body.get("value")
    when = body.get("when", "atual")
    circle_key = body.get("circle_key")
    if action == "role":
        if value not in ("", "__reset__") and value not in data.ROLES:
            raise BadRequest(t("papel inválido"), code="invalid_role")
        if when not in ("atual", "passado"):
            raise BadRequest(t("período inválido"), code="invalid_when")
    elif action == "dnc":
        if not isinstance(value, bool):
            raise BadRequest(t("valor inválido"), code="invalid_value")
        campaigns = need("campaigns", "add_do_not_contact", "remove_do_not_contact")
    elif action == "kind":
        if value is not None and value not in kinds.KINDS:
            raise BadRequest(t("tipo inválido"), code="invalid_kind")
    elif action == "circle_remove":
        if not isinstance(circle_key, str) or not circle_key or len(circle_key) > 40:
            raise BadRequest(t("círculo inválido"), code="invalid_circle")
        circles_mod = need("circles", "set_member", "owner_members")
        circle_row = con.execute("SELECT id FROM circles WHERE key = ?", (circle_key,)).fetchone()
        if circle_row is None:
            raise NotFound(circle_key)
        circle_id = circle_row[0]
        prev_circle_overrides = circles_mod.owner_members(con).get(circle_key, {})
    elif action == "list":   # value: the list's id; everyone selected goes into it
        lists = need("lists", "set_member", "get")
        if isinstance(value, bool) or not isinstance(value, int) or lists.get(con, value) is None:
            raise BadRequest(t("lista inválida"), code="invalid_list")

    updated = []
    undo = []
    skipped = 0
    for raw_uid in uids:
        pid = data.person_id(con, raw_uid)
        if pid is None:
            continue
        row = con.execute("SELECT uid, is_me FROM people WHERE id = ?", (pid,)).fetchone()
        if not row or row[1]:
            continue
        alive = row[0]
        # Each person is saved on its own: one the action cannot apply to (say, every identity
        # shared with someone else) is skipped, so what was already saved keeps its "Desfazer".
        n_undo = len(undo)
        try:
            _batch_one(con, action, pid, alive, value, when, circle_key, updated, undo,
                       campaigns if action == "dnc" else None,
                       circles_mod if action == "circle_remove" else None,
                       circle_id if action == "circle_remove" else None,
                       prev_circle_overrides if action == "circle_remove" else None)
        except BadRequest:
            del undo[n_undo:]
            skipped += 1
    return {"ok": True, "count": len(updated), "updated": updated, "undo": undo, "skipped": skipped}


def _batch_one(con, action, pid, alive, value, when, circle_key, updated, undo,
               campaigns, circles_mod, circle_id, prev_circle_overrides) -> None:
    """One person of `batch_people`: record the previous state in `undo`, then apply."""
    if action == "role":
        prev_said = data.said_view(con, pid)
        if prev_said and (prev_said["roles"] or prev_said["none"]):
            prev_roles = {r: w for r, w in prev_said["roles"].items() if r in data.ROLES}
            undo.append({"uid": alive, "action": "role", "roles": prev_roles, "none": bool(prev_said["none"])})
        else:
            undo.append({"uid": alive, "action": "role", "reset": True})
        if value == "__reset__":
            reset_roles(con, alive)
        elif value == "":
            set_roles(con, alive, {})
        else:   # adds the role; the other roles the owner gave stay
            kept = {r: w for r, w in (prev_said or {}).get("roles", {}).items() if r in data.ROLES}
            set_roles(con, alive, {**kept, value: when})
        updated.append(_row_summary(con, pid, alive))

    elif action == "dnc":
        prev_rows = campaigns.do_not_contact_rows(con, alive) if hasattr(campaigns, "do_not_contact_rows") else []
        undo.append({"uid": alive, "action": "dnc", "value": bool(prev_rows), "rows": prev_rows})
        if value:
            campaigns.add_do_not_contact(con, alive, getattr(campaigns, "DNC_REASON_UI", "code:ui"))
        else:
            campaigns.remove_do_not_contact(con, alive)
        updated.append(_row_summary(con, pid, alive))

    elif action == "kind":
        prev_kind = kinds.said(con, pid)
        prev_roles = current_roles(con, pid)
        undo.append({"uid": alive, "action": "kind", "kind": prev_kind,
                     "had_nao_pessoa": "nao_pessoa" in prev_roles})
        set_kind(con, alive, value)
        updated.append(_row_summary(con, pid, alive))

    elif action == "list":
        lists = need("lists", "set_member")
        res = lists.set_member(con, value, pid, True)
        undo.append({"uid": alive, "action": "list", "list_id": value, "before": res["before"] if res else None})
        updated.append({"uid": alive, "list": value})

    elif action == "circle_remove":
        core_row = con.execute(
            "SELECT core FROM circle_members WHERE circle_id = ? AND uid = ?", (circle_id, alive)
        ).fetchone()
        undo.append({
            "uid": alive, "action": "circle_remove", "circle_key": circle_key,
            "prev_member": prev_circle_overrides.get(pid),
            "prev_core": core_row[0] if core_row else None,
        })
        circles_mod.set_member(con, circle_key, alive, False)
        updated.append({"uid": alive, "removed_from_circle": circle_key})


def batch_undo(con, items) -> dict:
    """Restore previous states captured by `batch_people`."""
    if not isinstance(items, list) or not items or len(items) > MAX_BATCH:
        raise BadRequest(t("nada a desfazer"), code="nothing_to_undo")
    restored = 0
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("uid"), str):
            raise BadRequest(t("item inválido"), code="invalid_item")
        action = item.get("action")
        pid = data.person_id(con, item["uid"])
        if pid is None:
            continue
        alive = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]

        if action == "role":
            if item.get("reset"):
                reset_roles(con, alive)
            else:
                prev_roles = item.get("roles")
                if not isinstance(prev_roles, dict):
                    raise BadRequest(t("papéis inválidos"), code="invalid_roles")
                set_roles(con, alive, prev_roles)
            restored += 1

        elif action == "dnc":
            campaigns = need("campaigns", "add_do_not_contact", "remove_do_not_contact")
            if "rows" in item and hasattr(campaigns, "restore_do_not_contact"):
                raw_rows = item.get("rows")
                if not isinstance(raw_rows, list):
                    raise BadRequest(t("estado de não contatar inválido"), code="invalid_dnc_state")
                clean_rows = []
                for entry in raw_rows:
                    if (not isinstance(entry, dict)
                            or isinstance(entry.get("identity_id"), bool)
                            or not isinstance(entry.get("identity_id"), int)
                            or (entry.get("reason") is not None and not isinstance(entry.get("reason"), str))):
                        raise BadRequest(t("estado de não contatar inválido"), code="invalid_dnc_state")
                    clean_rows.append({
                        "identity_id": entry["identity_id"],
                        "reason": entry.get("reason"),
                        "created_at": entry.get("created_at") if isinstance(entry.get("created_at"), int) and not isinstance(entry.get("created_at"), bool) else None,
                    })
                campaigns.restore_do_not_contact(con, alive, clean_rows)
            elif item.get("value"):
                campaigns.add_do_not_contact(con, alive, getattr(campaigns, "DNC_REASON_UI", "code:ui"))
            else:
                campaigns.remove_do_not_contact(con, alive)
            restored += 1

        elif action == "kind":
            prev_kind = item.get("kind")
            if prev_kind is not None and prev_kind not in kinds.KINDS:
                raise BadRequest(t("tipo inválido"), code="invalid_kind")
            set_kind(con, alive, prev_kind)
            if item.get("had_nao_pessoa"):
                roles = current_roles(con, pid)
                roles["nao_pessoa"] = "atual"
                _write_roles(con, pid, roles)
            restored += 1

        elif action == "list":
            list_id, before = item.get("list_id"), item.get("before")
            if isinstance(list_id, bool) or not isinstance(list_id, int) or before not in (True, False, None):
                raise BadRequest(t("lista inválida"), code="invalid_list")
            need("lists", "set_member").set_member(con, list_id, pid, before)
            restored += 1

        elif action == "circle_remove":
            circle_key = item.get("circle_key")
            if not isinstance(circle_key, str) or not circle_key:
                raise BadRequest(t("círculo inválido"), code="invalid_circle")
            circles_mod = need("circles", "set_member")
            prev_member = item.get("prev_member")
            if prev_member not in (True, False, None):
                raise BadRequest(t("estado de círculo inválido"), code="invalid_circle_state")
            circles_mod.set_member(con, circle_key, alive, prev_member)
            # When the owner had no prior override (prev_member is None), restore the build's core flag too.
            if prev_member is None and item.get("prev_core") in (0, 1):
                crow = con.execute("SELECT id FROM circles WHERE key = ?", (circle_key,)).fetchone()
                if crow:
                    cid = crow[0]
                    con.execute("UPDATE circle_members SET core = ? WHERE circle_id = ? AND uid = ?",
                                (item["prev_core"], cid, alive))
                    con.execute("UPDATE circles SET size = (SELECT COUNT(*) FROM circle_members WHERE circle_id = ? AND core = 1)"
                                " WHERE id = ?", (cid, cid))
                    con.commit()
            restored += 1
        else:
            raise BadRequest(t("ação inválida"), code="invalid_action")

    return {"ok": True, "count": restored}
