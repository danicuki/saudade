"""On-screen updates and derived-step status for Sources and Preferences.

Replaces terminal command lists with live status (import ages, derived steps that are
stale or never ran, estimated times for local-model work) and background jobs run one
at a time through server.JOBS. Local-model (GPU) steps always require explicit
confirmation (`confirm: true`), and nothing ever contacts `:cloud` models.
"""

from __future__ import annotations

import contextlib
import inspect
import math
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

from .. import db, demo_mode, i18n, settings
from ..i18n import N_, t, tn
from . import actions, data, memo
from .server import JOBS, _me_needs_identify, _public_job, route

# Step registry: key -> (label, group, requires_confirm)
STEP_INFO: dict[str, tuple[str, str, bool]] = {
    "extrair": (N_("Extrair e-mail"), "rapido", False),
    "indexar": (N_("Indexar e-mail"), "rapido", False),
    "identificar": (N_("Identificar seus endereços"), "rapido", False),
    "importar": (N_("Importar fontes"), "rapido", False),
    "identify": (N_("Reidentificar seus endereços"), "rapido", False),
    "pessoas": (N_("Pessoas"), "rapido", False),
    "matches": (N_("Candidatos a duplicatas"), "rapido", False),
    "circulos": (N_("Círculos"), "rapido", False),
    "lacos": (N_("Laços"), "rapido", False),
    "emails": (N_("E-mails"), "rapido", False),
    "emails_dns": (N_("Verificar e-mails"), "rapido", False),
    "orgs_regras": (N_("Regras de empresas e nomes"), "rapido", False),
    "atualizar_rapido": (N_("Atualizar fontes, pessoas e regras"), "rapido", False),
    "enrich_gravatar": (N_("Consultar Gravatar"), "rapido", False),
    "enrich_github": (N_("Consultar GitHub"), "rapido", False),
    "enrich_website": (N_("Consultar sites pessoais"), "rapido", False),
    "temas": (N_("Temas"), "gpu", True),
    "historias": (N_("Histórias"), "gpu", True),
    "papeis": (N_("Papéis"), "gpu", True),
    "empresas": (N_("Empresas"), "gpu", True),
    "juiz": (N_("Juiz de duplicatas"), "gpu", True),
}

FAST_CHAIN = ("importar", "pessoas", "matches", "emails", "circulos")
SOURCES_STEPS = frozenset({"extrair", "indexar", "identificar", "importar", "identify", "pessoas", "circulos", "lacos", "emails",
                           "temas", "historias", "papeis", "empresas", "juiz"})
PREFS_STEPS = frozenset({"identify", "atualizar_rapido", "orgs_regras", "circulos", "matches",
                         "emails_dns", "enrich_gravatar", "enrich_github", "enrich_website"})
# Steps that always look something up outside this machine (each provider is switched on
# in Preferences before it is ever offered).
ONLINE_STEPS = frozenset({"emails_dns", "enrich_gravatar", "enrich_github", "enrich_website"})
# Steps that run the e-mail check, which asks the DNS when `online.dns` is on (see run_step).
DNS_STEPS = frozenset({"emails", "atualizar_rapido"})


def is_online(key: str) -> bool:
    """Whether running this update step, with the current preferences, makes requests
    outside this machine. The one rule behind every "consulta a internet" mark."""
    return key in ONLINE_STEPS or (key in DNS_STEPS and bool(settings.get("online.dns")))

STATUS_LABEL = {"ok": N_("em dia"), "desatualizado": N_("desatualizado"), "nunca": N_("nunca rodou")}


def _meta_int(con, key: str) -> int | None:
    raw = db.get_meta(con, key)
    if raw is None:
        return None
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return None


def _one(con, sql: str, args: tuple = ()) -> int:
    def count() -> int:
        row = con.execute(sql, args).fetchone()
        return int(row[0] or 0) if row else 0
    return memo.value(con, "count", (sql, args), count)   # the same counts for the page, its status and intake


def _max_col(con, table: str, col: str) -> int | None:
    row = con.execute(f"SELECT MAX({col}) FROM {table}").fetchone()
    if not row or row[0] is None:
        return None
    try:
        return int(float(row[0]))
    except (TypeError, ValueError):
        return None


def _fmt_minutes(minutes: int | None) -> str | None:
    if minutes is None:
        return None
    if minutes <= 0:
        return "< 1 min"
    if minutes < 60:
        return f"~{minutes} min"
    hours, rem = divmod(minutes, 60)
    return f"~{hours}h{rem:02d}" if rem else f"~{hours} h"


def _step(key: str, *, status: str, detail: str, ts: int | None = None, now: int,
          pending: int | None = None, estimate_min: int | None = None,
          model: str | None = None, available: bool = True) -> dict:
    label, group, confirm = STEP_INFO[key]
    days = data.age_days(ts, now)
    return {
        "key": key,
        "label": t(label),
        "group": group,
        "status": status,
        "status_label": t(STATUS_LABEL[status]),
        "detail": detail,
        "updated_at": data.day(ts),
        "age_days": days,
        "pending": pending,
        "estimate_min": estimate_min,
        "estimate_label": _fmt_minutes(estimate_min) if confirm else None,
        "model": model,
        "requires_confirm": confirm,
        "online": is_online(key),
        "available": available,
    }


def _model_name(module_name: str, attr: str = "MODEL") -> str | None:
    mod = data.optional(module_name)
    return getattr(mod, attr, None) if mod is not None else None


_story_counts: dict[tuple, dict] = {}


