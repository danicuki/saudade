"""What each resolved entity is: a person or an organisation.

The system exists to reach people. A bank, a shop, a support desk, a school's office or a
newsletter that is not a mailing list is an organisation: it keeps its history, but it is
not counted, ranked, grouped, related, reviewed or suggested as a person. Mailing lists stay
out of `people` altogether (`people.email_lists`).

One decision, in this order (`decide`):

1. the owner's word, kept by identity so it survives every rebuild: his explicit "é uma
   pessoa" / "é uma empresa" (`owner_kind`, the newest wins); else the roles he gave
   (`tags.is_not_a_person`: "não é pessoa" or "organização" -> organisation, any other role
   -> person);
2. else `person_org` (orgs.py) from THRESHOLD on: the local model's verdict, the name and
   desk-address rules and the person-name guard all write there;
3. else a person.

`apply` stores the result in `people.kind` ('pessoa' | 'organizacao' | 'outro', the last only
by the owner's word) and `people.kind_by`
(who said it: 'dono', 'modelo', 'regra:nome', 'regra:e-mail' or NULL). Every query about
people filters with `PERSON_ONLY` (or `person_only(alias)`); batch jobs that may run on
verdicts newer than the column call `decide_all`, the same rule computed on the spot.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict

from . import i18n
from .i18n import N_, t

PESSOA, ORGANIZACAO, OUTRO = "pessoa", "organizacao", "outro"
# OUTRO: neither a person nor an organisation (a bot, an AI agent, an automated service). Only
# the owner says it; it leaves the people like an organisation does, without being called one.
KINDS = (PESSOA, ORGANIZACAO, OUTRO)
OWNER = "dono"


def person_only(alias: str = "p") -> str:
    """SQL condition: the row of `people` aliased `alias` is a person (not an organisation)."""
    return f"{alias}.kind = '{PESSOA}'"


PERSON_ONLY = person_only("p")
PERSON_IDS = f"SELECT id FROM people WHERE kind = '{PESSOA}' AND is_me = 0"   # for `person_id IN (...)`
ORG_IDS = f"SELECT id FROM people WHERE kind != '{PESSOA}' AND is_me = 0"   # not people: organisations and others

SCHEMA = """
CREATE TABLE IF NOT EXISTS owner_kind (
    identity_id INTEGER PRIMARY KEY,  -- the person's own anchor when the owner said it
    kind TEXT NOT NULL,               -- pessoa | organizacao | outro
    created_at INTEGER NOT NULL
);
"""
COLUMNS = (("kind", f"TEXT NOT NULL DEFAULT '{PESSOA}'"), ("kind_by", "TEXT"))


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _add_missing_columns(con) -> bool:
    """Add any missing `COLUMNS` to `people`, ignoring concurrent duplicate-column races."""
    have = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    added = False
    for name, sql in COLUMNS:
        if name not in have:
            try:
                con.execute(f"ALTER TABLE people ADD COLUMN {name} {sql}")
                added = True
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise
    return added


def ensure(con) -> bool:
    """Give an older `people` table (built before kinds existed) its columns and fill them.
    True when it changed anything. The owner's table is created on first use."""
    if not _has(con, "people"):
        return False
    own_tx = not con.in_transaction
    if not _add_missing_columns(con):
        return False
    apply(con)
    if own_tx:
        con.commit()
    return True


def decide(owner_kind: str | None, owner_not_person: bool | None, org_p: float | None,
           org_model: str | None = None, threshold: float | None = None) -> tuple[str, str | None]:
    """The rule, on one entity's evidence -> (kind, who said it). `owner_kind`: his explicit
    word ('pessoa' | 'organizacao' | None); `owner_not_person`: tags.is_not_a_person (True: he
    said organisation or not a person, False: he gave some other role, None: no role);
    `org_p`/`org_model`: the person_org verdict that speaks for them, if any."""
    if threshold is None:
        from .orgs import THRESHOLD as threshold
    if owner_kind in KINDS:
        return owner_kind, OWNER
    if owner_not_person is True:
        return ORGANIZACAO, OWNER
    if owner_not_person is False:
        return PESSOA, OWNER
    if org_p is not None and org_p >= threshold:
        return ORGANIZACAO, org_model if (org_model or "").startswith("regra:") else "modelo"
    return PESSOA, None


