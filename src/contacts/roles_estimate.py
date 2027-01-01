"""Roles for everyone, in layers, without asking the local model about each person.

The local model (tags.py) reads a person's whole correspondence and takes many seconds a
person, so it only ever sees the few hundred most present. The rest get an estimate:

1. Rules, instant, for everyone (address-book, LinkedIn and Facebook-only cards too).
   Few and explicit, each with a probability and a reason the screens show:
   a LinkedIn connection never talked to is an acquaintance; someone writing from the
   domain of a company the owner worked at, in the years he was there, was a colleague
   ("colega": worked with him; whether they worked for him, "equipe", is not in the domain);
   someone in a group chat named like a family's who shares one of the owner's surnames
   is probably family (the surname alone is weak, and stays a doubt).
2. A fast classifier, per role, for everyone with a conversation (a closeness row): a
   logistic regression on what they talk about (the topics vector, reduced) and on how
   they talk (channels, years, closeness, shared groups, address book, LinkedIn, surname,
   employer overlap). It learns from the owner's own answers (strongest, weighted more)
   and from the local model's confident tags of its newest run (yes from 0.6, no up to
   0.15; the middle is left out). An owner's answer replaces the model's for that person.
   Its p is calibrated (Platt scaling on out-of-fold predictions). A role whose classifier
   ranks poorly (cross-validated average precision below MIN_AP) only raises doubts: its p
   is capped under the bar to show, so it feeds the review queue, never a "provável".
3. Who still needs the local model: the people with enough conversation, no word from
   the owner and no model run, whose estimate is in doubt for a role that matters
   (`needs_llm`, used by `contacts tag --uncertain N`).

Everything goes to `role_estimates`, rebuilt on every run (recomputable). The shared
rule `tags.effective_roles` uses an estimate only when the owner said nothing and the
model never ran, and only from p >= 0.7; the screens show it as "provável", and the
campaigns never take it as permission (only a past romance estimate keeps someone out).
Console output: aggregate numbers only.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections import defaultdict
from datetime import date, datetime, timezone

import numpy as np

from . import db, i18n, kinds, lexicon, mailfacts, settings, tags
from .evaluate import EVIDENCE_QUESTIONS
from .identity import norm_name

VERSION = "1"
TRAINED = ("familia", "amigo", "romance", "socio", "equipe", "colega", "negocios", "academico", "prestador")
# Roles added after the owner had answered people: until then colleagues went under "equipe" and
# business contacts (a buyer, a partner) under "prestador", so his answer naming the older role
# says nothing either way about the newer one (no label), instead of a "no".
FILED_UNDER = {"colega": "equipe", "negocios": "prestador"}
MODEL_TAGS = tuple(EVIDENCE_QUESTIONS)       # the roles the local model answers
MODEL_YES, MODEL_NO = 0.6, 0.15              # its tags used as labels; the middle is left out
OWNER_WEIGHT = 5.0                           # an owner's answer counts this many model labels
MIN_LABELS = 5                               # per class: fewer positives or negatives, no classifier
SVD_DIMS = 64
C = 0.1                                      # L2 strength: few labels, many features
FOLDS = 5
RECENT_DAYS = 730                            # an estimated role is "hoje" with contact this recent
CHANNELS = ("email", "whatsapp", "signal", "telegram", "facebook", "linkedin", "twitter")

# Rule probabilities.
P_LINKEDIN_ONLY = 0.7      # a LinkedIn connection never talked to: an acquaintance, professional
P_COLLEAGUE = 0.7          # wrote from a past employer's domain during the owner's years there: a colleague
                           # ("colega"; his own staff, "equipe", is for him or the model to say)
MIN_AP = 0.5               # a role whose classifier ranks worse than this (CV average precision) gives
                           # doubts only: its p is capped below ESTIMATE_SHOW, never shown as "provável"
P_FAMILY_GROUP_SURNAME = 0.8
P_FAMILY_GROUP = 0.5       # in-laws and cousins carry other surnames: a doubt, not a verdict
P_SURNAME = 0.4            # a shared surname alone: a doubt

SCHEMA = """
CREATE TABLE IF NOT EXISTS role_estimates (
    uid TEXT NOT NULL,
    tag TEXT NOT NULL,
    p REAL NOT NULL,
    "when" TEXT NOT NULL,          -- hoje | passado | sempre
    source TEXT NOT NULL,          -- regra | classificador
    reason TEXT,                   -- Portuguese, shown to the owner
    model_version TEXT,
    created_at INTEGER,
    PRIMARY KEY (uid, tag, source)
);
CREATE INDEX IF NOT EXISTS idx_role_estimates_tag ON role_estimates(tag, p);
CREATE TABLE IF NOT EXISTS role_estimate_reasons (
    uid TEXT NOT NULL,
    tag TEXT NOT NULL,
    source TEXT NOT NULL,
    reason_code TEXT NOT NULL,     -- JSON structured reason {"code": ..., ...}
    PRIMARY KEY (uid, tag, source)
);
"""

# A group chat's title saying it is a family's (accent-free), in the archive's languages (lexicon;
# relations.py also reads a couple's or a home's title).
FAMILY_TITLE = r"\b({group.family_title})"
# A university's mail domain: .edu/.ac, "univ"/"uni..." and the starts the user adds (setting
# `academic_domains`, e.g. "minhafacul." for minhafacul.br), read live on every use.
def academic_pattern() -> re.Pattern:
    return re.compile(r"(^|\.)(edu|ac)(\.|$)|univ|^uni"
                      + "".join(f"|^{re.escape(start)}" for start in settings.get("academic_domains")))


def __getattr__(name: str):
    if name == "ACADEMIC":
        return academic_pattern()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
SUFFIXES = {"com", "br", "org", "net", "edu", "gov", "co", "uk", "it", "de", "fr", "es", "io", "pt", "ar", "us",
            "info", "biz", "mx", "ca", "au", "jp", "ch", "nl", "be", "eu", "int", "mil", "ac", "me", "tv", "ind"}
COMPANY_NOISE = {
    "s", "a", "sa", "ltda", "me", "eireli", "inc", "llc", "ltd", "plc", "gmbh", "ag", "corp",
    "corporation", "company", "co", "the", "group", "grupo", "gruppo", "do", "da", "de", "dos", "das", "e",
    "di", "del", "della", "dello", "degli", "dei", "delle", "el", "la", "los", "las", "y",
    "srl", "srls", "spa", "snc", "sas", "onlus", "sl", "slu", "sau",
    "brasil", "brazil", "italia", "italy", "espana", "spain",
    "holding", "holdings", "international", "internacional", "internazionale",
}
GENERIC_WORDS = {
    "banco", "universidade", "instituto", "escola", "faculdade", "fundacao", "consultoria",
    "tecnologia", "software", "sistemas", "servicos", "solucoes", "global", "digital", "grupo",
    "associacao", "centro", "agencia", "editora", "industria", "comercio", "university", "institute",
    "bank", "school", "college", "foundation", "consulting", "systems", "solutions", "services",
    "ministerio", "secretaria", "prefeitura", "governo", "hospital", "clinica",
    "banca", "universita", "istituto", "scuola", "fondazione", "consulenza", "servizi", "soluzioni",
    "gruppo", "associazione", "agenzia", "editore", "azienda", "impresa", "societa", "ospedale",
    "studio", "comune", "regione", "ministero",
    "universidad", "escuela", "colegio", "fundacion", "asesoria", "servicios", "soluciones",
    "asociacion", "editorial", "empresa", "sociedad", "gobierno", "ayuntamiento", "estudio",
}
# Dotted legal suffixes (Italian S.r.l./S.p.A./S.n.c./S.a.s., Spanish S.L./S.A. de C.V./S. de R.L.)
# removed before norm_name splits on dots, so their single-letter fragments do not stay as tokens.
_ORG_DOTTED = re.compile(
    r"\b(?:s\.a\.\s*de\s*c\.v|s\.\s*de\s*r\.l|s\.r\.l\.s?|s\.p\.a|s\.n\.c|s\.a\.s|s\.l\.u?|s\.a\.u?)\.?(?=\W|$)",
    re.I,
)

# Why the classifier leans one way, per group of features (the reason shown with an estimate).
FEATURE_PT = {
    "temas": i18n.N_("os assuntos das conversas"), "email": i18n.N_("os e-mails"),
    "whatsapp": i18n.N_("o WhatsApp"), "signal": i18n.N_("o Signal"),
    "telegram": i18n.N_("o Telegram"), "facebook": i18n.N_("o Facebook"),
    "linkedin": i18n.N_("o LinkedIn"), "twitter": i18n.N_("o Twitter"),
    "calls": i18n.N_("as ligações"), "out_share": i18n.N_("quem escreve mais"),
    "years": i18n.N_("os anos de contato"), "since_first": i18n.N_("há quanto tempo se conhecem"),
    "since_last": i18n.N_("o último contato"), "today": i18n.N_("a proximidade hoje"),
    "peak": i18n.N_("a proximidade no auge"), "days": i18n.N_("os dias de conversa"),
    "groups": i18n.N_("os grupos em comum"), "in_agenda": i18n.N_("estar na sua agenda"),
    "has_linkedin": i18n.N_("o LinkedIn"), "has_facebook": i18n.N_("o Facebook"),
    "has_twitter": i18n.N_("o Twitter"), "has_phone": i18n.N_("ter telefone"),
    "has_email": i18n.N_("ter e-mail"), "same_surname": i18n.N_("o sobrenome igual ao seu"),
    "family_group": i18n.N_("um grupo de família"), "org_overlap": i18n.N_("a empresa em comum"),
    "is_org": i18n.N_("parecer empresa"), "has_vector": i18n.N_("os assuntos das conversas"),
    "units": i18n.N_("o volume de conversa com assunto"),
}
_CANON_FEATURE = {
    "has_vector": "temas",
    "has_linkedin": "linkedin",
    "has_facebook": "facebook",
    "has_twitter": "twitter",
}
_FEATURE_BY_PT = {pt: _CANON_FEATURE.get(key, key) for key, pt in FEATURE_PT.items()}
_ROLE_BY_PT = {pt: key for key, pt in tags.ROLE_LABEL.items()}
_HOW_CODE = {"seu endereço": "address", "seu LinkedIn": "linkedin"}
_HOW_LABEL = {"address": i18n.N_("seu endereço"), "linkedin": i18n.N_("seu LinkedIn")}
_RULE_TEXT = {
    "grupo_familia_sobrenome": i18n.N_("num grupo de família e com o seu sobrenome"),
    "grupo_familia": i18n.N_("num grupo de conversa com nome de família"),
    "mesmo_sobrenome": i18n.N_("tem o seu sobrenome (só isso é pouco)"),
    "linkedin_sem_conversa": i18n.N_("conexão no LinkedIn, sem nenhuma conversa (profissional)"),
}
_RULE_BY_PT = {pt: code for code, pt in _RULE_TEXT.items()}
_LEGACY_COLLEAGUE_RE = re.compile(
    r"^colega: e-mail na empresa onde você trabalhou \((\d{4})–(\d{4}), (seu endereço|seu LinkedIn)\)$"
)
_LEGACY_CLASSIFIER_RE = re.compile(r"^parecido com quem já é (.+?) para você(?:, por (.+))?$")
STRUCT = ("email", "whatsapp", "signal", "telegram", "facebook", "linkedin", "twitter", "calls", "out_share",
          "years", "since_first", "since_last", "today", "peak", "days", "groups", "in_agenda", "has_linkedin",
          "has_facebook", "has_twitter", "has_phone", "has_email", "same_surname", "family_group", "org_overlap",
          "is_org", "has_vector", "units")


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def ensure_schema(con) -> None:
    con.executescript(SCHEMA)


def _year(ts) -> int | None:
    return datetime.fromtimestamp(ts, timezone.utc).year if ts else None


# --- layer 1: rules ------------------------------------------------------------------------

def domain_key(domain: str) -> str:
    """The name part of a mail domain: 'mail.acme.com.br' -> 'acme'."""
    parts = [p for p in domain.lower().split(".") if p]
    while len(parts) > 1 and parts[-1] in SUFFIXES:
        parts.pop()
    return parts[-1] if parts else ""


def org_tokens(name: str) -> list[str]:
    """Meaningful tokens of an organisation name, dropping dotted legal suffixes and COMPANY_NOISE."""
    cleaned = _ORG_DOTTED.sub(" ", name or "")
    return [w for w in norm_name(cleaned).split() if w not in COMPANY_NOISE]


def company_keys(name: str) -> set[str]:
    """A company name reduced to compare with a domain: 'Acme Tecnologia S.A.' -> {'acmetecnologia',
    'acme'} (the first word too, unless it is a generic one like 'banco' or 'instituto')."""
    words = org_tokens(name)
    keys = {"".join(words)} if words else set()
    if len(words) > 1 and len(words[0]) >= 4 and words[0] not in GENERIC_WORDS:
        keys.add(words[0])
    return {k for k in keys if len(k) >= 3}


def owner_surnames(con) -> set[str]:
    from .classify import _owner_surnames

    try:
        own = {norm_name(s) for s in _owner_surnames(con) if norm_name(s)}
    except Exception:   # no mailbox indexed yet
        own = set()
    return own | {norm_name(s) for s in settings.get("family_surnames") if norm_name(s)}


def owner_workplaces(con, positions=None, now_year: int | None = None) -> dict[str, tuple[int, int, str]]:
    """Mail domains of places the owner worked -> (first year, last year, how it is known).
    From his own addresses at a company domain (the years he wrote from them), and from the
    jobs in his LinkedIn export whose company name is a domain seen in the archive. Webmail
    and academic domains are left out (a university is not a team)."""
    from .dossier import FREE_MAIL

    now_year = now_year or date.today().year
    out: dict[str, tuple[int, int, str]] = {}

    academic = academic_pattern()

    def keep(domain, first, last, how):
        if not domain or domain in FREE_MAIL or academic.search(domain) or first is None:
            return
        last = last or now_year
        if domain in out:
            first, last = min(first, out[domain][0]), max(last, out[domain][1])
        out[domain] = (first, last, how)

    if all(_has(con, t) for t in ("me", "addresses", "message_addresses", "messages")):
        for domain, first, last in con.execute(
                "SELECT ad.domain, MIN(m.ts), MAX(m.ts) FROM me JOIN addresses ad ON ad.email = me.email"
                " JOIN message_addresses a ON a.address_id = ad.id AND a.role = 'from'"
                f" JOIN {mailfacts.lines(con)} m ON m.id = a.message_id WHERE me.confirmed = 1 AND m.ts > 0 GROUP BY ad.domain"):
            keep(domain, _year(first), _year(last), "seu endereço")
    if positions is None:
        from . import owner

        positions = owner.positions()
    wanted = defaultdict(list)
    for company, first, last in positions:
        for key in company_keys(company):
            wanted[key].append((first, last))
    if wanted:
        domains = {r[0] for r in con.execute(
            "SELECT DISTINCT substr(value, instr(value, '@') + 1) FROM identities WHERE kind = 'email'")}
        for domain in domains:
            for first, last in wanted.get(domain_key(domain), ()):
                keep(domain, first, last, "seu LinkedIn")
    return out


def _person_names(con) -> dict[int, str]:
    return {pid: name or "" for pid, name in con.execute("SELECT id, name FROM people WHERE is_me = 0")}


def surname_people(con, surnames: set[str]) -> set[int]:
    """People whose last name (on the person, or the family name on a card) is one of the owner's."""
    if not surnames:
        return set()
    def has_one(names: str) -> bool:     # "ana pradella lusvarghi", "joao di tamburini": any of them, any place
        return any(f" {s} " in f" {names} " for s in surnames)

    out = {pid for pid, name in _person_names(con).items()
           if len(words := norm_name(name).split()) >= 2 and has_one(" ".join(words[1:]))}
    if _has(con, "person_cards") and _has(con, "cards"):
        for pid, family in con.execute("SELECT pc.person_id, k.family FROM person_cards pc"
                                       " JOIN cards k ON k.id = pc.card_id WHERE k.family IS NOT NULL"):
            if has_one(norm_name(family)):
                out.add(pid)
    return out


