"""What the web interface reads: people, the map, the home page, the sources.

The dossier, the identity matches and the campaigns belong to other modules
(`dossier`, `resolve`, `campaigns`), imported lazily: a module that is missing or
broken turns its feature off ({"available": false}) instead of the whole page.
The people list and the map have a plain-SQL fallback over `people`,
`closeness`, `person_tags` and `profile_overrides`, so the interface is useful
as soon as people and closeness exist. Every screen about people shows people only
(PERSON_ONLY, from kinds.py); organisations have their own screen (orgs_api.py).

Roles follow one rule for every screen, story and campaign: `tags.effective_roles`
(when the owner named roles for a person, exactly those, and the model's guesses
are dropped; otherwise the model's tags from its newest run). This module only
shapes that rule for the page and finds who has any role at all; it never reads
`person_tags` or `profile_overrides` to decide a role by itself.
"""

from __future__ import annotations

import importlib
import json
import re
import sys
import time
from datetime import datetime, timezone

from .. import closeness, i18n, kinds, settings
from .. import tags as rule
from ..text import plain
from ..i18n import N_, t, tn

# The roles the page edits, in its order. The older CLI vocabulary is mapped onto them.
# "equipe" worked for him; "colega" worked with him (same company, project or lab), not for him;
# "negocios" deals with him in business (a client, a partner, an investor, a supplier).
ROLES = ("familia", "amigo", "romance", "socio", "equipe", "colega", "academico", "negocios", "prestador", "conhecido",
         "nao_pessoa")
NONE_SAID = "desconhecido"   # the owner's "none of these roles" (the CLI's own word for it): model guesses drop
LABELS = {**rule.ROLE_LABEL, NONE_SAID: N_("nenhum destes papéis")}
ALIASES = {"prestador_de_servico": "prestador", "conjuge_ou_namoro": "romance", "organizacao": "nao_pessoa",
           "colega_trabalho": "colega", "colega_de_trabalho": "colega", "cliente": "negocios"}
CHANNELS = ("email", "phone", "whatsapp", "signal", "telegram", "linkedin", "facebook", "twitter", "instagram", "icq")

RANK = "MAX(COALESCE(c.today, 0), COALESCE(c.peak, 0) * 0.6)"   # the order tags.py and orgs.py use
# Every screen about people shows people only: organisations live on their own screen
# (orgs_api.py). One condition, over `people` aliased p (kinds.py decides and stores it).
PERSON_ONLY = kinds.PERSON_ONLY
UNCERTAIN = (0.35, 0.65)
STATUS_ORDER = ("active", "valid", "unknown", "stale", "dead")  # best first


from ..closeness import circle  # noqa: E402,F401