def _story_status(con, story_mod, limit: int) -> dict:
    """`story.story_status`, kept while nothing it reads has changed: it takes about 2 s on a
    large archive, and the screen asks again on every visit and while a job runs."""
    from .. import interactions

    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    counts = tuple(tuple(con.execute(f"SELECT COUNT(*), {what} FROM {table}").fetchone())
                   for table, what in (("person_story", "TOTAL(created_at)"), ("person_tags", "TOTAL(created_at)"),
                                       ("profile_overrides", "TOTAL(LENGTH(COALESCE(roles, '') || COALESCE(note, '') || COALESCE(relation, '')))"),
                                       ("owner_relations", "TOTAL(created_at)"), ("twitter_profiles", "0"),
                                       ("person_enrichment", "0")) if table in tables)
    stream = memo.value(con, "fingerprint", (), lambda: interactions.fingerprint(con))
    key = (con.execute("PRAGMA database_list").fetchone()[2], stream, counts, date.today().isoformat(),
           limit, story_mod.reader_model(), story_mod.writer_model(),
           *(db.get_meta(con, k) for k in ("people_built_at", "closeness_built_on", "circles_built_at")))
    if not key[0] or key not in _story_counts:
        found = story_mod.story_status(con, limit=limit)
        _story_counts.clear()      # one archive at a time: the last answer is enough
        _story_counts[key] = found
    return _story_counts[key]


