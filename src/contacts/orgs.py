"""Tell companies from people by reading a few of their messages.

Message counts cannot do this, but the text makes it obvious: a bank notice,
a shop's order update or a support desk reads nothing like a person. A local
model reads a handful of the contact's own messages and answers one yes/no
question; contacts judged to be organisations leave the ranking of people. What an entity
is, in the end, is decided in one place (kinds.py), where the owner's word wins.
"""

from __future__ import annotations

from collections import defaultdict
import re
import contextlib
import time

from . import classify, db, i18n, markers, settings, tags
from .i18n import t
from .evaluate import noul

MODEL = "gemma4:26b-a4b-it-q8_0"  # 11 of 16 right on a small hand-labelled set, against 7 for qwen3.6:35b
QUESTION = (
    "O CONTATO é uma empresa, banco, loja, instituição, serviço de atendimento ou sistema automático, "
    "e não uma pessoa física escrevendo pessoalmente a EU?"
)
THRESHOLD = 0.6
SCHEMA = """
CREATE TABLE IF NOT EXISTS person_org (
    anchor INTEGER PRIMARY KEY,   -- smallest identity id of the person when judged
    p REAL NOT NULL,              -- probability that this is an organisation, not a person
    model TEXT NOT NULL,
    created_at INTEGER
);
"""


def state_for(con, person_id: int, n: int = 6) -> str:
    name = con.execute("SELECT name FROM people WHERE id = ?", (person_id,)).fetchone()[0]
    domains = [r[0] for r in con.execute(
        "SELECT DISTINCT substr(i.value, instr(i.value, '@') + 1) FROM person_identities pi"
        " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email' WHERE pi.person_id = ? LIMIT 4",
        (person_id,),
    )]
    theirs = [text[:400] for _, text in classify.snippets(con, person_id) if markers.by_contact(text)]
    if len(theirs) > n:
        step = len(theirs) / n
        theirs = [theirs[int(i * step)] for i in range(n)]
    return (f"Nome do contato: {name or '(sem nome)'}\n"
            + (f"Domínios de e-mail do contato: {', '.join(domains)}\n" if domains else "")
            + "MENSAGENS ESCRITAS PELO CONTATO:\n" + "\n".join(theirs))


# Everyone a campaign can pick: the closeness ranking, plus the contacts it counts as known
# (address book, LinkedIn, Signal, Telegram) that exchanged anything with the owner, since a
# campaign can match them by theme. A contact with no exchange at all has no theme to match.
POPULATION_SQL = """
SELECT p.id, (SELECT MIN(identity_id) FROM person_identities WHERE person_id = p.id)
FROM people p LEFT JOIN closeness c ON c.person_id = p.id
WHERE p.is_me = 0 AND (c.person_id IS NOT NULL OR (
      (p.in_agenda = 1 OR EXISTS (
          SELECT 1 FROM person_identities pi JOIN identities i ON i.id = pi.identity_id
          WHERE pi.person_id = p.id AND i.kind IN ('linkedin', 'signal', 'telegram')))
      AND COALESCE(p.n_in_personal, 0) + COALESCE(p.n_out, 0) + p.chat_in + p.chat_out + p.n_groups > 0))
ORDER BY MAX(COALESCE(c.today, 0), COALESCE(c.peak, 0) * 0.6) DESC LIMIT ?
"""
# A person counts as judged when any of their identities was the anchor of a verdict:
# a merge changes the smallest identity id, not the answer.
JUDGED_SQL = "SELECT DISTINCT pi.person_id FROM person_org g JOIN person_identities pi ON pi.identity_id = g.anchor"


# A business word in a name ("Salão", "Ltda", "Store") and a desk address's local part
# (contato@, sales@), in the archive's languages (lexicon "org.business", "org.desk_local").
BUSINESS_WORDS = r"\b({org.business})\b"
GENERIC_LOCAL = r"^({org.desk_local})\b"
RULE_P = 0.9
# "Acme via SignService" <ajuda@signservice.example>: a service sending on someone's behalf. The
# address is the service's, whoever is named before "via"; the name after "via" is the domain's.
RELAYED_NAME = re.compile(r"^.+?\s+via\s+(\S+)\s*$", re.I)


def relay_address(name: str | None, domains: list[str]) -> bool:
    """A sender name "X via Service" on an address of that service's own domain."""
    m = RELAYED_NAME.match((name or "").strip())
    if not m:
        return False
    service = "".join(ch for ch in _plain(m.group(1)) if ch.isalnum())
    return len(service) >= 3 and any(
        service in {"".join(ch for ch in _plain(label) if ch.isalnum()) for label in d.split(".")[:-1]}
        for d in domains)