def family_group_people(con, surnames: set[str]) -> set[int]:
    """People in a group chat whose title looks like a family's (a family word, or one of the
    owner's surnames in it)."""
    if not (_has(con, "chat_threads") and _has(con, "chat_members")):
        return set()
    family_title = lexicon.compile(FAMILY_TITLE, lexicon.langs("archive"), re.I)
    groups = [tid for tid, title in con.execute("SELECT id, title FROM chat_threads WHERE is_group = 1")
              if title and (family_title.search(norm_name(title))
                            or set(norm_name(title).split()) & surnames)]
    if not groups:
        return set()
    return {pid for (pid,) in con.execute(
        "SELECT DISTINCT pi.person_id FROM chat_members cm JOIN person_identities pi ON pi.identity_id = cm.identity_id"
        " WHERE cm.thread_id IN (SELECT value FROM json_each(?))", (json.dumps(groups),))}


def colleagues(con, workplaces: dict, now: int) -> dict[int, tuple[str, str, str]]:
    """person -> (when, reason, domain): wrote with the owner from one of his workplaces'
    domains in the years he was there (an address the owner wrote to; machines left out)."""
    if not workplaces or not all(_has(con, t) for t in ("addresses", "address_stats")):
        return {}
    now_year = datetime.fromtimestamp(now, timezone.utc).year
    out: dict[int, tuple[str, str, str]] = {}
    for pid, domain, first, last in con.execute(
            "SELECT pi.person_id, ad.domain, s.first_ts, s.last_ts FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email'"
            " JOIN addresses ad ON ad.email = i.value JOIN address_stats s ON s.address_id = ad.id"
            " WHERE s.is_machine = 0 AND s.n_out >= 1 AND ad.domain IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(workplaces)),)):
        y0, y1, how = workplaces[domain]
        a, b = _year(first), _year(last)
        if a is None or b is None or b < y0 or a > y1 + 1:
            continue
        current = y1 >= now_year - 1 and (last or 0) >= now - RECENT_DAYS * 86400
        when = "hoje" if current else "passado"
        reason = f"colega: e-mail na empresa onde você trabalhou ({y0}–{y1}, {how})"
        if when == "hoje" or pid not in out:
            out[pid] = (when, reason, domain)
    return out


def linkedin_only(con) -> set[int]:
    """People with a LinkedIn connection and no conversation at all, on any channel."""
    talked = {r[0] for r in con.execute("SELECT DISTINCT person_id FROM interaction_channels")} \
        if _has(con, "interaction_channels") else set()
    if _has(con, "closeness"):
        talked |= {r[0] for r in con.execute("SELECT person_id FROM closeness")}
    linked = {r[0] for r in con.execute(
        "SELECT DISTINCT pi.person_id FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
        " WHERE i.kind = 'linkedin'")}
    return linked - talked


def parse_legacy_reason(reason: str | None) -> dict | None:
    """Recover a structured reason dict from a legacy Portuguese `role_estimates.reason` string."""
    if not reason:
        return None
    if reason in _RULE_BY_PT:
        return {"code": _RULE_BY_PT[reason]}
    m = _LEGACY_COLLEAGUE_RE.match(reason)
    if m:
        return {"code": "colega_empresa", "from": int(m.group(1)), "to": int(m.group(2)),
                "how": _HOW_CODE.get(m.group(3), "linkedin")}
    m = _LEGACY_CLASSIFIER_RE.match(reason)
    if m:
        role_pt, feats_pt = m.group(1), m.group(2)
        tag = _ROLE_BY_PT.get(role_pt, role_pt)
        feats = [_FEATURE_BY_PT[part] for part in (feats_pt.split(" e ") if feats_pt else ()) if part in _FEATURE_BY_PT]
        return {"code": "classificador", "tag": tag, "features": feats}
    return None


def render_reason(reason: str | None, reason_code: str | dict | None = None) -> str:
    """Render an estimated role's reason in the active interface language from its structured
    `reason_code` (falling back to parsing legacy Portuguese `reason` rows)."""
    spec: dict | None = None
    if isinstance(reason_code, dict):
        spec = reason_code
    elif isinstance(reason_code, str) and reason_code:
        try:
            parsed = json.loads(reason_code)
            if isinstance(parsed, dict):
                spec = parsed
        except ValueError:
            spec = None
    if spec is None:
        spec = parse_legacy_reason(reason)
    if not spec:
        return reason or ""
    code = spec.get("code")
    if code in _RULE_TEXT:
        return i18n.t(_RULE_TEXT[code])
    if code == "colega_empresa":
        how_key = _HOW_LABEL.get(spec.get("how") or "", _HOW_LABEL["linkedin"])
        return i18n.t(
            "colega: e-mail na empresa onde você trabalhou ({start}–{end}, {how})",
            start=spec.get("from", ""),
            end=spec.get("to", ""),
            how=i18n.t(how_key),
        )
    if code == "classificador":
        tag = spec.get("tag") or ""
        role_lbl = tags.role_label(tag) if tag in tags.ROLE_LABEL else str(tag)
        feats = [i18n.t(FEATURE_PT[f]) for f in (spec.get("features") or ()) if f in FEATURE_PT]
        if feats:
            return i18n.t(
                "parecido com quem já é {role} para você, por {features}",
                role=role_lbl,
                features=i18n.join(feats),
            )
        return i18n.t("parecido com quem já é {role} para você", role=role_lbl)
    return reason or ""


def rules(con, surnames: set[str] | None = None, workplaces: dict | None = None,
          now: int | None = None) -> tuple[list[tuple[int, str, float, str, str]], dict[str, set[int]]]:
    """-> ([(person, tag, p, when, reason)], the flags the classifier also uses)."""
    detailed, flags = _rules_structured(con, surnames=surnames, workplaces=workplaces, now=now)
    return [(pid, tag, p, when, reason) for pid, tag, p, when, reason, _ in detailed], flags


def _rules_structured(
    con, surnames: set[str] | None = None, workplaces: dict | None = None, now: int | None = None,
) -> tuple[list[tuple[int, str, float, str, str, dict]], dict[str, set[int]]]:
    now = now or int(time.time())
    surnames = owner_surnames(con) if surnames is None else surnames
    workplaces = owner_workplaces(con) if workplaces is None else workplaces
    me = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    same = surname_people(con, surnames) - me
    family = family_group_people(con, surnames) - me
    work = {pid: v for pid, v in colleagues(con, workplaces, now).items() if pid not in me}
    linked = linkedin_only(con) - me
    out: list[tuple[int, str, float, str, str, dict]] = []
    for pid in same | family:
        if pid in same and pid in family:
            out.append((pid, "familia", P_FAMILY_GROUP_SURNAME, "sempre",
                        _RULE_TEXT["grupo_familia_sobrenome"], {"code": "grupo_familia_sobrenome"}))
        elif pid in family:
            out.append((pid, "familia", P_FAMILY_GROUP, "sempre",
                        _RULE_TEXT["grupo_familia"], {"code": "grupo_familia"}))
        else:
            out.append((pid, "familia", P_SURNAME, "sempre",
                        _RULE_TEXT["mesmo_sobrenome"], {"code": "mesmo_sobrenome"}))
    for pid, (when, reason, domain) in work.items():
        y0, y1, how = workplaces[domain]
        out.append((pid, "colega", P_COLLEAGUE, when, reason,
                    {"code": "colega_empresa", "from": y0, "to": y1, "how": _HOW_CODE.get(how, "linkedin")}))
    for pid in linked:
        out.append((pid, "conhecido", P_LINKEDIN_ONLY, "hoje",
                    _RULE_TEXT["linkedin_sem_conversa"], {"code": "linkedin_sem_conversa"}))
    flags = {"same_surname": same, "family_group": family, "org_overlap": set(work), "linkedin_only": linked}
    return out, flags


# --- layer 2: the fast classifier ------------------------------------------------------------

def topic_basis(con, dims: int = SVD_DIMS):
    """PCA of every person's topic vector (fitted on all people) -> (uid -> reduced vector, n_units)."""
    from sklearn.decomposition import PCA

    if not _has(con, "person_vectors"):
        return {}, {}
    rows = con.execute("SELECT uid, n_units, vector FROM person_vectors ORDER BY uid").fetchall()
    if len(rows) < 3:
        return {}, {}
    from . import embed

    matrix = np.frombuffer(b"".join(r[2] for r in rows), dtype=np.float16).reshape(len(rows), embed.DIM)
    matrix = matrix.astype(np.float32)
    k = min(dims, len(rows) - 1, matrix.shape[1])
    reduced = PCA(k, random_state=0).fit_transform(matrix)
    if k < dims:
        reduced = np.hstack([reduced, np.zeros((len(rows), dims - k), dtype=reduced.dtype)])
    return {r[0]: reduced[n] for n, r in enumerate(rows)}, {r[0]: r[1] for r in rows}


def features(con, pids: list[int], flags: dict[str, set[int]], now: int, dims: int = SVD_DIMS):
    """-> (matrix, column names): structural features then the reduced topic vector."""
    uid = dict(con.execute("SELECT id, uid FROM people"))
    base = {pid: (agenda or 0, groups or 0) for pid, agenda, groups in
            con.execute("SELECT id, in_agenda, n_groups FROM people")}
    close = {r[0]: r[1:] for r in con.execute(
        "SELECT person_id, today, peak, days, first_day, last_day FROM closeness")} if _has(con, "closeness") else {}
    chans: dict[int, dict[str, float]] = defaultdict(dict)
    calls: dict[int, float] = defaultdict(float)
    sent: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    if _has(con, "interaction_channels"):
        for pid, ch, n_in, n_out, n_calls in con.execute(
                "SELECT person_id, channel, n_in, n_out, n_calls FROM interaction_channels"):
            chans[pid][ch] = chans[pid].get(ch, 0) + (n_in or 0) + (n_out or 0)
            calls[pid] += n_calls or 0
            sent[pid][0] += n_in or 0
            sent[pid][1] += n_out or 0
    kinds: dict[int, set[str]] = defaultdict(set)
    for pid, kind in con.execute("SELECT DISTINCT pi.person_id, i.kind FROM person_identities pi"
                                 " JOIN identities i ON i.id = pi.identity_id"):
        kinds[pid].add(kind)
    org = dict(con.execute("SELECT pi.person_id, MAX(g.p) FROM person_org g JOIN person_identities pi"
                           " ON pi.identity_id = g.anchor GROUP BY pi.person_id")) if _has(con, "person_org") else {}
    vectors, units = topic_basis(con, dims)
    today_ord = datetime.fromtimestamp(now, timezone.utc).date().toordinal()

    def years_ago(day) -> float:
        return (today_ord - date.fromisoformat(day[:10]).toordinal()) / 365.25 if day else 0.0

    rows = []
    for pid in pids:
        agenda, groups = base.get(pid, (0, 0))
        today, peak, days, first, last = close.get(pid, (0, 0, 0, None, None))
        n_in, n_out = sent[pid]
        vector = vectors.get(uid.get(pid))
        k = kinds[pid]
        row = [math.log1p(chans[pid].get(ch, 0)) for ch in CHANNELS] + [
            math.log1p(calls[pid]), n_out / (n_in + n_out) if n_in + n_out else 0.5,
            (years_ago(first) - years_ago(last)) if first and last else 0.0,
            years_ago(first), years_ago(last) if last else 40.0,
            (today or 0) / 100, (peak or 0) / 100, math.log1p(days or 0), math.log1p(groups), float(bool(agenda)),
            float("linkedin" in k), float("facebook" in k), float("twitter" in k),
            float(bool(k & {"phone", "whatsapp", "signal"})), float("email" in k),
            float(pid in flags.get("same_surname", ())), float(pid in flags.get("family_group", ())),
            float(pid in flags.get("org_overlap", ())), float(org.get(pid) or 0.0),
            float(vector is not None), math.log1p(units.get(uid.get(pid), 0)),
        ]
        rows.append(row + (list(vector) if vector is not None else [0.0] * dims))
    names = list(STRUCT) + [f"temas{i}" for i in range(dims)]
    return np.asarray(rows, dtype=np.float64).reshape(len(pids), len(names)), names


def labels(con) -> dict[int, tuple[dict[str, int], float, str]]:
    """person -> ({role: 1|0}, sample weight, 'dono'|'modelo'). The owner's roles, where he
    named any (his "none of these" too), are the whole truth for that person: every trained
    role he left out is a no, except a newer role whose older bucket he named (FILED_UNDER),
    which stays unlabelled. Otherwise the model's newest run, its confident answers only."""
    out: dict[int, tuple[dict[str, int], float, str]] = {}
    if _has(con, "profile_overrides"):
        for (pid,) in con.execute("SELECT DISTINCT pi.person_id FROM profile_overrides o"
                                  " JOIN person_identities pi ON pi.identity_id = o.anchor").fetchall():
            told = tags.owner_said(con, pid)
            if told and told["roles"]:
                named = {"nao_pessoa" if r == "organizacao" else r for r in told["roles"]}
                out[pid] = ({t: int(t in named) for t in TRAINED
                             if t in named or FILED_UNDER.get(t) not in named}, OWNER_WEIGHT, "dono")
    if _has(con, "person_tags"):
        for (pid,) in con.execute("SELECT DISTINCT pi.person_id FROM person_tags t"
                                  " JOIN person_identities pi ON pi.identity_id = t.anchor").fetchall():
            if pid in out:
                continue
            said = {}
            for tag, p, _ in tags.model_tags(con, pid):
                if tag in TRAINED and tag in MODEL_TAGS:
                    if p >= MODEL_YES:
                        said[tag] = 1
                    elif p <= MODEL_NO:
                        said[tag] = 0
            if said:
                out[pid] = (said, 1.0, "modelo")
    return out


def _classifier():
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return make_pipeline(StandardScaler(), LogisticRegression(C=C, max_iter=5000))


def _logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))[:, None]