def steps_status(con, sources_list: list[dict] | None = None, now: int | None = None) -> list[dict]:
    """Freshness and time estimates for every fast and local-model step shown on Sources."""
    now = int(time.time()) if now is None else now
    have = data.tables(con)
    if sources_list is None:
        sources_list = data.sources(con, now=now)["sources"]

    import_times = [s["imported_ts"] for s in sources_list if s.get("imported_ts")]
    non_gmail_times = [s["imported_ts"] for s in sources_list if s["key"] != "gmail" and s.get("imported_ts")]
    newest_import = max(import_times) if import_times else None
    newest_other = max(non_gmail_times) if non_gmail_times else newest_import

    has_people = "people" in have and _one(con, "SELECT COUNT(*) FROM people WHERE is_me = 0") > 0
    has_closeness = "closeness" in have and has_people
    people_at = _meta_int(con, "people_built_at")
    ref_ts = max((ts for ts in (people_at, newest_import) if ts is not None), default=None)
    # 60 s grace avoids flagging steps produced inside the same chain as stale against each other.
    stale_after = (ref_ts - 60) if ref_ts is not None else None

    try:
        waiting = actions.decisions_waiting(con) if has_people else 0
    except actions.Unavailable:
        waiting = 0
    from .. import ingest

    needs_id = _me_needs_identify(con) if "messages" in have else False
    needs_recut = ingest.body_new_stale(con) if "messages" in have else False

    out: list[dict] = []

    # --- Gmail extraction & indexing steps (shown on the main base when Gmail files or mail exist) ---
    if _main_base():
        from .. import intake

        gmail_disk = intake._inspect_source_disk("gmail")
        ingested_at = _meta_int(con, "ingested_at")
        ingest_running = db.get_meta(con, "ingest_state") == "running"
        has_mail = "messages" in have and (ingested_at is not None or _one(con, "SELECT COUNT(*) FROM messages") > 0)
        if gmail_disk["files"] or has_mail or ingest_running:
            if gmail_disk.get("needs_extract"):
                out.append(_step("extrair", status="desatualizado", detail=t("zip aguardando extração"), now=now))
            elif gmail_disk.get("mboxes"):
                mbox_ts = max(int(p.stat().st_mtime) for p in gmail_disk["mboxes"])
                out.append(_step("extrair", status="ok", detail=data.age_label(data.age_days(mbox_ts, now)) or t("extraído"),
                                 ts=mbox_ts, now=now))
            else:
                out.append(_step("extrair", status="ok" if ingested_at else "nunca",
                                 detail=t("já extraído") if ingested_at else t("nenhum zip do Gmail recebido"),
                                 ts=ingested_at, now=now, available=bool(gmail_disk.get("zips"))))

            if ingest_running:
                out.append(_step("indexar", status="desatualizado", detail=t("leitura interrompida no meio"),
                                 ts=ingested_at, now=now))
            elif intake.gmail_needs_ingest(con):
                out.append(_step("indexar", status="nunca" if ingested_at is None else "desatualizado",
                                 detail=t("aguardando indexação") if ingested_at is None else t("caixa mais nova que o índice"),
                                 ts=ingested_at, now=now))
            elif ingested_at is not None:
                out.append(_step("indexar", status="ok",
                                 detail=data.age_label(data.age_days(ingested_at, now)) or t("em dia"),
                                 ts=ingested_at, now=now))
            else:
                out.append(_step("indexar", status="nunca", detail=t("ainda não indexado"), now=now,
                                 available=bool(gmail_disk.get("mboxes"))))

            identified_at = _meta_int(con, "identified_at")
            if not has_mail:
                out.append(_step("identificar", status="nunca", detail=t("depende da indexação do e-mail"),
                                 now=now, available=False))
            elif needs_id or (ingested_at is not None and identified_at != ingested_at):
                out.append(_step("identificar", status="desatualizado", detail=t("endereços seus para conferir"),
                                 ts=identified_at, now=now))
            else:
                out.append(_step("identificar", status="ok",
                                 detail=data.age_label(data.age_days(identified_at, now)) or t("em dia"),
                                 ts=identified_at, now=now))

    # --- Fast steps (no local model) ---
    if newest_other is not None:
        days = data.age_days(newest_other, now)
        out.append(_step("importar", status="ok", detail=data.age_label(days) or t("importado"),
                         ts=newest_other, now=now))
    else:
        out.append(_step("importar", status="nunca", detail=t("nenhum arquivo de sources/ importado"), now=now))

    if not has_people:
        out.append(_step("pessoas", status="nunca", detail=t("ainda não reunidas"), now=now))
    elif waiting > 0:
        out.append(_step("pessoas", status="desatualizado",
                         detail=tn(waiting, "{n} decisão esperando", "{n} decisões esperando"),
                         ts=people_at, now=now, pending=waiting))
    elif needs_id:
        out.append(_step("pessoas", status="desatualizado", detail=t("novos endereços seus para reidentificar"),
                         ts=people_at, now=now))
    elif needs_recut:
        out.append(_step("pessoas", status="desatualizado", detail=t("línguas do arquivo mudaram"),
                         ts=people_at, now=now))
    elif people_at is not None and newest_import is not None and people_at < newest_import - 60:
        out.append(_step("pessoas", status="desatualizado", detail=t("há fontes mais novas"),
                         ts=people_at, now=now))
    else:
        age = data.age_label(data.age_days(people_at, now))
        out.append(_step("pessoas", status="ok", detail=age or t("em dia"), ts=people_at, now=now))

    # Circles
    circles_at = _meta_int(con, "circles_built_at")
    n_circles = _one(con, "SELECT COUNT(*) FROM circles") if "circles" in have else 0
    if circles_at is None and n_circles == 0:
        out.append(_step("circulos", status="nunca", detail=t("ainda não calculados"), now=now,
                         available=data.optional("circles") is not None))
    elif circles_at is not None and stale_after is not None and circles_at < stale_after:
        out.append(_step("circulos", status="desatualizado", detail=t("base atualizada depois"),
                         ts=circles_at, now=now, available=data.optional("circles") is not None))
    else:
        age = data.age_label(data.age_days(circles_at, now))
        detail = (tn(n_circles, "{n} círculo · {age}", "{n} círculos · {age}", age=age) if age
                  else tn(n_circles, "{n} círculo", "{n} círculos"))
        out.append(_step("circulos", status="ok", detail=detail, ts=circles_at, now=now,
                         available=data.optional("circles") is not None))

    # Ties
    ties_at = _meta_int(con, "ties_built_at")
    n_ties = _one(con, "SELECT COUNT(*) FROM ties") if "ties" in have else 0
    if ties_at is None and n_ties == 0:
        out.append(_step("lacos", status="nunca", detail=t("ainda não calculados"), now=now,
                         available=data.optional("ties") is not None))
    elif ties_at is not None and stale_after is not None and ties_at < stale_after:
        out.append(_step("lacos", status="desatualizado", detail=t("base atualizada depois"),
                         ts=ties_at, now=now, available=data.optional("ties") is not None))
    else:
        age = data.age_label(data.age_days(ties_at, now))
        out.append(_step("lacos", status="ok", detail=age or tn(n_ties, "{n} laço", "{n} laços"),
                         ts=ties_at, now=now, available=data.optional("ties") is not None))

    # Emails
    emails_at = _meta_int(con, "deliverability_refreshed_at")
    n_emails = _one(con, "SELECT COUNT(*) FROM email_status") if "email_status" in have else 0
    if emails_at is None and "email_status" in have:
        emails_at = _max_col(con, "email_status", "checked_at")
    if emails_at is None and n_emails == 0:
        out.append(_step("emails", status="nunca", detail=t("ainda não verificados"), now=now,
                         available=data.optional("deliverability") is not None))
    elif emails_at is not None and stale_after is not None and emails_at < stale_after:
        out.append(_step("emails", status="desatualizado", detail=t("base atualizada depois"),
                         ts=emails_at, now=now, available=data.optional("deliverability") is not None))
    elif emails_at is not None and (data.age_days(emails_at, now) or 0) > 30:
        out.append(_step("emails", status="desatualizado",
                         detail=data.age_label(data.age_days(emails_at, now)) or t("antigo"),
                         ts=emails_at, now=now, available=data.optional("deliverability") is not None))
    else:
        age = data.age_label(data.age_days(emails_at, now))
        out.append(_step("emails", status="ok", detail=age or t("em dia"), ts=emails_at, now=now,
                         available=data.optional("deliverability") is not None))

    # --- Local-model (GPU) steps: always show estimate and require confirmation ---
    top_ranked = (
        f"SELECT p.id, p.uid FROM closeness c JOIN people p ON p.id = c.person_id"
        f" WHERE p.is_me = 0 AND {data.PERSON_ONLY}"
        f" ORDER BY {data.RANK} DESC LIMIT 300"
    )
    n_top = _one(con, f"SELECT COUNT(*) FROM ({top_ranked})") if has_closeness else 0

    # Topics (embed + topics)
    topics_at = _meta_int(con, "topics_built_at")
    n_topics = _one(con, "SELECT COUNT(*) FROM topic_clusters WHERE label IS NOT NULL") if "topic_clusters" in have else 0
    unembedded = _one(con, "SELECT COUNT(*) FROM units WHERE vector IS NULL") if "units" in have else None
    topics_model = _model_name("topics", "LABEL_MODEL") or _model_name("embed", "MODEL")
    if topics_at is None and n_topics == 0:
        n_msgs = (_one(con, "SELECT COUNT(*) FROM messages") if "messages" in have else 0) + (
            _one(con, "SELECT COUNT(*) FROM chat_messages") if "chat_messages" in have else 0)
        est = max(1, min(60, math.ceil(n_msgs / 5000))) if n_msgs else 1
        out.append(_step("temas", status="nunca", detail=t("ainda não agrupados"), now=now,
                         estimate_min=est, model=topics_model, available=data.optional("topics") is not None))
    elif (unembedded or 0) > 0:
        est = max(1, math.ceil((unembedded or 0) / 2500) + 1)
        out.append(_step("temas", status="desatualizado",
                         detail=tn(unembedded, "{n} trecho novo", "{n} trechos novos"),
                         ts=topics_at, now=now, pending=unembedded, estimate_min=est,
                         model=topics_model, available=data.optional("topics") is not None))
    elif topics_at is not None and stale_after is not None and topics_at < stale_after:
        out.append(_step("temas", status="desatualizado", detail=t("base atualizada depois"),
                         ts=topics_at, now=now, estimate_min=2,
                         model=topics_model, available=data.optional("topics") is not None))
    else:
        age = data.age_label(data.age_days(topics_at, now))
        detail = (tn(n_topics, "{n} tema · {age}", "{n} temas · {age}", age=age) if age
                  else tn(n_topics, "{n} tema", "{n} temas"))
        out.append(_step("temas", status="ok", detail=detail,
                         ts=topics_at, now=now, estimate_min=1, model=topics_model,
                         available=data.optional("topics") is not None))

    # Stories
    story_mod = data.optional("story")
    story_limit = settings.get("story_people")
    stories_at = _meta_int(con, "stories_built_at")
    if stories_at is None and "person_story" in have:
        stories_at = _max_col(con, "person_story", "created_at")
    if story_mod is not None and has_closeness:
        st = _story_status(con, story_mod, story_limit)
        n_stories = int(st["written"])
        outdated_stories = int(st["outdated"])
        missing_stories = int(st["missing"])
        r_m, w_m = str(st["reader_model"]), str(st["model"])
        story_model = w_m if r_m == w_m else f"{r_m} · {w_m}"
    else:
        n_stories = _one(con, "SELECT COUNT(*) FROM person_story") if "person_story" in have else 0
        outdated_stories = 0
        missing_stories = 0
        story_model = _model_name("story")
    each = story_mod.seconds_each(con) if story_mod is not None else 0

    def minutes(stories: int) -> int:
        return max(1, round(stories * each / 60))

    if stories_at is None and n_stories == 0:
        est = minutes(missing_stories)
        detail = (tn(missing_stories, "{n} pessoa sem história", "{n} pessoas sem história")
                  if missing_stories else t("ainda não escritas"))
        out.append(_step("historias", status="nunca", detail=detail,
                         now=now, pending=missing_stories, estimate_min=est, model=story_model,
                         available=story_mod is not None))
    elif outdated_stories > 0 and missing_stories > 0:
        pending_stories = outdated_stories + missing_stories
        est = minutes(pending_stories)
        detail = tn(
            outdated_stories,
            "{n} atrasada · {missing} sem história",
            "{n} atrasadas · {missing} sem história",
            missing=i18n.fmt_num(missing_stories),
        )
        out.append(_step("historias", status="desatualizado", detail=detail,
                         ts=stories_at, now=now, pending=pending_stories, estimate_min=est,
                         model=story_model, available=story_mod is not None))
    elif outdated_stories > 0:
        est = minutes(outdated_stories)
        detail = tn(outdated_stories, "{n} história atrasada", "{n} histórias atrasadas")
        out.append(_step("historias", status="desatualizado", detail=detail,
                         ts=stories_at, now=now, pending=outdated_stories, estimate_min=est,
                         model=story_model, available=story_mod is not None))
    elif missing_stories > 0:
        est = minutes(missing_stories)
        out.append(_step("historias", status="desatualizado",
                         detail=t("{n} sem história", n=i18n.fmt_num(missing_stories)),
                         ts=stories_at, now=now, pending=missing_stories, estimate_min=est,
                         model=story_model, available=story_mod is not None))
    elif stories_at is not None and stale_after is not None and stories_at < stale_after and n_stories == 0:
        out.append(_step("historias", status="desatualizado", detail=t("base atualizada depois"),
                         ts=stories_at, now=now, estimate_min=2, model=story_model,
                         available=story_mod is not None))
    else:
        age = data.age_label(data.age_days(stories_at, now))
        detail = (tn(n_stories, "{n} escrita · {age}", "{n} escritas · {age}", age=age) if age
                  else tn(n_stories, "{n} escrita", "{n} escritas"))
        out.append(_step("historias", status="ok", detail=detail,
                         ts=stories_at, now=now, pending=0, estimate_min=1, model=story_model,
                         available=story_mod is not None))

    # Roles (model)
    tags_at = _meta_int(con, "tags_built_at")
    n_tags = _one(con, "SELECT COUNT(DISTINCT anchor) FROM person_tags") if "person_tags" in have else 0
    if tags_at is None and "person_tags" in have:
        tags_at = _max_col(con, "person_tags", "created_at")
    missing_tags = 0
    if n_top:
        if "person_tags" in have:
            missing_tags = _one(
                con,
                f"SELECT COUNT(*) FROM ({top_ranked}) t WHERE NOT EXISTS ("
                "  SELECT 1 FROM person_identities pi JOIN person_tags pt ON pt.anchor = pi.identity_id"
                "  WHERE pi.person_id = t.id)",
            )
        else:
            missing_tags = n_top
    tags_model = _model_name("tags")
    if tags_at is None and n_tags == 0:
        est = max(1, round(missing_tags * 10 / 60)) if missing_tags else 1
        detail = (tn(missing_tags, "{n} pessoa para classificar", "{n} pessoas para classificar")
                  if missing_tags else t("ainda não rodou"))
        out.append(_step("papeis", status="nunca", detail=detail,
                         now=now, pending=missing_tags, estimate_min=est, model=tags_model))
    elif missing_tags > 0:
        est = max(1, round(missing_tags * 10 / 60))
        out.append(_step("papeis", status="desatualizado",
                         detail=t("{n} sem papel do modelo", n=i18n.fmt_num(missing_tags)),
                         ts=tags_at, now=now, pending=missing_tags, estimate_min=est, model=tags_model))
    elif tags_at is not None and stale_after is not None and tags_at < stale_after:
        out.append(_step("papeis", status="desatualizado", detail=t("base atualizada depois"),
                         ts=tags_at, now=now, estimate_min=2, model=tags_model))
    else:
        age = data.age_label(data.age_days(tags_at, now))
        out.append(_step("papeis", status="ok", detail=age or t("em dia"), ts=tags_at, now=now,
                         pending=0, estimate_min=1, model=tags_model))

    # Companies (model)
    orgs_at = _meta_int(con, "orgs_built_at")
    n_orgs_judged = _one(con, "SELECT COUNT(*) FROM person_org") if "person_org" in have else 0
    if orgs_at is None and "person_org" in have:
        orgs_at = _max_col(con, "person_org", "created_at")
    pending_orgs = 0
    if has_closeness:
        if "person_org" in have:
            pending_orgs = _one(
                con,
                "SELECT COUNT(*) FROM closeness c JOIN people p ON p.id = c.person_id"
                " WHERE p.is_me = 0 AND NOT EXISTS ("
                "   SELECT 1 FROM person_identities pi JOIN person_org g ON g.anchor = pi.identity_id"
                "   WHERE pi.person_id = p.id)",
            )
        else:
            pending_orgs = _one(con, "SELECT COUNT(*) FROM closeness")
    orgs_model = _model_name("orgs")
    if orgs_at is None and n_orgs_judged == 0:
        est = max(1, round(pending_orgs * 3 / 60)) if pending_orgs else 1
        detail = (tn(pending_orgs, "{n} contato para examinar", "{n} contatos para examinar")
                  if pending_orgs else t("ainda não rodou"))
        out.append(_step("empresas", status="nunca", detail=detail,
                         now=now, pending=pending_orgs, estimate_min=est, model=orgs_model))
    elif pending_orgs > 0:
        est = max(1, round(pending_orgs * 3 / 60))
        out.append(_step("empresas", status="desatualizado",
                         detail=t("{n} por examinar", n=i18n.fmt_num(pending_orgs)),
                         ts=orgs_at, now=now, pending=pending_orgs, estimate_min=est, model=orgs_model))
    else:
        age = data.age_label(data.age_days(orgs_at, now))
        out.append(_step("empresas", status="ok", detail=age or t("em dia"), ts=orgs_at, now=now,
                         pending=0, estimate_min=1, model=orgs_model))

    # Duplicate judge
    judge_model = _model_name("resolve")
    if "match_candidates" not in have:
        out.append(_step("juiz", status="nunca", detail=t("sem pares calculados"), now=now,
                         estimate_min=1, model=judge_model, available=data.optional("resolve") is not None))
    else:
        unjudged = _one(
            con, "SELECT COUNT(*) FROM match_candidates WHERE status = 'pending' AND p_judge IS NULL AND prior >= 0.40"
        )
        judged_at = _max_col(con, "match_candidates", "created_at")
        if unjudged > 0:
            est = max(1, round(unjudged * 2 / 60))
            out.append(_step("juiz", status="desatualizado",
                             detail=tn(unjudged, "{n} par sem juiz", "{n} pares sem juiz"),
                             ts=judged_at, now=now, pending=unjudged, estimate_min=est,
                             model=judge_model, available=data.optional("resolve") is not None))
        else:
            out.append(_step("juiz", status="ok", detail=t("todos julgados"), ts=judged_at, now=now,
                             pending=0, estimate_min=0, model=judge_model,
                             available=data.optional("resolve") is not None))

    return out


