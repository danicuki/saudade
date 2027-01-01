"""Calibration of duplicate-match probabilities from the owner's own decisions.

The hand-tuned prior in resolve.py is a starting point: on a real archive, some slices
(two e-mails with the same common name) are almost always different people, while others
(a social profile and a phone number with the same full name) are almost always one person.

This module learns shallow boosted trees, trained exclusively on the owner's `link_decisions`,
on three kinds of signal:
- the structured features already stored in `match_candidates.features` (names, rarity,
  written contacts, mutual contacts, the local judge's answer...);
- what each side does (`_side_context`): whether both write to the owner, whether the owner
  writes to both, whether their periods overlap, whether they appear in the same e-mails or
  groups (two people), free or corporate mail, a LinkedIn or address-book entry on a side, how
  many other people in the base could answer to the same name (`Names`), and whether one side's
  own words name the company in the other's profile;
  A side is the pair's anchor identity plus the identities sharing an address-book entry with
  it, so a confirmed pair (one person now) is described like a pending one;
- the sorted pair of identity kinds (`email+email`, `linkedin+phone`, ...).

Safety and honesty rules:
- With few decisions, nothing changes: training requires at least MIN_TOTAL decided pairs
  (with at least MIN_CLASS positives and MIN_CLASS negatives), and each pair only receives a
  calibrated probability when both its evidence kind and its identity-kind pair have at least
  MIN_SLICE owner decisions.
- Thresholds are measured on repeated out-of-fold cross-validation predictions, never
  guessed, and on decided pairs weighted by how much they resemble the pairs still waiting
  (`_shift_weights`): the owner decides what the queue shows first, so his decisions as they
  are would overstate how right the model is on the rest.
  * `low_cutoff`: highest p <= 0.40 whose weighted negative predictive value reaches the
    configured precision (default 95%) with at least MIN_CUTOFF_SUPPORT examples. Pairs below
    it leave the queue as "provavelmente diferentes".
  * `high_cutoff`: lowest p >= 0.70 whose weighted positive predictive value reaches the
    configured precision (default 98%) with at least MIN_CUTOFF_SUPPORT examples. Pairs above
    it qualify for automatic merging ONLY when the owner turns on `review_calib_auto_merge`
    (off by default), and always appear in "O sistema juntou" with a reason and undo.
- Incremental by input hash: if the owner's decisions, settings, and candidate set did not
  change, training is skipped.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
import time
import unicodedata
from collections import Counter

import numpy as np

from . import db, i18n, mailfacts, settings
from .i18n import N_

VERSION = "4"
MIN_TOTAL = 30
MIN_CLASS = 10
MIN_SLICE = 5
MIN_CUTOFF_SUPPORT = 10
FOLDS = 5
C = 0.5
MAX_LOW_CUTOFF = 0.40
MIN_HIGH_CUTOFF = 0.70
REPEATS = 3   # repeated cross-validation for the out-of-fold predictions
# Signals whose direction is known: more of them never makes "same person" less likely (+1)
# or more likely (-1). Keeps the boosted trees from reading noise backwards on few decisions.
_MONOTONE = {
    "prior_logit": 1, "judge_logit": 1, "written_strong": 1,
    "names_clash": -1, "suffix_clash": -1, "conflict": -1, "log_same_email": -1, "log_same_group": -1,
    "log_rivals_min": -1, "org_named": 1,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS match_calibration (
    candidate_id INTEGER PRIMARY KEY,
    p_cal REAL NOT NULL,
    band TEXT NOT NULL,           -- low | mid | high
    reason TEXT,
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS match_calibration_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    input_hash TEXT NOT NULL,
    active INTEGER NOT NULL,
    n_pos INTEGER NOT NULL,
    n_neg INTEGER NOT NULL,
    auc REAL,
    brier REAL,
    low_cutoff REAL,
    high_cutoff REAL,
    metrics_json TEXT,
    updated_at INTEGER
);
"""

_BASE_NAMES = (
    "prior_logit", "has_judge", "judge_logit",
    "log_mutual", "mutual_ratio", "log_shared_groups",
    "log_carriers", "log_expected", "log_first_count", "log_written_n",
    "ev_written", "ev_name", "ev_first_only", "ev_local_part",
    "rel_same", "rel_contained", "rel_other_middle", "rel_first_only", "rel_local_part",
    "names_agree", "names_clash", "names_profile_clash", "names_unknown", "names_other_middle",
    "written_strong", "written_chat", "written_email",
    "rarity_rare", "rarity_uncommon", "rarity_usual", "rarity_common",
    "complementary", "parallel_chats", "sequence", "same_org_domain", "same_org_name",
    "country_match", "country_clash", "suffix_clash", "conflict", "ambiguous",
    "local_full", "local_initial", "handle_match", "written_link", "written_profile",
)

