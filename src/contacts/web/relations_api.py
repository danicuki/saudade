"""Routes of the relations between people (contacts.relations): the owner's word on a pair,
the review queue of doubtful pairs, and the graph data the circles screen can draw.

Everything goes through `contacts.relations`; this file only turns it into routes. The
dossier's own data (each person in common with their inferred relation) is added in
actions.dossier.
"""

from __future__ import annotations

import re

from .. import i18n
from ..i18n import N_, NX_, t, tn
from . import actions, data
from .server import _int, route

UID = re.compile(r"[\w-]{1,40}")

# Menu groups, relation labels, hints and phrases (relations.py belongs to another front, so the
# web layer maps its codes to N_() msgids and translates on read without touching relations.py).
GROUP_CODE = {"Família": "familia", "Outros": "outros", "": "nenhuma"}
GROUP_LABEL = {"familia": N_("Família"), "outros": N_("Outros"), "nenhuma": ""}

REL_LABEL = {
    "conjuge": N_("cônjuge"), "familia": N_("família"), "colega": N_("colega"), "negocios": N_("negócios"),
    "amigos": N_("amigos"), "mesmo_grupo": N_("mesmo grupo"), "nenhuma": N_("nenhuma"),
    "pai": N_("pai"), "mae": N_("mãe"), "genitor": N_("pai ou mãe"),
    "filho": N_("filho"), "filha": N_("filha"), "filho_a": N_("filho(a)"),
    "irmao": N_("irmão"), "irma": N_("irmã"), "irmao_a": N_("irmão(ã)"),
    "avo": N_("avô"), "avo_f": N_("avó"), "avo_a": N_("avô ou avó"),
    "neto": N_("neto"), "neta": N_("neta"), "neto_a": N_("neto(a)"),
    "tio": N_("tio"), "tia": N_("tia"), "tio_a": N_("tio(a)"),
    "sobrinho": N_("sobrinho"), "sobrinha": N_("sobrinha"), "sobrinho_a": N_("sobrinho(a)"),
    "primo": N_("primo"), "prima": N_("prima"), "primo_a": N_("primo(a)"),
    "sogro": N_("sogro"), "sogra": N_("sogra"), "sogro_a": N_("sogro(a)"),
    "genro": N_("genro"), "nora": N_("nora"), "genro_nora": N_("genro ou nora"),
    "cunhado": N_("cunhado"), "cunhada": N_("cunhada"), "cunhado_a": N_("cunhado(a)"),
    "padrasto": N_("padrasto"), "madrasta": N_("madrasta"), "padrasto_a": N_("padrasto ou madrasta"),
    "enteado": N_("enteado"), "enteada": N_("enteada"), "enteado_a": N_("enteado(a)"),
    "ex_conjuge": N_("ex-cônjuge"), "ex_marido": N_("ex-marido"), "ex_mulher": N_("ex-mulher"),
    "meio_irmao": N_("meio-irmão"), "meia_irma": N_("meia-irmã"), "meio_irmao_a": N_("meio-irmão(ã)"),
    "irmao_criacao": N_("irmão de criação"), "irma_criacao": N_("irmã de criação"),
    "irmao_criacao_a": N_("irmão(ã) de criação"),
    "parente": N_("outro parente"),
}
MENU_ITEM_LABEL = {
    "nenhuma": N_("nenhuma relação"),
    "primo": NX_("menu", "primo"),
    "prima": NX_("menu", "prima"),
}
REL_HINT = {
    "irmao_criacao": N_("filho do padrasto ou da madrasta"),
    "irma_criacao": N_("filha do padrasto ou da madrasta"),
    "meio_irmao": N_("com um só pai ou mãe em comum"),
    "meia_irma": N_("com um só pai ou mãe em comum"),
}
ASK_KIN = N_("família (que parentesco?)")
REL_PHRASE = {
    "conjuge": N_("cônjuge de"), "familia": N_("família de"), "colega": N_("colega de"),
    "negocios": N_("negócios com"), "amigos": N_("amizade com"), "mesmo_grupo": N_("no mesmo grupo que"),
}


