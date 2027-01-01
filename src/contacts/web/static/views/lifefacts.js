// The dated facts of a person (Profile): jobs, studies, homes, trips, family. Each line opens the messages
// that show it, and the owner has the last word: right, wrong, another wording, or a fact of their own.
import { $, api, html, icon, mount, N_, t, tn, toast } from "../lib.js";
import { passage } from "./ask.js";

const KINDS = [["work", N_("Trabalho")], ["study", N_("Estudos")], ["home", N_("Onde morou")], ["trip", N_("Viagens")], ["family", N_("Família")]];
const BY_PLACE = new Set(["home", "trip"]);

function form(edit) {
  const byPlace = BY_PLACE.has(edit.kind);
  const off = edit.saving ? "disabled" : "";
  return html`<form class="life-form" data-life-form novalidate>
    <label><span>${t("Tipo")}</span><select name="kind" ${off}>${KINDS.map(([id, label]) => html`<option value="${id}" ${id === edit.kind ? "selected" : ""}>${t(label)}</option>`)}</select></label>
    ${byPlace ? "" : html`<label class="life-wide"><span>${t("O que foi")}</span><input name="what" maxlength="120" autocomplete="off" value="${edit.what || ""}" ${off}></label>`}
    <label class="life-wide"><span>${byPlace ? t("Lugar") : t("Lugar (se quiser)")}</span><input name="place" maxlength="120" autocomplete="off" value="${edit.place || ""}" ${off}></label>
    <label><span>${t("Começo")}</span><input name="start" maxlength="10" size="10" placeholder="2012-05" autocomplete="off" value="${edit.start || ""}" ${off}></label>
    <label><span>${t("Fim")}</span><input name="end" maxlength="10" size="10" placeholder="2015" autocomplete="off" value="${edit.end || ""}" ${off}></label>
    <span class="row life-form-actions"><button class="btn primary sm" type="submit" ${off}>${t("Salvar")}</button>
      <button class="btn sm" type="button" data-life-cancel>${t("Cancelar")}</button></span>
    ${edit.error ? html`<div class="place-edit-error" role="alert">${icon("alert")}<span>${edit.error}</span></div>` : ""}
  </form>`;
}

function row(f, state) {
  if (state.edit?.key === f.key) return html`<li>${form(state.edit)}</li>`;
  const open = state.proof?.key === f.key;
  return html`<li data-life="${f.key}">
    <span class="life-when">${f.when}</span>
    <span class="life-what"><span>${f.text}</span>${f.source === "owner" ? html` <span class="src owner">${t("você")}</span>` : ""}</span>
    <span class="row life-tools">
      ${f.messages ? html`<button type="button" class="rel-opt rel-quiet" data-life-proof aria-expanded="${open}">${open ? t("fechar") : tn(f.messages, "{n} mensagem", "{n} mensagens")}</button>` : ""}
      ${f.source === "owner" ? "" : html`<span class="fb"><button type="button" data-life-verdict="right" class="${f.right ? "on" : ""}" aria-pressed="${f.right}" title="${t("certo")}" aria-label="${t("certo")}">${icon("check")}</button>
        <button type="button" data-life-verdict="wrong" title="${t("errado")}" aria-label="${t("errado")}">${icon("x")}</button></span>`}
      <button type="button" class="btn ghost sm" data-life-edit title="${t("Corrigir")}" aria-label="${t("Corrigir")}">${icon("edit")}</button>
      ${f.source === "owner" ? html`<button type="button" class="btn ghost sm" data-life-back>${f.messages ? t("voltar ao que as mensagens dizem") : t("apagar")}</button>` : ""}
    </span>
    ${open ? html`<div class="life-proof">${state.proof.items ? state.proof.items.map((c, n) => passage({ ...c, n: n + 1 })) : html`<p class="muted small">${t("Carregando…")}</p>`}</div>` : ""}
  </li>`;
}

/** The card, or nothing at all while no fact is known (then one quiet button adds the first). */
export function lifeCard(life, state) {
  const shown = life.filter((f) => !f.wrong);
  const wrong = life.filter((f) => f.wrong);
  return html`<section class="card" id="person-life-card">
    <div class="card-head card-head-split"><div class="card-head-title"><h2>${t("Linha da vida")}</h2>${shown.length ? html`<span class="hint">${t("o que as mensagens contam, com data")}</span>` : ""}</div>
      <span class="row card-head-actions"><button type="button" class="btn ghost sm" data-life-add>${icon("plus")}${t("Acrescentar")}</button></span></div>
    ${state.edit && !state.edit.key ? form(state.edit) : ""}
    ${shown.length ? html`<ul class="list-plain life-list">${shown.map((f) => row(f, state))}</ul>` : html`<p class="muted small">${t("Ainda sem fatos com data: trabalho, estudos, casas, viagens, família.")}</p>`}
    ${wrong.length ? html`<details class="wrong-facts"><summary>${tn(wrong.length, "{n} fato que você marcou como errado não aparece", "{n} fatos que você marcou como errados não aparecem")}</summary>
      <ul class="list-plain">${wrong.map((f) => html`<li data-life="${f.key}"><span>${f.when} · ${f.text}</span>
        <button type="button" class="btn ghost sm" data-life-back>${t("não está errado")}</button></li>`)}</ul></details>` : ""}
  </section>`;
}

