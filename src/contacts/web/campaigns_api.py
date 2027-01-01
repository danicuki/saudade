"""Campaign routes: create something to share, see who should get it, draft, mark.

Everything goes through `contacts.campaigns` (who is suggested and why, drafts,
statuses, the contact log, do-not-contact); this file only turns its functions
into routes. Choosing people embeds the content with the local model and drafting
a tier takes minutes, so both run as background jobs the page polls.
"""

from __future__ import annotations

import re
import time
import urllib.parse

from .. import demo_mode, i18n
from . import actions, data
from .server import JOBS, route

_ARTICLE_ERRORS = {
    "o link precisa começar com http:// ou https://": i18n.N_("o link precisa começar com http:// ou https://"),
    "não encontrei esse site": i18n.N_("não encontrei esse site"),
    "esse link não é de um site público": i18n.N_("esse link não é de um site público"),
    "muitos redirecionamentos nesse link": i18n.N_("muitos redirecionamentos nesse link"),
    "não consegui abrir esse link": i18n.N_("não consegui abrir esse link"),
    "a página quase não tem texto (talvez peça login); cole o texto à mão": i18n.N_(
        "a página quase não tem texto (talvez peça login); cole o texto à mão"
    ),
}
_RE_SITE_STATUS = re.compile(r"^o site respondeu (\d+)$")


def _localize_article_error(msg: str) -> str:
    if msg in _ARTICLE_ERRORS:
        return i18n.t(_ARTICLE_ERRORS[msg])
    if m := _RE_SITE_STATUS.match(msg):
        return i18n.t("o site respondeu {status}", status=m.group(1))
    return msg


def _module():
    return actions.need("campaigns", "create", "suggest", "entries", "list_campaigns")


def _campaign(con, cid: int) -> dict:
    row = con.execute("SELECT id, created_at, title, kind, url, body, language, status FROM campaigns WHERE id = ?",
                      (cid,)).fetchone()
    if not row:
        raise actions.NotFound(cid)
    return dict(zip(("id", "created_at", "title", "kind", "url", "body", "language", "status"), row))


def _pace(campaigns, con) -> dict | None:
    """E-mails marked as sent today, against the daily goal: a hint for the owner, never a block."""
    if not hasattr(campaigns, "sent_today"):
        return None
    return {"today": campaigns.sent_today(con), "goal": list(campaigns.SEND_GOAL), "hint": campaigns.SEND_HINT}


def list_campaigns(con) -> dict:
    campaigns = _module()
    out = {"available": True, "items": campaigns.list_campaigns(con), "kinds": list(campaigns.KINDS)}
    if pace := _pace(campaigns, con):
        out["pace"] = pace
    if hasattr(campaigns, "accepted_people"):
        out["accepted"] = campaigns.accepted_people(con)
    return out


@route("GET", "/api/campaigns", kept=True)
def get_campaigns(con, query, body):
    return list_campaigns(con)


def _start_suggest(cid: int) -> dict:
    campaigns = _module()

    def work(job_con, progress):
        return campaigns.suggest(job_con, cid)

    return JOBS.start(i18n.t("campanha {cid}: escolher pessoas", cid=cid), work,
                      meta={"campaign": cid, "kind": "suggest"})


@route("POST", "/api/campaigns/read-link")
def post_read_link(con, query, body):
    """The owner's piece read from its link (title, text, language), to fill the form."""
    if demo_mode.active():
        raise actions.BadRequest(demo_mode.outbound_error(), code="demo_mode")
    from .. import article
    try:
        return article.read(con, body.get("url") or "")
    except (ValueError, RuntimeError) as exc:
        raise actions.BadRequest(_localize_article_error(str(exc)), code="read_link_failed")


def _valid_url(raw) -> str | None:
    """Only http:// and https:// URLs with a host are accepted (empty -> None)."""
    url = str(raw or "").strip()
    if not url:
        return None
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise actions.BadRequest(i18n.t("o link precisa começar com http:// ou https://"), code="invalid_url")
    return url