def relation_label(code: str, fallback: str | None = None) -> str:
    """Localized label for a relation code."""
    key = REL_LABEL.get(code)
    if key:
        return t(key)
    return fallback if fallback is not None else code.replace("_", " ")


def _menu_label(code: str, fallback: str | None = None) -> str:
    key = MENU_ITEM_LABEL.get(code)
    if key:
        return t(key)
    return relation_label(code, fallback)


def _relation_phrase(self_relation: str, self_label: str) -> str:
    key = REL_PHRASE.get(self_relation)
    if key:
        return t(key)
    return t("{label} de", label=self_label)


def localize_menu(groups: list[dict] | None) -> list[dict]:
    """Attach a stable group `code` ('familia' | 'outros' | 'nenhuma') and localize group names,
    item labels and hints."""
    out = []
    for g in groups or ():
        code = g.get("code") or GROUP_CODE.get(g.get("group", ""), "")
        group_key = GROUP_LABEL.get(code)
        group_text = t(group_key) if group_key else g.get("group", "")
        items = []
        for item in g.get("items") or ():
            rel_code = item.get("relation", "")
            entry = {**item, "label": _menu_label(rel_code, item.get("label"))}
            if "hint" in item:
                hint_key = REL_HINT.get(rel_code)
                entry["hint"] = t(hint_key) if hint_key else item["hint"]
            items.append(entry)
        out.append({**g, "code": code, "group": group_text, "items": items})
    return out


def _localize_side(side: dict | None) -> dict | None:
    if not side:
        return side
    if side.get("me") and side.get("name") == "você":
        return {**side, "name": t("você")}
    return side


_FACT_REL = {
    "parent": "genitor", "grand": "avo_a", "uncle": "tio_a", "inlaw": "sogro_a", "step": "padrasto_a",
    "spouse": "conjuge", "ex": "ex_conjuge", "sib": "irmao_a", "half": "meio_irmao_a",
    "stepsib": "irmao_criacao_a", "cousin": "primo_a", "siblaw": "cunhado_a",
}
_SYMMETRIC_FACTS = frozenset({"spouse", "ex", "sib", "half", "stepsib", "cousin", "siblaw"})


def _render_premise(prem: dict) -> str:
    kind = prem.get("kind") or ""
    a = prem.get("a") or "?"
    b = prem.get("b") or "?"
    if a == "me" and kind in _SYMMETRIC_FACTS:
        a, b = b, a
    rel_code = prem.get("rel") or _FACT_REL.get(kind, kind)
    rel_lbl = relation_label(rel_code)
    if b == "me" and a != "me":
        return t("{who} é seu(sua) {relation}", who=a or "?", relation=rel_lbl)
    if a == "me":
        return t("você é {relation} de {other}", relation=rel_lbl, other=b or "?")
    return t("{who} é {relation} de {other}", who=a or "?", relation=rel_lbl, other=b or "?")