# ---------------------------------------------------------------- execution


def _recut_if_stale(con) -> int:
    """Re-slice `messages.body_new` from stored bodies when `data_languages` changed."""
    from .. import ingest

    if "messages" not in data.tables(con):
        return 0
    if ingest.body_new_stale(con):
        return ingest.recut_bodies(con)
    return 0


def _run_identify(con) -> None:
    from .. import cli, identity

    tables = data.tables(con)
    if "messages" not in tables:
        return
    try:
        cli.main(["identify"])
    except SystemExit:
        # Demo or seedless DB where `me` lives in SQLite without config.json: still recompute flags/stats.
        if (db.get_meta(con, "ingest_state") in (None, "done")
                and "label_kinds" in tables
                and con.execute(f"SELECT 1 FROM me WHERE {identity.MINE} LIMIT 1").fetchone()):
            _recut_if_stale(con)
            identity._derive(con)
        else:
            raise


def _refresh_ask(con) -> None:
    """Ask's index follows the base a step just rebuilt (its words only: no model here)."""
    from .. import memoria

    memoria.refresh(con=con)


def _auto_transcribe_voice(con, on_progress=None, should_stop=None) -> dict | None:
    """Optional end-of-update voice transcription (`voice_auto`): never fails the update chain."""
    if not settings.get("voice_auto"):
        return None
    try:
        from . import voice_api

        return voice_api.run_auto_for_update(con, on_progress=on_progress, should_stop=should_stop)
    except (Exception, SystemExit) as exc:
        data.log(t("transcrição automática de voz falhou ({error})", error=type(exc).__name__))
        return {"why": "transcribe_failed", "error": type(exc).__name__, "done": 0}


