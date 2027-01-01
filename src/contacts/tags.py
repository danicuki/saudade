"""Tags with a probability each, and whether each still holds today.

For every person, the whole correspondence is searched for the passages that
reveal the relationship (see `evidence`), the owner's own career is put in
front (see `owner`), and a local model answers one yes/no question per tag,
read as a probability. Each tag found is then asked a second question: is it
still true today? Family never lapses.

Measured on a small hand-labelled set (16 people): 13 of 16 whole people right
with qwen3.8, 12 with gemma4 26B; past versus present 7 of 7 with both.
Tags are independent: a person can be a friend and a former business partner.

The two questions are redone apart. The tag questions depend on the evidence
only, and are asked again when it changes; a question added later (a new role:
"colega", "negocios") is asked alone of the people already tagged, on the same
evidence, without redoing the others. "Still true today?" depends also on
time: it is asked again when contact resumes in a new quarter, and as a silence
crosses 3, 6, 12, 24 and 48 months, so a partnership that ended quietly stops
being shown as current without redoing the expensive questions.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date, datetime

from . import classify, closeness, db, evidence, i18n, owner
from .evaluate import EVIDENCE_QUESTIONS, SAME_TEXT_BATCH, noul, still_true
from .i18n import N_, t
from .identity import norm_name

MODEL = "qwen3.8:latest"
VERSION = 2          # bump when questions change, so tags are redone
CTX = 24576
SILENCE_MONTHS = (3, 6, 12, 24, 48)   # "still true today?" is asked again as a silence crosses each

SCHEMA = """
CREATE TABLE IF NOT EXISTS person_tags (
    anchor INTEGER NOT NULL,      -- the person's own anchor when tagged (see own_anchor; runs before it: the smallest id)
    tag TEXT NOT NULL,
    p REAL NOT NULL,              -- probability that the tag is (or was) true
    p_current REAL,               -- probability that it still holds today (NULL when p < 0.5)
    model TEXT NOT NULL,
    input_hash TEXT NOT NULL,     -- '<evidence hash>/<still key>': p is redone when the first part
                                  -- changes, only p_current when the second does (see still_key)
    created_at INTEGER,
    PRIMARY KEY (anchor, tag)
);
"""
LABEL = {"familia": N_("família"), "socio": N_("sócio"), "romance": N_("relacionamento"), "academico": N_("acadêmico"),
         "prestador": N_("prestador de serviço"), "equipe": N_("equipe"), "colega": N_("colega"),
         "negocios": N_("relação de negócios")}


def _schema(con) -> None:
    columns = {r[1] for r in con.execute("PRAGMA table_info(person_tags)")}
    if columns and "p_current" not in columns:
        con.execute("DROP TABLE person_tags")  # first method, superseded
    con.executescript(SCHEMA)


def state_for(con, person_id: int, about: str, surnames: set[str]) -> str:
    name = con.execute("SELECT name FROM people WHERE id = ?", (person_id,)).fetchone()[0] or ""
    text, _ = evidence.gather(con, person_id)
    facts = []
    parts = norm_name(name).split()
    if parts and parts[-1] in {norm_name(s) for s in surnames}:
        facts.append("FATO: o CONTATO tem o mesmo sobrenome que EU.")
    return "\n\n".join(x for x in (about, "\n".join(facts), text) if x)


def still_key(last_day: str | None, today: str) -> str:
    """What the answer to "still true today?" depends on, coarsely: the quarter of the last
    contact, and how long the silence since then has lasted (see SILENCE_MONTHS). A steady
    relationship is asked again once a quarter; a silent one as the silence grows, and
    never again after four years of it."""
    if not last_day:
        return "nunca"
    last = date.fromisoformat(last_day[:10])
    months = max(0, (date.fromisoformat(today[:10]) - last).days) // 30
    silence = next((f"<{edge}m" for edge in SILENCE_MONTHS if months < edge), "velho")
    return f"{last.year}T{(last.month - 1) // 3 + 1}~{silence}"


def _stored_key(input_hash: str, created_at: int | None, last_day: str | None) -> tuple[str, str | None]:
    """-> (evidence hash, still key) of a stored run. Runs from before the key was kept asked
    "still true" on the day they were made: their key is rebuilt from that day, unless there
    was contact after it (then it is unknown, and the question is asked again)."""
    evidence_hash, _, key = input_hash.partition("/")
    if key:
        return evidence_hash, key
    asked = datetime.fromtimestamp(created_at).date().isoformat() if created_at else None
    if not asked or (last_day and last_day[:10] > asked):
        return evidence_hash, None
    return evidence_hash, still_key(last_day, asked)


def tag_people(model: str = MODEL, limit: int = 300, today: str | None = None,
               uids: list[str] | None = None, incertos: int = 0) -> None:
    """Tag the `limit` people most present today or at their peak, and everyone in the
    "passado" circle as well (close once, distant today): those are the people a campaign
    offers to reconnect with, and a past romance among them must be known before that.
    `incertos` adds that many of the people the estimates leave in doubt
    (roles_estimate.needs_llm). `uids` tags exactly those people instead (by their live uid,
    whatever their rank: the web redoes someone the owner just joined or split); the input
    hash still skips whoever has not changed."""
    con = db.connect()
    _schema(con)
    if uids is not None:
        from .people import live_uid

        live = sorted({u for u in (live_uid(con, uid) for uid in uids) if u})
        people = con.execute(
            "SELECT p.id, c.last_day FROM people p LEFT JOIN closeness c ON c.person_id = p.id"
            " WHERE p.is_me = 0 AND p.uid IN (SELECT value FROM json_each(?)) ORDER BY p.id",
            (json.dumps(live),)).fetchall()
    else:
        from . import kinds

        kind_join = f" JOIN people p ON p.id = c.person_id AND p.is_me = 0 AND {kinds.PERSON_ONLY}" if _has_kind(con) else ""
        faded_sql = closeness.circles_sql()["passado"]
        people = con.execute(
            f"""
            SELECT person_id, last_day FROM (
                SELECT c.person_id, c.last_day, ({faded_sql}) AS faded,
                       ROW_NUMBER() OVER (ORDER BY MAX(c.today, c.peak * 0.6) DESC, c.person_id) AS n
                FROM closeness c{kind_join})
            WHERE n <= ? OR faded ORDER BY n
            """,
            (limit,),
        ).fetchall()
    extra = 0
    if incertos and uids is None:
        from .roles_estimate import needs_llm

        listed = {pid for pid, _ in people}
        doubtful = [pid for pid in needs_llm(con, incertos) if pid not in listed]
        last = dict(con.execute("SELECT person_id, last_day FROM closeness WHERE person_id IN"
                                " (SELECT value FROM json_each(?))", (json.dumps(doubtful),)))
        people += [(pid, last.get(pid)) for pid in doubtful]
        extra = len(doubtful)
    about = owner.facts()
    surnames = classify._owner_surnames(con)
    today = today or date.today().isoformat()
    # Every person's own anchor. An identity two people share (a family landline) is
    # neither's anchor, and its rows are never cleared as one person's old runs: they may
    # be the other one's (runs made before own anchors sat on the smallest id).
    own = dict(con.execute(OWN_ANCHORS_SQL))
    anchors = set(own.values())
    shared = {r[0] for r in con.execute(
        "SELECT identity_id FROM person_identities GROUP BY identity_id HAVING COUNT(DISTINCT person_id) > 1")}
    if uids is not None:
        print(t("{n} pessoas pedidas, modelo {model}.", n=i18n.fmt_num(len(people)), model=model), flush=True)
    elif incertos:
        print(t(
            "{n} pessoas (as {limit} mais presentes hoje ou no auge e todo o círculo “passado”, mais {extra} com papel estimado em dúvida), modelo {model}.",
            n=i18n.fmt_num(len(people)), limit=i18n.fmt_num(limit), extra=i18n.fmt_num(extra), model=model,
        ), flush=True)
    else:
        print(t(
            "{n} pessoas (as {limit} mais presentes hoje ou no auge e todo o círculo “passado”), modelo {model}.",
            n=i18n.fmt_num(len(people)), limit=i18n.fmt_num(limit), model=model,
        ), flush=True)
    started, done, refreshed, completed, skipped, failed = time.monotonic(), 0, 0, 0, 0, 0
    from . import ollama

    with ollama.logged_step("tag", con, lazy=True):
        for person_id, last_day in people:
            anchor = own.get(person_id)
            if anchor is None:
                continue
            state = state_for(con, person_id, about, surnames)
            digest = hashlib.sha256(f"{VERSION}|{model}|{state}".encode()).hexdigest()[:16]
            key = still_key(last_day, today)
            stored = con.execute("SELECT tag, p, input_hash, created_at FROM person_tags WHERE anchor = ?",
                                 (anchor,)).fetchall()
            stored_hash = min(r[2] for r in stored) if stored else ""
            known = _stored_key(stored_hash, min(r[3] or 0 for r in stored), last_day) if stored else (None, None)
            # A question added after this person's run (a new role) is asked alone, on the same
            # evidence: the others' answers stand. Every question's answer is stored, so a tag
            # missing from the run is a question never asked.
            missing = [tag for tag in EVIDENCE_QUESTIONS if tag not in {r[0] for r in stored}] if known[0] == digest else []
            # Earlier runs of this person sit under identities that were its anchor before a merge.
            old = {r[0] for r in con.execute("SELECT identity_id FROM person_identities WHERE person_id = ?", (person_id,))}
            old = [(a,) for a in old - anchors - shared - {anchor}]
            if known == (digest, key) and not missing:
                if old or stored_hash != f"{digest}/{key}":
                    con.executemany("DELETE FROM person_tags WHERE anchor = ?", old)
                    con.execute("UPDATE person_tags SET input_hash = ? WHERE anchor = ?", (f"{digest}/{key}", anchor))
                    con.commit()
                skipped += 1
                continue
            ollama.mark_step_used()
            try:
                new: dict[str, float] = {}
                if known[0] == digest:      # same evidence: only new questions, and "still true today?" if out of date
                    probs = {tag: p for tag, p, _, _ in stored}
                    new = {tag: noul(model, state, EVIDENCE_QUESTIONS[tag], CTX, batch=SAME_TEXT_BATCH) for tag in missing}
                    probs.update(new)
                    again = known[1] != key
                else:
                    probs = {tag: noul(model, state, text, CTX, batch=SAME_TEXT_BATCH) for tag, text in EVIDENCE_QUESTIONS.items()}
                    again = True
                current = {tag: still_true(model, state, tag, last_day, today) for tag, p in probs.items()
                           if p >= 0.5 and (again or tag in new)}
            except SystemExit:
                raise
            except Exception as exc:
                failed += 1
                if failed <= 3:
                    print("  " + t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
                continue
            # Only after a good answer: a failed call never loses the tags there are.
            con.executemany("DELETE FROM person_tags WHERE anchor = ?", old)
            if known[0] == digest:
                if again:
                    con.executemany("UPDATE person_tags SET p_current = ? WHERE anchor = ? AND tag = ?",
                                    [(current.get(tag), anchor, tag) for tag in probs if tag not in new])
                con.executemany("INSERT INTO person_tags VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [(anchor, tag, p, current.get(tag), model, "", int(time.time())) for tag, p in new.items()])
                con.execute("UPDATE person_tags SET input_hash = ? WHERE anchor = ?", (f"{digest}/{key}", anchor))
                con.commit()
                if not new:
                    refreshed += 1
                    continue
                completed += 1
            else:
                con.execute("DELETE FROM person_tags WHERE anchor = ?", (anchor,))
                con.executemany(
                    "INSERT INTO person_tags VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(anchor, tag, p, current.get(tag), model, f"{digest}/{key}", int(time.time())) for tag, p in probs.items()],
                )
                con.commit()
                done += 1
            if (done + completed) % 10 == 0:    # whole runs and runs with only the new questions
                rate = (time.monotonic() - started) / (done + completed)
                left = (len(people) - done - completed - refreshed - skipped - failed) * rate / 3600
                print("  " + t("{done} feitas, {rate}s cada, faltam ~{left} h",
                               done=i18n.fmt_num(done + completed), rate=f"{rate:.0f}", left=f"{left:.1f}"),
                      flush=True)
    if uids is None:
        db.set_meta(con, "tags_built_at", int(time.time()))
        con.commit()
    con.close()
    print(t(
        "Pronto: {done} pessoas, {refreshed} só com o 'ainda hoje?' refeito, "
        "{completed} só com as perguntas novas, {skipped} já em dia, "
        "{failed} falhas, {mins} min.",
        done=i18n.fmt_num(done),
        refreshed=i18n.fmt_num(refreshed),
        completed=i18n.fmt_num(completed),
        skipped=i18n.fmt_num(skipped),
        failed=i18n.fmt_num(failed),
        mins=f"{(time.monotonic() - started) / 60:.0f}",
    ))


def print_tags(query: str | None = None, limit: int = 50, threshold: float = 0.5) -> None:
    """Each person with how present they are and their tags. Prints names: run it yourself."""
    con = db.connect()
    _schema(con)
    classify.ensure_schema(con)
    from . import kinds

    person_filter = f" AND {kinds.PERSON_ONLY}" if _has_kind(con) else ""
    wanted = norm_name(query) if query else ""
    rows = con.execute(
        f"""
        SELECT p.id, p.name, c.today, c.peak, c.peak_from, c.last_day
        FROM closeness c JOIN people p ON p.id = c.person_id
        WHERE p.is_me = 0{person_filter}
          AND EXISTS (SELECT 1 FROM person_tags t WHERE t.anchor IN
                      (SELECT identity_id FROM person_identities WHERE person_id = p.id))
        ORDER BY MAX(c.today, c.peak * 0.6) DESC
        """
    ).fetchall()
    shown = 0
    for person_id, name, today, peak, peak_from, last_day in rows:
        if wanted and wanted not in norm_name(name or ""):
            continue
        parts = []
        for role in effective_roles(con, person_id, threshold):
            when_key = role["when"]
            lbl = role_label(role["tag"])
            if role["source"] == "owner":
                if when_key == "hoje":
                    parts.append(t("{role} (você) hoje", role=lbl))
                elif when_key == "passado":
                    parts.append(t("{role} (você) no passado", role=lbl))
                else:
                    parts.append(t("{role} (você)", role=lbl))
            elif role["source"] == "estimado":
                pct = f"{100 * role['p']:.0f}%"
                if when_key == "hoje":
                    parts.append(t("{role} provável, {pct} hoje", role=lbl, pct=pct))
                elif when_key == "passado":
                    parts.append(t("{role} provável, {pct} no passado", role=lbl, pct=pct))
                else:
                    parts.append(t("{role} provável, {pct}", role=lbl, pct=pct))
            else:
                pct = f"{100 * role['p']:.0f}%"
                if when_key == "hoje":
                    parts.append(t("{role} {pct} hoje", role=lbl, pct=pct))
                elif when_key == "passado":
                    parts.append(t("{role} {pct} no passado", role=lbl, pct=pct))
                else:
                    parts.append(f"{lbl} {pct}")
        told = owner_said(con, person_id)
        header_info = t(
            "hoje {today} · auge {peak} em {year} · último contato {last_day}",
            today=f"{today:.0f}", peak=f"{peak:.0f}", year=peak_from[:4], last_day=last_day,
        )
        print(f"{name}  [{header_info}]")
        print("    " + (" · ".join(parts) or t("sem papel definido (amizade ou contato pessoal)")))
        if told and told["note"]:
            print("    " + t("sua nota: {note}", note=told["note"]))
        shown += 1
        if shown >= limit:
            break
    con.close()


# --- the roles every screen, story and campaign uses ---------------------------------

# The owner's words (from `contacts review`/`set`, and from the web page) -> tag names. The
# older CLI's "colega de trabalho" (worked together, neither partner nor subordinate) and
# "cliente" (buys from him or his company) are what "colega" and "negocios" now name.
OWNER_TO_TAG = {"prestador_de_servico": "prestador", "conjuge_ou_namoro": "romance",
                "colega_de_trabalho": "colega", "cliente": "negocios"}
ROLE_LABEL = {
    **LABEL, "amigo": N_("amigo"), "colega_de_trabalho": N_("colega de trabalho"),
    "colega_de_estudo": N_("colega de estudo"), "cliente": N_("cliente"), "conhecido": N_("conhecido"),
    "organizacao": N_("organização"), "nao_pessoa": N_("não é pessoa"),
}


def role_label(tag: str) -> str:
    """The role's display label in the current language."""
    key = ROLE_LABEL.get(tag)
    return t(key) if key else tag.replace("_", " ")