def render_reason_code(spec: dict) -> str | None:
    """Render one structured relation `reason_codes` entry in the active interface language."""
    if not isinstance(spec, dict):
        return None
    code = spec.get("code") or ""
    if code == "dono":
        return t("você disse")
    if code == "modelo_grupos":
        return t("o modelo local leu os grupos em comum")
    if code == "grupo_familia":
        sz = i18n.fmt_num(spec.get("size", 0))
        if spec.get("talk"):
            return t("o mesmo grupo de família de {size} pessoas (os dois escrevem lá)", size=sz)
        return t("o mesmo grupo de família de {size} pessoas", size=sz)
    if code == "grupo_minimo":
        return t("um grupo só de vocês três")
    if code == "grupo_pequeno":
        return t("conversam no mesmo grupo de {size} pessoas", size=i18n.fmt_num(spec.get("size", 0)))
    if code == "mesmo_grupo":
        count = int(spec.get("n") or 1)
        sz = i18n.fmt_num(spec.get("size", 0))
        if count == 1:
            return t("no mesmo grupo de {size} pessoas", size=sz)
        return t("em {count} grupos em comum (o menor com {size} pessoas)", count=i18n.fmt_num(count), size=sz)
    if code == "emails_juntos":
        return tn(int(spec.get("n") or 1), "{n} conversa de e-mail com vocês", "{n} conversas de e-mail com vocês")
    if code in ("emails_so_os_dois", "emails_so_os_dois_mesmo_genero"):
        return tn(int(spec.get("n") or 1), "{n} conversa de e-mail só com os dois", "{n} conversas de e-mail só com os dois")
    if code == "dominio_familia":
        return t("e-mails no domínio da família ({domain})", domain=spec.get("domain", ""))
    if code == "mesmo_dominio":
        domain = spec.get("domain", "")
        uni = spec.get("place") == "universidade"
        y0, y1 = spec.get("from"), spec.get("to")
        if y0 is not None and y1 is not None:
            if y0 == y1:
                return (t("estiveram na mesma universidade ({domain}) em {year}", domain=domain, year=y0) if uni
                        else t("trabalharam na mesma empresa ({domain}) em {year}", domain=domain, year=y0))
            return (t("estiveram na mesma universidade ({domain}) de {start} a {end}", domain=domain, start=y0, end=y1) if uni
                    else t("trabalharam na mesma empresa ({domain}) de {start} a {end}", domain=domain, start=y0, end=y1))
        return (t("e-mails na mesma universidade ({domain})", domain=domain) if uni
                else t("e-mails na mesma empresa ({domain})", domain=domain))
    if code == "dominio_outra_epoca":
        domain = spec.get("domain", "")
        if spec.get("place") == "universidade":
            return t("na mesma universidade ({domain}), em épocas diferentes", domain=domain)
        return t("na mesma empresa ({domain}), em épocas diferentes", domain=domain)
    if code == "org_ficha":
        return t("a mesma empresa nas fichas ({org})", org=spec.get("org", ""))
    if code == "org_dominio":
        return t("a empresa da ficha de um é o domínio do outro ({domain})", domain=spec.get("domain", ""))
    if code == "telefone_trabalho":
        holders = i18n.fmt_num(spec.get("holders", 0))
        if spec.get("what") == "email":
            return t("o mesmo e-mail de {holders} pessoas (um escritório?)", holders=holders)
        return t("o mesmo telefone de {holders} pessoas (um escritório?)", holders=holders)
    if code == "fixo":
        return t("dividem o mesmo telefone fixo")
    if code == "email_comum":
        return t("dividem o mesmo e-mail")
    if code == "telefone":
        return t("dividem o mesmo número de telefone")
    if code == "sobrenome_casado_duplo":
        return t("compartilham o último sobrenome ({surname}) com sobrenomes do meio diferentes",
                 surname=spec.get("surname", ""))
    if code in ("sobrenome_casado", "sobrenome_casado_incerto"):
        return t("{who} usa o sobrenome de {other} ({surname})",
                 who=spec.get("who", ""), other=spec.get("other", ""), surname=spec.get("surname", ""))
    if code == "sobrenome":
        return t("mesmo sobrenome ({surname})", surname=spec.get("surname", ""))
    if code == "sobrenome_raro":
        return t("mesmo sobrenome, raro ({surname})", surname=spec.get("surname", ""))
    if code == "sobrenome_comum":
        return t("mesmo sobrenome, muito comum ({surname})", surname=spec.get("surname", ""))
    if code == "carrega_sobrenome":
        return t("{who} carrega o sobrenome {surname}", who=spec.get("who", ""), surname=spec.get("surname", ""))
    if code.startswith("ficha_"):
        return t("a ficha de {who} na sua agenda diz “{word}” de {other}",
                 who=spec.get("who", ""), word=spec.get("word", ""), other=spec.get("other", ""))
    if code == "mesmos_sobrenomes":
        return t("os mesmos dois sobrenomes ({surnames})", surnames=spec.get("surnames", ""))
    if code == "dono_parentesco":
        return t(
            "você chama {who_a} de {rel_a} e {who_b} de {rel_b}",
            who_a=spec.get("who_a", ""),
            rel_a=relation_label(spec.get("rel_a", "")),
            who_b=spec.get("who_b", ""),
            rel_b=relation_label(spec.get("rel_b", "")),
        )
    if code == "dono_familia":
        return t("os dois são da sua família")
    if code == "dono_trabalho":
        return t("os dois trabalharam com você")
    if code == "dono_academico":
        return t("os dois são da sua vida acadêmica")
    if code == "dono_amigos":
        return t("os dois são seus amigos")
    if code == "dono_trabalho_negocios":
        return t("um trabalhou com você e o outro foi cliente ou parceiro, nas mesmas conversas")
    if code == "empresas_diferentes":
        return t("de empresas diferentes ({domain_a}, {domain_b}) nas mesmas conversas de e-mail",
                 domain_a=spec.get("domain_a", ""), domain_b=spec.get("domain_b", ""))
    if code == "deducao":
        prems = [ _render_premise(pr) for pr in (spec.get("premises") or ()) if isinstance(pr, dict) ]
        return t("porque {premises}", premises=i18n.join(prems)) if prems else None
    return None