def _main_base() -> bool:
    """Is the web on the owner's own base? Only that one imports the files in sources/:
    a demo or scratch base must never receive the real archive."""
    from .. import paths

    if demo_mode.active():
        return False
    return str(db.DB) != ":memory:" and Path(db.DB).resolve() == (paths.DATA / "contacts.db").resolve()


@contextlib.contextmanager
def _marking_imported(con):
    """Remember which files on disk are now in the base, for the sources read inside. One that
    was not read (a broken file, a source this step does not touch) keeps the mark it had, so
    a file waiting to be imported goes on being offered."""
    from .. import intake

    began = int(time.time())
    try:
        yield
    finally:
        if con is not None:
            before = dict(con.execute("SELECT key, value FROM meta WHERE key LIKE 'intake_fp:%'"))
            intake.mark_imported_fingerprints(con)
            for item in intake.CATALOG:
                stamp = _meta_int(con, "ingested_at" if item["key"] == "gmail" else f"imported_at:{item['db_key']}")
                mark = f"intake_fp:{item['key']}"
                if stamp is not None and stamp >= began:
                    continue
                if mark in before:
                    db.set_meta(con, mark, before[mark])
                else:
                    con.execute("DELETE FROM meta WHERE key = ?", (mark,))
            con.commit()


def run_step(con, key: str, on_progress=None, should_stop=None) -> None:
    """Execute one update step synchronously. Monkeypatched in tests for heavy/GPU steps."""
    from .. import circles, cli, closeness, extract, ingest, interactions, orgs, ties

    if demo_mode.active():
        if key in ("extrair", "indexar", "importar"):
            raise actions.BadRequest(demo_mode.import_error(), code="demo_mode")
        if key in ("emails_dns", "enrich_gravatar", "enrich_github", "enrich_website"):
            raise actions.BadRequest(demo_mode.outbound_error(), code="demo_mode")

    if key == "extrair":
        if not _main_base():
            raise actions.BadRequest(t("esta base não é a principal: extrair o e-mail só na base principal"))

        def _ext_prog(done_b: int, total_b: int) -> None:
            if on_progress is None:
                return
            frac = (done_b / total_b) if total_b > 0 else 0.0
            if total_b < 2**30:
                detail = t("Extraindo e-mail: {done} MB de {total} MB…",
                           done=i18n.fmt_num(done_b / 2**20, 0), total=i18n.fmt_num(total_b / 2**20, 0))
            else:
                detail = t("Extraindo e-mail: {done} GB de {total} GB…",
                           done=i18n.fmt_num(done_b / 2**30, 2), total=i18n.fmt_num(total_b / 2**30, 2))
            on_progress(frac, detail)

        with extract.using_progress(_ext_prog if on_progress is not None else None):
            cli.main(["extract"])
    elif key == "indexar":
        if not _main_base():
            raise actions.BadRequest(t("esta base não é a principal: indexar o e-mail só na base principal"))

        def _ing_prog(done_b: int, total_b: int, n_msgs: int) -> None:
            if on_progress is None:
                return
            frac = (done_b / total_b) if total_b > 0 else 0.0
            detail = tn(
                n_msgs,
                "Indexando e-mail: {n} mensagem ({pct})…",
                "Indexando e-mail: {n} mensagens ({pct})…",
                pct=i18n.fmt_pct(frac),
            )
            on_progress(frac, detail)

        with _marking_imported(con), ingest.using_progress(_ing_prog if on_progress is not None else None):
            cli.main(["ingest"])
    elif key == "identificar":
        if con is not None:
            _run_identify(con)
    elif key == "importar":
        if not _main_base():
            raise actions.BadRequest(t("esta base não é a principal: importar as fontes só na base principal"))
        with _marking_imported(con):
            cli.main(["import"])
    elif key == "identify":
        from .. import text_index

        _run_identify(con)
        cli.main(["people"])
        text_index.sync(con)
        _refresh_ask(con)
    elif key == "pessoas":
        from .. import text_index

        if "messages" in data.tables(con):
            _recut_if_stale(con)
            if _me_needs_identify(con):
                _run_identify(con)
        cli.main(["people"])
        text_index.sync(con)
        _refresh_ask(con)
    elif key == "matches":
        if data.optional("resolve") is not None:
            cli.main(["matches"])
            cli.main(["people"])   # with the links just made, as `contacts atualizar` does
            _refresh_ask(con)      # people were joined: the passages name who they are now
    elif key in ("emails", "emails_dns"):
        if data.optional("deliverability") is not None:
            use_dns = bool(settings.get("online.dns")) and not demo_mode.active()
            cli.main(["emails", "--dns"] if use_dns else ["emails"])
    elif key == "circulos":
        if con is not None and "people" not in data.tables(con):
            raise SystemExit(circles.no_people_message())
        if con is not None and {"person_identities", "chat_threads", "chat_messages"} <= data.tables(con):
            interactions.ensure(con)
        closeness.build(con)   # the circles stand on closeness, whose rule is in the same preferences
        circles.build(con, thread_weight=circles.OWNER_THREAD_WEIGHT, name_with_model=False)
    elif key == "lacos":
        ties.build(con)
    elif key == "orgs_regras":
        if con is not None and "people" not in data.tables(con):
            raise SystemExit(t("As pessoas ainda não foram reunidas: abra a tela Fontes e atualize a etapa Pessoas antes."))
        orgs.name_rules(con)
        orgs.person_name_guard(con)
        closeness.build(con)
    elif key == "atualizar_rapido":
        if _main_base():
            with contextlib.suppress(SystemExit):   # one file missing or broken: its old rows stay
                with _marking_imported(con):
                    cli.main(["import"])
        if "messages" in data.tables(con):
            _recut_if_stale(con)
            if _me_needs_identify(con):
                _run_identify(con)
        cli.main(["people"])
        if data.optional("resolve") is not None:
            cli.main(["matches"])
            cli.main(["people"])
        if data.optional("deliverability") is not None:
            use_dns = bool(settings.get("online.dns")) and not demo_mode.active()
            cli.main(["emails", "--dns"] if use_dns else ["emails"])
        if data.optional("circles") is not None:
            circles.build(con, thread_weight=circles.OWNER_THREAD_WEIGHT, name_with_model=False)
        if data.optional("roles_estimate") is not None:
            cli.main(["papeis-estimar"])
        if data.optional("relations") is not None:
            cli.main(["relacoes"])
        from .. import text_index

        def _fast_voice_prog(done_n: int, total_n: int) -> None:
            if on_progress is not None:
                on_progress((done_n / total_n) if total_n > 0 else 0.0, _voice_detail(done_n, total_n))

        _auto_transcribe_voice(con, on_progress=_fast_voice_prog, should_stop=should_stop)
        text_index.sync(con)
        _refresh_ask(con)
    elif key == "enrich_gravatar":
        cli.main(["enrich", "--provider", "gravatar"])
    elif key == "enrich_github":
        cli.main(["enrich", "--provider", "github"])
    elif key == "enrich_website":
        cli.main(["enrich", "--provider", "website"])
    elif key == "temas":
        from .. import ollama

        with ollama.logged_step("temas", con):
            cli.main(["embed"])
            cli.main(["topics"])
    elif key == "historias":
        from .. import ollama

        with ollama.logged_step("historias", con, lazy=True):
            cli.main(["story", "--limit", str(settings.get("story_people"))])
    elif key == "papeis":
        from .. import ollama

        with ollama.logged_step("papeis", con, lazy=True):
            cli.main(["tag", "--limit", "300", "--incertos", "50"])
    elif key == "empresas":
        from .. import ollama

        with ollama.logged_step("empresas", con, lazy=True):
            cli.main(["orgs", "--todos"])
    elif key == "juiz":
        from .. import ollama

        with ollama.logged_step("juiz", con):
            cli.main(["judge", "--limit", "5000"])
    else:
        raise actions.BadRequest(t("etapa desconhecida: {step}", step=key))