@route("POST", "/api/campaigns")
def post_campaign(con, query, body):
    campaigns = _module()
    title = str(body.get("title") or "").strip()
    kind = body.get("kind")
    if not title:
        raise actions.BadRequest(i18n.t("dê um título"), code="missing_title")
    if kind not in campaigns.KINDS:
        raise actions.BadRequest(i18n.t("tipo inválido"), code="invalid_kind")
    text = str(body.get("body") or "").strip()
    if len(text) > 200_000:
        raise actions.BadRequest(i18n.t("texto grande demais"), code="text_too_long")
    main_url = _valid_url(body.get("url"))
    language = str(body.get("language") or "").strip() or None
    if language is None and hasattr(campaigns, "campaign_language"):
        language = campaigns.campaign_language(title, text)   # "detectar": decided here, so it can be checked
    versions = {}
    other = str(body.get("other_language") or "").strip()
    other_title, other_url = str(body.get("other_title") or "").strip(), _valid_url(body.get("other_url"))
    if other_title or other_url:
        if not other:
            raise actions.BadRequest(i18n.t("escolha a língua da outra versão"), code="missing_other_language")
        if other == language:
            raise actions.BadRequest(
                i18n.t("a outra versão está marcada na mesma língua do original ({language}); "
                       "escolha a língua certa de cada uma", language=i18n.label("language", language)),
                code="duplicate_language",
            )
        versions[other] = {"title": other_title or title, "url": other_url}
    # Choosing people is a job, and only one runs at a time: refuse before creating
    # anything, so a retry never leaves an empty duplicate behind.
    if busy := JOBS.running():
        raise actions.BadRequest(
            i18n.t("já há um trabalho rodando: {label}. Espere terminar para criar a campanha.", label=busy["label"]),
            code="job_running",
        )
    try:
        cid = campaigns.create(con, title, kind, url=main_url, body=text or None,
                               language=language, versions=versions)
    except ValueError as exc:
        raise actions.BadRequest(str(exc), code="invalid_campaign")
    try:
        job = _start_suggest(cid)
    except actions.BadRequest:
        campaigns.delete(con, cid)  # another job started in between: leave nothing half-made
        raise
    return {"id": cid, "job": job["id"]}


def _subject(campaigns, campaign: dict, entry: dict) -> str:
    """The e-mail subject, the same for the e-mail app and for Gmail: the draft's, else the
    title of the version this person gets (their language; for an owner-written draft with
    none recorded, the language it is written in; else the original)."""
    if hasattr(campaigns, "subject_for"):
        return campaigns.subject_for(campaign, entry)
    if entry.get("subject"):
        return entry["subject"]
    if campaign.get("versions") and hasattr(campaigns, "version_for"):
        return campaigns.version_for(campaign["versions"], entry.get("language"), campaign["language"])[1]["title"]
    return campaign["title"]


def _full(campaigns, con, cid: int) -> dict:
    campaign = _campaign(con, cid)
    campaign["versions"] = campaigns.versions(con, cid) if hasattr(campaigns, "versions") else {}
    return campaign


def _public(campaigns, campaign: dict, entry: dict) -> dict:
    """One person's row for the page: both send links carry the same subject."""
    entry.pop("person_id", None)
    if entry["channel"] == "email" and entry["address"]:
        subject = _subject(campaigns, campaign, entry)
        entry["link"] = campaigns.compose_link("email", entry["address"], subject, entry.get("draft") or "")
        entry["gmail"] = campaigns.compose_link("gmail", entry["address"], subject, entry.get("draft") or "")
    return entry


def _groups():
    """The group-chat suggestions (campaign_groups), or None while that module is missing."""
    try:
        return actions.need("campaign_groups", "entries", "left_out", "member_groups", "set_status")
    except actions.Unavailable:
        return None