_FEATURE_PT = {
    "prior_logit": N_("pontuação das regras"),
    "judge_logit": N_("opinião do modelo local"),
    "log_mutual": N_("contatos em comum"),
    "mutual_ratio": N_("contatos em comum acima do acaso"),
    "log_shared_groups": N_("grupos em comum"),
    "ev_written": N_("contato escrito na conversa"),
    "ev_name": N_("nome igual ou parecido"),
    "ev_first_only": N_("só primeiro nome"),
    "ev_local_part": N_("nome no e-mail"),
    "rel_same": N_("mesmo nome completo"),
    "rel_contained": N_("um nome dentro do outro"),
    "rel_other_middle": N_("outro nome do meio"),
    "names_agree": N_("nomes compatíveis"),
    "written_strong": N_("contato citado só por um lado"),
    "rarity_rare": N_("nome raro"),
    "rarity_uncommon": N_("nome pouco comum"),
    "complementary": N_("canais complementares"),
    "sequence": N_("conversas em sequência"),
    "same_org_domain": N_("mesmo domínio de empresa"),
    "same_org_name": N_("mesma empresa"),
    "country_match": N_("mesmo país"),
    "local_full": N_("nome inteiro no e-mail"),
    "local_initial": N_("iniciais no e-mail"),
    "handle_match": N_("@ do X igual ao endereço"),
    "written_link": N_("perfil na assinatura dos e-mails"),
    "written_profile": N_("contato no perfil público"),
    "both_active": N_("os dois lados escrevem para você"),
    "log_owner_wrote_min": N_("você escreve para os dois lados"),
    "overlap_years": N_("as duas épocas se sobrepõem"),
    "gap_years": N_("uma época termina antes da outra começar"),
    "log_same_email": N_("aparecem juntos nos mesmos e-mails"),
    "log_same_group": N_("estão juntos nos mesmos grupos"),
    "linkedin_side": N_("um lado é do LinkedIn"),
    "agenda_side": N_("um lado está na sua agenda"),
    "names_in_common": N_("várias partes do nome iguais"),
    "org_named": N_("um lado cita a empresa do outro"),
}
_FEATURE_MSGIDS = frozenset(_FEATURE_PT.values())
_KIND_MSGIDS = frozenset({N_("e-mail"), N_("telefone")})


def localize_reason(reason: str | None) -> str | None:
    """Translate the technical calibration breakdown for `title` tooltips while keeping stored rows in PT."""
    if not reason or i18n.current() == i18n.DEFAULT:
        return reason
    pos_prefix = "calibrado nas suas decisões: "
    neg_prefix = "calibrado como diferentes: "
    if reason.startswith(pos_prefix):
        positive, raw_tail = True, reason[len(pos_prefix):]
    elif reason.startswith(neg_prefix):
        positive, raw_tail = False, reason[len(neg_prefix):]
    else:
        return reason
    parts = []
    for item in raw_tail.split(" · "):
        if item in _FEATURE_MSGIDS:
            parts.append(i18n.t(item))
        elif " × " in item:
            parts.append(" × ".join(i18n.t(p) if p in _KIND_MSGIDS else p for p in item.split(" × ")))
        else:
            parts.append(item)
    signals = " · ".join(parts)
    if positive:
        return i18n.t("calibrado nas suas decisões: {signals}", signals=signals)
    return i18n.t("calibrado como diferentes: {signals}", signals=signals)


def ensure_schema(con) -> None:
    db.ddl(con, SCHEMA)


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _logit(p: float) -> float:
    p = min(0.995, max(0.005, float(p)))
    return math.log(p / (1.0 - p))


def _logit_arr(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-4, 1.0 - 1e-4)
    return np.log(p / (1.0 - p)).reshape(-1, 1)


def _extract_base(f: dict, prior: float, p_judge: float | None) -> list[float]:
    written = f.get("written") or {}
    channels = written.get("channels") or ()
    rarity = f.get("rarity") or {}
    same_app = f.get("same_app") or {}
    mutual = float(f.get("mutual") or 0)
    expected = max(0.2, float(f.get("mutual_expected") or 0.2))
    ev = f.get("evidence") or ""
    rel = f.get("relation") or ""
    names = f.get("names") or "unknown"
    rcls = rarity.get("class") or ""
    same_org = f.get("same_org") or ""
    country = f.get("country") or ""
    lform = f.get("local_form") or ""
    return [
        _logit(prior if prior is not None else 0.5),
        1.0 if p_judge is not None else 0.0,
        _logit(p_judge) if p_judge is not None else 0.0,
        math.log1p(max(0.0, mutual)),
        min(20.0, max(0.0, mutual) / expected),
        math.log1p(max(0.0, float(f.get("shared_groups") or 0))),
        math.log1p(max(0.0, float(rarity.get("carriers") or 0))),
        math.log1p(max(0.0, float(rarity.get("expected") or 0))),
        math.log1p(max(0.0, float(f.get("first_count") or 0))),
        math.log1p(max(0.0, float(written.get("n") or 0))),
        1.0 if ev == "written" else 0.0,
        1.0 if ev == "name" else 0.0,
        1.0 if ev == "first_only" else 0.0,
        1.0 if ev == "local_part" else 0.0,
        1.0 if rel == "same" else 0.0,
        1.0 if rel == "contained" else 0.0,
        1.0 if rel == "other_middle" else 0.0,
        1.0 if rel == "first_only" else 0.0,
        1.0 if rel == "local_part" else 0.0,
        1.0 if names == "agree" else 0.0,
        1.0 if names == "clash" else 0.0,
        1.0 if names == "profile_clash" else 0.0,
        1.0 if names == "unknown" else 0.0,
        1.0 if names == "other_middle" else 0.0,
        1.0 if written.get("strong") else 0.0,
        1.0 if "chat" in channels else 0.0,
        1.0 if "email" in channels else 0.0,
        1.0 if rcls == "rare" else 0.0,
        1.0 if rcls == "uncommon" else 0.0,
        1.0 if rcls == "usual" else 0.0,
        1.0 if rcls == "common" else 0.0,
        1.0 if f.get("complementary") else 0.0,
        1.0 if "parallel" in same_app.values() else 0.0,
        1.0 if "sequence" in same_app.values() else 0.0,
        1.0 if same_org == "domain" else 0.0,
        1.0 if same_org == "org" else 0.0,
        1.0 if country == "match" else 0.0,
        1.0 if country == "clash" else 0.0,
        1.0 if f.get("suffix_clash") else 0.0,
        1.0 if f.get("conflict") else 0.0,
        1.0 if f.get("ambiguous") else 0.0,
        1.0 if lform == "full" else 0.0,
        1.0 if lform == "initial" else 0.0,
        1.0 if f.get("handle") else 0.0,
        1.0 if "link" in channels else 0.0,
        1.0 if "profile" in channels else 0.0,
    ]