def __getattr__(name: str):
    if name in ("CLOSE", "PRESENT", "PAST_PEAK", "CIRCLES"):
        return getattr(closeness, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def log(message: str) -> None:
    from . import memo

    memo.doubt()   # an answer given in spite of a failure is not kept for the next request
    print(f"[web] {message}", file=sys.stderr, flush=True)


def optional(name: str):
    """Another module of the project, or None when it is missing or fails to load."""
    try:
        return importlib.import_module(f"contacts.{name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"contacts.{name}":
            log(t("módulo {name} não carregou ({error})", name=name, error=type(exc).__name__))
        return None
    except Exception as exc:  # a module being written by someone else may be broken for a moment
        log(t("módulo {name} não carregou ({error})", name=name, error=type(exc).__name__))
        return None


def tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}


def columns(con, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def day(ts: int | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d") if ts else None


def age_days(ts: int | None, now: int | None = None) -> int | None:
    """Whole days elapsed since epoch `ts` (clamped at 0), or None."""
    if ts is None:
        return None
    now = int(time.time()) if now is None else now
    return max(0, (now - int(ts)) // 86400)


def age_label(days: int | None) -> str | None:
    """Plain age for Sources ('hoje', 'há 1 dia', 'há 33 dias', 'há 4 meses')."""
    if days is None:
        return None
    if days == 0:
        return t("hoje")
    if days < 90:
        return tn(days, "há {n} dia", "há {n} dias")
    if days < 365:
        return tn(days // 30, "há {n} mês", "há {n} meses")
    return tn(days // 365, "há {n} ano", "há {n} anos")


def _ids(ids) -> str:
    return json.dumps(sorted(set(ids)))


def person_id(con, uid: str) -> int | None:
    if "people" not in tables(con):  # `contacts people` has not run yet: nobody to find (404, not 500)
        return None
    row = con.execute("SELECT id FROM people WHERE uid = ?", (uid,)).fetchone()
    if row is None:  # an old link to someone since merged into another person
        from ..people import live_uid

        alive = live_uid(con, uid)
        row = con.execute("SELECT id FROM people WHERE uid = ?", (alive,)).fetchone() if alive and alive != uid else None
    return row[0] if row else None


# ---------------------------------------------------------------- roles

def role_name(raw: str | None) -> str | None:
    """A role in the page's vocabulary (the older CLI names mapped onto it)."""
    return ALIASES.get(raw, raw) if raw else None


def _when(tag: str, p_current) -> str:
    if tag == "familia":
        return "sempre"
    return "hoje" if (p_current or 0) >= 0.5 else "passado"


def said_view(con, pid: int) -> dict | None:
    """What the owner said about the person (tags.owner_said), in the page's vocabulary:
    {"relation", "roles": {role: "atual"|"passado"}, "note", "none"}; None when nothing.
    `none` is the owner's "none of these roles" (no role left, the model's guesses dropped)."""
    told = rule.owner_said(con, pid)
    if not told:
        return None
    roles = {role_name(r): w for r, w in told["roles"].items() if r != NONE_SAID}
    relation = told["relation"] if told["relation"] != NONE_SAID else None
    return {"relation": role_name(relation), "roles": roles, "note": told["note"] or "",
            "none": NONE_SAID in told["roles"] and not roles}


def model_view(con, pid: int) -> list[dict]:
    """Every tag of the model's newest run for the person, likely or not (the dossier's editor
    shows them all next to the owner's word)."""
    return [{"tag": role_name(tag), "label": t(LABELS.get(tag, tag)), "p": round(p, 3),
             "p_current": None if pc is None else round(pc, 3), "when": _when(tag, pc)}
            for tag, p, pc in rule.model_tags(con, pid)]


def candidates(con, ids=None) -> set[int]:
    """People who can have a role at all: some model tag, some word from the owner, or an
    estimate likely enough to show (tags.ESTIMATE_SHOW)."""
    return _assessable(con, ids) | set(rule.estimates_by_person(con, ids))


def _assessable(con, ids=None) -> set[int]:
    """People with some model tag or some word from the owner (whose roles need the whole rule)."""
    have, out = tables(con), set()
    for table in ("person_tags", "profile_overrides"):
        if table not in have:
            continue
        sql = (f"SELECT DISTINCT pi.person_id FROM {table} t JOIN person_identities pi ON pi.identity_id = t.anchor")
        args: tuple = ()
        if ids is not None:
            sql += " WHERE pi.person_id IN (SELECT value FROM json_each(?))"
            args = (_ids(ids),)
        out |= {r[0] for r in con.execute(sql, args)}
    return out


def roles_by_person(con, ids=None) -> dict[int, list[dict]]:
    """person id -> the person's roles (tags.effective_roles), for everyone who has any."""
    return rule.effective_roles_all(con, ids)


def said_none(con, ids=None, roles: dict | None = None) -> set[int]:
    """People the owner answered with "none of these roles" (no role left, the model's guesses
    dropped): they are answered, not "sem papel". `roles` = roles_by_person when at hand."""
    roles = roles_by_person(con, ids) if roles is None else roles
    out = set()
    for pid, told in rule.owner_said_all(con, ids).items():
        if pid in roles:
            continue
        named = {role_name(r): w for r, w in told["roles"].items() if r != NONE_SAID}
        if NONE_SAID in told["roles"] and not named:
            out.add(pid)
    return out


APP_PT = {"twitter": "Twitter", "whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram",
          "facebook": "Facebook", "linkedin": "LinkedIn", "instagram": "Instagram"}
_SHUT_MSG = {
    frozenset({"block"}): N_("bloqueado no {apps}"),
    frozenset({"mute"}): N_("silenciado no {apps}"),
}


def shut_reasons(con, ids) -> dict[int, str]:
    """Why the owner's rule keeps each of these people out of contact although he never marked
    them: he blocked or muted them on an app (social_events 'block'/'mute'), e.g. {pid:
    "bloqueado no Twitter"}. Nobody when the user does not count blocks as "do not contact"
    (setting `blocked_as_do_not_contact`). Lifted only by a newer export without the block.
    The one rule for that reason, on lists and on the dossier (actions.shut_reason)."""
    if not ids or "social_events" not in tables(con) or not settings.get("blocked_as_do_not_contact"):
        return {}
    by_pid: dict[int, dict[str, set[str]]] = {}
    for pid, source, kind in con.execute(
        "SELECT DISTINCT pi.person_id, e.source, e.kind FROM social_events e"
        " JOIN person_identities pi ON pi.identity_id = e.identity_id"
        " WHERE e.kind IN ('block', 'mute') AND pi.person_id IN (SELECT value FROM json_each(?))",
        (_ids(ids),),
    ):
        by_pid.setdefault(pid, {}).setdefault(kind, set()).add(APP_PT.get(source, source))
    out: dict[int, str] = {}
    for pid, found in by_pid.items():
        apps = sorted(set().union(*found.values()))
        where = " e no ".join(apps) if i18n.current() == "pt" else i18n.join(apps)
        key = _SHUT_MSG.get(frozenset(found), N_("bloqueado ou silenciado no {apps}"))
        out[pid] = t(key, apps=where)
    return out


def kept_out_details(con, ids) -> tuple[set[int], dict[int, str]]:
    """Split out-of-contact people into (owner-marked pids, {pid: shut_reason}) for bulk screens,
    matching `actions.do_not_contact` and `actions.shut_reason`."""
    if not ids:
        return set(), {}
    owner_dnc: set[int] = set()
    if "do_not_contact" in tables(con):
        owner_dnc = {r[0] for r in con.execute(
            "SELECT DISTINCT pi.person_id FROM do_not_contact d JOIN person_identities pi ON pi.identity_id = d.identity_id"
            " WHERE pi.person_id IN (SELECT value FROM json_each(?))", (_ids(ids),))}
    return owner_dnc, shut_reasons(con, ids)


def kept_out(con, ids) -> set[int]:
    """Of these people, those never to contact: the owner's mark (do_not_contact) on any of
    their identities, or a block or mute of his on some app when `blocked_as_do_not_contact`
    is on (matching actions.shut_reason and dossier)."""
    owner_dnc, shut_map = kept_out_details(con, ids)
    return owner_dnc | set(shut_map)


def photos_of(con, ids) -> set[int]:
    """Of these person ids, those with a local photo to display (one batch query)."""
    if not ids:
        return set()
    mod = optional("photos")
    return mod.people_with_photo(con, ids) if mod is not None else set()


def main_role(roles: list[dict] | None) -> str | None:
    """The role that colours the person: "not a person" when the owner said so, then the
    owner's present roles before the past ones (in the page's order); for the model's
    roles, its most likely one."""
    if not roles:
        return None
    if any(r["source"] == "owner" for r in roles):
        names = [role_name(r["tag"]) for r in roles]
        if "nao_pessoa" in names:
            return "nao_pessoa"
        order = {r: i for i, r in enumerate(ROLES)}
        best = min(roles, key=lambda r: (r["when"] == "passado", order.get(role_name(r["tag"]), 99)))
        return role_name(best["tag"])
    return role_name(max(roles, key=lambda r: r["p"])["tag"])


def says_not_person(roles: list[dict] | None) -> bool:
    """The owner said this is an organisation or not a person (tags.NOT_A_PERSON)."""
    return any(r["source"] == "owner" and r["tag"] in rule.NOT_A_PERSON for r in roles or ())


def person_meta(con, have: set[str], pids: list[int]) -> dict[int, dict]:
    """Batch-fetch display fields (roles, temperature circle, photo, DNC, hint) for `<= 100` rows."""
    if not pids:
        return {}
    pids_json = _ids(pids)
    has_closeness = "closeness" in have
    c_join = "LEFT JOIN closeness c ON c.person_id = p.id" if has_closeness else (
        "LEFT JOIN (SELECT NULL AS person_id, NULL AS today, NULL AS peak) c ON 0"
    )
    base_rows = con.execute(
        f"SELECT p.id, p.uid, p.name, c.today, c.peak"
        f" FROM json_each(?) j JOIN people p ON p.id = j.value {c_join}",
        (pids_json,),
    ).fetchall()

    hints: dict[int, str] = {}
    if {"person_identities", "identities"} <= have:
        nameless = [pid for pid, _, name, *_ in base_rows if not name]
        if nameless:
            for pid, val in con.execute(
                "SELECT pi.person_id, i.value FROM json_each(?) j"
                " JOIN person_identities pi ON pi.person_id = j.value"
                " JOIN identities i ON i.id = pi.identity_id"
                " ORDER BY pi.person_id, i.kind != 'email', i.id",
                (_ids(nameless),),
            ):
                hints.setdefault(pid, val or "")

    roles_map = roles_by_person(con, pids)
    owner_dnc, shut_map = kept_out_details(con, pids)
    with_photo = photos_of(con, pids)

    out: dict[int, dict] = {}
    for pid, uid, name, today, peak in base_rows:
        roles = roles_map.get(pid, [])
        reason = shut_map.get(pid)
        out[pid] = {
            "uid": uid,
            "name": name or "",
            "hint": "" if name else hints.get(pid, ""),
            "today": today,
            "peak": peak,
            "circle": closeness.circle(today, peak),
            "roles": roles,
            "main_role": main_role(roles),
            "dnc": pid in owner_dnc or reason is not None,
            "dnc_owner": pid in owner_dnc,
            "shut": reason is not None,
            "shut_reason": reason,
            "has_photo": pid in with_photo,
        }
    return out


# ---------------------------------------------------------------- email status

def best_status_sql(con) -> str:
    """SQL for a person's best email status, as an index into STATUS_ORDER (deliverability's
    `email_status`): an address with no verdict counts as unknown; NULL = no address at all."""
    rank = "CASE s.status " + " ".join(f"WHEN '{x}' THEN {i}" for i, x in enumerate(STATUS_ORDER)) + " ELSE 2 END"
    base = ("FROM person_identities pi JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " {join} WHERE pi.person_id = p.id")
    if "email_status" not in tables(con):
        return f"(SELECT 2 {base.format(join='')} LIMIT 1)"
    key = "s.identity_id = pi.identity_id" if "identity_id" in columns(con, "email_status") else "s.email = i.value"
    return f"(SELECT MIN({rank}) {base.format(join=f'LEFT JOIN email_status s ON {key}')})"


# ---------------------------------------------------------------- people list

SORTS = {
    "rank": RANK, "today": "COALESCE(c.today, -1)", "peak": "COALESCE(c.peak, -1)",
    "name": "NULLIF(plain(p.name), '')", "last": "last",   # accents ignored; nameless people last
}


PHONE_KINDS = ("phone", "whatsapp", "signal")
_PHONE_TEXT = re.compile(r"[\d\s()+.\-/]+")   # what a number looks like when typed or pasted


def register_plain(con) -> None:
    """The SQL function plain(name) of `search_clause`."""
    con.create_function("plain", 1, plain, deterministic=True)


def search_clause(term: str, original: bool = False) -> tuple[str, list]:
    """Name, e-mail or any identity containing the text. A phone typed the usual way
    ("(11) 90000-0001", "+55 11 90000-0001", "011 900000001") also matches its stored
    E.164 form: the whole number exactly, or a part of it by its digits. With `original`
    (the base has `people.name_auto`), someone the owner renamed is still found by the name
    the sources give."""
    def part(text: str) -> str:   # "%" and "_" are letters here, not wildcards
        return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"

    clauses = ["plain(p.name) LIKE ? ESCAPE '\\'",
               "EXISTS (SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
               " WHERE pi.person_id = p.id AND i.value LIKE ? ESCAPE '\\')"]
    args: list = [part(plain(term)), part(term.lower())]
    if original:
        clauses.append("(p.name_auto IS NOT NULL AND p.name_auto != p.name AND plain(p.name_auto) LIKE ? ESCAPE '\\')")
        args.append(part(plain(term)))
    digits = re.sub(r"\D", "", term).lstrip("0")
    if len(digits) >= 6 and _PHONE_TEXT.fullmatch(term):
        from ..phones import normalize_phone

        whole = normalize_phone(term, settings.get("default_region"))
        phone_kinds = ", ".join(f"'{k}'" for k in PHONE_KINDS)
        clauses.append("EXISTS (SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                       f" WHERE pi.person_id = p.id AND i.kind IN ({phone_kinds}) AND (i.value = ? OR i.value LIKE ?))")
        args += [whole or "", f"%{digits}%"]
    return "(" + " OR ".join(clauses) + ")", args


LAYER_KEYS = tuple(key for key, *_ in kinds.LAYERS)
SAVED_VIEWS = ("esfriaram", "sem_papel", "sem_email_ok", "duplicatas")


def _pending_duplicates(con) -> dict[int, dict]:
    """person id -> {id: candidate_id, n: distinct peer count, other: peer name} for everyone
    with a pending pair in match_candidates (matching actions.match_count / resolve.review_queue)."""
    have = tables(con)
    if not {"match_candidates", "person_identities", "people"} <= have:
        return {}
    resolve = optional("resolve")
    unlikely = getattr(resolve, "UNLIKELY_SQL", "0")
    persons = getattr(resolve, "PERSONS_ONLY_SQL", "1")
    rows = con.execute(
        "SELECT c.id, x.person_id, y.person_id, px.name, py.name"
        " FROM match_candidates c"
        " JOIN (SELECT identity_id, MIN(person_id) AS person_id FROM person_identities GROUP BY identity_id) x"
        "   ON x.identity_id = c.ident_a"
        " JOIN (SELECT identity_id, MIN(person_id) AS person_id FROM person_identities GROUP BY identity_id) y"
        "   ON y.identity_id = c.ident_b"
        " JOIN people px ON px.id = x.person_id"
        " JOIN people py ON py.id = y.person_id"
        f" WHERE c.status = 'pending' AND x.person_id != y.person_id AND NOT ({unlikely}) AND {persons}"
        " ORDER BY ABS(COALESCE(c.p_judge, c.prior, 0.5) - 0.5) ASC, c.id ASC"
    ).fetchall()
    by_pid: dict[int, dict] = {}
    seen_peers: dict[int, set[int]] = {}
    for cid, pa, pb, na, nb in rows:
        for me, other, other_name in ((pa, pb, nb or ""), (pb, pa, na or "")):
            peers = seen_peers.setdefault(me, set())
            if other in peers:
                continue
            peers.add(other)
            if me not in by_pid:
                by_pid[me] = {"id": cid, "n": 1, "other": other_name}
            else:
                by_pid[me]["n"] += 1
    return by_pid


def person_langs(con) -> list[str]:
    """The languages you talk in with someone, most people first (the filter on People)."""
    if "person_language" not in tables(con):
        return []
    return [r[0] for r in con.execute("SELECT lang FROM person_language GROUP BY lang ORDER BY COUNT(*) DESC")]


def people_list(con, q: str = "", role: str = "", channel: str = "", circle_key: str = "", email: str = "",
                sort: str = "rank", desc: bool = True, limit: int = 50, offset: int = 0,
                layer: str = "", view: str = "", lang: str = "", word: str = "",
                lst: str = "", list_out: bool = False, gender: str = "",
                country: str = "", city: str = "", place_sure: str = "",
                scope: str = "known") -> tuple[int, list[dict]]:
    """One page of people (never organisations: PERSON_ONLY), with the filters of the page -> (total, rows)."""
    total, rows, _genders, _scope_info = people_list_page(
        con, q=q, role=role, channel=channel, circle_key=circle_key, email=email, sort=sort,
        desc=desc, limit=limit, offset=offset, layer=layer, view=view, lang=lang, word=word,
        lst=lst, list_out=list_out, gender=gender,
        country=country, city=city, place_sure=place_sure, scope=scope,
        include_genders=False, include_scope=False,
    )
    return total, rows


def _ensured(con, module, have: set[str]) -> set[str]:
    """The tables, once `module` has worked out its own; the same as before while the base is
    busy: the page goes without them, and the next visit tries again."""
    import sqlite3

    from . import memo

    try:
        module.ensure(con)
    except sqlite3.OperationalError:
        memo.doubt()
        return have
    return tables(con)


def people_list_page(con, q: str = "", role: str = "", channel: str = "", circle_key: str = "", email: str = "",
                     sort: str = "rank", desc: bool = True, limit: int = 50, offset: int = 0,
                     layer: str = "", view: str = "", lang: str = "", word: str = "",
                     lst: str = "", list_out: bool = False, gender: str = "",
                     country: str = "", city: str = "", place_sure: str = "",
                     scope: str = "known", include_genders: bool = True,
                     include_scope: bool = True) -> tuple[int, list[dict], dict[str, int] | None, dict]:
    """One page of people (never organisations: PERSON_ONLY), with the filters of the page,
    facet counts `{'f': int, 'm': int, 'none': int}` over all non-gender filters (within the
    same scope) when `include_genders` and `estimate_gender` are enabled, and `scope_info`
    `{'scope': 'known'|'all', 'stored_out': int, 'stored_in': int, 'everyone_pref': bool}`."""
    from .. import people_query

    pref_everyone = bool(settings.get("people_list_everyone"))
    has_layer = layer in LAYER_KEYS
    has_q = bool(q.strip())
    known_only = (scope != "all") and (not pref_everyone) and (not has_layer) and (not has_q)
    effective_scope = "known" if known_only else "all"

    have = tables(con)
    if "people" not in have:  # `contacts people` has not run yet
        return 0, [], None, None
    kinds.ensure(con)
    gender_on = bool(settings.get("estimate_gender"))
    if gender_on and "person_gender" not in have:
        gender_mod = optional("gender")
        if gender_mod is not None and hasattr(gender_mod, "ensure"):
            have = _ensured(con, gender_mod, have)
    places_mod = optional("places")
    if "person_place" not in have and places_mod is not None and hasattr(places_mod, "ensure"):
        have = _ensured(con, places_mod, have)
    has_closeness = "closeness" in have
    join = "LEFT JOIN closeness c ON c.person_id = p.id" if has_closeness else \
        "LEFT JOIN (SELECT NULL AS person_id, NULL AS today, NULL AS peak, NULL AS peak_from, NULL AS last_day) c ON 0"
    other_where, other_args = ["p.is_me = 0", PERSON_ONLY], []
    register_plain(con)   # the order by name needs it too
    if has_q:   # found once: the counts and the page below each ask again for the same people
        clause, found = search_clause(q.strip(), "name_auto" in columns(con, "people"))
        other_where.append("p.id IN (SELECT value FROM json_each(?))")
        other_args.append(_ids(pid for (pid,) in con.execute(f"SELECT p.id FROM people p WHERE {clause}", found)))
    circles_map = closeness.circles_sql()
    if circle_key in circles_map:
        other_where.append(circles_map[circle_key])
    elif circle_key == "ranking":
        other_where.append("c.person_id IS NOT NULL")
    elif circle_key == "fora":
        other_where.append("c.person_id IS NULL")
    if has_layer:
        other_where.append(kinds.layer_condition(layer))
    if lang:
        if "person_language" in have and re.fullmatch(r"[a-z]{2}", lang):
            other_where.append("p.id IN (SELECT person_id FROM person_language WHERE lang = ?)")
            other_args.append(lang)
        else:
            other_where.append("0")
    if lst:
        from .. import lists
        if not str(lst).isdigit() or not lists.exists(con, int(lst)):
            other_where.append("0")
        else:
            op = "NOT IN" if list_out else "IN"
            other_where.append(f"p.id {op} (SELECT value FROM json_each(?))")
            other_args.append(_ids(lists.member_ids(con, int(lst))))
    if word.strip():
        terms = people_query.normalize({"mentions": word.split()})["mentions"]
        other_where.append("p.id IN (SELECT value FROM json_each(?))")
        other_args.append(_ids(people_query.mentioners(con, terms) if terms else {}))
    if country or city or place_sure:
        pl_sql, pl_args = people_query.place_filter_sql(
            con, country=country, city=city, place_sure=place_sure, alias="p",
        )
        other_where.append(pl_sql)
        other_args += pl_args
    used = "interaction_channels" in have  # where they actually talked; else the kinds of identity they have
    if channel in CHANNELS:
        if used and channel != "phone":
            other_where.append("p.id IN (SELECT person_id FROM interaction_channels WHERE channel = ?)")
        else:
            other_where.append("EXISTS (SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                               " WHERE pi.person_id = p.id AND i.kind = ?)")
        other_args.append(channel)
    roles_all = None
    if role:
        roles_all = roles_by_person(con)
        if role == "sem_papel":   # the owner's "none of these roles" is an answer: not listed here
            other_where.append("p.id NOT IN (SELECT value FROM json_each(?))")
            other_args.append(_ids(set(roles_all) | said_none(con, roles=roles_all)))
        else:
            holders = [pid for pid, roles in roles_all.items() if any(role_name(r["tag"]) == role for r in roles)]
            other_where.append("p.id IN (SELECT value FROM json_each(?))")
            other_args.append(_ids(holders))
    best = best_status_sql(con)
    if email == "none":
        other_where.append(f"{best} IS NULL")
    elif email in STATUS_ORDER:
        other_where.append(f"{best} = ?")
        other_args.append(STATUS_ORDER.index(email))
    dups: dict[int, dict] | None = None
    if view == "esfriaram":
        if has_closeness:
            other_where.append("c.peak >= 12 AND COALESCE(c.today, 0) < c.peak * 0.4")
        else:
            other_where.append("0")
    elif view == "sem_papel":
        if roles_all is None:
            roles_all = roles_by_person(con)
        other_where.append("p.id NOT IN (SELECT value FROM json_each(?))")
        other_args.append(_ids(set(roles_all) | said_none(con, roles=roles_all)))
    elif view == "sem_email_ok":
        other_where.append(f"({best} IS NULL OR {best} >= 2)")
    elif view == "duplicatas":
        dups = _pending_duplicates(con)
        other_where.append("p.id IN (SELECT value FROM json_each(?))")
        other_args.append(_ids(dups))

    known_sql, known_args = kinds.known_where(con, "p") if (known_only or include_scope) else ("1", [])
    where = [*other_where, known_sql] if known_only else list(other_where)
    args = [*other_args, *known_args] if known_only else list(other_args)

    genders: dict[str, int] | None = None
    if include_genders and gender_on:
        g_counts = {"f": 0, "m": 0, "none": 0}
        base_where = " AND ".join(where)
        if "person_gender" in have:
            for g_val, cnt in con.execute(
                f"SELECT COALESCE(pg.gender, 'none'), COUNT(*)"
                f" FROM people p {join} LEFT JOIN person_gender pg ON pg.person_id = p.id"
                f" WHERE {base_where} GROUP BY COALESCE(pg.gender, 'none')",
                args,
            ):
                if g_val in g_counts:
                    g_counts[g_val] = int(cnt)
        else:
            g_counts["none"] = int(con.execute(f"SELECT COUNT(*) FROM people p {join} WHERE {base_where}", args).fetchone()[0])
        genders = g_counts

    if gender:
        if gender_on and "person_gender" in have and gender in people_query.GENDERS:
            g_sql, g_args = people_query.gender_sql(gender, alias="p")
            where.append(g_sql)
            args += g_args
            other_where.append(g_sql)
            other_args += g_args
        else:
            where.append("0")
            other_where.append("0")

    stored_count = 0
    if include_scope:
        other_sql_where = " AND ".join(other_where)
        stored_count = int(
            con.execute(
                f"SELECT COUNT(*) FROM people p {join} WHERE {other_sql_where} AND NOT ({known_sql})",
                [*other_args, *known_args],
            ).fetchone()[0]
        )
    scope_info = {
        "scope": effective_scope,
        "stored_out": stored_count if known_only else 0,
        "stored_in": 0 if known_only else stored_count,
        "everyone_pref": pref_everyone,
    }

    last = ("COALESCE(c.last_day, date(NULLIF(MAX(COALESCE(p.last_ts, 0), COALESCE(p.chat_last_ts, 0)), 0), 'unixepoch'))")
    if view == "esfriaram" and sort == "rank":
        order = "(COALESCE(c.peak, 0) - COALESCE(c.today, 0))"
    else:
        order = SORTS.get(sort, RANK)
    direction = "DESC" if desc else "ASC"
    sql_where = " AND ".join(where)
    total = con.execute(f"SELECT COUNT(*) FROM people p {join} WHERE {sql_where}", args).fetchone()[0]
    rows = con.execute(
        f"""
        SELECT p.id, p.uid, p.name, c.today, c.peak, c.peak_from, {last} AS last,
               (SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id
                WHERE pi.person_id = p.id ORDER BY i.kind != 'email', i.id LIMIT 1), {best}
        FROM people p {join}
        WHERE {sql_where}
        ORDER BY {order} IS NULL, {order} {direction}, p.id
        LIMIT ? OFFSET ?
        """,
        [*args, limit, offset],
    ).fetchall()
    ids = [r[0] for r in rows]
    kinds_of: dict[int, list[str]] = {}
    for pid, kind in con.execute(
        "SELECT DISTINCT pi.person_id, i.kind FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id IN (SELECT value FROM json_each(?))", (_ids(ids),)
    ):
        kinds_of.setdefault(pid, []).append(kind)
    talked: dict[int, list[str]] = {}
    if used:
        for pid, ch in con.execute(
            "SELECT person_id, channel FROM interaction_channels WHERE person_id IN (SELECT value FROM json_each(?))"
            " ORDER BY last_ts DESC", (_ids(ids),)
        ):
            talked.setdefault(pid, []).append(ch)
    owner_dnc, shut_map = kept_out_details(con, ids)
    with_photo = photos_of(con, ids)
    places_of: dict[int, dict] = {}
    if ids and "person_place" in have and places_mod is not None:
        for p_id, p_cc, p_reg, p_city, p_conf in con.execute(
            "SELECT person_id, country, region, city, confidence FROM person_place"
            " WHERE person_id IN (SELECT value FROM json_each(?))",
            (_ids(ids),),
        ):
            places_of[p_id] = {
                "country": p_cc,
                "city": places_mod.city_name(p_cc, p_city) if p_city else None,
                "label": places_mod.format_place(p_cc, p_reg, p_city),
                "sure": places_mod.is_sure(p_conf),
            }
    if roles_all is None:
        roles_all = roles_by_person(con, ids)
    out = []
    for pid, uid, name, today, peak, peak_from, last_day, hint, status in rows:
        roles = roles_all.get(pid, [])
        reason = shut_map.get(pid)
        item = {
            "uid": uid, "name": name or "", "hint": "" if name else (hint or ""),
            "today": today, "peak": peak, "peak_year": (peak_from or "")[:4] or None, "last": last_day,
            "circle": circle(today, peak), "roles": roles, "main_role": main_role(roles),
            "channels": talked.get(pid, []) if used else
            sorted(set(kinds_of.get(pid, [])), key=lambda k: CHANNELS.index(k) if k in CHANNELS else 99),
            "email_status": "none" if status is None else STATUS_ORDER[status],
            "not_person": says_not_person(roles),
            "dnc": pid in owner_dnc or reason is not None,
            "dnc_owner": pid in owner_dnc,
            "shut": reason is not None,
            "shut_reason": reason,
            "has_photo": pid in with_photo,
            "place": places_of.get(pid),
        }
        if dups is not None:
            item["duplicate"] = dups.get(pid)
        out.append(item)
    return total, out, genders, scope_info


def org_people(con, ids) -> set[int]:
    """Of these, the organisations (kinds.py, decided now)."""
    return kinds.organisations(con, ids) if ids and "people" in tables(con) else set()


# ---------------------------------------------------------------- map

def person_topics(con) -> tuple[list[dict], dict[int, list[int]]]:
    """(topics, person id -> topic ids), when the topics module has run. Its tables are
    read by column name, since they belong to another module."""
    have = tables(con)
    if not {"topic_clusters", "person_topics"} <= have:
        return [], {}
    tc, pt = columns(con, "topic_clusters"), columns(con, "person_topics")
    id_col = "id" if "id" in tc else ("cluster_id" if "cluster_id" in tc else None)
    label_col = "label" if "label" in tc else ("name" if "name" in tc else None)
    topic_col = next((c for c in ("cluster_id", "topic_id", "topic") if c in pt), None)
    if not (id_col and label_col and topic_col):
        return [], {}
    noise = "AND COALESCE(is_noise, 0) = 0" if "is_noise" in tc else ""
    topics = [{"id": tid, "label": label} for tid, label in con.execute(
        f"SELECT {id_col}, {label_col} FROM topic_clusters WHERE {label_col} IS NOT NULL {noise} ORDER BY {label_col}")]
    keep = {topic["id"] for topic in topics}
    share = "share" if "share" in pt else ("weight" if "weight" in pt else "1")
    if "uid" in pt:
        rows = con.execute(f"SELECT p.id, t.{topic_col} FROM person_topics t JOIN people p ON p.uid = t.uid"
                           f" ORDER BY t.{share} DESC")
    elif "person_id" in pt:
        rows = con.execute(f"SELECT person_id, {topic_col} FROM person_topics ORDER BY {share} DESC")
    elif "anchor" in pt:
        rows = con.execute(f"SELECT pi.person_id, t.{topic_col} FROM person_topics t"
                           f" JOIN person_identities pi ON pi.identity_id = t.anchor ORDER BY t.{share} DESC")
    else:
        return topics, {}
    by_person: dict[int, list[int]] = {}
    for pid, tid in rows:
        if tid in keep:
            by_person.setdefault(pid, []).append(tid)
    return topics, by_person


def _topics_other_language_count(con) -> int:
    """How many non-noise labelled topic clusters are in another language than the active UI."""
    mod = optional("topics")
    if mod is not None and hasattr(mod, "other_language_count"):
        return mod.other_language_count(con)
    return 0


def map_points(con) -> dict:
    """Everyone in the closeness ranking, compact: [uid, name, today, peak, peak year, main role, topic ids]."""
    if "closeness" not in tables(con):
        return {"points": [], "topics": [], "topics_other_language": 0}
    roles_all = roles_by_person(con)
    topics, topics_of = person_topics(con)
    points = []
    for pid, uid, name, today, peak, peak_from in con.execute(
        f"SELECT p.id, p.uid, p.name, c.today, c.peak, c.peak_from FROM closeness c JOIN people p ON p.id = c.person_id"
        f" WHERE p.is_me = 0 AND {PERSON_ONLY}"
    ):
        roles = roles_all.get(pid)
        if says_not_person(roles):
            continue
        role = main_role(roles)
        points.append([uid, name or "", today, peak, (peak_from or "")[:4], role, topics_of.get(pid, [])[:5]])
    close_band, present_band, past_peak = closeness.thresholds()
    return {"points": points, "topics": topics,
            "topics_other_language": _topics_other_language_count(con),
            "circles": {"close": close_band, "present": present_band, "past_peak": past_peak}}


# ---------------------------------------------------------------- sources

CHAT_IDENTITIES = ("SELECT cm.identity_id FROM chat_members cm JOIN chat_threads t ON t.id = cm.thread_id"
                   " WHERE t.source = ? AND t.is_group = 0")
SOCIAL_IDENTITIES = "SELECT identity_id FROM social_events WHERE source = ?"

def _people_of(con, have: set[str], identity_sql: str, args: tuple) -> int:
    """How many people (not raw accounts) the identities that `identity_sql` selects belong to.
    A follow-only Twitter account or a Facebook stranger is not a person: it has no row in
    person_identities and is not counted. Before `contacts people` runs, the accounts."""
    if not {"people", "person_identities"} <= have:
        return con.execute(f"SELECT COUNT(DISTINCT identity_id) FROM ({identity_sql})", args).fetchone()[0]
    return con.execute(
        f"SELECT COUNT(DISTINCT pi.person_id) FROM person_identities pi JOIN people p ON p.id = pi.person_id"
        f" WHERE p.is_me = 0 AND {PERSON_ONLY} AND pi.identity_id IN ({identity_sql})", args).fetchone()[0]


def sources(con, now: int | None = None) -> dict:
    """Per source: how many messages, threads and people, the date range and import age. Home,
    Sources (twice) and its status all ask for it, and it counts the whole archive."""
    from . import memo

    if now is None:
        return memo.value(con, "sources", (), lambda: _sources(con, int(time.time())))
    return _sources(con, now)


def _sources(con, now: int) -> dict:
    have = tables(con)
    out = []
    if "messages" in have:
        from .. import db

        n, first, last = con.execute(
            "SELECT COUNT(*), MIN(CASE WHEN ts >= 631152000 THEN ts END), MAX(ts) FROM messages").fetchone()
        imported_raw = db.get_meta(con, "ingested_at")
        imported_ts = _parse_ts(imported_raw)
        if n or imported_ts is not None:
            threads = con.execute("SELECT COUNT(DISTINCT gm_thrid) FROM messages").fetchone()[0]
            people = 0
            if "address_stats" in have:
                people = con.execute("SELECT COUNT(*) FROM address_stats WHERE is_machine = 0 AND n_in_personal >= 1"
                                     " AND n_out >= 1").fetchone()[0]
            out.append({"key": "gmail", "kind": "email", "messages": n, "threads": threads, "groups": 0,
                        "people": people, "first": day(first), "last": day(last),
                        "imported_ts": imported_ts, "imported_at": day(imported_ts)})
    for source, n, first, last in con.execute(
        "SELECT t.source, COUNT(*), MIN(m.ts), MAX(m.ts) FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id"
        " GROUP BY t.source ORDER BY COUNT(*) DESC"
    ).fetchall():
        threads, groups = con.execute(
            "SELECT SUM(is_group = 0), SUM(is_group = 1) FROM chat_threads WHERE source = ?", (source,)).fetchone()
        people = _people_of(con, have, CHAT_IDENTITIES, (source,))
        imported_ts = _imported_ts(con, source)
        out.append({"key": source, "kind": "chat", "messages": n, "threads": threads or 0, "groups": groups or 0,
                    "people": people, "first": day(first), "last": day(last),
                    "imported_ts": imported_ts, "imported_at": day(imported_ts)})
    known = {s["key"] for s in out}
    for source, n, first, last in con.execute(
        "SELECT source, COUNT(*), MIN(ts), MAX(ts) FROM social_events GROUP BY source ORDER BY COUNT(*) DESC"
    ).fetchall():
        imported_ts = _imported_ts(con, source)
        entry = {"key": source, "kind": "social", "messages": 0, "threads": 0, "groups": 0, "people": 0,
                 "first": day(first), "last": day(last), "imported_ts": imported_ts, "imported_at": day(imported_ts)}
        if source in known:
            entry = next(s for s in out if s["key"] == source)
            entry["first"] = min(filter(None, [entry["first"], day(first)]), default=None)
            entry["last"] = max(filter(None, [entry["last"], day(last)]), default=None)
            # the people of the chats and of the signals, each person once
            entry["people"] = _people_of(con, have, f"{CHAT_IDENTITIES} UNION {SOCIAL_IDENTITIES}", (source, source))
        else:
            out.append(entry)
            entry["people"] = _people_of(con, have, SOCIAL_IDENTITIES, (source,))
        entry["social_events"] = n
    cards = []
    if "cards" in have:
        cards = [{"origin": o, "n": n} for o, n in con.execute(
            "SELECT origin, COUNT(*) FROM cards GROUP BY origin ORDER BY COUNT(*) DESC")]
        for c in cards:
            if not any(s["key"] == c["origin"] for s in out):
                imported_ts = _imported_ts(con, c["origin"])
                out.append({"key": c["origin"], "kind": "cards", "messages": 0, "threads": 0, "groups": 0,
                            "people": c["n"], "first": None, "last": None,
                            "imported_ts": imported_ts, "imported_at": day(imported_ts)})
    voice_by_source: dict[str, dict] = {}
    if {"chat_threads", "chat_messages"} <= have:
        from .. import voice

        voice_by_source = voice.stats(con)
    for s in out:
        s["cards"] = next((c["n"] for c in cards if c["origin"] == s["key"]), 0)
        days = age_days(s.get("imported_ts"), now)
        s["age_days"] = days
        s["age_label"] = age_label(days) or t("sem data")
        vinfo = voice_by_source.get(s["key"])
        if vinfo and vinfo["messages"] > 0:
            s["voice"] = vinfo
    identities = [{"kind": k, "n": n} for k, n in con.execute(
        "SELECT kind, COUNT(*) FROM identities GROUP BY kind ORDER BY COUNT(*) DESC")]
    return {"sources": out, "identities": identities}


def _parse_ts(raw) -> int | None:
    if raw is None:
        return None
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return None


def _imported_ts(con, source: str) -> int | None:
    """Importers record `imported_at:<source>` (epoch) in meta; older ones may not."""
    row = con.execute("SELECT value FROM meta WHERE key IN (?, ?)", (f"imported_at:{source}", f"{source}_imported_at")
                      ).fetchone()
    return _parse_ts(row[0]) if row else None


def _imported(con, source: str) -> str | None:
    return day(_imported_ts(con, source))


# ---------------------------------------------------------------- home

def home(con) -> dict:
    """The headline numbers: people only (as layers that add up, with a one-line hint each),
    organisations and mailing lists apart; the circles of the closeness ranking."""
    from . import memo

    return memo.value(con, "home", (), lambda: _home(con))


def _home(con) -> dict:
    have = tables(con)
    layers = kinds.layers(con)
    circles_map = closeness.circles_sql()
    circles = {k: 0 for k in circles_map}
    ranked = 0
    if {"closeness", "people"} <= have:
        for key, cond in circles_map.items():
            circles[key] = con.execute(
                f"SELECT COUNT(*) FROM closeness c JOIN people p ON p.id = c.person_id"
                f" WHERE p.is_me = 0 AND {PERSON_ONLY} AND {cond}").fetchone()[0]
        ranked = sum(circles.values())
    return {
        "people": {
            "total": layers["pessoas"],
            "known": layers["conhecidas"],
            "stored": layers["guardadas"],
            "everyone_pref": bool(settings.get("people_list_everyone")),
            "ranked": ranked,
            **circles,
        },
        "layers": [{"key": key, "label": t(label), "hint": t(hint), "n": layers[key]} for key, label, hint in kinds.LAYERS],
        "orgs": layers["empresas"], "lists": layers["listas"],
        "sources": sources(con)["sources"] if "people" in have else [],
        "roles_missing": roles_missing(con),
        "roles_uncertain": len(uncertain_roles(con, limit=1000)),
    }


def top_people(con, n: int) -> list[tuple]:
    if "closeness" not in tables(con):
        return []
    return con.execute(
        f"SELECT p.id, p.uid, p.name, c.today, c.peak, c.peak_from, c.last_day FROM closeness c"
        f" JOIN people p ON p.id = c.person_id WHERE p.is_me = 0 AND {PERSON_ONLY} ORDER BY {RANK} DESC LIMIT ?", (n,)
    ).fetchall()


def roles_missing(con, top: int = 100) -> dict:
    """Among the most present people, those with no role from the owner nor the model
    (the owner's "none of these roles" counts as answered)."""
    rows = top_people(con, top)
    ids = [r[0] for r in rows]
    roles = roles_by_person(con, ids)
    answered = said_none(con, ids, roles)
    missing_rows = [(pid, uid, name, today, peak)
                    for pid, uid, name, today, peak, *_ in rows if pid not in roles and pid not in answered]
    shown = missing_rows[:8]
    with_photo = photos_of(con, [pid for pid, *_ in shown])
    missing = [{"uid": uid, "name": name or "", "today": today, "peak": peak, "has_photo": pid in with_photo}
               for pid, uid, name, today, peak in shown]
    return {"n": len(missing_rows), "of": len(rows), "people": missing}


def estimate_view(by_tag: dict) -> list[dict]:
    """A person's estimates (tags.estimates_by_person) in model_view's shape, source 'estimado'."""
    from ..roles_estimate import render_reason

    return sorted(({"tag": role_name(tag), "label": t(LABELS.get(tag, tag)), "p": round(p, 3), "p_current": None,
                    "when": "sempre" if tag == "familia" else when, "source": "estimado",
                    "reason": render_reason(reason, code)}
                   for tag, (p, when, reason, code) in by_tag.items()), key=lambda r: -r["p"])


def uncertain_roles(con, limit: int = 40, top: int = 400, top_estimated: int = 3000) -> list[dict]:
    """People whose roles are in doubt and the owner has not named (a note alone does not
    answer the question), most present first: among the `top` most present, those the model
    is unsure about (some tag of its newest run with p in 0.35-0.65); among the
    `top_estimated` most present, those neither he nor the model has seen whose estimate
    (roles_estimate) is in doubt for a role that matters (family, romance, partner, friend):
    each answer there also teaches the estimates the most."""
    rows = top_people(con, max(top, top_estimated))
    ids = [r[0] for r in rows]
    top_ids = ids[:top]
    models = rule.model_tags_all(con, top_ids)
    said = rule.owner_said_all(con, top_ids)
    estimated = rule.estimates_by_person(con, ids, rule.ESTIMATE_DOUBT[0])
    assessed = rule.assessed_people(con) if estimated else set()
    picked: list[tuple[int, dict]] = []
    for pid, uid, name, today, peak, peak_from, last_day in rows:
        item = {"uid": uid, "name": name or "", "today": today, "peak": peak, "peak_year": (peak_from or "")[:4],
                "last": last_day}
        raw_model = models.get(pid)
        if raw_model:
            mine = [{"tag": role_name(tag), "label": t(LABELS.get(tag, tag)), "p": round(p, 3),
                     "p_current": None if pc is None else round(pc, 3), "when": _when(tag, pc)}
                    for tag, p, pc in raw_model]
            doubtful = [entry["tag"] for entry in mine if UNCERTAIN[0] <= entry["p"] <= UNCERTAIN[1]]
            told = said.get(pid)
            if not doubtful or (told and told["roles"]):
                continue
            picked.append((pid, {**item, "uncertain": doubtful, "tags": mine}))
        else:
            by_tag = estimated.get(pid)
            if not by_tag or pid in assessed:
                continue
            doubtful = [role_name(tag) for tag in rule.ESTIMATE_MATTER if tag in by_tag and by_tag[tag][0] <= UNCERTAIN[1]]
            if not doubtful:
                continue
            picked.append((pid, {**item, "uncertain": doubtful, "tags": estimate_view(by_tag), "estimated": True}))
        if len(picked) >= limit:
            break
    with_photo = photos_of(con, [pid for pid, _ in picked])
    return [{**entry, "has_photo": pid in with_photo} for pid, entry in picked]