@route("GET", r"/api/campaigns/(?P<cid>\d{1,9})")
def get_campaign(con, query, body, cid):
    campaigns = _module()
    cid = int(cid)
    campaign = _full(campaigns, con, cid)
    people = [_public(campaigns, campaign, e) for e in campaigns.entries(con, cid)]
    groups, groups_left = [], []
    if module := _groups():
        groups, groups_left = module.entries(con, cid), module.left_out(con, cid)
        by_uid = module.member_groups(con, cid)
        for e in people:   # "também no grupo X" on their own card
            e["groups"] = by_uid.get(e["uid"], [])
    job = JOBS.running()
    left_out = campaigns.left_out_people(con, cid) if hasattr(campaigns, "left_out_people") else []
    over_cap: dict[str, int] = {}
    for group in left_out:
        if group.get("reason_code") == "over_cap" or (
            "reason_code" not in group and group["reason"] == getattr(campaigns, "OVER_CAP", None)
        ):
            for person in group["people"]:
                over_cap[person["tier"]] = over_cap.get(person["tier"], 0) + 1
    tier_labels = campaigns.tier_labels() if hasattr(campaigns, "tier_labels") else campaigns.TIER_LABEL
    skip_reasons = campaigns.skip_reasons() if hasattr(campaigns, "skip_reasons") else list(
        getattr(campaigns, "SKIP_REASONS", ())
    )
    out = {"available": True, "campaign": campaign, "people": people,
           "tiers": list(campaigns.TIERS), "tier_labels": tier_labels,
           "job": job["id"] if job and job.get("meta", {}).get("campaign") == cid else None,
           "left_out": left_out, "over_cap": over_cap,
           "skip_reasons": skip_reasons,
           "groups": groups, "groups_left_out": groups_left}
    if pace := _pace(campaigns, con):
        out["pace"] = pace
    return out


@route("POST", r"/api/campaigns/(?P<cid>\d{1,9})/suggest")
def post_suggest(con, query, body, cid):
    _campaign(con, int(cid))
    return {"job": _start_suggest(int(cid))["id"]}


UID = re.compile(r"[\w-]{1,40}")


@route("POST", r"/api/campaigns/(?P<cid>\d{1,9})/people")
def post_include(con, query, body, cid):
    """The owner adds a person himself (`uid`, optional `tier`): someone he invited in person,
    or a past romance who is a friend today. Never someone marked "não contatar" or blocked."""
    campaigns = actions.need("campaigns", "include")
    cid = int(cid)
    _campaign(con, cid)
    uid, tier = body.get("uid"), body.get("tier") or "proximos"
    if not isinstance(uid, str) or not UID.fullmatch(uid):
        raise actions.BadRequest(i18n.t("pessoa inválida"), code="invalid_person")
    if tier not in campaigns.TIERS:
        raise actions.BadRequest(i18n.t("faixa inválida"), code="invalid_tier")
    try:
        entry = campaigns.include(con, cid, uid, tier)
    except KeyError:
        raise actions.NotFound(uid)
    except ValueError as exc:
        raise actions.BadRequest(str(exc), code="cannot_include")
    return _public(campaigns, _full(campaigns, con, cid), entry)