_SIDE_NAMES = (
    "both_active", "one_silent", "log_wrote_min", "log_owner_wrote_min", "overlap_years", "gap_years",
    "log_same_email", "log_same_group", "both_email", "free_mail", "corp_domains_differ",
    "linkedin_side", "agenda_side", "log_side_size",
    "log_rivals_min", "log_rivals_max", "names_in_common", "org_named",
)
SIGNED_MAILS = 40        # a sender's latest emails whose endings are searched for the other side's company
ORG_MIN = 5              # a shorter company name ("Oi", "Itau") turns up inside other words
_YEAR = 365.25 * 86400


class Names:
    """Who else in the base could answer to a name: the people whose full name is the same as a
    side's, contains it or is contained in it. A pair with no such rival has nobody else to be;
    one with several is a guess, however well the two names agree."""

    def __init__(self, con) -> None:
        from . import resolve

        self.names: dict[int, set[tuple[str, ...]]] = {}     # identity -> its full names
        self.holders: dict[int, set[int]] = {}               # identity -> people holding it now
        for pid, iid in con.execute("SELECT person_id, identity_id FROM person_identities"):
            self.holders.setdefault(iid, set()).add(pid)
        raw = []
        if _has(con, "cards") and _has(con, "card_identities"):
            for iid, origin, name, nickname in con.execute(
                    "SELECT ci.identity_id, c.origin, c.name, c.nickname FROM card_identities ci"
                    " JOIN cards c ON c.id = ci.card_id"):
                raw.append((iid, name))
                if origin != "twitter":     # there the nickname is the @
                    raw.append((iid, nickname))
        if _has(con, "addresses") and _has(con, "message_addresses"):
            shown: Counter[int] = Counter()
            identity_of = dict(con.execute("SELECT ad.id, i.id FROM addresses ad"
                                           " JOIN identities i ON i.kind = 'email' AND i.value = ad.email"))
            for aid, name, *_ in mailfacts.rows(con, "mail_names", "WHERE name != '' ORDER BY address_id, n DESC, name"):
                if (iid := identity_of.get(aid)) is not None and shown[iid] < 3:
                    shown[iid] += 1
                    raw.append((iid, name))
        self.by_first: dict[str, dict[tuple[str, ...], set[int]]] = {}     # first name -> full name -> people
        for iid, text in raw:
            name = resolve.tokens(text)[0] if text else ()
            if len(name) >= 2:
                self.names.setdefault(iid, set()).add(name)
                for pid in self.holders.get(iid, ()):
                    self.by_first.setdefault(name[0], {}).setdefault(name, set()).add(pid)
        self.relation = resolve.relation
        self._answering: dict[tuple[str, ...], set[int]] = {}

    def of(self, ids: set[int]) -> set[tuple[str, ...]]:
        return set().union(*(self.names.get(i, set()) for i in ids))

    def people(self, ids: set[int]) -> set[int]:
        return set().union(*(self.holders.get(i, set()) for i in ids))

    def answering(self, name: tuple[str, ...]) -> set[int]:
        """The people this name could be of; the same name comes in many pairs."""
        if (found := self._answering.get(name)) is None:
            found = self._answering[name] = set().union(*(
                pids for other, pids in self.by_first.get(name[0], {}).items()
                if self.relation(name, other) in ("same", "contained")))
        return found

    def rivals(self, names: set[tuple[str, ...]], own: set[int]) -> int:
        return len(set().union(*map(self.answering, names)) - own)


# Company lines that name no company; found in anyone's text, they would prove nothing.
_NO_COMPANY = frozenset({"freelancer", "freelance", "autonomo", "autonoma", "independent", "independente", "selfemployed",
                         "consultant", "consultor", "consultora", "empresa", "company", "aposentado", "aposentada",
                         "retired", "student", "estudante", "brasil", "brazil", "startup", "stealthstartup"})


def _plain(text: str | None) -> str:
    """Letters and digits only, without accents: how a company is looked for in running text."""
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", text or "").lower())


def _org_keys(org: str | None) -> set[str]:
    """The company names in a profile's company line, as they would be found in running text:
    whole, without accents, spaces or punctuation. Everyday words are no company."""
    from .roles_estimate import GENERIC_WORDS

    return {key for part in re.split(r"[|/,(]| [-–] ", org or "")
            if len(key := _plain(part)) >= ORG_MIN and key not in GENERIC_WORDS and key not in _NO_COMPANY}


