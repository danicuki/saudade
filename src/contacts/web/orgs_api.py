"""Companies: the organisations, apart from the people (kinds.py decides which is which).

A bank, a shop, a school's office, a service: the owner keeps their history, but they are
not people, so they never show in the people list, the counts, the map, the circles, the
reviews or the campaigns. Here each one has its name, addresses, how many messages went
each way and when, and the owner's people who work there (same organisation e-mail domain,
or the organisation on their card). Two actions: "é uma pessoa" (his word, kept by
identity: it goes back to the people) and "não contatar". Talking to organisations or
reading the history with each one is another product (docs/PRODUCT.md, roadmap).
"""

from __future__ import annotations

from collections import defaultdict
import json

from .. import kinds
from ..i18n import N_, t
from . import actions, data
from .server import _int, route

SORTS = {
    "volume": "(COALESCE(p.n_in_personal, 0) + COALESCE(p.chat_in, 0) + COALESCE(p.n_out, 0) + COALESCE(p.chat_out, 0))",
    "last": "MAX(COALESCE(p.last_ts, 0), COALESCE(p.chat_last_ts, 0))",
    "name": "NULLIF(plain(p.name), '')",
}
WHY = {   # people.kind_by -> why this is an organisation, in the owner's words
    kinds.OWNER: N_("você disse"),
    "modelo": N_("o modelo local leu as mensagens"),
    "regra:nome": N_("o nome tem palavra de empresa"),
    "regra:e-mail": N_("endereço de atendimento (contato@, vendas@…)"),
}
ORG_WHERE = f"p.is_me = 0 AND p.kind != '{kinds.PESSOA}'"   # organisations and others (bots, agents)
MAX_PEOPLE = 60