def _extra(key: str) -> re.Pattern | None:
    """The user's own words for a rule (settings `org_name_words`, `org_desk_addresses`)."""
    words = [re.escape(w) for w in settings.get(key)]
    return re.compile(r"\b(" + "|".join(words) + r")\b", re.I) if words else None


def _builtin(template: str) -> re.Pattern:
    from . import lexicon

    return lexicon.compile(template, lexicon.langs("archive"), re.I)


def business_test():
    """`business_name` for a loop over many names: the languages and the user's words are read once."""
    builtin, extra = _builtin(BUSINESS_WORDS), _extra("org_name_words")
    return lambda name: bool(builtin.search(name or "") or (extra and extra.search(name or "")))


def business_name(name: str | None) -> bool:
    """A business word in the name: the built-in list plus the user's `org_name_words`."""
    return business_test()(name)


def desk_test():
    """`desk_address` for a loop over many addresses (see `business_test`)."""
    builtin, extra = _builtin(GENERIC_LOCAL), _extra("org_desk_addresses")
    return lambda local: bool(builtin.search(local or "") or (extra and extra.match(local or "")))


def desk_address(local: str | None) -> bool:
    """A desk address (contato@, vendas@...): the built-in list plus `org_desk_addresses`."""
    return desk_test()(local)


# A name that is a web address ("Exemplo.com.br", "www.loja.example"): a shop or a site.
# "ana.souza" is not one (no top-level domain); an e-mail address used as a name is the person's.
_TLD = (r"(?:com|net|org|gov|edu|io|co|me|app|dev|biz|info|tv|ai|br|pt|es|it|uk|de|fr|us|ar|mx|cl|ca|au|eu"
        r"|nl|ch|il|jp|example)")
DOMAIN_NAME = re.compile(rf"^\s*(?:www\.)?[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.{_TLD}\s*$", re.I)
# What a brand adds to its domain's own name ("Exemplo Brasil" on exemplo.com.br).
_BRAND_EXTRA = {"www", "com", "net", "org", "br", "brasil", "brazil"}


def domain_name(name: str | None) -> bool:
    """The whole name is a web address."""
    return bool(name) and "@" not in name and bool(DOMAIN_NAME.match(name))


def brand_name(name: str | None, emails: list[str], per_domain: dict[str, int], is_program) -> bool:
    """The name is just the brand of the domain its addresses are on ("Exemplo" writing from
    pedidos@exemplo.com.br), and the domain is a company's: not free mail, and several
    addresses on it in the base, or this one a desk or program address. A person's own
    domain ("ana@anasouza.example", "Ana") holds one address: still a person."""
    from .dossier import _free_mail
    from .identity import norm_name

    words = norm_name(name or "").split()
    if not words or not emails:
        return False
    labels: set[str] = set()
    for email in emails:
        domain = email.partition("@")[2]
        if not domain or _free_mail(domain):
            return False
        if per_domain.get(domain, 0) < 2 and not is_program(email):
            return False
        labels.update(domain.split(".")[:-1])
    return (all(w in labels or w in _BRAND_EXTRA for w in words)
            and any(w in labels and len(w) >= 3 for w in words))


def org_like_test():
    """A test for names (see `business_test`): a business word in it, or the whole name is a web
    address. Not a person's name."""
    business = business_test()
    return lambda name: business(name) or domain_name(name)


def _owner_decided(con) -> set[int]:
    """People whose kind or roles the owner already stated (profile_overrides or owner_kind)."""
    said: set[int] = set()
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'profile_overrides'").fetchone():
        said |= {r[0] for r in con.execute(
            "SELECT DISTINCT pi.person_id FROM profile_overrides o JOIN person_identities pi ON pi.identity_id = o.anchor"
            " WHERE o.roles IS NOT NULL OR o.relation IS NOT NULL")}
    if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'owner_kind'").fetchone():   # "é uma pessoa/empresa"
        said |= {r[0] for r in con.execute(
            "SELECT DISTINCT pi.person_id FROM owner_kind o JOIN person_identities pi ON pi.identity_id = o.identity_id")}
    return said