class Calibrated:
    """A regularised logistic regression (its odds shrink toward the base rate) followed by
    Platt scaling fitted on its out-of-fold predictions, so that p means what it says."""

    def __init__(self, model, platt):
        self.model, self.platt = model, platt

    def __getitem__(self, i):          # the pipeline's steps, for the reasons (scaler, regression)
        return self.model[i]

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        return self.platt.predict_proba(_logit(self.model.predict_proba(X)[:, 1]))


def fit_role(X: np.ndarray, y: np.ndarray, w: np.ndarray, folds: int = FOLDS, seed: int = 0) -> tuple[Calibrated, dict]:
    """A calibrated logistic regression and its cross-validated quality (out-of-fold
    predictions, before calibration: ROC AUC and average precision, unweighted; and the
    Brier score of the calibrated out-of-fold p, which is slightly optimistic)."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
    from sklearn.model_selection import StratifiedKFold
    from threadpoolctl import threadpool_limits

    pos, neg = int(y.sum()), int(len(y) - y.sum())
    k = min(folds, pos, neg)
    oof = np.zeros(len(y))
    with threadpool_limits(1):   # so small a table takes longer spread over every core
        for train, test in StratifiedKFold(k, shuffle=True, random_state=seed).split(X, y):
            model = _classifier().fit(X[train], y[train], logisticregression__sample_weight=w[train])
            oof[test] = model.predict_proba(X[test])[:, 1]
    platt = LogisticRegression(C=1.0).fit(_logit(oof), y, sample_weight=w)
    metrics = {"pos": pos, "neg": neg, "auc": float(roc_auc_score(y, oof)),
               "ap": float(average_precision_score(y, oof)), "base": pos / len(y),
               "brier": float(brier_score_loss(y, platt.predict_proba(_logit(oof))[:, 1]))}
    model = _classifier().fit(X, y, logisticregression__sample_weight=w)
    return Calibrated(model, platt), metrics


def _reason_with_code(model, x: np.ndarray, names: list[str], tag: str) -> tuple[str, dict]:
    """Which groups of features push this person's estimate up the most -> (PT text, code dict)."""
    scaler, lr = model[0], model[-1]
    push = (scaler.transform(x[None])[0]) * lr.coef_[0]
    groups: dict[str, float] = defaultdict(float)
    for name, value in zip(names, push):
        groups["temas" if name.startswith("temas") else name] += value
    top_groups = [g for g, v in sorted(groups.items(), key=lambda kv: -kv[1]) if v > 0][:2]
    top_pt = list(dict.fromkeys(FEATURE_PT[g] for g in top_groups))
    top_codes = list(dict.fromkeys(_CANON_FEATURE.get(g, g) for g in top_groups))
    label = tags.ROLE_LABEL.get(tag, tag)
    pt_text = f"parecido com quem já é {label} para você" + (f", por {' e '.join(top_pt)}" if top_pt else "")
    return pt_text, {"code": "classificador", "tag": tag, "features": top_codes}