def _scope(ids) -> tuple[str, tuple]:
    if ids is None:
        return "", ()
    return " AND pi.person_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(set(ids))),)


def _verdicts(con, table: str, columns: str, ids) -> dict[int, dict[bool, list[tuple]]]:
    """person -> {on a shared identity?: [rows]} for a table keyed by identity (`anchor` or
    `identity_id`): a verdict on an identity only this person holds is theirs; one on an
    identity another person holds too (a family landline) speaks for them only when they
    have none of their own."""
    key = "anchor" if table == "person_org" else "identity_id"
    where, args = _scope(ids)
    out: dict[int, dict[bool, list]] = defaultdict(lambda: defaultdict(list))
    for pid, shared, *rest in con.execute(
            f"SELECT pi.person_id, (SELECT COUNT(DISTINCT x.person_id) FROM person_identities x"
            f" WHERE x.identity_id = t.{key}) > 1, {columns} FROM {table} t"
            f" JOIN person_identities pi ON pi.identity_id = t.{key} WHERE 1{where}", args):
        out[pid][bool(shared)].append(tuple(rest))
    return out


def _theirs(by_shared: dict[bool, list]) -> list:
    return by_shared.get(False) or by_shared.get(True) or []


def decide_all(con, ids=None) -> dict[int, tuple[str, str | None]]:
    """person id -> (kind, who said it), by `decide`, for `ids` (default: everyone in
    `people`). Read-only: the same rule `apply` stores, for jobs that may run on verdicts
    newer than the column. The owner himself is always a person."""
    if not _has(con, "people"):
        return {}
    if ids is None:
        pids = [r[0] for r in con.execute("SELECT id FROM people")]
    else:
        pids = sorted(set(ids))
    if not pids or not _has(con, "person_identities"):
        return {pid: (PESSOA, None) for pid in pids}
    scope = None if ids is None else pids
    org = {}
    if _has(con, "person_org"):
        for pid, by in _verdicts(con, "person_org", "t.p, t.model", scope).items():
            org[pid] = max(_theirs(by), key=lambda r: r[0])
    said: dict[int, str] = {}
    if _has(con, "owner_kind"):
        for pid, by in _verdicts(con, "owner_kind", "t.kind, t.created_at", scope).items():
            said[pid] = max(_theirs(by), key=lambda r: r[1])[0]
    roles: dict[int, bool | None] = {}
    if _has(con, "profile_overrides"):
        from . import tags

        where, args = _scope(scope)
        for (pid,) in con.execute(
                "SELECT DISTINCT pi.person_id FROM profile_overrides o JOIN person_identities pi"
                f" ON pi.identity_id = o.anchor WHERE (o.roles IS NOT NULL OR o.relation IS NOT NULL){where}",
                args).fetchall():
            roles[pid] = tags.is_not_a_person(con, pid)
    me = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    out = {}
    for pid in pids:
        if pid in me:
            out[pid] = (PESSOA, None)
            continue
        p, model = org.get(pid, (None, None))
        out[pid] = decide(said.get(pid), roles.get(pid), p, model)
    return out


def organisations(con, ids=None) -> set[int]:
    """Of `ids` (default: everyone), who is not a person right now (decide_all): an
    organisation or another kind of entity (OUTRO)."""
    return {pid for pid, (kind, _) in decide_all(con, ids).items() if kind != PESSOA}