def _side_context(con, records: list[dict]) -> dict[int, list[float]]:
    """What each side of a pair does, by candidate id (`_SIDE_NAMES`).

    A side is the pair's anchor identity plus the identities that share an address-book entry
    with it. The current people cannot be used: once the owner says "same person", the two
    sides are one person and cannot be told apart, and a side measured at merge time is
    smaller than a whole person, which would teach the model that small means "same". The
    anchor's entry is the same for a decided pair and a pending one.

    An address a profile only lists in its own contact window (`sources.CONTACT_INFO_SOURCE`)
    is not part of a side: it is one more address of that profile, not a second correspondent,
    and counting it would turn "a profile and an address" into "two people with two addresses",
    a kind of pair the owner's decisions say much less about."""
    out: dict[int, list[float]] = {}
    if not records or not _has(con, "identities"):
        return out
    from . import resolve
    from .sources import CONTACT_INFO_SOURCE

    card_of: dict[int, set[int]] = {}
    members: dict[int, set[int]] = {}
    if _has(con, "card_identities"):
        listed = {cid for (cid,) in con.execute("SELECT id FROM cards WHERE source = ?", (CONTACT_INFO_SOURCE,))} \
            if _has(con, "cards") else set()
        for cid, iid in con.execute("SELECT card_id, identity_id FROM card_identities"):
            if cid in listed:
                continue
            card_of.setdefault(iid, set()).add(cid)
            members.setdefault(cid, set()).add(iid)

    def side_of(iid: int) -> set[int]:
        found = {iid}
        for cid in card_of.get(iid, ()):
            found |= members[cid]
        return found

    sides = {r["id"]: (side_of(r["ident_a"]), side_of(r["ident_b"])) for r in records}
    wanted = set().union(*(a | b for a, b in sides.values()))
    among, packed = "IN (SELECT value FROM json_each(?))", (json.dumps(sorted(wanted)),)
    ident = {iid: (kind, value) for iid, kind, value in con.execute(
        f"SELECT id, kind, value FROM identities WHERE id {among}", packed)}
    origins: dict[int, set[str]] = {}
    if _has(con, "cards"):
        for iid, origin in con.execute(
                f"SELECT ci.identity_id, c.origin FROM card_identities ci JOIN cards c ON c.id = ci.card_id"
                f" WHERE ci.identity_id {among}", packed):
            origins.setdefault(iid, set()).add(origin)

    # email: messages they wrote (personal), messages the owner wrote to them, and when
    address_of: dict[int, int] = {}
    wrote: dict[int, int] = {}
    owner_wrote: dict[int, int] = {}
    span: dict[int, list[int]] = {}
    emails = {value: iid for iid, (kind, value) in ident.items() if kind == "email"}
    lines = mailfacts.lines(con)
    have_mail = all(_has(con, t) for t in ("addresses", "message_addresses", "message_flags", "messages"))
    if emails and have_mail:
        rows = con.execute(f"SELECT id, email FROM addresses WHERE email {among}", (json.dumps(list(emails)),)).fetchall()
        address_of = {emails[email]: aid for aid, email in rows}
        by_address = {aid: iid for iid, aid in address_of.items()}
        if by_address:
            for aid, mine, n, first, last in con.execute(
                    f"SELECT a.address_id, f.from_me, COUNT(*), MIN(m.ts), MAX(m.ts) FROM message_addresses a"
                    f" JOIN message_flags f ON f.message_id = a.message_id AND f.is_bulk = 0 AND f.is_spam = 0"
                    f" JOIN {lines} m ON m.id = a.message_id"
                    f" WHERE a.address_id {among}"
                    f" AND ((f.from_me = 0 AND a.role = 'from') OR (f.from_me = 1 AND a.role IN ('to', 'cc')))"
                    f" GROUP BY a.address_id, f.from_me", (json.dumps(list(by_address)),)):
                iid = by_address[aid]
                (owner_wrote if mine else wrote)[iid] = n
                if first:
                    old = span.get(iid)
                    span[iid] = [min(old[0], first), max(old[1], last)] if old else [first, last]
    # chats: one-to-one messages (both ways) and the groups each identity is in
    chat_one: dict[int, int] = {}
    groups: dict[int, set[int]] = {}
    if all(_has(con, t) for t in ("chat_members", "chat_threads", "chat_messages")):
        for iid, tid, is_group, n, first, last in con.execute(
                f"SELECT cm.identity_id, t.id, t.is_group, COUNT(m.id), MIN(m.ts), MAX(m.ts) FROM chat_members cm"
                f" JOIN chat_threads t ON t.id = cm.thread_id"
                f" LEFT JOIN chat_messages m ON m.thread_id = t.id AND t.is_group = 0"
                f" WHERE cm.identity_id {among} GROUP BY cm.identity_id, t.id", packed):
            if is_group:
                groups.setdefault(iid, set()).add(tid)
                continue
            chat_one[iid] = chat_one.get(iid, 0) + n
            if first:
                old = span.get(iid)
                span[iid] = [min(old[0], first), max(old[1], last)] if old else [first, last]

    # names: who else could be either side; companies: whether one side's own words name the other's
    known = Names(con) if _has(con, "person_identities") else None
    orgs_of: dict[int, set[str]] = {}
    said: dict[int, str] = {}
    if _has(con, "cards"):
        for iid, org, title in con.execute(
                f"SELECT ci.identity_id, c.org, c.title FROM card_identities ci JOIN cards c ON c.id = ci.card_id"
                f" WHERE ci.identity_id {among}", packed):
            orgs_of.setdefault(iid, set()).update(_org_keys(org))
            said[iid] = said.get(iid, "") + " " + _plain(title)
    if _has(con, "twitter_profiles"):
        for iid, bio, site in con.execute(
                f"SELECT identity_id, bio, website FROM twitter_profiles WHERE identity_id {among}", packed):
            said[iid] = said.get(iid, "") + " " + _plain(bio) + " " + _plain(site)
    for iid, (kind, value) in ident.items():
        if kind == "email":
            said[iid] = said.get(iid, "") + " " + _plain(value.rpartition("@")[2])

    def signed(iid: int) -> str:
        """The endings of the emails this address sent, where a signature names a company."""
        if iid not in address_of or not wrote.get(iid):
            return ""
        return " ".join(_plain(resolve.own_text(body or "")[-resolve.SIGNATURE_TAIL:]) for (body,) in con.execute(
            f"SELECT body FROM messages WHERE id IN (SELECT m.id FROM message_addresses a"
            f" JOIN message_flags f ON f.message_id = a.message_id AND f.from_me = 0 AND f.is_bulk = 0 AND f.is_spam = 0"
            f" JOIN {lines} m ON m.id = a.message_id"
            f" WHERE a.address_id = ? AND a.role = 'from' ORDER BY m.ts DESC LIMIT ?)", (address_of[iid], SIGNED_MAILS)))

    signatures: dict[int, str] = {}

    def names_org(orgs: set[str], ids: set[int]) -> bool:
        """Whether what these identities say of themselves names one of these companies."""
        if not orgs:
            return False
        for iid in ids:
            if iid not in signatures:
                signatures[iid] = signed(iid)
            if any(org in said.get(iid, "") or org in signatures[iid] for org in orgs):
                return True
        return False

    def about_names(ids_a: set[int], ids_b: set[int]) -> list[float]:
        rivals, common = (0, 0), 0
        if known:
            own = known.people(ids_a | ids_b)
            na, nb = known.of(ids_a), known.of(ids_b)
            rivals = sorted((known.rivals(na, own), known.rivals(nb, own)))
            common = max((len(set(x) & set(y)) for x in na for y in nb), default=0)
        orgs_a, orgs_b = (set().union(*(orgs_of.get(i, set()) for i in ids)) for ids in (ids_a, ids_b))
        return [math.log1p(rivals[0]), math.log1p(rivals[1]), float(common),
                float(names_org(orgs_a, ids_b) or names_org(orgs_b, ids_a))]

    def summary(ids: set[int]) -> dict:
        s = {"wrote": 0, "owner": 0, "first": None, "last": None, "addresses": set(), "groups": set(),
             "free": 0, "corp": set(), "email": 0, "origins": set()}
        for iid in ids:
            kind, value = ident.get(iid, ("", ""))
            if kind == "email":
                s["email"] += 1
                domain = value.rpartition("@")[2]
                if domain.split(".")[0] in resolve._FREE_MAIL:
                    s["free"] += 1
                elif domain:
                    s["corp"].add(domain)
            if iid in address_of:
                s["addresses"].add(address_of[iid])
            s["wrote"] += wrote.get(iid, 0) + chat_one.get(iid, 0)
            s["owner"] += owner_wrote.get(iid, 0) + chat_one.get(iid, 0)
            s["groups"] |= groups.get(iid, set())
            s["origins"] |= origins.get(iid, set())
            if iid in span:
                first, last = span[iid]
                s["first"] = first if s["first"] is None else min(s["first"], first)
                s["last"] = last if s["last"] is None else max(s["last"], last)
        return s

    @functools.lru_cache(maxsize=None)
    def mails(aid: int) -> frozenset[int]:
        """The messages an address is in, read once however many pairs it is in."""
        return frozenset(mid for (mid,) in con.execute(
            "SELECT message_id FROM message_addresses WHERE address_id = ?", (aid,)))

    for cid, (ids_a, ids_b) in sides.items():
        a, b = summary(ids_a), summary(ids_b)
        overlap = gap = 0.0
        if a["first"] is not None and b["first"] is not None:
            lo, hi = max(a["first"], b["first"]), min(a["last"], b["last"])
            overlap, gap = max(0.0, (hi - lo) / _YEAR), max(0.0, (lo - hi) / _YEAR)
        same_email = 0
        if a["addresses"] and b["addresses"] and have_mail:
            same_email = len(frozenset().union(*map(mails, a["addresses"])) & frozenset().union(*map(mails, b["addresses"])))
        active_a, active_b = a["wrote"] > 0, b["wrote"] > 0
        out[cid] = [
            float(active_a and active_b),
            float(active_a != active_b),
            math.log1p(min(a["wrote"], b["wrote"])),
            math.log1p(min(a["owner"], b["owner"])),
            min(20.0, overlap),
            min(20.0, gap),
            math.log1p(same_email),
            math.log1p(len(a["groups"] & b["groups"])),
            float(a["email"] > 0 and b["email"] > 0),
            float(a["free"] + b["free"] > 0),
            float(bool(a["corp"]) and bool(b["corp"]) and not a["corp"] & b["corp"]),
            float("linkedin" in a["origins"] | b["origins"]),
            float("agenda" in a["origins"] | b["origins"]),
            math.log1p(max(len(ids_a), len(ids_b))),
            *about_names(ids_a, ids_b),
        ]
    return out


