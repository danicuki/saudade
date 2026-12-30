"""Preferences routes: show, save and apply the user's settings (contacts.settings).

The owner's own e-mail addresses have their own pair of routes (/api/preferences/me): the
list the page shows joins what he typed (the "me" setting) with what the system found and
what waits for his word (the `me` table), and each change is written at once.

GET returns every setting with its explanation, value and default, grouped as the page
shows them; POST takes {"values": {key: value}}, checks them all (nothing is written
when one is wrong) and writes the preferences file atomically, readable by the owner
only. When changed settings affect stored derived tables, the answer returns structured
`apply_steps` (plain Portuguese labels + step keys), and POST /api/preferences/apply
runs only those steps in a single background job.
"""

from __future__ import annotations

from .. import demo_mode, identity, paths, settings
from ..i18n import N_, t, tn
from . import actions, data, updates_api
from .server import JOBS, _me_needs_identify, _public_job, route

APPLY_MAP: dict[str, dict] = {
    "contacts identify": {"step": "identify", "label": N_("Reidentificar seus endereços e reconstruir pessoas")},
    "contacts atualizar": {"step": "atualizar_rapido", "label": N_("Atualizar fontes, pessoas e regras")},
    "contacts orgs": {"step": "orgs_regras", "label": N_("Reaplicar regras de empresas e nomes")},
    "contacts circulos": {"step": "circulos", "label": N_("Recalcular círculos e laços")},
    "contacts matches": {"step": "matches", "label": N_("Recalcular a fila de duplicatas com suas decisões")},
    "contacts emails --dns": {"step": "emails_dns", "label": N_("Verificar validade dos e-mails (com DNS)")},
    "contacts enrich --provider gravatar": {"step": "enrich_gravatar", "label": N_("Consultar perfis no Gravatar")},
    "contacts enrich --provider github": {"step": "enrich_github", "label": N_("Consultar perfis no GitHub")},
    "contacts enrich --provider website": {"step": "enrich_website", "label": N_("Consultar sites pessoais")},
}
_ONLINE_SWITCHES = frozenset({"online.dns", "online.gravatar", "online.github", "online.website"})


def _apply_steps(changed: list[str], current_values: dict) -> list[dict]:
    """Structured steps needed to apply `changed` settings, omitting online providers switched off.
    `online` says whether the step, with the preferences just saved, consults the internet."""
    out: list[dict] = []
    seen: set[str] = set()
    for key in changed:
        if key in _ONLINE_SWITCHES and not current_values.get(key):
            continue
        cmd = settings.BY_KEY[key].apply
        if not cmd or cmd not in APPLY_MAP:
            continue
        item = APPLY_MAP[cmd]
        if item["step"] not in seen:
            seen.add(item["step"])
            out.append({**item, "label": t(item["label"]), "online": updates_api.is_online(item["step"])})
    return out


def _online(cmd: str | None) -> bool:
    """Whether the step that applies a setting consults the internet (updates_api.is_online)."""
    return cmd in APPLY_MAP and updates_api.is_online(APPLY_MAP[cmd]["step"])


def _voice_model_choices(current_val: str) -> list[dict]:
    """Narrow `voice_model` choices on Preferences to `"auto"` plus the models installed on this computer.
    Never fails: Preferences must always open even if the voice engine cannot be imported or probed."""
    try:
        from .. import voice_engine
        from . import voice_api

        installed = list(voice_engine.installed_models(engine=voice_api._ENGINE))
    except Exception:
        installed = []
    auto_label = (
        t("Melhor instalado ({model})", model=installed[0])
        if installed
        else t("Melhor instalado neste computador")
    )
    choices = [{"value": "auto", "label": auto_label}]
    for m in installed:
        choices.append({"value": m, "label": m})
    if current_val and current_val != "auto" and current_val not in installed:
        choices.append({
            "value": current_val,
            "label": t("{model} (não encontrado neste computador)", model=current_val),
        })
    return choices