def _domains(con, pids) -> dict[int, list[str]]:
    """person -> their e-mail domains, organisation domains (not webmail) first."""
    from ..dossier import _free_mail

    out: dict[int, list[str]] = defaultdict(list)
    for pid, domain in con.execute(
            "SELECT DISTINCT pi.person_id, lower(substr(i.value, instr(i.value, '@') + 1)) FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " WHERE pi.person_id IN (SELECT value FROM json_each(?)) ORDER BY 2", (data._ids(pids),)):
        if domain:
            out[pid].append(domain)
    return {pid: sorted(ds, key=lambda d: (_free_mail(d), d)) for pid, ds in out.items()}


class Workplaces:
    """Who of the owner's people is at the displayed organisations: the same organisation
    e-mail domain (webmail never counts), or the organisation's name on their card. Only the
    requested `targets` ((name, domains) pairs) are looked up, avoiding a full-base scan."""

    def __init__(self, con, targets: list[tuple[str | None, list[str]]] | None = None) -> None:
        from ..circles import base_domain, org_key
        from ..dossier import _free_mail

        self.base, self.key, self.free = base_domain, org_key, _free_mail
        self.by_domain: dict[str, set[int]] = defaultdict(set)
        self.by_org: dict[str, set[int]] = defaultdict(set)
        if targets is None:
            for pid, domain in con.execute(
                    "SELECT DISTINCT pi.person_id, lower(substr(i.value, instr(i.value, '@') + 1)) FROM person_identities pi"
                    " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
                    f" JOIN people p ON p.id = pi.person_id WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"):
                if domain and not _free_mail(domain):
                    self.by_domain[base_domain(domain)].add(pid)
            if {"cards", "person_cards"} <= data.tables(con):
                for pid, org in con.execute(
                        "SELECT DISTINCT pc.person_id, c.org FROM person_cards pc JOIN cards c ON c.id = pc.card_id"
                        f" JOIN people p ON p.id = pc.person_id WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"
                        " AND c.org IS NOT NULL AND c.org != ''"):
                    if key := org_key(org):
                        self.by_org[key].add(pid)
            return

        wanted_domains = {base_domain(d) for _, ds in targets for d in ds if d and not _free_mail(d)}
        wanted_orgs = {k for name, _ in targets if (k := org_key(name or ""))}
        if wanted_domains:
            matched_domains = [
                d for (d,) in con.execute(
                    "SELECT DISTINCT lower(substr(value, instr(value, '@') + 1))"
                    " FROM identities WHERE kind = 'email' AND instr(value, '@') > 0")
                if d and not _free_mail(d) and base_domain(d) in wanted_domains
            ]
            if matched_domains:
                for pid, domain in con.execute(
                    "SELECT DISTINCT pi.person_id, lower(substr(i.value, instr(i.value, '@') + 1))"
                    " FROM identities i"
                    " JOIN person_identities pi ON pi.identity_id = i.id"
                    " JOIN people p ON p.id = pi.person_id"
                    f" WHERE i.kind = 'email' AND p.is_me = 0 AND {kinds.PERSON_ONLY}"
                    " AND lower(substr(i.value, instr(i.value, '@') + 1)) IN (SELECT value FROM json_each(?))",
                    (json.dumps(matched_domains),),
                ):
                    self.by_domain[base_domain(domain)].add(pid)
        if wanted_orgs and {"cards", "person_cards"} <= data.tables(con):
            matched_orgs = [
                org for (org,) in con.execute(
                    "SELECT DISTINCT org FROM cards WHERE org IS NOT NULL AND org != ''")
                if org_key(org) in wanted_orgs
            ]
            if matched_orgs:
                for pid, org in con.execute(
                    "SELECT DISTINCT pc.person_id, c.org FROM cards c"
                    " JOIN person_cards pc ON pc.card_id = c.id"
                    " JOIN people p ON p.id = pc.person_id"
                    f" WHERE c.org IN (SELECT value FROM json_each(?)) AND p.is_me = 0 AND {kinds.PERSON_ONLY}",
                    (json.dumps(matched_orgs),),
                ):
                    if key := org_key(org):
                        self.by_org[key].add(pid)

    def of(self, name: str, domains: list[str]) -> set[int]:
        found: set[int] = set()
        for domain in domains:
            if not self.free(domain):
                found |= self.by_domain.get(self.base(domain), set())
        if key := self.key(name or ""):
            found |= self.by_org.get(key, set())
        return found


def _row(pid, uid, name, n_in, n_out, first, last, kind_by, domains, n_people, dnc) -> dict:
    why_key = WHY.get(kind_by or "")
    return {"uid": uid, "name": name or "", "domains": domains[:4], "n_in": n_in or 0, "n_out": n_out or 0,
            "first": data.day(first), "last": data.day(last), "why": t(why_key) if why_key else t("regra"),
            "kind_by": kind_by, "n_people": n_people, "dnc": dnc}


COLUMNS = ("p.id, p.uid, p.name, COALESCE(p.n_in_personal, 0) + COALESCE(p.chat_in, 0),"
           " COALESCE(p.n_out, 0) + COALESCE(p.chat_out, 0),"
           " NULLIF(MIN(COALESCE(p.first_ts, 9e18), COALESCE(p.chat_first_ts, 9e18)), 9e18),"
           " NULLIF(MAX(COALESCE(p.last_ts, 0), COALESCE(p.chat_last_ts, 0)), 0), p.kind_by")


def listing(con, q: str = "", sort: str = "volume", desc: bool = True, limit: int = 50, offset: int = 0) -> dict:
    """One page of organisations, and their counts apart from the people's."""
    if "people" not in data.tables(con):
        return {"total": 0, "all": 0, "with_messages": 0, "lists": 0, "rows": []}
    con.create_function("plain", 1, lambda s: data.plain(s or ""), deterministic=True)
    where, args = [ORG_WHERE], []
    if q.strip():
        clause, found = data.search_clause(q.strip(), "name_auto" in data.columns(con, "people"))
        where.append(clause)
        args += found
    sql_where = " AND ".join(where)
    order = SORTS.get(sort, SORTS["volume"])
    total = con.execute(f"SELECT COUNT(*) FROM people p WHERE {sql_where}", args).fetchone()[0]
    rows = con.execute(f"SELECT {COLUMNS} FROM people p WHERE {sql_where}"
                       f" ORDER BY {order} IS NULL, {order} {'DESC' if desc else 'ASC'}, p.id LIMIT ? OFFSET ?",
                       [*args, limit, offset]).fetchall()
    ids = [r[0] for r in rows]
    domains = _domains(con, ids)
    places = Workplaces(con, [(r[2], domains.get(r[0], [])) for r in rows])
    dnc = data.kept_out(con, ids)
    everyone, with_messages = con.execute(
        f"SELECT COUNT(*), SUM(COALESCE(n_in_personal, 0) + chat_in + COALESCE(n_out, 0) + chat_out > 0)"
        f" FROM people p WHERE {ORG_WHERE}").fetchone()
    layers = kinds.layers(con)
    return {"total": total, "all": everyone, "with_messages": with_messages or 0, "lists": layers["listas"],
            "rows": [_row(*r, domains.get(r[0], []), len(places.of(r[2], domains.get(r[0], []))), r[0] in dnc)
                     for r in rows]}


def detail(con, uid: str) -> dict:
    """One organisation: its addresses and numbers, the messages each way and when, the
    owner's people who work there, and his marks."""
    pid = data.person_id(con, uid)
    if pid is None:
        raise actions.NotFound(uid)
    row = con.execute(f"SELECT {COLUMNS}, p.kind FROM people p WHERE p.id = ?", (pid,)).fetchone()
    *head, kind = row
    domains = _domains(con, [pid]).get(pid, [])
    identities = [{"kind": k, "value": v} for k, v in con.execute(
        "SELECT i.kind, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE pi.person_id = ? ORDER BY i.kind, i.value LIMIT 40", (pid,))]
    staff = sorted(Workplaces(con, [(head[2], domains)]).of(head[2], domains) - {pid})
    close = {}
    if "closeness" in data.tables(con) and staff:
        close = dict(con.execute("SELECT person_id, today FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))",
                                 (data._ids(staff),)))
    people = [{"uid": u, "name": n or "", "today": close.get(p)} for p, u, n in con.execute(
        "SELECT id, uid, name FROM people WHERE id IN (SELECT value FROM json_each(?))", (data._ids(staff),))]
    people.sort(key=lambda x: (-(x["today"] or 0), x["name"]))
    alive = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]
    explicit_dnc = bool(actions.do_not_contact(con, pid))
    reason = actions.shut_reason(con, pid)
    return {**_row(*head, domains, len(people), explicit_dnc or reason is not None),
            "uid": alive, "kind": kind, "identities": identities, "people": people[:MAX_PEOPLE],
            "said": kinds.said(con, pid), "name_info": actions._name_of(con, pid), "dnc_explicit": explicit_dnc,
            "shut": reason is not None, "shut_reason": reason}


@route("GET", "/api/companies", kept=True)
def get_orgs(con, query, body):
    size = _int(query, "size", 50, 1, 500)
    page = _int(query, "page", 1, 1, 100_000)
    out = listing(con, q=query.get("q", ""), sort=query.get("sort", "volume"), desc=query.get("dir", "desc") != "asc",
                  limit=size, offset=(page - 1) * size)
    return {**out, "page": page, "size": size}


@route("GET", r"/api/companies/(?P<uid>[\w-]{1,40})", kept=True)
def get_org(con, query, body, uid):
    return detail(con, uid)


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/kind")
def post_kind(con, query, body, uid):
    """The owner's word on what this is: {"kind": "pessoa" | "organizacao" | "outro" | null}."""
    return actions.set_kind(con, uid, body.get("kind"))