NOT_A_PERSON = ("organizacao", "nao_pessoa")
# Estimates (roles_estimate.py): shown, as "provável", from this probability; between these
# two, the roles that matter most are doubts worth the owner's answer or a model run.
ESTIMATE_SHOW = 0.7
ESTIMATE_DOUBT = (0.35, 0.65)
ESTIMATE_MATTER = ("familia", "romance", "socio", "amigo")


# Each person's own anchor: the smallest identity that person alone holds, else the smallest
# (the same rule as resolve._anchor). A number two people share, such as a family landline,
# gets the smallest ids (address-book phones come first), so the smallest id of either
# person may well be that shared number; a verdict written there would speak for both.
OWN_ANCHORS_SQL = """
SELECT pi.person_id, COALESCE(MIN(CASE WHEN n.holders = 1 THEN pi.identity_id END), MIN(pi.identity_id))
FROM person_identities pi
JOIN (SELECT identity_id, COUNT(DISTINCT person_id) AS holders FROM person_identities GROUP BY identity_id) n
  ON n.identity_id = pi.identity_id
GROUP BY pi.person_id
"""


def _shared_identities(con, person_id: int) -> set[int]:
    """The person's identities that another person holds too."""
    return {r[0] for r in con.execute(
        "SELECT DISTINCT o.identity_id FROM person_identities o WHERE o.person_id != ?"
        " AND o.identity_id IN (SELECT identity_id FROM person_identities WHERE person_id = ?)",
        (person_id, person_id))}