def fast_chain_info() -> list[dict]:
    """Ordered fast steps run by "Atualizar tudo" (`tudo_rapido`), for the confirmation dialog,
    each with whether it consults the internet under the current preferences."""
    return [{"key": k, "label": t(STEP_INFO[k][0]), "online": is_online(k)} for k in FAST_CHAIN]


def run_backup() -> dict | None:
    """Back up next to `db.DB` before a screen update (skipping only in-memory databases):
    the owner's decisions every time, the whole database once a day. Clicks follow one
    another, so the day's first database copy is kept rather than replaced by each click
    (`contacts backup` and `contacts atualizar` still replace it). Monkeypatched in tests."""
    from .. import backup as backup_mod

    if str(db.DB) == ":memory:":
        return None
    return backup_mod.backup(keep_today=True)


def stop_asked(stop_event) -> Callable[[], bool]:
    """Whether the owner asked this job to stop, or the app's window is closing."""
    from . import desktop_api

    return lambda: stop_event.is_set() or bool(
        desktop_api.SHELL is not None and desktop_api.SHELL.leaving.is_set())


def backup_first() -> None:
    """The copy made before a job changes anything: without it, nothing is changed."""
    try:
        run_backup()
    except SystemExit as exc:
        if exc.code in (0, None):
            return
        reason = exc.code if isinstance(exc.code, str) else t("código {code}", code=exc.code)
    except Exception as exc:
        reason = type(exc).__name__
    else:
        return
    raise SystemExit(t("A cópia de segurança falhou ({reason}); nada foi mudado.", reason=reason))