def render_reason_codes(codes: list[dict] | None, fallback: str = "") -> str:
    """Render a relation's `reason_codes` list into a localized string (keeping exact PT
    wording when in Portuguese and `fallback` is present)."""
    if i18n.current() == i18n.DEFAULT and fallback:
        return fallback
    if not codes:
        return t("você disse") if fallback == "você disse" else fallback
    parts = [rendered for spec in codes if (rendered := render_reason_code(spec))]
    return i18n.join(parts) if parts else (t("você disse") if fallback == "você disse" else fallback)


def render_conflict_codes(codes: list[dict] | None, fallback: str | None = None) -> str | None:
    if i18n.current() == i18n.DEFAULT and fallback is not None:
        return fallback
    if not codes:
        return fallback
    notes = []
    for spec in codes:
        if not isinstance(spec, dict):
            continue
        code = spec.get("code")
        if code == "merge_conflict":
            old_labels = [relation_label(r) for r in (spec.get("old") or ())]
            cur_label = relation_label(spec.get("current") or "")
            if old_labels:
                notes.append(t("você marcou {old} antes e {current} depois",
                               old=i18n.join(old_labels), current=cur_label))
        elif code == "logic_conflict":
            rel_lbl = relation_label(spec.get("relation") or "")
            why = render_reason_codes(spec.get("reason_codes"), spec.get("reason") or "")
            notes.append(t("pela lógica seria {relation} ({reason})", relation=rel_lbl, reason=why))
    return "; ".join(notes) if notes else fallback


def localize_relation(rel: dict | None) -> dict | None:
    """Localize labels, suggestions, phrases, conflicts and reasons of one relation view dict."""
    if not rel:
        return rel
    out = dict(rel)
    code = out.get("relation")
    if out.get("ask_kin"):
        out["label"] = t(ASK_KIN)
    elif code:
        out["label"] = relation_label(code, out.get("label"))
    if out.get("self_relation"):
        out["self_label"] = relation_label(out["self_relation"], out.get("self_label"))
    if "reason" in out or "reason_codes" in out:
        out["reason"] = render_reason_codes(out.get("reason_codes"), out.get("reason") or "")
    if out.get("conflict") is not None or out.get("conflict_codes"):
        out["conflict"] = render_conflict_codes(out.get("conflict_codes"), out.get("conflict"))
    out.pop("conflict_codes", None)
    if isinstance(out.get("suggest"), list):
        out["suggest"] = [{**c, "label": relation_label(c.get("relation", ""), c.get("label"))} for c in out["suggest"]]
    if isinstance(out.get("others"), list):
        out["others"] = [{**o, "label": relation_label(o.get("relation", ""), o.get("label"))} for o in out["others"]]
    if "phrase" in out and out.get("self_relation"):
        out["phrase"] = _relation_phrase(out["self_relation"], out.get("self_label") or "")
    if "a" in out and isinstance(out["a"], dict):
        out["a"] = _localize_side(out["a"])
    if "b" in out and isinstance(out["b"], dict):
        out["b"] = _localize_side(out["b"])
    return out