def name_rules(con) -> int:
    """Organisations you can tell by name, no model needed: a business word in the name
    ("Salão Exemplo", "Clínica Exemplo", "Empresa Exemplo Ltda"), a name that is a web
    address ("Exemplo.com.br") or just its domain's brand ("Exemplo" on pedidos@exemplo.com.br), or a desk address
    (contato@, reservas@...). Written to person_org (model 'regra:nome' / 'regra:e-mail')
    on each entity's own exclusive anchor (tags.own_anchor) for entities nobody judged yet;
    the owner's word still wins over it (tags.effective_roles, profile_overrides, owner_kind).
    Stale rule rows are cleared when settings change or when `org_name_rules` is switched off."""
    db.ddl(con, SCHEMA)
    con.execute("DELETE FROM person_org WHERE model IN ('regra:nome', 'regra:e-mail')")
    if not settings.get("org_name_rules"):
        con.commit()
        return 0
    judged = {r[0] for r in con.execute(JUDGED_SQL)}
    said = _owner_decided(con)
    own = dict(con.execute(tags.OWN_ANCHORS_SQL))
    emails_by: dict[int, list[str]] = defaultdict(list)
    kinds_by: dict[int, set[str]] = defaultdict(set)
    for pid, kind, value in con.execute(
        "SELECT pi.person_id, i.kind, i.value FROM person_identities pi"
        " JOIN identities i ON i.id = pi.identity_id"
        " JOIN people p ON p.id = pi.person_id WHERE p.is_me = 0"
    ):
        kinds_by[pid].add(kind)
        if kind == "email" and value:
            emails_by[pid].append(value)
    from .identity import machine_test

    is_business, is_desk, machine = business_test(), desk_test(), machine_test()

    def is_program(email: str) -> bool:
        return is_desk(email.partition("@")[0]) or machine(email)

    per_domain: dict[str, int] = defaultdict(int)   # addresses on each domain, in the whole base
    for (value,) in con.execute("SELECT value FROM identities WHERE kind = 'email'"):
        per_domain[value.partition("@")[2]] += 1
    p_cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    name_expr = "COALESCE(name_auto, name)" if "name_auto" in p_cols else "name"
    rows, now = [], int(time.time())
    for pid, name in con.execute(f"SELECT id, {name_expr} FROM people WHERE is_me = 0"):
        anchor = own.get(pid)
        if pid in judged or pid in said or anchor is None:
            continue
        emails = emails_by.get(pid, [])
        locals_ = [e.split("@")[0] for e in emails]
        kinds = kinds_by.get(pid, set())
        by_name = (is_business(name) or domain_name(name)
                   or (kinds <= {"email"} and brand_name(name, emails, per_domain, is_program)))
        by_desk = bool(locals_) and kinds <= {"email"} and (
            all(is_desk(l) for l in locals_) or relay_address(name, [e.split("@")[-1] for e in emails]))
        if by_name or by_desk:
            rows.append((anchor, RULE_P, "regra:nome" if by_name else "regra:e-mail", now))
    con.executemany("INSERT OR REPLACE INTO person_org(anchor, p, model, created_at) VALUES (?, ?, ?, ?)", rows)
    con.commit()
    return len(rows)