def own_anchor(con, person_id: int) -> int | None:
    """The identity the owner's word about this person, and the model's tags, are written
    to: the smallest identity nobody else holds, else the smallest one."""
    ids = [r[0] for r in con.execute(
        "SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY identity_id", (person_id,))]
    if not ids:
        return None
    shared = _shared_identities(con, person_id)
    return next((i for i in ids if i not in shared), ids[0])


def _merge_said(rows) -> dict:
    import json

    out = {"roles": {}, "relation": None, "note": None, "closeness": None}
    notes = []
    for relation, roles, closeness, note in rows:
        try:
            parsed = json.loads(roles) if roles else {}
        except ValueError:
            parsed = {}
        if isinstance(parsed, list):
            parsed = {r: "atual" for r in parsed}
        for role, when in (parsed.items() if isinstance(parsed, dict) else ()):
            out["roles"][OWNER_TO_TAG.get(role, role)] = "passado" if when == "passado" else "atual"
        out["relation"] = out["relation"] or (OWNER_TO_TAG.get(relation, relation) if relation else None)
        out["closeness"] = out["closeness"] or closeness
        if note and note not in notes:
            notes.append(note)
    out["note"] = " · ".join(notes) or None
    if out["relation"] and out["relation"] not in out["roles"]:
        out["roles"][out["relation"]] = "atual"   # `set --relation X --roles Y` means both
    return out