def _reason(model, x: np.ndarray, names: list[str], tag: str) -> str:
    """Which groups of features push this person's estimate up the most."""
    return _reason_with_code(model, x, names, tag)[0]


def build(con=None, now: int | None = None, quiet: bool = False) -> dict:
    """Rules for everyone, the classifier for everyone with a conversation; rewrites role_estimates.
    -> aggregate summary (metrics per role, shown estimates per role, how many need the model)."""
    own = con is None
    con = con or db.connect()
    ensure_schema(con)
    now = now or int(time.time())
    started = time.monotonic()

    found, flags = _rules_structured(con, now=now)
    uid = dict(con.execute(f"SELECT p.id, p.uid FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"))
    ranked = [r[0] for r in con.execute("SELECT person_id FROM closeness ORDER BY person_id")] \
        if _has(con, "closeness") else []
    ranked = [pid for pid in ranked if pid in uid]
    known = labels(con)
    kin = {pid for pid, tag, *_ in found if tag == "familia"}
    pids = sorted(set(ranked) | {pid for pid in known if pid in uid})
    X, names = features(con, pids, flags, now)
    row_of = {pid: n for n, pid in enumerate(pids)}
    last = dict(con.execute("SELECT person_id, last_day FROM closeness")) if _has(con, "closeness") else {}
    recent = datetime.fromtimestamp(now - RECENT_DAYS * 86400, timezone.utc).date().isoformat()

    version = f"{VERSION}/{datetime.fromtimestamp(now, timezone.utc).date().isoformat()}"
    rows = [(uid[pid], tag, round(p, 4), when, "regra", reason, version, now)
            for pid, tag, p, when, reason, _ in found if pid in uid]
    code_rows = [(uid[pid], tag, "regra", json.dumps(spec, ensure_ascii=False))
                 for pid, tag, _, _, _, spec in found if pid in uid]
    metrics: dict[str, dict] = {}
    for tag in TRAINED:
        have = [(row_of[pid], said[tag], weight, source) for pid, (said, weight, source) in known.items()
                if tag in said and pid in row_of]
        pos = sum(1 for _, y, _, _ in have if y)
        if pos < MIN_LABELS or len(have) - pos < MIN_LABELS:
            metrics[tag] = {"pos": pos, "neg": len(have) - pos, "skipped": True,
                            "owner": sum(1 for h in have if h[3] == "dono")}
            continue
        idx = np.asarray([h[0] for h in have])
        model, m = fit_role(X[idx], np.asarray([h[1] for h in have]), np.asarray([h[2] for h in have], dtype=float))
        m["owner"] = sum(1 for h in have if h[3] == "dono")
        metrics[tag] = m
        if not ranked:
            continue
        sel = np.asarray([row_of[pid] for pid in ranked])
        probs = model.predict_proba(X[sel])[:, 1]
        if m["ap"] < MIN_AP:
            m["capped"] = True
            probs = np.minimum(probs, tags.ESTIMATE_DOUBT[1])
        if tag == "familia":
            # Kinship is a fact, not a likeness: talking about the same things as the family,
            # as closely, makes a friend look like a cousin. Without a cue of kin (a family
            # surname, a family group) the classifier only raises a doubt for the owner.
            probs = np.asarray([p if pid in kin else min(p, tags.ESTIMATE_DOUBT[1])
                                for pid, p in zip(ranked, probs)])
        for pid, p, n in zip(ranked, probs, sel):
            when = "sempre" if tag == "familia" else ("hoje" if (last.get(pid) or "") >= recent else "passado")
            reason, spec = _reason_with_code(model, X[n], names, tag) if p >= tags.ESTIMATE_DOUBT[0] else (None, None)
            rows.append((uid[pid], tag, round(float(p), 4), when, "classificador", reason, version, now))
            if spec is not None:
                code_rows.append((uid[pid], tag, "classificador", json.dumps(spec, ensure_ascii=False)))
    con.execute("DELETE FROM role_estimates")
    con.executemany("INSERT OR REPLACE INTO role_estimates VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.execute("DELETE FROM role_estimate_reasons")
    con.executemany("INSERT OR REPLACE INTO role_estimate_reasons VALUES (?, ?, ?, ?)", code_rows)
    con.commit()

    summary = {"metrics": metrics, "rules": defaultdict(int), "shown": defaultdict(int), "labels": {
        "dono": sum(1 for v in known.values() if v[2] == "dono"), "modelo": sum(1 for v in known.values() if v[2] == "modelo")}}
    for _, tag, p, *_ in found:
        summary["rules"][f"{tag} {p:.2f}"] += 1
    assessed = tags.assessed_people(con)
    for pid, by_tag in tags.estimates_by_person(con).items():
        if pid not in assessed:
            for tag in by_tag:
                summary["shown"][tag] += 1
    summary["needs_llm"] = len(needs_llm(con, assessed=assessed))
    summary["predicted"] = len(ranked)
    if own:
        con.close()

    if not quiet:
        print(i18n.t(
            "Rótulos para treinar: {owner} pessoas com a sua palavra (peso {weight}), {model} com o modelo local.",
            owner=i18n.fmt_num(summary["labels"]["dono"]),
            weight=f"{OWNER_WEIGHT:g}",
            model=i18n.fmt_num(summary["labels"]["modelo"]),
        ), flush=True)
        rules_str = ", ".join(f"{k} → {i18n.fmt_num(n)}" for k, n in sorted(summary["rules"].items()))
        print(i18n.t("Regras: {rules}.", rules=rules_str), flush=True)
        print(i18n.t("Classificador ({n} pessoas com conversa), validação cruzada:",
                     n=i18n.fmt_num(summary["predicted"])), flush=True)
        for tag, m in metrics.items():
            if m.get("skipped"):
                print("  " + i18n.t("{tag} poucos exemplos ({pos} sim, {neg} não): sem classificador",
                                    tag=f"{tag:10}", pos=m["pos"], neg=m["neg"]), flush=True)
            elif m.get("capped"):
                print("  " + i18n.t(
                    "{tag} {pos} sim / {neg} não ({owner} seus) · AUC {auc} · precisão média {ap} (acaso {base}) · Brier {brier} · fraco: só dúvidas, nada mostrado",
                    tag=f"{tag:10}", pos=f"{m['pos']:4}", neg=f"{m['neg']:4}", owner=m["owner"],
                    auc=f"{m['auc']:.2f}", ap=f"{m['ap']:.2f}", base=f"{m['base']:.2f}", brier=f"{m['brier']:.3f}",
                ), flush=True)
            else:
                print("  " + i18n.t(
                    "{tag} {pos} sim / {neg} não ({owner} seus) · AUC {auc} · precisão média {ap} (acaso {base}) · Brier {brier}",
                    tag=f"{tag:10}", pos=f"{m['pos']:4}", neg=f"{m['neg']:4}", owner=m["owner"],
                    auc=f"{m['auc']:.2f}", ap=f"{m['ap']:.2f}", base=f"{m['base']:.2f}", brier=f"{m['brier']:.3f}",
                ), flush=True)
        shown_str = (", ".join(f"{role_tag} {i18n.fmt_num(n)}"
                               for role_tag, n in sorted(summary["shown"].items(), key=lambda kv: -kv[1]))
                     or i18n.t("nenhuma"))
        print(i18n.t("Estimativas mostradas (p ≥ 0,7, só para quem você e o modelo ainda não viram): {shown}.",
                     shown=shown_str), flush=True)
        print(i18n.t("Para o modelo local (contacts tag --incertos N): {n} pessoas em dúvida. {sec}s.",
                     n=i18n.fmt_num(summary["needs_llm"]), sec=f"{(time.monotonic() - started):.0f}"), flush=True)
    return summary


# --- layer 3: who still needs the local model ---------------------------------------------------

def doubts(con, ids=None, assessed: set[int] | None = None, roles=tags.ESTIMATE_MATTER) -> dict[int, list[str]]:
    """person -> the roles that matter (tags.ESTIMATE_MATTER) whose estimate is in doubt, for
    people with no word from the owner and no model run."""
    assessed = tags.assessed_people(con) if assessed is None else assessed
    low, high = tags.ESTIMATE_DOUBT
    out = {}
    for pid, by_tag in tags.estimates_by_person(con, ids, low).items():
        if pid in assessed:
            continue
        doubtful = [t for t in roles if t in by_tag and by_tag[t][0] <= high]
        if doubtful:
            out[pid] = doubtful
    return out


def needs_llm(con, limit: int | None = None, min_days: int = 5, assessed: set[int] | None = None) -> list[int]:
    """People to send to the local model next, most present first: at least `min_days` days
    of conversation, no word from the owner, no model run, and an estimate in doubt for a
    role that matters and that the model answers (family, romance, partner: it is never
    asked "friend", so a doubt on that one waits for the owner)."""
    if not _has(con, "closeness"):
        return []
    doubtful = doubts(con, assessed=assessed, roles=[t for t in tags.ESTIMATE_MATTER if t in MODEL_TAGS])
    out = [pid for (pid,) in con.execute(
        "SELECT c.person_id FROM closeness c JOIN people p ON p.id = c.person_id WHERE p.is_me = 0"
        f" AND {kinds.PERSON_ONLY} AND c.days >= ?"
        " ORDER BY MAX(c.today, c.peak * 0.6) DESC, c.person_id", (min_days,)) if pid in doubtful]
    return out[:limit] if limit else out


# --- command line -------------------------------------------------------------------------------

def register(sub) -> list[str]:
    p = sub.add_parser("papeis-estimar", help="estima papéis para todos (regras e um classificador rápido treinado "
                                              "nas suas respostas e no modelo local); mostra só números")
    p.add_argument("--incertos", action="store_true",
                   help="só conta quem ainda precisa do modelo local (papel estimado em dúvida)")
    return ["papeis-estimar"]


def run(args) -> None:
    if args.incertos:
        con = db.connect()
        print(i18n.t(
            "{n} pessoas com 5+ dias de conversa e papel estimado em dúvida, sem a sua palavra nem o modelo local.",
            n=i18n.fmt_num(len(needs_llm(con))),
        ))
        con.close()
        return
    build()