def _vectorize(records: list[dict], kind_pairs: list[str],
               context: dict[int, list[float]] | None = None) -> tuple[np.ndarray, list[str]]:
    kp_index = {kp: i for i, kp in enumerate(kind_pairs)}
    names = list(_BASE_NAMES) + list(_SIDE_NAMES) + [f"kp:{kp}" for kp in kind_pairs] + ["kp:other"]
    X = np.zeros((len(records), len(names)), dtype=float)
    base_len, side_len = len(_BASE_NAMES), len(_SIDE_NAMES)
    context = context or {}
    for row_i, rec in enumerate(records):
        X[row_i, :base_len] = _extract_base(rec["features"], rec["prior"], rec["p_judge"])
        if (ctx := context.get(rec["id"])) is not None:
            X[row_i, base_len:base_len + side_len] = ctx
        idx = kp_index.get(rec["kind_pair"])
        X[row_i, base_len + side_len + (idx if idx is not None else len(kind_pairs))] = 1.0
    return X, names


def _shift_weights(X_decided: np.ndarray, X_waiting: np.ndarray) -> np.ndarray:
    """How much each decided pair looks like the pairs still waiting (mean 1).

    The owner decides the pairs the queue shows first (the closest people, the most uncertain),
    so his decisions are not a sample of what waits. Precision measured on them as they are
    would speak for the pairs already decided. A classifier that tells decided from waiting
    gives each decided pair the weight p / (1 - p), so cutoffs are measured on decided pairs
    that resemble the waiting ones."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import StratifiedKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    n = len(X_decided)
    if len(X_waiting) < MIN_CLASS or n < MIN_CLASS:
        return np.ones(n)
    Z = np.vstack([X_decided, X_waiting])
    d = np.r_[np.zeros(n), np.ones(len(X_waiting))]
    p = np.zeros(len(Z))
    for tr, va in StratifiedKFold(n_splits=FOLDS, shuffle=True, random_state=0).split(Z, d):
        model = make_pipeline(StandardScaler(), LogisticRegression(C=0.3, max_iter=3000))
        p[va] = model.fit(Z[tr], d[tr]).predict_proba(Z[va])[:, 1]
    p = np.clip(p[:n], 0.02, 0.98)
    w = p / (1.0 - p)
    return np.clip(w / w.mean(), 0.05, 10.0)


def _make_model(names: list[str]):
    """Trees: the owner's verdicts depend on combinations (a usual name is fine between a
    LinkedIn profile and a phone, not between two addresses), which a linear model cannot
    express. Two kinds, averaged: shallow boosted ones, and a forest of random ones, which
    errs in other places, so the average orders the pairs better than either on few decisions."""
    from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier, VotingClassifier

    boosted = HistGradientBoostingClassifier(
        max_depth=3, learning_rate=0.05, max_iter=200, l2_regularization=1.0,
        monotonic_cst=[_MONOTONE.get(n, 0) for n in names], random_state=0)
    forest = ExtraTreesClassifier(400, min_samples_leaf=3, max_features=0.3, random_state=0, n_jobs=-1)
    return VotingClassifier([("boosted", boosted), ("forest", forest)], voting="soft")


def _measure_cutoffs(oof: np.ndarray, y: np.ndarray, low_target: float, high_target: float,
                     min_support: int = MIN_CUTOFF_SUPPORT,
                     weights: np.ndarray | None = None) -> tuple[float | None, float | None, dict]:
    """Choose low and high probability cutoffs directly from out-of-fold CV precision, each
    pair weighted by how much it looks like the pairs still waiting (`_shift_weights`). A
    cutoff needs `min_support` decided pairs beyond it, and half as many in effective weight."""
    w = np.ones(len(y)) if weights is None else weights
    oof = np.round(oof, 4)  # the grid and the masks on the same rounding as the scores stored

    def enough(mask) -> bool:
        if int(mask.sum()) < min_support:
            return False
        ws = w[mask]
        return float(ws.sum() ** 2 / (ws ** 2).sum()) >= min_support / 2

    low_cutoff: float | None = None
    low_stats: dict = {}
    grid_low = sorted({round(float(v), 4) for v in oof if v <= MAX_LOW_CUTOFF})
    for t in reversed(grid_low):
        mask = oof <= t
        if not enough(mask):
            continue
        npv = float(np.average(y[mask] == 0, weights=w[mask]))
        if npv >= low_target:
            low_cutoff = t
            low_stats = {"n": int(mask.sum()), "npv": round(npv, 4), "npv_raw": round(float((y[mask] == 0).mean()), 4)}
            break

    high_cutoff: float | None = None
    high_stats: dict = {}
    grid_high = sorted({round(float(v), 4) for v in oof if v >= MIN_HIGH_CUTOFF})
    for t in grid_high:
        mask = oof >= t
        if not enough(mask):
            continue
        ppv = float(np.average(y[mask] == 1, weights=w[mask]))
        if ppv >= high_target:
            high_cutoff = t
            high_stats = {"n": int(mask.sum()), "ppv": round(ppv, 4), "ppv_raw": round(float((y[mask] == 1).mean()), 4)}
            break

    if low_cutoff is not None and high_cutoff is not None and low_cutoff >= high_cutoff:
        high_cutoff, high_stats = None, {}
    return low_cutoff, high_cutoff, {"low": low_stats, "high": high_stats}


def _explain(pipe, x: np.ndarray, names: list[str], kind_pair_label: str, positive: bool) -> str:
    """Short Portuguese summary of the top signals behind a calibrated score."""
    scaler, lr = pipe.named_steps["standardscaler"], pipe.named_steps["logisticregression"]
    contrib = scaler.transform(x[None])[0] * lr.coef_[0]
    scored = []
    for name, val in zip(names, contrib):
        if (val > 0.15 if positive else val < -0.15):
            if name.startswith("kp:"):
                label = kind_pair_label
            else:
                label = _FEATURE_PT.get(name)
            if label:
                scored.append((abs(float(val)), label))
    scored.sort(reverse=True)
    top = list(dict.fromkeys(label for _, label in scored))[:3]
    if positive:
        return "calibrado nas suas decisões: " + (" · ".join(top) if top else kind_pair_label)
    return "calibrado como diferentes: " + (" · ".join(top) if top else kind_pair_label)


def _load_records(con) -> tuple[list[dict], list[dict], dict[tuple[int, int], bool]]:
    from . import resolve

    ident_kind = dict(con.execute("SELECT id, kind FROM identities")) if _has(con, "identities") else {}
    decisions: dict[tuple[int, int], bool] = {}
    if _has(con, "link_decisions"):
        for a, b, same in con.execute("SELECT a, b, same FROM link_decisions"):
            decisions[(min(a, b), max(a, b))] = bool(same)
    decided: list[dict] = []
    to_score: list[dict] = []
    rows = con.execute(
        "SELECT id, ident_a, ident_b, features, prior, p_judge, status FROM match_candidates ORDER BY id"
    ).fetchall()
    for cid, ia, ib, features_json, prior, p_judge, status in rows:
        try:
            f = json.loads(features_json) if features_json else {}
        except ValueError:
            f = {}
        kpair = resolve.ident_kind_pair(ident_kind.get(ia), ident_kind.get(ib))
        rec = {
            "id": cid, "ident_a": ia, "ident_b": ib, "features": f,
            "features_json": features_json or "{}",
            "prior": float(prior or 0.5), "p_judge": p_judge,
            "status": status, "evidence": f.get("evidence") or "other",
            "kind_pair": kpair,
        }
        key = (min(ia, ib), max(ia, ib))
        verdict = decisions.get(key)
        if verdict is None and status in ("confirmed", "rejected"):
            verdict = status == "confirmed"
        if verdict is not None:
            rec["y"] = 1 if verdict else 0
            decided.append(rec)
        if status in ("pending", "auto"):
            to_score.append(rec)
    return decided, to_score, decisions


def _input_hash(decided: list[dict], to_score: list[dict], low_prec: int, high_prec: int) -> str:
    h = hashlib.sha256()
    h.update(f"{VERSION}|{low_prec}|{high_prec}|".encode())
    for rec in decided:
        h.update(
            f"D:{rec['ident_a']}:{rec['ident_b']}:{rec['y']}:{rec['prior']:.4f}:"
            f"{'' if rec['p_judge'] is None else round(float(rec['p_judge']), 4)}:"
            f"{rec['kind_pair']}:{rec['features_json']}\n".encode()
        )
    for rec in to_score:
        h.update(
            f"S:{rec['id']}:{rec['prior']:.4f}:"
            f"{'' if rec['p_judge'] is None else round(float(rec['p_judge']), 4)}:"
            f"{rec['kind_pair']}:{rec['features_json']}\n".encode()
        )
    return h.hexdigest()[:24]


def train_and_score(con, force: bool = False, min_total: int = MIN_TOTAL,
                    min_class: int = MIN_CLASS, min_slice: int = MIN_SLICE,
                    min_support: int = MIN_CUTOFF_SUPPORT) -> dict:
    """Train the logistic calibration model on `link_decisions` with stratified CV and score
    pending/auto candidates. Incremental by input hash; does nothing when decisions are scarce."""
    from . import resolve

    if not _has(con, "match_candidates"):
        return {"active": False, "reused": False, "scored": 0}
    ensure_schema(con)
    low_prec = int(settings.get("review_calib_low_precision"))
    high_prec = int(settings.get("review_calib_high_precision"))
    decided, to_score, _ = _load_records(con)
    digest = _input_hash(decided, to_score, low_prec, high_prec)

    prev = con.execute(
        "SELECT input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json"
        " FROM match_calibration_state WHERE id = 1"
    ).fetchone()
    if not force and prev and prev[0] == digest:
        return {
            "active": bool(prev[1]), "reused": True, "n_pos": prev[2], "n_neg": prev[3],
            "auc": prev[4], "brier": prev[5], "low_cutoff": prev[6], "high_cutoff": prev[7],
            "scored": con.execute("SELECT COUNT(*) FROM match_calibration").fetchone()[0],
        }

    now = int(time.time())
    y = np.asarray([r["y"] for r in decided], dtype=int)
    n_pos = int(y.sum()) if len(y) else 0
    n_neg = int(len(y) - n_pos)

    if len(decided) < min_total or n_pos < min_class or n_neg < min_class:
        con.execute("DELETE FROM match_calibration")
        con.execute(
            "INSERT OR REPLACE INTO match_calibration_state"
            " (id, input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at)"
            " VALUES (1, ?, 0, ?, ?, NULL, NULL, NULL, NULL, ?, ?)",
            (digest, n_pos, n_neg, json.dumps({"reason": "poucas decisões"}), now),
        )
        con.commit()
        return {"active": False, "reused": False, "n_pos": n_pos, "n_neg": n_neg, "scored": 0}

    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import brier_score_loss, roc_auc_score
    from sklearn.model_selection import StratifiedKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from threadpoolctl import threadpool_limits

    ev_counts = Counter(r["evidence"] for r in decided)
    kp_counts = Counter(r["kind_pair"] for r in decided)
    known_kp = sorted(kp for kp, n in kp_counts.items() if n >= min_slice)

    waiting = [r for r in to_score if r["status"] == "pending"]
    context = _side_context(con, decided + to_score)
    X_train, feat_names = _vectorize(decided, known_kp, context)
    X_waiting, _ = _vectorize(waiting, known_kp, context)

    k = min(FOLDS, n_pos, n_neg)
    oof = np.zeros(len(decided), dtype=float)
    # On one core: these tables are small, and spread over all of them the training mostly waits
    # for the others (up to four times longer while the computer does something else).
    with threadpool_limits(1):
        for seed in range(REPEATS):  # repeated CV: cutoffs from one split depend on luck
            for tr, va in StratifiedKFold(n_splits=k, shuffle=True, random_state=seed).split(X_train, y):
                m = _make_model(feat_names).fit(X_train[tr], y[tr])
                oof[va] += m.predict_proba(X_train[va])[:, 1] / REPEATS

    # Optional Platt calibration on OOF predictions, kept only when it improves Brier score.
    raw_brier = float(brier_score_loss(y, oof))
    platt = LogisticRegression(C=1.0, max_iter=500).fit(_logit_arr(oof), y)
    oof_platt = platt.predict_proba(_logit_arr(oof))[:, 1]
    platt_brier = float(brier_score_loss(y, oof_platt))
    use_platt = platt_brier < raw_brier
    oof_cal = oof_platt if use_platt else oof
    brier = platt_brier if use_platt else raw_brier
    auc = float(roc_auc_score(y, oof_cal))

    weights = _shift_weights(X_train, X_waiting)
    low_cutoff, high_cutoff, cut_stats = _measure_cutoffs(
        oof_cal, y, low_prec / 100.0, high_prec / 100.0, min_support=min_support, weights=weights
    )
    with threadpool_limits(1):
        full_model = _make_model(feat_names).fit(X_train, y)
    explainer = make_pipeline(StandardScaler(), LogisticRegression(C=C, max_iter=2000)).fit(X_train, y)

    eligible = [r for r in to_score if ev_counts[r["evidence"]] >= min_slice and kp_counts[r["kind_pair"]] >= min_slice]
    scored_rows = []
    if eligible:
        X_pred, _ = _vectorize(eligible, known_kp, context)
        raw_p = full_model.predict_proba(X_pred)[:, 1]
        probs = platt.predict_proba(_logit_arr(raw_p))[:, 1] if use_platt else raw_p
        for rec, p_val, x_row in zip(eligible, probs, X_pred):
            p_float = round(float(p_val), 4)
            if low_cutoff is not None and p_float <= low_cutoff:
                band = "low"
            elif high_cutoff is not None and p_float >= high_cutoff:
                band = "high"
            else:
                band = "mid"
            kp_label = resolve._kind_pair_label(rec["kind_pair"])
            reason = _explain(explainer, x_row, feat_names, kp_label, positive=p_float >= 0.5)
            scored_rows.append((rec["id"], p_float, band, reason, now))

    metrics = {
        "auc": round(auc, 4),
        "brier": round(brier, 4),
        "platt": use_platt,
        "cutoffs": cut_stats,
        "ev_slices": dict(ev_counts),
        "kp_slices": dict(kp_counts),
        "scored": len(scored_rows),
        "low": sum(1 for r in scored_rows if r[2] == "low"),
        "mid": sum(1 for r in scored_rows if r[2] == "mid"),
        "high": sum(1 for r in scored_rows if r[2] == "high"),
    }

    con.execute("DELETE FROM match_calibration")
    if scored_rows:
        con.executemany("INSERT INTO match_calibration VALUES (?, ?, ?, ?, ?)", scored_rows)
    con.execute(
        "INSERT OR REPLACE INTO match_calibration_state"
        " (id, input_hash, active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at)"
        " VALUES (1, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)",
        (digest, n_pos, n_neg, round(auc, 4), round(brier, 4), low_cutoff, high_cutoff,
         json.dumps(metrics, ensure_ascii=False), now),
    )
    con.commit()
    return {
        "active": True, "reused": False, "n_pos": n_pos, "n_neg": n_neg,
        "auc": round(auc, 4), "brier": round(brier, 4),
        "low_cutoff": low_cutoff, "high_cutoff": high_cutoff,
        "scored": len(scored_rows),
        "low": metrics["low"], "mid": metrics["mid"], "high": metrics["high"],
    }


def state(con) -> dict | None:
    """Summary of the latest calibration state, or None when never built."""
    if not _has(con, "match_calibration_state"):
        return None
    row = con.execute(
        "SELECT active, n_pos, n_neg, auc, brier, low_cutoff, high_cutoff, metrics_json, updated_at"
        " FROM match_calibration_state WHERE id = 1"
    ).fetchone()
    if row is None:
        return None
    metrics = {}
    try:
        metrics = json.loads(row[7]) if row[7] else {}
    except ValueError:
        pass
    return {
        "active": bool(row[0]), "n_pos": row[1], "n_neg": row[2],
        "auc": row[3], "brier": row[4], "low_cutoff": row[5], "high_cutoff": row[6],
        "metrics": metrics, "updated_at": row[8],
    }


def scores(con) -> dict[int, tuple[float, str, str | None]]:
    """candidate_id -> (p_cal, band, reason), empty dict when calibration is inactive or missing."""
    st = state(con)
    if not st or not st["active"] or not _has(con, "match_calibration"):
        return {}
    return {
        cid: (float(p_cal), band, reason)
        for cid, p_cal, band, reason in con.execute(
            "SELECT candidate_id, p_cal, band, reason FROM match_calibration"
        )
    }