def owner_said(con, person_id: int) -> dict | None:
    """What the owner said about a person, merged over every identity of theirs that carries
    a verdict (after merges a person can have several): {"roles": {tag: "atual"|"passado"},
    "relation": str|None, "note": str|None, "closeness": int|None}; None when nothing.

    A verdict on an identity another person holds too (a family landline) may be about that
    other person. Field by field (roles, note, closeness), the person's own rows win: those
    on identities only they hold, or on their own anchor; a row on a shared identity speaks
    for them only where they have no own row, so older verdicts still show and a correction
    made on one holder no longer reaches the other."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'profile_overrides'").fetchone():
        return None
    rows = con.execute(
        "SELECT anchor, relation, roles, closeness, note FROM profile_overrides WHERE anchor IN"
        " (SELECT identity_id FROM person_identities WHERE person_id = ?) ORDER BY anchor", (person_id,)
    ).fetchall()
    if not rows:
        return None
    shared = _shared_identities(con, person_id) & {r[0] for r in rows}
    own = own_anchor(con, person_id) if shared else None
    mine = _merge_said([r[1:] for r in rows if r[0] not in shared or r[0] == own])
    # A row on an identity only this person holds is their whole word: the web writes there
    # (actions._owner_rows copies the shared rows' fields into it on the first save), so a
    # note cleared or roles reset there must not bring back the other holder's.
    if not shared or any(r[0] not in shared for r in rows):
        return mine
    theirs = _merge_said([r[1:] for r in rows if r[0] in shared and r[0] != own])
    out = dict(mine)
    if not mine["roles"]:
        out["roles"], out["relation"] = theirs["roles"], theirs["relation"]
    out["note"] = mine["note"] or theirs["note"]
    out["closeness"] = mine["closeness"] or theirs["closeness"]
    return out


def model_tags(con, person_id: int) -> list[tuple[str, float, float | None]]:
    """(tag, p, p_current) from the person's most recent tagging only: after merges a person
    can carry several anchors' old runs, and a role a newer run rejected must not linger."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'person_tags'").fetchone():
        return []
    # The newest run, skipping an identity shared with someone else (a family landline) that
    # is that other person's anchor: its tags are about them, not about this person. A run on
    # an identity only this person holds wins over one on a shared identity (made before
    # runs were anchored on the person's own identity).
    row = con.execute(
        """
        SELECT t.anchor FROM person_tags t
        WHERE t.anchor IN (SELECT identity_id FROM person_identities WHERE person_id = :pid)
          AND (t.anchor = (SELECT MIN(identity_id) FROM person_identities WHERE person_id = :pid)
               OR NOT EXISTS (SELECT 1 FROM person_identities o WHERE o.identity_id = t.anchor AND o.person_id != :pid
                              AND t.anchor = (SELECT MIN(identity_id) FROM person_identities
                                              WHERE person_id = o.person_id)))
        ORDER BY EXISTS (SELECT 1 FROM person_identities o WHERE o.identity_id = t.anchor AND o.person_id != :pid),
                 t.created_at DESC, t.anchor
        LIMIT 1
        """, {"pid": person_id}).fetchone()
    if not row:
        return []
    return con.execute("SELECT tag, p, p_current FROM person_tags WHERE anchor = ? ORDER BY p DESC", (row[0],)).fetchall()