/** Draws the card in `box` and answers its buttons. */
export function bindLife(box, uid, first) {
  let life = first;
  const state = { edit: null, proof: null };
  const typed = () => {
    const at = $("[data-life-form]", box);
    return at ? Object.fromEntries(new FormData(at)) : {};
  };
  /** The selector of what has the focus in the card, to find it again in the new drawing. */
  const focused = () => {
    const el = box.contains(document.activeElement) ? document.activeElement : null;
    if (!el) return null;
    if (el.form) return `[data-life-form] ${el.name ? `[name=${el.name}]` : "[type=submit]"}`;
    const key = el.closest("[data-life]")?.dataset.life;
    const what = [...el.attributes].map((a) => a.name).find((name) => name.startsWith("data-life-"));
    return what ? `${key ? `[data-life="${key}"] ` : ""}[${what}${el.dataset.lifeVerdict ? `="${el.dataset.lifeVerdict}"` : ""}]` : null;
  };
  const draw = (focus) => {
    const at = focus || focused();
    const caret = focus ? null : document.activeElement?.selectionStart;
    mount(box, lifeCard(life, state));
    if (!at) return;
    const row = at.match(/^\[data-life="[^"]+"\]/)?.[0];
    const el = $(at, box) || (row && $(`${row} button`, box)) || $("[data-life-add]", box);
    el?.focus();
    if (caret != null) el?.setSelectionRange?.(caret, caret);
  };
  const save = async (body) => {
    const fromForm = body.verdict === "mine";       // a mark on another line leaves an open form alone
    try {
      const said = await api.post(`/api/person/${uid}/life-fact`, body);
      life = said.life;
      if (!fromForm) Object.assign(state.edit || {}, typed());
      if (fromForm || (state.edit?.key && !life.some((f) => f.key === state.edit.key))) state.edit = null;
      draw(fromForm && said.key ? `[data-life="${said.key}"] [data-life-edit]` : undefined);
      return true;
    } catch (err) {
      if (fromForm && state.edit) {
        Object.assign(state.edit, { saving: false, error: err.message });
        draw("[data-life-form] [name=what], [data-life-form] [name=place]");
      } else toast(err.message, "bad");
      return false;
    }
  };
  box.addEventListener("click", async (e) => {
    if (state.edit) Object.assign(state.edit, typed());       // what was typed stays through any new drawing
    const key = e.target.closest("[data-life]")?.dataset.life;
    const fact = life.find((f) => f.key === key);
    if (e.target.closest("[data-life-add]")) {
      state.edit = { kind: "work" };
      draw("[data-life-form] [name=kind]");
    } else if (e.target.closest("[data-life-cancel]")) {
      const at = state.edit?.key;
      state.edit = null;
      draw(at ? `[data-life="${at}"] [data-life-edit]` : "[data-life-add]");
    } else if (!fact) {
      // a click anywhere else in the card
    } else if (e.target.closest("[data-life-edit]")) {
      state.edit = { ...fact };
      draw("[data-life-form] [name=what], [data-life-form] [name=place]");
    } else if (e.target.closest("[data-life-back]")) {
      await save({ key, verdict: null });
    } else if (e.target.closest("[data-life-verdict]")) {
      const said = e.target.closest("[data-life-verdict]").dataset.lifeVerdict;
      await save({ key, verdict: said === "right" && fact.right ? null : said });
    } else if (e.target.closest("[data-life-proof]")) {
      if (state.proof?.key === key) {
        state.proof = null;
        draw(`[data-life="${key}"] [data-life-proof]`);
        return;
      }
      state.proof = { key, items: null };
      draw(`[data-life="${key}"] [data-life-proof]`);
      try {
        const { messages } = await api.get(`/api/person/${uid}/life-fact`, { key });
        if (state.proof?.key !== key) return;
        state.proof.items = messages;
      } catch (err) {
        state.proof = null;
        toast(err.message, "bad");
      }
      if (state.edit) Object.assign(state.edit, typed());
      draw();
    }
  });
  box.addEventListener("change", (e) => {
    if (e.target.name !== "kind" || !state.edit) return;
    Object.assign(state.edit, typed());       // a home asks for a place, a job for what it was
    draw("[data-life-form] [name=kind]");
  });
  box.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.edit || state.edit.saving) return;
    const { key = null, about = "them" } = state.edit;
    Object.assign(state.edit, typed(), { saving: true, error: null });
    const { kind, what = "", place = "", start = "", end = "" } = state.edit;
    draw();
    if (await save({ key, verdict: "mine", values: { kind, about, what, place, start, end } })) toast(t("Salvo"));
  });
  box.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !state.edit) return;
    e.preventDefault();
    e.stopPropagation();                      // closes the form, not the side panel
    $("[data-life-cancel]", box)?.click();
  });
  draw();
}