def apply(con, ids=None) -> dict[str, int]:
    """Store the decision in people.kind and people.kind_by, for `ids` or everyone. Does not
    commit: it lands with the caller's work. -> {kind: how many} among those decided."""
    if not _has(con, "people"):
        return {}
    _add_missing_columns(con)
    decided = decide_all(con, ids)
    if ids is None:
        con.execute(f"UPDATE people SET kind = '{PESSOA}', kind_by = NULL")
        rows = [(k, by, pid) for pid, (k, by) in decided.items() if (k, by) != (PESSOA, None)]
    else:
        rows = [(k, by, pid) for pid, (k, by) in decided.items()]
    con.executemany("UPDATE people SET kind = ?, kind_by = ? WHERE id = ?", rows)
    if _has(con, "person_gender"):
        # Organisations never carry a gender row; someone flipped back to `pessoa` gets refreshed.
        con.execute(f"DELETE FROM person_gender WHERE person_id IN (SELECT id FROM people WHERE kind != '{PESSOA}')")
        if ids is not None:
            restored = [pid for pid, (k, _) in decided.items() if k == PESSOA]
            if restored:
                from . import gender

                gender.refresh_people(con, restored)
    count: dict[str, int] = defaultdict(int)
    for kind, _ in decided.values():
        count[kind] += 1
    return dict(count)


# --- the owner's word -----------------------------------------------------------------------

def ensure_schema(con) -> None:
    from . import db

    db.ddl(con, SCHEMA)


def said(con, person_id: int) -> str | None:
    """The owner's explicit word on what this entity is ('pessoa' | 'organizacao'), or None."""
    if not _has(con, "owner_kind"):
        return None
    by = _verdicts(con, "owner_kind", "t.kind, t.created_at", [person_id]).get(person_id)
    return max(_theirs(by), key=lambda r: r[1])[0] if by else None


def set_said(con, person_id: int, anchor: int | None, kind: str | None) -> None:
    """Write the owner's word on the person's own anchor (an identity only they hold): 'pessoa',
    'organizacao', or None to take it back. Rows on the person's other own identities go, so
    his newest word is the only one. Does not commit."""
    if kind is not None and kind not in KINDS:
        raise ValueError(t("tipo inválido"))
    if kind is not None and anchor is None:
        raise ValueError(t("identidade ausente"))
    ensure_schema(con)
    own = [r[0] for r in con.execute(
        "SELECT pi.identity_id FROM person_identities pi WHERE pi.person_id = ? AND NOT EXISTS"
        " (SELECT 1 FROM person_identities o WHERE o.identity_id = pi.identity_id AND o.person_id != pi.person_id)",
        (person_id,))]
    con.execute("DELETE FROM owner_kind WHERE identity_id IN (SELECT value FROM json_each(?))", (json.dumps(own),))
    if kind is not None:
        con.execute("INSERT OR REPLACE INTO owner_kind(identity_id, kind, created_at) VALUES (?, ?, ?)",
                    (anchor, kind, int(time.time())))


def forget_contrary(con, person_id: int, kind: str) -> None:
    """The owner just said, through roles, that this is `kind`: an earlier explicit word saying
    the opposite goes (his newest word wins). If the contrary word sits on a shared identity,
    keep it untouched for the other holder and record `kind` on this person's own identity so it
    overrides via `_theirs`. Does not commit."""
    current = said(con, person_id)
    if current is None or current == kind:
        return
    set_said(con, person_id, None, None)
    still = said(con, person_id)
    if still is not None and still != kind:
        own = [r[0] for r in con.execute(
            "SELECT pi.identity_id FROM person_identities pi WHERE pi.person_id = ? AND NOT EXISTS"
            " (SELECT 1 FROM person_identities o WHERE o.identity_id = pi.identity_id AND o.person_id != pi.person_id)"
            " ORDER BY pi.identity_id LIMIT 1", (person_id,))]
        if own:
            set_said(con, person_id, own[0], kind)


# --- what the numbers mean ------------------------------------------------------------------