def _has_estimates(con) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = 'role_estimates'").fetchone())


def estimates_by_person(con, ids=None, minimum: float = ESTIMATE_SHOW) -> dict[int, dict[str, tuple]]:
    """person id -> tag -> (p, when, reason, reason code) of the most likely estimate
    (roles_estimate: rules and the fast classifier) with p >= minimum. Raw: says nothing of the
    owner's word or of a model run, which win over any estimate (see effective_roles). The
    reason is written by `estimate_role`, only for the estimates that are shown."""
    if not _has_estimates(con):
        return {}
    has_codes = bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = 'role_estimate_reasons'").fetchone())
    join_codes = " LEFT JOIN role_estimate_reasons r ON r.uid = e.uid AND r.tag = e.tag AND r.source = e.source" if has_codes else ""
    code_col = "r.reason_code" if has_codes else "NULL"
    sql = (f'SELECT p.id, e.tag, e.p, e."when", e.reason, {code_col}'
           f" FROM role_estimates e JOIN people p ON p.uid = e.uid{join_codes} WHERE e.p >= ?")
    args: list = [minimum]
    if ids is not None:
        sql += " AND p.id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(sorted(set(ids))))
    out: dict[int, dict[str, tuple]] = {}
    for pid, tag, p, when, reason, rcode in con.execute(sql + " ORDER BY e.p", args):
        out.setdefault(pid, {})[tag] = (p, when, reason, rcode)   # ordered by p: the likeliest stays
    return out