def run_steps(job_con, progress, ordered: list[str], total: int, should_stop, *,
              allow_import_warn: bool, after_step=None) -> tuple[list[str], list[str]]:
    """Run `ordered` inside a job, telling the page where it is, until done or asked to stop.
    Returns the names of the steps done and the warnings of an import that went on without a
    source. `after_step(key)` is called after each step that worked."""
    done_labels: list[str] = []
    warnings: list[str] = []
    accepted = inspect.signature(run_step).parameters   # a test's stand-in may take neither
    for idx, key in enumerate(ordered):
        if should_stop():
            break
        step_label = t(STEP_INFO[key][0])
        progress(idx, total, t("Etapa {step}/{total}: {label}…", step=idx + 1, total=total, label=step_label))

        def _sub(frac: float, detail_text: str, base_idx: int = idx) -> None:
            clamped = max(0.0, min(0.99, float(frac)))
            progress(round(base_idx + clamped, 3), total, detail_text)

        call_kw = {k: v for k, v in (("on_progress", _sub), ("should_stop", should_stop)) if k in accepted}
        try:
            run_step(job_con, key, **call_kw)
        except SystemExit as exc:
            if not (allow_import_warn and key == "importar"):
                raise
            warnings.append(str(exc))
            continue
        if after_step is not None:
            after_step(key)
        done_labels.append(step_label)
    return done_labels, warnings