@route("POST", r"/api/campaigns/(?P<cid>\d{1,9})/people/(?P<uid>[\w-]{1,40})")
def post_campaign_person(con, query, body, cid, uid):
    """The owner's edit (`draft`, `subject`), decision (`status`, with an optional `note`: why
    he skipped; 'aceitou' records consent to the newsletter, with the `subscribe_email` the
    person gave, if any) or `consent: false` (withdraws it, in every campaign)."""
    campaigns = actions.need("campaigns", "set_status", "set_draft")
    cid = int(cid)
    if not con.execute("SELECT 1 FROM campaign_people WHERE campaign_id = ? AND uid = ?", (cid, uid)).fetchone():
        raise actions.NotFound(uid)
    note = body.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        raise actions.BadRequest(i18n.t("motivo inválido (até 300 letras)"), code="invalid_note")
    note = (note or "").strip() or None
    address = body.get("subscribe_email")
    if address is not None:
        if not isinstance(address, str) or (address.strip() and not campaigns.valid_email(address.strip())):
            raise actions.BadRequest(i18n.t("e-mail inválido"), code="invalid_email")
    try:
        if "draft" in body:
            draft, subject = body.get("draft"), body.get("subject")
            if not isinstance(draft, str) or len(draft) > 20_000 or (subject is not None and not isinstance(subject, str)):
                raise actions.BadRequest(i18n.t("rascunho inválido"), code="invalid_draft")
            campaigns.set_draft(con, cid, uid, draft, subject)
        if "status" in body:
            if body["status"] not in campaigns.STATUSES:
                raise actions.BadRequest(i18n.t("estado inválido"), code="invalid_status")
            if demo_mode.active() and body["status"] in ("enviado", "respondeu", "aceitou"):
                raise actions.BadRequest(demo_mode.campaign_send_error(), code="demo_mode")
            campaigns.set_status(con, cid, uid, body["status"], note)
        if address is not None:
            campaigns.set_subscribe_email(con, cid, uid, address)
        if "consent" in body:
            if body["consent"] is not False:
                raise actions.BadRequest(i18n.t("para registrar o consentimento, marque 'aceitou'"),
                                         code="invalid_consent")
            actions.need("campaigns", "withdraw_consent").withdraw_consent(con, None, uid)
    except ValueError as exc:   # e.g. someone who may no longer be contacted can only be skipped
        raise actions.BadRequest(str(exc), code="invalid_change")
    entry = next(e for e in campaigns.entries(con, cid) if e["uid"] == uid)
    return _public(campaigns, _full(campaigns, con, cid), entry)


def _valid_group_key(key) -> bool:
    """Non-empty group key up to 300 chars without control characters (allows Signal
    base64 '=' padding and punctuation in title-fallback keys)."""
    return isinstance(key, str) and 1 <= len(key) <= 300 and not any(ord(c) < 32 or ord(c) == 127 for c in key)


def _group_key(con, cid: int, key) -> str:
    if not _valid_group_key(key) or not con.execute(
            "SELECT 1 FROM campaign_groups WHERE campaign_id = ? AND thread_key = ?", (cid, key)).fetchone():
        raise actions.NotFound(str(key)[:40])
    return key


@route("POST", r"/api/campaigns/(?P<cid>\d{1,9})/groups")
def post_campaign_group(con, query, body, cid):
    """The owner's edit of a group's draft (`draft`) or decision (`status`: enviado marks every
    member as contacted and skips their own pending rows; leaving it undoes that; pulado, with
    an optional `note`). The group is named by its stable `key`."""
    module = actions.need("campaign_groups", "set_status", "set_draft", "entries")
    cid = int(cid)
    _campaign(con, cid)
    key = _group_key(con, cid, body.get("key"))
    note = body.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        raise actions.BadRequest(i18n.t("motivo inválido (até 300 letras)"), code="invalid_note")
    out = {}
    try:
        if "draft" in body:
            if not isinstance(body["draft"], str) or len(body["draft"]) > 20_000:
                raise actions.BadRequest(i18n.t("rascunho inválido"), code="invalid_draft")
            module.set_draft(con, cid, key, body["draft"])
        if "status" in body:
            if body["status"] not in module.STATUSES:
                raise actions.BadRequest(i18n.t("estado inválido"), code="invalid_status")
            if demo_mode.active() and body["status"] == "enviado":
                raise actions.BadRequest(demo_mode.campaign_send_error(), code="demo_mode")
            out = module.set_status(con, cid, key, body["status"], (note or "").strip() or None)
    except ValueError as exc:   # someone in the group may no longer be reached: only skipping
        raise actions.BadRequest(str(exc), code="invalid_change")
    group = next(g for g in module.entries(con, cid) if g["key"] == key)
    return {**group, **out}


