"""Preferences routes: show, save and apply the user's settings (contacts.settings).

GET returns every setting with its explanation, value and default, grouped as the page
shows them; POST takes {"values": {key: value}}, checks them all (nothing is written
when one is wrong) and writes the preferences file atomically, readable by the owner
only. When changed settings affect stored derived tables, the answer returns structured
`apply_steps` (plain Portuguese labels + step keys), and POST /api/preferences/apply
runs only those steps in a single background job.
"""

from __future__ import annotations

from .. import demo_mode, paths, settings
from ..i18n import N_, t, tn
from . import actions, updates_api
from .server import JOBS, _public_job, route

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


def _payload(con=None) -> dict:
    cfg = settings.path()
    is_default = cfg.resolve() == (paths.DATA / "config.json").resolve()
    running = _public_job(con, JOBS.running()) if con is not None else None
    described = [{**item, "online": _online(item.get("apply"))} for item in settings.describe()]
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