LAYERS = (
    ("conversou", N_("pessoas com quem você conversou"),
     N_("você escreveu e a pessoa escreveu de volta, por e-mail ou numa conversa individual")),
    ("so_voce", N_("você escreveu, sem resposta"),
     N_("você mandou mensagem e a pessoa nunca escreveu para você")),
    ("so_elas", N_("escreveram, sem resposta sua"),
     N_("a pessoa escreveu para você e você nunca respondeu")),
    ("so_grupos", N_("só em grupos com você"),
     N_("nenhuma mensagem só entre vocês; aparecem em grupos de conversa em que você está")),
    ("so_listas", N_("só em listas de e-mail com você"),
     N_("nenhuma mensagem só entre vocês; aparecem em listas ou conversas grandes de e-mail em que você está")),
    ("so_contatos", N_("só nos seus contatos"),
     N_("estão na agenda, no LinkedIn ou nas redes, sem nenhuma conversa nem grupo em comum")),
)
_WROTE = "(COALESCE({a}.n_out, 0) + COALESCE({a}.chat_out, 0))"          # the owner wrote to them
_GOT = "(COALESCE({a}.n_in_personal, 0) + COALESCE({a}.chat_in, 0))"     # they wrote to the owner
_GROUPS = "COALESCE({a}.n_groups, 0)"
_CARDS = "COALESCE({a}.n_cards, 0)"
_EMAILS = "COALESCE({a}.n_emails, 0)"


def layer_condition(key: str, alias: str = "p") -> str:
    """SQL condition for one layer (LAYERS) over `people` aliased `alias` (people only is a
    separate condition: PERSON_ONLY)."""
    wrote, got, groups, cards, emails = (x.format(a=alias) for x in (_WROTE, _GOT, _GROUPS, _CARDS, _EMAILS))
    return {
        "conversou": f"{wrote} > 0 AND {got} > 0",
        "so_voce": f"{wrote} > 0 AND {got} = 0",
        "so_elas": f"{wrote} = 0 AND {got} > 0",
        "so_grupos": f"{wrote} = 0 AND {got} = 0 AND {groups} > 0",
        "so_listas": f"{wrote} = 0 AND {got} = 0 AND {groups} = 0 AND {cards} = 0 AND {emails} > 0",
        "so_contatos": f"{wrote} = 0 AND {got} = 0 AND {groups} = 0 AND ({cards} > 0 OR {emails} = 0)",
    }[key]


LAYERS_SQL = (f"SELECT SUM({PERSON_ONLY}), "
              + ", ".join(f"SUM({PERSON_ONLY} AND {layer_condition(key)})" for key, *_ in LAYERS)
              + f", SUM(p.kind != '{PESSOA}') FROM people p WHERE p.is_me = 0")


def layers(con) -> dict:
    """The people as layers that add up, plus organisations and mailing lists apart, by
    aggregate SQL alone: {"pessoas", "conversou", "so_voce", "so_elas", "so_grupos",
    "so_listas", "so_contatos", "empresas", "listas"}."""
    out = {"pessoas": 0, **{key: 0 for key, *_ in LAYERS}, "empresas": 0, "listas": 0}
    if not _has(con, "people"):
        return out
    ensure(con)
    row = con.execute(LAYERS_SQL).fetchone()
    for key, value in zip(("pessoas", *(k for k, *_ in LAYERS), "empresas"), row):
        out[key] = value or 0
    if _has(con, "email_lists"):
        out["listas"] = con.execute("SELECT COUNT(*) FROM email_lists").fetchone()[0]
    return out


def summary(con) -> str:
    """One line for the command line: numbers only."""
    n = layers(con)
    parts = "; ".join(f"{i18n.fmt_num(n[key])} {t(label)}" for key, label, _ in LAYERS)
    return t("Pessoas: {people} ({parts}). À parte: {orgs} empresas e serviços, {lists} listas de e-mail.",
             people=i18n.fmt_num(n["pessoas"]), parts=parts,
             orgs=i18n.fmt_num(n["empresas"]), lists=i18n.fmt_num(n["listas"]))