def estimate_role(tag: str, p: float, when: str, reason: str | None, code: str | None = None) -> dict:
    """An estimate in effective_roles' shape, with source 'estimado' and the reason it was made."""
    from . import roles_estimate

    return {"tag": tag, "label": role_label(tag), "p": round(p, 3), "p_current": None,
            "when": "sempre" if tag == "familia" else when, "source": "estimado",
            "reason": roles_estimate.render_reason(reason, code)}


def estimated_roles(con, person_id: int, threshold: float = ESTIMATE_SHOW) -> list[dict]:
    """The person's estimates likely enough to show (p >= ESTIMATE_SHOW), most likely first."""
    found = estimates_by_person(con, [person_id], max(threshold, ESTIMATE_SHOW)).get(person_id, {})
    return sorted((estimate_role(tag, *row) for tag, row in found.items()), key=lambda r: -r["p"])


def _has_kind(con) -> bool:
    return "kind" in {r[1] for r in con.execute("PRAGMA table_info(people)")}


def _own_anchors_for(con, pids) -> dict[int, int]:
    """person_id -> own_anchor for the given person ids, in one query."""
    if not pids:
        return {}
    packed = json.dumps(sorted(set(pids)))
    return dict(con.execute(
        """
        SELECT pi.person_id,
               COALESCE(MIN(CASE WHEN NOT EXISTS (
                   SELECT 1 FROM person_identities o
                   WHERE o.identity_id = pi.identity_id AND o.person_id != pi.person_id
               ) THEN pi.identity_id END), MIN(pi.identity_id))
        FROM person_identities pi
        WHERE pi.person_id IN (SELECT value FROM json_each(?))
        GROUP BY pi.person_id
        """,
        (packed,),
    ))