def _export(con, cid: int | None) -> dict:
    """The Substack import file: only the e-mails of people who agreed to receive the
    newsletter (consent), nothing else; who accepted but has no address to export is listed
    by name for the owner's page. Built here, downloaded by the page; nothing leaves the machine."""
    if demo_mode.active():
        raise actions.BadRequest(demo_mode.campaign_send_error(), code="demo_mode")
    import csv
    import io

    campaigns = actions.need("campaigns", "substack_emails")
    emails, skipped = campaigns.substack_emails(con, cid)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["email"])
    writer.writerows([e] for e in emails)
    names = {}
    if skipped and "people" in data.tables(con):
        names = dict(con.execute(f"SELECT uid, name FROM people WHERE uid IN ({','.join('?' * len(skipped))})",
                                 [uid for uid, _ in skipped]))
    filename = campaigns.substack_path(cid).name if hasattr(campaigns, "substack_path") else "substack.csv"
    return {"n": len(emails), "csv": out.getvalue(), "filename": filename,
            "skipped": [{"uid": uid, "name": names.get(uid), "reason": reason} for uid, reason in skipped]}


@route("GET", r"/api/campaigns/(?P<cid>\d{1,9})/substack")
def get_substack(con, query, body, cid):
    """This campaign's Substack file (see `_export`)."""
    cid = int(cid)
    _campaign(con, cid)
    return _export(con, cid)


@route("GET", "/api/campaigns/substack")
def get_substack_all(con, query, body):
    """Everyone who accepted, in any campaign, once each (see `_export`)."""
    _module()
    return _export(con, None)


def _merge_draft_results(people_res: dict, groups_res: dict) -> dict:
    """Merge batch draft counts and optional `language_fallbacks` lists from people + groups."""
    out: dict = {}
    fallbacks: dict[tuple[str, str], int] = {}
    for src in (people_res, groups_res):
        for k, v in (src or {}).items():
            if k == "language_fallbacks":
                for item in v or ():
                    pair = (item["requested"], item["used"])
                    fallbacks[pair] = fallbacks.get(pair, 0) + int(item.get("n") or 0)
            elif isinstance(v, (int, float)):
                out[k] = out.get(k, 0) + v
    if fallbacks:
        out["language_fallbacks"] = [
            {"requested": req, "used": used, "n": n} for (req, used), n in sorted(fallbacks.items())
        ]
    return out