def _payload(con=None) -> dict:
    cfg = settings.path()
    is_default = cfg.resolve() == (paths.DATA / "config.json").resolve()
    running = _public_job(con, JOBS.running()) if con is not None else None
    described = []
    for item in settings.describe():
        entry = {**item, "online": _online(item.get("apply"))}
        if entry["key"] == "voice_model":
            entry["choices"] = _voice_model_choices(str(entry.get("value") or "auto"))
        described.append(entry)
    return {"groups": [{"key": key, "label": t(label), "help": t(help)} for key, label, help in settings.GROUPS],
            "settings": described, "problems": [{"key": k, "message": m} for k, m in settings.problems()],
            "file": "data/config.json" if is_default else cfg.name,
            "running_job": running}


@route("GET", "/api/preferences")
def get_settings(con, query, body):
    return _payload(con)


_DEMO_BLOCKED_SETTINGS = frozenset({
    "online.dns", "online.gravatar", "online.github", "online.website",
    "ollama_host", "web_hosts",
})


@route("POST", "/api/preferences")
def post_settings(con, query, body):
    values = body.get("values")
    if not isinstance(values, dict) or not values:
        raise actions.BadRequest(t("nada para salvar"))
    if demo_mode.active():
        for k, v in values.items():
            if k in _DEMO_BLOCKED_SETTINGS and v not in (False, "", [], None):
                raise actions.BadRequest(demo_mode.network_settings_error(), code="demo_mode")
    try:
        result = settings.save(values)
    except ValueError as exc:
        raise actions.BadRequest(str(exc)) from None
    if set(result["changed"]) & {"estimate_gender", "default_region", "data_languages", "language"}:
        if (gmod := data.optional("gender")) and hasattr(gmod, "ensure"):
            gmod.ensure(con)
    apply_steps = _apply_steps(result["changed"], settings.values())
    return {**_payload(con), **result, "apply_steps": apply_steps}


@route("POST", "/api/preferences/apply")
def post_apply_settings(con, query, body):
    """Run only the recomputation steps needed by the preferences just saved (1 job at a time)."""
    steps = body.get("steps")
    if not isinstance(steps, list) or not steps or not all(isinstance(s, str) for s in steps):
        raise actions.BadRequest(t("nenhuma etapa para aplicar"))
    bad = [s for s in steps if s not in updates_api.PREFS_STEPS]
    if bad:
        raise actions.BadRequest(t("etapa desconhecida: {step}", step=bad[0]))
    if demo_mode.active():
        for s in steps:
            if s in ("emails_dns", "enrich_gravatar", "enrich_github", "enrich_website"):
                raise actions.BadRequest(demo_mode.outbound_error(), code="demo_mode")
    ordered = list(dict.fromkeys(steps))
    label = (t(updates_api.STEP_INFO[steps[0]][0]) if len(steps) == 1
             else tn(len(ordered), "aplicar mudanças ({n} etapa)", "aplicar mudanças ({n} etapas)"))
    return updates_api.start_steps(steps, label, meta={"kind": "settings", "steps": ordered})


# ------------------------------------------------------------------ the owner's own addresses

_ORIGINS = frozenset({"seed", "sent", "name", "owner"})
_STATE_ORDER = {"mine": 0, "review": 1, "not_mine": 2}


def _seeds() -> list[str]:
    return list(dict.fromkeys(s.strip().lower() for s in settings.get("me") or [] if s.strip()))


def _own_addresses(con) -> dict:
    """Every address the system knows about the owner. `state`: mine (he said so, or typed
    it), review (found by the system, waiting for his word) or not_mine. `counts` says whether
    the address counts as his today: one found only by his name does not until he confirms.
    `origin` is where it came from (seed, sent, name, owner). `needs_apply`: what the list
    says is not in the messages and people yet."""
    seeds = _seeds()
    rows: dict[str, tuple] = {}
    if con is not None and "me" in data.tables(con):
        rows = {email: (source, int(n or 0), confirmed)
                for email, source, n, confirmed in con.execute("SELECT email, source, n_sent, confirmed FROM me")}
    out = []
    for email in dict.fromkeys([*seeds, *rows]):
        source, n_sent, confirmed = rows.get(email, ("seed", 0, 1))
        state = "mine" if confirmed == 1 else "not_mine" if confirmed == 0 else "review"
        out.append({"email": email, "state": state, "origin": source if source in _ORIGINS else "seed", "n_sent": n_sent,
                    "counts": state == "mine" or (state == "review" and source != "name")})
    out.sort(key=lambda a: (_STATE_ORDER[a["state"]], -a["n_sent"], a["email"]))
    return {"addresses": out, "seeds": seeds, "needs_apply": bool(con is not None and _me_needs_identify(con))}