def owner_said_all(con, ids=None) -> dict[int, dict]:
    """person id -> owner_said(con, pid) for every person in `ids` (default: all) who has
    a row in profile_overrides, loaded in bulk with the exact same shared-identity rule."""
    if ids is not None and not ids:
        return {}
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'profile_overrides'").fetchone():
        return {}
    if ids is not None:
        where, args = " WHERE pi.person_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(set(ids))),)
    else:
        where, args = "", ()
    by_person: dict[int, list[tuple]] = {}
    seen: set[tuple[int, int]] = set()
    for pid, anchor, relation, roles, closeness, note, shared in con.execute(
        "SELECT pi.person_id, o.anchor, o.relation, o.roles, o.closeness, o.note,"
        " EXISTS (SELECT 1 FROM person_identities x WHERE x.identity_id = o.anchor AND x.person_id != pi.person_id)"
        " FROM profile_overrides o JOIN person_identities pi ON pi.identity_id = o.anchor"
        f"{where} ORDER BY pi.person_id, o.anchor",
        args,
    ):
        if (pid, anchor) in seen:
            continue
        seen.add((pid, anchor))
        by_person.setdefault(pid, []).append((anchor, relation, roles, closeness, note, bool(shared)))
    need_own = [pid for pid, rows in by_person.items() if all(r[5] for r in rows)]
    own_map = _own_anchors_for(con, need_own)
    out: dict[int, dict] = {}
    for pid, rows in by_person.items():
        if not any(r[5] for r in rows):
            out[pid] = _merge_said([r[1:5] for r in rows])
            continue
        if any(not r[5] for r in rows):
            out[pid] = _merge_said([r[1:5] for r in rows if not r[5]])
            continue
        own = own_map.get(pid)
        mine = _merge_said([r[1:5] for r in rows if r[0] == own])
        theirs = _merge_said([r[1:5] for r in rows if r[0] != own])
        merged = dict(mine)
        if not mine["roles"]:
            merged["roles"], merged["relation"] = theirs["roles"], theirs["relation"]
        merged["note"] = mine["note"] or theirs["note"]
        merged["closeness"] = mine["closeness"] or theirs["closeness"]
        out[pid] = merged
    return out


def model_tags_all(con, ids=None) -> dict[int, list[tuple[str, float, float | None]]]:
    """person id -> model_tags(con, pid) for every person in `ids` (default: all) who has
    a model run, loaded in one query with the exact same newest-run and shared-identity rule."""
    if ids is not None and not ids:
        return {}
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'person_tags'").fetchone():
        return {}
    if ids is not None:
        where, args = " WHERE pi.person_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(set(ids))),)
    else:
        where, args = "", ()
    out: dict[int, list[tuple[str, float, float | None]]] = {}
    for pid, tag, p, p_current in con.execute(
        f"""
        WITH tagged AS (
            SELECT anchor, MAX(created_at) AS newest FROM person_tags GROUP BY anchor
        ),
        holders AS (
            SELECT DISTINCT pi.person_id, pi.identity_id AS anchor, ta.newest,
                   (SELECT MIN(identity_id) FROM person_identities WHERE person_id = pi.person_id) AS min_id,
                   EXISTS (SELECT 1 FROM person_identities o
                           WHERE o.identity_id = pi.identity_id AND o.person_id != pi.person_id) AS is_shared
            FROM tagged ta
            JOIN person_identities pi ON pi.identity_id = ta.anchor
            {where}
        ),
        best AS (
            SELECT person_id, anchor,
                   ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY is_shared, newest DESC, anchor) AS rn
            FROM holders h
            WHERE h.anchor = h.min_id
               OR NOT EXISTS (
                   SELECT 1 FROM person_identities o
                   WHERE o.identity_id = h.anchor AND o.person_id != h.person_id
                     AND h.anchor = (SELECT MIN(identity_id) FROM person_identities WHERE person_id = o.person_id)
               )
        )
        SELECT b.person_id, t.tag, t.p, t.p_current
        FROM best b
        JOIN person_tags t ON t.anchor = b.anchor
        WHERE b.rn = 1
        ORDER BY b.person_id, t.p DESC
        """,
        args,
    ):
        out.setdefault(pid, []).append((tag, p, p_current))
    return out