def _plain(text: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()


def person_name_guard(con, min_count: int | None = None) -> int:
    """"Carlos Exemplo" is a person even if all his mail is about work: the model reads a
    work-only correspondence as an organisation. A first name that many people in the base
    carry, a surname after it, and no business word in the name -> a person (p 0.2), whatever
    the model or the desk-address rule said. Names with a business word ("Carlos Exemplo
    Advogados") stay organisations. Returns how many verdicts changed. Settings:
    `person_name_guard` (off: removes stale guard rows and changes nothing else) and
    `person_name_guard_min` (how many people make a first name common, when `min_count` is
    not given)."""
    if not settings.get("person_name_guard"):
        if con is not None and con.execute("SELECT 1 FROM sqlite_master WHERE name = 'person_org'").fetchone():
            con.execute("DELETE FROM person_org WHERE model = 'regra:nome de pessoa'")
            con.commit()
        return 0
    if min_count is None:
        min_count = settings.get("person_name_guard_min")
    p_cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    p_name_expr = "COALESCE(p.name_auto, p.name)" if "name_auto" in p_cols else "p.name"
    bare_name_expr = "COALESCE(name_auto, name)" if "name_auto" in p_cols else "name"
    firsts: dict[str, int] = {}
    for (name,) in con.execute(f"SELECT {bare_name_expr} FROM people WHERE {bare_name_expr} != ''"):
        toks = _plain(name).split()
        if toks:
            firsts[toks[0]] = firsts.get(toks[0], 0) + 1
    common = {w for w, n in firsts.items() if n >= min_count and len(w) >= 3}
    is_business = business_test()
    stale = []
    for anchor, name in con.execute(
            f"SELECT g.anchor, {p_name_expr} FROM person_org g LEFT JOIN person_identities pi ON pi.identity_id = g.anchor"
            " LEFT JOIN people p ON p.id = pi.person_id WHERE g.model = 'regra:nome de pessoa'"):
        toks = _plain(name).split()
        if not (len(toks) >= 2 and toks[0] in common and not is_business(name)):
            stale.append((anchor,))
    if stale:
        con.executemany("DELETE FROM person_org WHERE anchor = ?", stale)
    changed = []
    for anchor, name, p in con.execute(
            f"SELECT g.anchor, {p_name_expr}, g.p FROM person_org g JOIN person_identities pi ON pi.identity_id = g.anchor"
            " JOIN people p ON p.id = pi.person_id WHERE g.p >= ?", (THRESHOLD,)):
        toks = _plain(name).split()
        if len(toks) >= 2 and toks[0] in common and not is_business(name):
            changed.append((0.2, "regra:nome de pessoa", anchor))
    con.executemany("UPDATE person_org SET p = ?, model = ? WHERE anchor = ?", changed)
    con.commit()
    return len(changed)


def find_orgs(limit: int | None = 800, model: str = MODEL) -> None:
    """Judge the top `limit` of the ranking not judged yet; None = everyone a campaign can pick."""
    con = db.connect()
    db.ddl(con, SCHEMA)
    if not settings.get("person_name_guard"):
        person_name_guard(con)
    by_rule = name_rules(con)
    print(t("Empresas pelo nome ou pelo e-mail (sem modelo): {n}.", n=i18n.fmt_num(by_rule)), flush=True)
    people = con.execute(POPULATION_SQL, (-1 if limit is None else limit,)).fetchall()
    judged = {r[0] for r in con.execute(JUDGED_SQL)}
    said = _owner_decided(con)
    own = dict(con.execute(tags.OWN_ANCHORS_SQL))
    todo = [(pid, own.get(pid)) for pid, _ in people if pid not in judged and pid not in said and own.get(pid) is not None]
    if limit is not None:
        print(t("{todo} contatos a examinar (de {total} no topo do ranking).",
                todo=i18n.fmt_num(len(todo)), total=i18n.fmt_num(len(people))), flush=True)
    else:
        print(t("{todo} contatos a examinar (de {total} que uma campanha pode escolher).",
                todo=i18n.fmt_num(len(todo)), total=i18n.fmt_num(len(people))), flush=True)
    started = time.monotonic()
    from . import ollama

    with (ollama.logged_step("orgs", con) if todo else contextlib.nullcontext()):
        for done, (person_id, anchor) in enumerate(todo, start=1):
            try:
                p = noul(model, state_for(con, person_id), QUESTION, 24576)
            except Exception:
                continue
            con.execute("INSERT OR REPLACE INTO person_org VALUES (?, ?, ?, ?)", (anchor, p, model, int(time.time())))
            con.commit()
            if done % 100 == 0:
                rate = (time.monotonic() - started) / done
                print("  " + t("{done} feitos, {rate}s cada, faltam ~{mins} min",
                               done=i18n.fmt_num(done), rate=f"{rate:.1f}",
                               mins=f"{(len(todo) - done) * rate / 60:.0f}"), flush=True)
    n_org = con.execute("SELECT COUNT(*) FROM person_org WHERE p >= ?", (THRESHOLD,)).fetchone()[0]
    n_doubt = con.execute("SELECT COUNT(*) FROM person_org WHERE p >= 0.3 AND p < ?", (THRESHOLD,)).fetchone()[0]
    total = con.execute("SELECT COUNT(*) FROM person_org").fetchone()[0]
    print(t("Examinados: {total}. Organizações: {orgs}. Em dúvida: {doubt}.",
            total=i18n.fmt_num(total), orgs=i18n.fmt_num(n_org), doubt=i18n.fmt_num(n_doubt)))
    print(t("Nomes de pessoa que tinham sido lidos como empresa, devolvidos a pessoa: {n}.",
            n=i18n.fmt_num(person_name_guard(con))))
    from . import closeness

    if not closeness.is_current(con):   # nobody became an organisation, nor stopped being one
        closeness.build(con)
    db.set_meta(con, "orgs_built_at", int(time.time()))
    con.commit()
    con.close()