def _voice_detail(done_n: int, total_n: int) -> str:
    return t("Transcrevendo mensagens de voz novas ({done} de {total})…",
             done=i18n.fmt_num(done_n), total=i18n.fmt_num(total_n))


def transcribe_new_voice(job_con, progress, at: int, total: int, should_stop) -> dict | None:
    """The new voice messages, at the end of a job, when the preferences ask for it."""
    if not settings.get("voice_auto") or should_stop():
        return None
    progress(at, total, t("Transcrevendo mensagens de voz novas…"))
    return _auto_transcribe_voice(job_con, should_stop=should_stop,
                                  on_progress=lambda done_n, total_n: progress(at, total, _voice_detail(done_n, total_n)))


def job_result(ordered: list[str], done_labels: list[str], warnings: list[str], *, stopped: bool) -> dict:
    """What the page shows when the job ends."""
    if stopped:
        return {"steps": ordered, "stopped": True, "message": t("Atualização interrompida."), "warnings": warnings}
    done_text = ", ".join(done_labels) if done_labels else t("concluído")
    if warnings:
        summary = t("Pronto: {done}. Aviso na importação ({warning}).", done=done_text, warning=warnings[0])
    else:
        summary = t("Pronto: {done}.", done=done_text)
    return {"steps": ordered, "message": summary, "warnings": warnings}


def start_steps(steps: list[str], label: str, *, allow_import_warn: bool = False,
                meta: dict | None = None, do_backup: bool = True,
                auto_voice: bool = False) -> dict:
    """Queue a single background job that backs up the database first and runs `steps` in order."""
    import threading

    ordered = list(dict.fromkeys(steps))
    if not ordered:
        raise actions.BadRequest(t("nenhuma etapa para rodar"))
    stop_event = threading.Event()
    should_stop = stop_asked(stop_event)

    def work(job_con, progress):
        total = len(ordered)
        if do_backup:
            progress(0, total, t("Cópia de segurança…"))
            backup_first()
        done_labels, warnings = run_steps(job_con, progress, ordered, total, should_stop,
                                          allow_import_warn=allow_import_warn)
        if auto_voice:
            vres = transcribe_new_voice(job_con, progress, total, total, should_stop)
            if (vres or {}).get("done", 0) > 0:
                try:
                    from .. import text_index

                    text_index.sync(job_con)
                    _refresh_ask(job_con)
                except (Exception, SystemExit) as exc:
                    data.log(t("índice após transcrição de voz falhou ({error})", error=type(exc).__name__))
        # a step that only warned (an import missing one source) was run all the same
        stopped = should_stop() and len(done_labels) + len(warnings) < len(ordered)
        if not stopped:
            progress(total, total, t("Pronto."))
        return job_result(ordered, done_labels, warnings, stopped=stopped)

    job = JOBS.start(label, work, meta=meta or {"kind": "update", "steps": ordered}, stop_event=stop_event)
    return {"job": job["id"]}


@route("GET", "/api/sources/status")
def get_sources_status(con, query, body):
    src = data.sources(con)
    return {"steps": steps_status(con, src["sources"]), "fast_chain": fast_chain_info(),
            "running_job": _public_job(con, JOBS.running())}


@route("POST", "/api/sources/run")
def post_sources_run(con, query, body):
    """Run one update step or the full fast chain (`tudo_rapido`), one job at a time.
    Local-model (GPU) steps and `tudo_rapido` require explicit `confirm: true`."""
    raw_steps = body.get("steps")
    raw_step = body.get("step")
    if raw_steps is not None:
        if not isinstance(raw_steps, list) or not raw_steps or not all(isinstance(s, str) for s in raw_steps):
            raise actions.BadRequest(t("etapas inválidas"))
        requested = list(raw_steps)
    elif isinstance(raw_step, str) and raw_step:
        requested = [raw_step]
    else:
        raise actions.BadRequest(t("escolha o que atualizar"))

    if requested == ["tudo_rapido"]:
        if body.get("confirm") is not True:
            raise actions.BadRequest(t("confirme antes de atualizar tudo"))
        steps_fast = [s for s in FAST_CHAIN if s != "importar"] if demo_mode.active() else list(FAST_CHAIN)
        return start_steps(steps_fast, t("atualizar tudo (passos rápidos)"),
                           allow_import_warn=True, meta={"kind": "sources", "steps": steps_fast},
                           auto_voice=True)

    if demo_mode.active():
        for s in requested:
            if s in ("extrair", "indexar", "importar"):
                raise actions.BadRequest(demo_mode.import_error(), code="demo_mode")
            if s in ("emails_dns", "enrich_gravatar", "enrich_github", "enrich_website"):
                raise actions.BadRequest(demo_mode.outbound_error(), code="demo_mode")

    bad = [s for s in requested if s not in SOURCES_STEPS]
    if bad:
        raise actions.BadRequest(t("etapa desconhecida: {step}", step=bad[0]))

    needs_confirm = any(STEP_INFO[s][2] for s in requested)
    if needs_confirm and body.get("confirm") is not True:
        raise actions.BadRequest(t("confirme antes de rodar um trabalho com o modelo local"))

    label = (t(STEP_INFO[requested[0]][0]) if len(requested) == 1
             else tn(len(requested), "atualizar {n} etapa", "atualizar {n} etapas"))
    return start_steps(requested, label, meta={"kind": "sources", "steps": requested})