@route("GET", "/api/preferences/me")
def get_own_addresses(con, query, body):
    return _own_addresses(con)


def _forget_different_from_me(con, emails: list[str]) -> None:
    """An earlier "these are different people" between one of these addresses and the owner
    no longer stands once he says the address is his (as "Isto sou eu" does)."""
    have = data.tables(con)
    if not {"identities", "people", "person_identities", "link_decisions"} <= have:
        return
    owner_ids = [r[0] for r in con.execute(
        "SELECT pi.identity_id FROM people p JOIN person_identities pi ON pi.person_id = p.id WHERE p.is_me = 1")]
    for email in emails:
        row = con.execute("SELECT id FROM identities WHERE kind = 'email' AND value = ?", (email,)).fetchone()
        for oid in owner_ids if row else ():
            if oid != row[0]:
                con.execute("DELETE FROM link_decisions WHERE a = ? AND b = ? AND same = 0", (min(row[0], oid), max(row[0], oid)))
    con.commit()


@route("POST", "/api/preferences/me")
def post_own_addresses(con, query, body):
    """One change to the owner's addresses, written at once: {"action": "add", "emails": text
    or list} (several at a time, separated by spaces, commas or lines), {"action": "mine",
    "email"} or {"action": "not_mine", "email"}. Messages and people follow at the next
    rebuild, which the page offers (POST /api/people/rebuild with "identify")."""
    action = body.get("action")
    if action == "add":
        from .intake_api import _save_owner_seed_emails

        _forget_different_from_me(con, _save_owner_seed_emails(con, body.get("emails")))
        return {"ok": True, **_own_addresses(con)}
    if action not in ("mine", "not_mine"):
        raise actions.BadRequest(t("ação inválida"), code="invalid_action")
    email = actions.clean_email(body.get("email"))
    if not email:
        raise actions.BadRequest(t("informe um endereço de e-mail válido"), code="invalid_email")
    row = con.execute("SELECT source FROM me WHERE email = ?", (email,)).fetchone() if "me" in data.tables(con) else None
    seeds = _seeds()
    if row is None and email not in seeds:
        raise actions.BadRequest(t("este endereço não está na sua lista"), code="unknown_address")
    if action == "mine":
        identity.curate_me(con, confirm=[email])
        _forget_different_from_me(con, [email])
        return {"ok": True, **_own_addresses(con)}
    # The system starts from the addresses that are his: the last one cannot go.
    rest = [s for s in seeds if s != email]
    other = con.execute(
        f"SELECT me.email FROM me WHERE me.email != ? AND {identity.MINE}"
        " ORDER BY me.confirmed IS NULL, me.n_sent DESC, me.email LIMIT 1", (email,)).fetchone() if row is not None else None
    if not rest and other is None:
        raise actions.BadRequest(t("este é o seu único endereço: adicione outro antes de tirar este"), code="last_address")
    if email in seeds:      # the typed list never ends up empty: another address of his takes the place
        settings.save({"me": rest or [other[0]]})
    if row is not None:
        seen = "addresses" in data.tables(con) and con.execute(
            "SELECT 1 FROM addresses WHERE email = ?", (email,)).fetchone()
        if row[0] == "seed" and not seen:      # typed by mistake and in no message: nothing to remember
            con.execute("DELETE FROM me WHERE email = ?", (email,))
            con.commit()
        else:
            identity.curate_me(con, reject=[email])
    return {"ok": True, **_own_addresses(con)}