@route("POST", r"/api/campaigns/(?P<cid>\d{1,9})/drafts")
def post_drafts(con, query, body, cid):
    """Write drafts with the local model in the background: one person (`uid`) or a tier."""
    cid = int(cid)
    _campaign(con, cid)
    uid, tier, group = body.get("uid"), body.get("tier") or None, body.get("group")
    since = int(time.time())
    if group:
        module = actions.need("campaign_groups", "draft", "exclusion")
        key = _group_key(con, cid, group)
        stored = con.execute("SELECT status, members FROM campaign_groups WHERE campaign_id = ? AND thread_key = ?",
                             (cid, key)).fetchone()
        if stored[0] != "sugerido":
            raise actions.BadRequest(i18n.t("só grupos ainda sugeridos ganham rascunho"), code="group_not_suggested")
        if reason := module.exclusion(con, key, module._members(stored[1])):
            raise actions.BadRequest(i18n.t("{reason}: este grupo não pode receber pelo sistema", reason=reason),
                                     code="group_excluded")

        def work(job_con, progress):
            if hasattr(module, "draft_with_info"):
                text, fb = module.draft_with_info(job_con, cid, key)
            else:
                text, fb = module.draft(job_con, cid, key), None
            res: dict = {"group": key, "draft": text}
            if fb:
                res["language_fallback"] = fb
            return res

        job = JOBS.start(i18n.t("campanha {cid}: rascunho do grupo", cid=cid), work,
                         meta={"campaign": cid, "kind": "drafts", "group": key})
        return {"job": job["id"]}
    if uid:
        campaigns = actions.need("campaigns", "draft")
        row = con.execute("SELECT status FROM campaign_people WHERE campaign_id = ? AND uid = ?", (cid, uid)).fetchone()
        if not row:
            raise actions.NotFound(uid)
        if row[0] in getattr(campaigns, "DONE", ("enviado", "respondeu", "aceitou")):
            raise actions.BadRequest(i18n.t("esta mensagem já foi enviada; não dá para reescrever o rascunho"),
                                     code="already_sent")
        if hasattr(campaigns, "exclusion") and (reason := campaigns.exclusion(con, cid, uid)):
            raise actions.BadRequest(i18n.t("{reason}: esta pessoa não pode mais ser contatada", reason=reason),
                                     code="person_excluded")
        total = 1

        def work(job_con, progress):
            if hasattr(campaigns, "draft_with_info"):
                text, fb = campaigns.draft_with_info(job_con, cid, uid)
            else:
                text, fb = campaigns.draft(job_con, cid, uid), None
            res: dict = {"uid": uid, "draft": text}
            if fb:
                res["language_fallback"] = fb
            return res
    else:
        campaigns = actions.need("campaigns", "draft_all")
        if tier is not None and tier not in campaigns.TIERS:
            raise actions.BadRequest(i18n.t("faixa inválida"), code="invalid_tier")
        total = con.execute(
            "SELECT COUNT(*) FROM campaign_people WHERE campaign_id = ? AND (? IS NULL OR tier = ?)"
            " AND status IN ('sugerido', 'aprovado') AND edited = 0", (cid, tier, tier)).fetchone()[0]

        def work(job_con, progress):
            from .. import ollama

            with ollama.logged_step("campanha: rascunhos", job_con, lazy=True):
                groups = {}
                if tier is None and (module := _groups()) and hasattr(module, "draft_all"):
                    groups = module.draft_all(job_con, cid)   # the whole campaign: its groups first (top of the page)
                done = campaigns.draft_all(job_con, cid, tier=tier)
                return _merge_draft_results(done, groups)

    def poll(poll_con):
        """Progress straight from the table: model drafts written since the job started
        (the owner's own edits meanwhile are not the model's progress)."""
        done = poll_con.execute(
            "SELECT COUNT(*) FROM campaign_people WHERE campaign_id = ? AND (? IS NULL OR tier = ?) AND (? IS NULL OR uid = ?)"
            " AND draft_model IS NOT NULL AND edited = 0 AND updated_at >= ?", (cid, tier, tier, uid, uid, since)).fetchone()[0]
        return done, total

    if uid:
        label = i18n.t("campanha {cid}: rascunho", cid=cid)
    elif tier:
        tlabels = campaigns.tier_labels() if hasattr(campaigns, "tier_labels") else campaigns.TIER_LABEL
        label = i18n.t("campanha {cid}: rascunhos ({tier})", cid=cid, tier=tlabels.get(tier, tier))
    else:
        label = i18n.t("campanha {cid}: rascunhos", cid=cid)
    job = JOBS.start(label, work, poll=poll, meta={"campaign": cid, "kind": "drafts", "tier": tier, "uid": uid})
    return {"job": job["id"]}


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/dnc")
def post_dnc(con, query, body, uid):
    """Mark or unmark "não contatar". An old link (a uid a merge absorbed) acts on the person
    it belongs to now: the mark goes on that person's identities, never on nobody."""
    campaigns = actions.need("campaigns", "add_do_not_contact", "remove_do_not_contact")
    pid = data.person_id(con, uid)   # follows an absorbed uid to the person who holds it now
    if pid is None:
        raise actions.NotFound(uid)
    alive = con.execute("SELECT uid FROM people WHERE id = ?", (pid,)).fetchone()[0]
    prev_rows = campaigns.do_not_contact_rows(con, alive) if hasattr(campaigns, "do_not_contact_rows") else []
    if body.get("value"):
        raw_reason = str(body.get("reason") or "").strip()
        default_code = getattr(campaigns, "DNC_REASON_UI", "code:ui")
        norm = (campaigns.normalize_dnc_reason(raw_reason)
                if hasattr(campaigns, "normalize_dnc_reason") else (raw_reason or None))
        explicit = bool(norm and norm != default_code)
        campaigns.add_do_not_contact(con, alive, norm or default_code, preserve_existing=not explicit)
    else:
        campaigns.remove_do_not_contact(con, alive)
    return {
        "dnc": actions.do_not_contact(con, pid),
        "undo": [{"uid": alive, "action": "dnc", "value": bool(prev_rows), "rows": prev_rows}],
    }