def _format_owner_roles(told: dict) -> list[dict]:
    out = []
    for tag, when in told["roles"].items():
        if tag == "desconhecido":
            continue
        past = when == "passado"
        out.append({"tag": tag, "label": role_label(tag), "p": 1.0,
                    "p_current": 0.0 if past else 1.0,
                    "when": "sempre" if tag == "familia" else ("passado" if past else "hoje"), "source": "owner"})
    return out


def _format_model_roles(model: list[tuple[str, float, float | None]], threshold: float = 0.5) -> list[dict]:
    out = []
    for tag, p, p_current in model:
        if p < threshold:
            continue
        when = "sempre" if tag == "familia" else ("hoje" if (p_current or 0) >= 0.5 else "passado")
        out.append({"tag": tag, "label": t(ROLE_LABEL[tag]) if tag in ROLE_LABEL else tag, "p": round(p, 3),
                    "p_current": None if p_current is None else round(p_current, 3), "when": when, "source": "model"})
    return out


def assessed_people(con) -> set[int]:
    """People whose roles are known without an estimate: the owner named their roles (his
    "none of these" too) or the local model has a run for them."""
    said = owner_said_all(con)
    return {pid for pid, told in said.items() if told["roles"]} | set(model_tags_all(con))


def effective_roles_all(con, ids=None, threshold: float = 0.5) -> dict[int, list[dict]]:
    """person id -> effective_roles(con, pid, threshold) for everyone in `ids` (default: all)
    who has any role, loaded in bulk instead of per person."""
    if ids is not None and not ids:
        return {}
    said = owner_said_all(con, ids)
    models = model_tags_all(con, ids)
    estimates = estimates_by_person(con, ids, max(threshold, ESTIMATE_SHOW))
    out: dict[int, list[dict]] = {}
    for pid in set(said) | set(models) | set(estimates):
        told = said.get(pid)
        if told and told["roles"]:
            roles = _format_owner_roles(told)
        elif model := models.get(pid):
            roles = _format_model_roles(model, threshold)
        elif by_tag := estimates.get(pid):
            roles = sorted((estimate_role(tag, *row) for tag, row in by_tag.items()), key=lambda r: -r["p"])
        else:
            roles = []
        if roles:
            out[pid] = roles
    return out


def effective_roles(con, person_id: int, threshold: float = 0.5) -> list[dict]:
    """The roles to show and act on. When the owner named roles (or a relation) for the
    person, those are the roles, exactly: the model's guesses are dropped, because the
    owner judged guessed kinship and romance as the worst errors. Otherwise the model's
    tags from the latest run, dated: family is forever, the others today or in the past.
    With neither, the estimates (rules and the fast classifier, roles_estimate) likely
    enough to show, p >= ESTIMATE_SHOW: an estimate never speaks over the owner or a run.
    Each: {tag, label, p, p_current, when ("hoje"|"passado"|"sempre"),
    source ("owner"|"model"|"estimado")}; an estimate also carries its "reason"."""
    told = owner_said(con, person_id)
    if told and told["roles"]:
        return _format_owner_roles(told)
    model = model_tags(con, person_id)
    if not model:
        return estimated_roles(con, person_id, threshold)
    return _format_model_roles(model, threshold)


def is_not_a_person(con, person_id: int) -> bool | None:
    """The owner's verdict that this is an organisation or not a person; None if he said nothing."""
    told = owner_said(con, person_id)
    if not told or not told["roles"]:
        return None
    return any(tag in NOT_A_PERSON for tag in told["roles"])