def _localize_bundle(bundle: dict) -> dict:
    out = dict(bundle)
    if "choices" in out:
        out["choices"] = localize_menu(out["choices"])
    if "items" in out:
        out["items"] = [localize_relation(it) for it in out["items"]]
    if "conflicts" in out:
        out["conflicts"] = [localize_relation(it) for it in out["conflicts"]]
    return out


def _module():
    return actions.need("relations", "set_owner", "pair_view", "review_queue", "graph")


def _person(con, uid) -> int:
    if not isinstance(uid, str) or not UID.fullmatch(uid):
        raise actions.BadRequest(t("pessoa inválida"), code="invalid_person")
    pid = data.person_id(con, uid)
    if pid is None:
        raise actions.NotFound(uid)
    return pid


@route("POST", "/api/relations")
def post_relation(con, query, body):
    """The owner on how two people relate: {a, b, relation} with relation one of
    relations.OWNER_CHOICES ('nenhuma' hides the pair), or null to take his word back."""
    relations = _module()
    a, b = _person(con, body.get("a")), _person(con, body.get("b"))
    relation = body.get("relation")
    if relation is not None and relation not in relations.OWNER_CHOICES:
        raise actions.BadRequest(t("relação inválida"), code="invalid_relation")
    try:
        relations.set_owner(con, a, b, relation)
    except ValueError as exc:
        raise actions.BadRequest(actions.translate_value_error(exc), code="invalid_relation")
    relations.deduce(con)                 # what follows by logic shows at once
    return {"ok": True, "relation": localize_relation(relations.pair_view(con, a, b))}


@route("POST", "/api/relations/deduce")
def post_deduce(con, query, body):
    """Run the kinship logic now and list what it found, for one-click confirmation."""
    relations = actions.need("relations", "deduce", "deductions")
    found = relations.deduce(con)
    return {**_localize_bundle(relations.deductions(con)), "found": found["found"], "disagree": found["conflicts"]}


@route("GET", "/api/relations/deductions", kept=True)
def get_deductions(con, query, body):
    return _localize_bundle(actions.need("relations", "deductions").deductions(con, _int(query, "limit", 60, 1, 300)))


@route("POST", r"/api/person/(?P<uid>[\w-]{1,40})/parentesco")
def post_kin(con, query, body, uid):
    """The owner's own kinship to this person (relations.KIN word, or null to take it back)."""
    return actions.set_kin(con, uid, body.get("kind"))


@route("GET", "/api/review/relations", kept=True)
def get_review(con, query, body):
    return _localize_bundle(_module().review_queue(con, _int(query, "limit", 30, 1, 200)))


@route("GET", "/api/relations/graph", kept=True)
def get_graph(con, query, body):
    """Nodes (people, with closeness) and edges (relation, p, weight) for a map of the circles."""
    try:
        min_p = max(0.0, min(1.0, float(query.get("min_p", 0.5))))
    except ValueError:
        min_p = 0.5
    raw = _module().graph(con, min_p, _int(query, "limit", 300, 1, 2000))
    edges = [{**e, "label": relation_label(e.get("kind", ""), e.get("label"))} for e in raw.get("edges") or ()]
    return {**raw, "edges": edges}


@route("GET", r"/api/person/(?P<uid>[\w-]{1,40})/relations")
def get_person_relations(con, query, body, uid):
    """The person's relations to show: the owner's words and the likely ones, with names."""
    found = _module().for_person(con, _person(con, uid))
    return {"available": True, "of": [localize_relation(x) for x in found["of"]]}
