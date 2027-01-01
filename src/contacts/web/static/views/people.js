// People: saved views, filter chips, "Mais filtros", sortable headers, quick row actions,
// Shift+click batch bar, side-panel drawer, and persistent filter/sort/page/scroll memory.
import {
  $, $$, ago, api, bar, bindPager, channelIcon, CHANNEL_LABEL, date, debounce, empty, hashQuery, html, icon, initials, languageName, latestOnly, link, mount, N_,
  num, NX_, pagerHtml, renderMsg, ROLE_LABEL, ROLES, roleChip, roleKey, score, setHashQuery, statusBadge, STATUS, t, tempBar, tempKey, tn, toast,
} from "../lib.js";
import { activeDrawerUid, bindDrawer, closeDrawer, openDrawer, refreshDrawerNav } from "../drawer.js";

const SIZE = 50;
const VIEWS = [
  ["", N_("Todas")],
  ["esfriaram", N_("Esfriaram")],
  ["sem_papel", N_("Sem papel")],
  ["sem_email_ok", N_("Sem e-mail que funcione")],
  ["duplicatas", N_("Possíveis duplicatas")],
];
const CIRCLES = [
  ["ranking", N_("Com proximidade")],
  ["proximos", NX_("círculo", "Próximos")],
  ["presentes", NX_("círculo", "Presentes")],
  ["passado", NX_("círculo", "Passado")],
  ["distantes", NX_("círculo", "Distantes")],
  ["fora", N_("Sem proximidade")],
];
const GENDERS = [
  ["f", N_("Mulheres")],
  ["m", N_("Homens")],
  ["none", N_("Não identificado")],
];
const COLUMNS = [
  ["name", N_("Pessoa"), "asc"],
  ["today", N_("Hoje"), "desc"],
  ["peak", N_("Auge"), "desc"],
  ["last", N_("Último contato"), "desc"],
];
const STATE_KEY = "people.state";

if (typeof document !== "undefined") {
  document.addEventListener("load", (e) => {
    const img = e.target;
    if (img instanceof HTMLImageElement) {
      img.closest(".avatar-photo")?.classList.add("is-loaded");
    }
  }, true);
  document.addEventListener("error", (e) => {
    const img = e.target;
    if (img instanceof HTMLImageElement) {
      const box = img.closest(".avatar-photo");
      if (box) {
        img.remove();
        box.classList.remove("avatar-photo", "is-loaded");
      }
    }
  }, true);
}

export function photoUrl(photo) {
  if (!photo) return null;
  if (typeof photo === "string") {
    return photo.startsWith("/api/") || photo.startsWith("data:image/") ? photo : null;
  }
  if (photo.photo?.local && typeof photo.photo.src === "string"
      && (photo.photo.src.startsWith("/api/") || photo.photo.src.startsWith("data:image/"))) {
    return photo.photo.src;
  }
  if (photo.has_photo && photo.uid) return `/api/people/${encodeURIComponent(photo.uid)}/photo`;
  return null;
}

export function avatar(name, _role, cls = "", photo = null) {
  const tKey = tempKey(photo);
  const src = photoUrl(photo);
  if (src) {
    return html`<span class="avatar avatar-photo ${cls}" data-temp="${tKey}"><span class="avatar-init">${initials(name)}</span><img src="${src}" loading="lazy" decoding="async" alt=""><span class="ring temp-ring-${tKey}"></span></span>`;
  }
  return html`<span class="avatar ${cls}" data-temp="${tKey}"><span class="ring temp-ring-${tKey}"></span>${initials(name)}</span>`;
}

// ---------------------------------------------------------------- shared quick actions & role popover (F2)

let rolePop = null;
let rolePopCleanup = null;

export function closeRoleMenu() {
  if (rolePopCleanup) { rolePopCleanup(); rolePopCleanup = null; }
  if (rolePop) { rolePop.remove(); rolePop = null; }
  document.querySelectorAll("tr.menu-open").forEach((r) => r.classList.remove("menu-open"));
}

/** Floating role picker anchored to `anchor`. Calls `onPick(roleKey | "" | "__reset__")`. */
export function openRoleMenu(anchor, currentRole, onPick) {
  const wasSame = rolePop && rolePop._anchor === anchor;
  closeRoleMenu();
  if (wasSame) return;

  const pop = document.createElement("div");
  pop.className = "role-popover";
  pop.setAttribute("role", "menu");
  pop._anchor = anchor;
  const personRoles = ROLES.filter((r) => r !== "nao_pessoa");
  mount(pop, html`
    <div class="role-pop-title">${t("Papel principal")}</div>
    ${personRoles.map((r) => html`<button type="button" role="menuitem" class="role-pop-item ${currentRole === r ? "on" : ""}" data-pick-role="${r}">
      <i class="dot r-${r}"></i><span>${ROLE_LABEL[r]}</span>${currentRole === r ? icon("check") : ""}</button>`)}
    <hr class="role-pop-sep">
    <button type="button" role="menuitem" class="role-pop-item muted" data-pick-role="">${t("Nenhum destes papéis")}</button>
    <button type="button" role="menuitem" class="role-pop-item muted" data-pick-role="__reset__">${t("Voltar ao palpite do modelo")}</button>
  `);
  document.body.append(pop);
  rolePop = pop;
  anchor.closest("tr")?.classList.add("menu-open");

  const rect = anchor.getBoundingClientRect();
  const pw = pop.offsetWidth || 210;
  const ph = pop.offsetHeight || 320;
  const left = Math.max(8, Math.min(window.innerWidth - pw - 8, rect.right - pw));
  const below = rect.bottom + 4 + ph <= window.innerHeight - 8;
  const top = below ? rect.bottom + 4 : Math.max(8, rect.top - ph - 4);
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;

  pop.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-pick-role]");
    if (!btn) return;
    const picked = btn.dataset.pickRole;
    closeRoleMenu();
    onPick(picked);
  });
  const onOutside = (e) => {
    if (!pop.contains(e.target) && !anchor.contains(e.target)) closeRoleMenu();
  };
  const onKey = (e) => {
    if (e.key === "Escape") { e.stopPropagation(); closeRoleMenu(); }
  };
  const onScroll = () => closeRoleMenu();
  setTimeout(() => {
    document.addEventListener("click", onOutside, true);
    document.addEventListener("keydown", onKey, true);
    window.addEventListener("scroll", onScroll, { passive: true, capture: true });
  }, 0);
  rolePopCleanup = () => {
    document.removeEventListener("click", onOutside, true);
    document.removeEventListener("keydown", onKey, true);
    window.removeEventListener("scroll", onScroll, true);
  };
}

/** A menu of the owner's lists (and a new one) next to `anchor`; `onPick(listId, name)`. */
export async function openListMenu(anchor, onPick) {
  const wasSame = rolePop && rolePop._anchor === anchor;
  closeRoleMenu();
  if (wasSame) return;
  let lists = [];
  try { lists = (await api.get("/api/lists")).lists; } catch (err) { toast(err.message, "bad"); return; }
  const pop = document.createElement("div");
  pop.className = "role-popover list-popover";
  pop.setAttribute("role", "menu");
  pop._anchor = anchor;
  mount(pop, html`
    <div class="role-pop-title">${t("Pôr na lista")}</div>
    ${lists.map((l) => html`<button type="button" role="menuitem" class="role-pop-item" data-pick-list="${l.id}">
      ${icon("list")}<span>${l.name}</span><span class="muted small">${num(l.n)}</span></button>`)}
    ${lists.length ? html`<hr class="role-pop-sep">` : ""}
    <form class="list-pop-new"><input type="text" name="name" maxlength="60" required autocomplete="off" placeholder="${t("Nova lista")}"
      aria-label="${t("Nome da nova lista")}"><button class="btn sm" type="submit">${icon("plus")}</button></form>
  `);
  document.body.append(pop);
  rolePop = pop;
  const rect = anchor.getBoundingClientRect();
  const pw = pop.offsetWidth || 230;
  const ph = pop.offsetHeight || 200;
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - pw - 8, rect.left))}px`;
  pop.style.top = `${rect.bottom + 4 + ph <= window.innerHeight - 8 ? rect.bottom + 4 : Math.max(8, rect.top - ph - 4)}px`;
  if (!lists.length) $("input", pop)?.focus();
  pop.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-pick-list]");
    if (!btn) return;
    const l = lists.find((x) => String(x.id) === btn.dataset.pickList);
    closeRoleMenu();
    onPick(Number(btn.dataset.pickList), l?.name || "");
  });
  pop.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const made = await api.post("/api/lists", { name: e.target.elements.name.value });
      closeRoleMenu();
      onPick(made.id, made.name);
    } catch (err) { toast(err.message, "bad"); }
  });
  const onOutside = (e) => { if (!pop.contains(e.target) && !anchor.contains(e.target)) closeRoleMenu(); };
  const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); closeRoleMenu(); } };
  setTimeout(() => {
    document.addEventListener("click", onOutside, true);
    document.addEventListener("keydown", onKey, true);
  }, 0);
  rolePopCleanup = () => {
    document.removeEventListener("click", onOutside, true);
    document.removeEventListener("keydown", onKey, true);
  };
}

export function rowActionsHtml(p, { circle = false } = {}) {
  const shutOnly = Boolean(p.shut && !p.dnc_owner);
  const dncTitle = shutOnly
    ? t("{reason} — para mudar, ajuste em Preferências", { reason: renderMsg(p.shut_reason) || t("bloqueado ou silenciado num app") })
    : p.dnc ? t("Tirar de não contatar") : t("Marcar como não contatar");
  return html`<div class="row-actions" role="group" aria-label="${t("Ações rápidas")}">
    <button class="btn sm" type="button" data-quick-role="${p.uid}" title="${t("Definir papel principal")}">${icon("edit")}${t("Papel")}</button>
    <button class="btn sm ${p.dnc ? "on" : ""}" type="button" data-quick-dnc="${p.uid}"
      title="${dncTitle}"
      aria-label="${dncTitle}">${icon("ban")}</button>
    <button class="btn sm" type="button" data-quick-kind="organizacao" data-uid-act="${p.uid}" title="${t("Não é pessoa: marcar como empresa")}">${icon("building")}${t("Empresa")}</button>
    <button class="btn sm" type="button" data-quick-kind="outro" data-uid-act="${p.uid}" title="${t("Não é pessoa: robô, serviço ou outro")}">${icon("bot")}${t("Outro")}</button>
    ${circle ? html`<button class="btn sm danger" type="button" data-quick-remove="${p.uid}" title="${t("Não é deste círculo: sai na hora")}">${icon("x")}${t("Tirar")}</button>` : ""}
  </div>`;
}

export function handleQuickDnc(item, onToggle) {
  if (item?.shut && !item?.dnc_owner) {
    const reason = renderMsg(item.shut_reason);
    const why = reason
      ? reason[0].toUpperCase() + reason.slice(1)
      : t("Bloqueado ou silenciado num app");
    toast(t('{why} — para mudar, ajuste "Bloqueados e silenciados contam como não contatar" em Preferências.', { why }));
    return;
  }
  onToggle(!item?.dnc_owner);
}

export function batchBarHtml(count, { circle = false, list = false } = {}) {
  if (!count) return "";
  return html`<div class="batch-bar" role="region" aria-label="${t("Ações em lote")}">
    <strong class="batch-count">${tn(count, "{n} selecionada", "{n} selecionadas")}</strong>
    <button class="btn sm" type="button" data-batch-role>${icon("edit")}${t("Papel")}</button>
    ${list ? html`<button class="btn sm" type="button" data-batch-list>${icon("list")}${t("Lista")}</button>` : ""}
    <button class="btn sm" type="button" data-batch-dnc="1">${icon("ban")}${t("Não contatar")}</button>
    <button class="btn sm" type="button" data-batch-kind="organizacao">${icon("building")}${t("Empresa")}</button>
    <button class="btn sm" type="button" data-batch-kind="outro">${icon("bot")}${t("Outro")}</button>
    ${circle ? html`<button class="btn sm danger" type="button" data-batch-circle-remove>${icon("x")}${t("Tirar do círculo")}</button>` : ""}
    <button class="btn ghost sm" type="button" data-batch-clear title="${t("Limpar seleção")}">${icon("x")}${t("Limpar")}</button>
  </div>`;
}

export function batchToastLabel(payload, count) {
  if (payload.action === "role") {
    if (payload.value === "__reset__") return tn(count, "Papel voltou ao modelo ({n} pessoa)", "Papel voltou ao modelo ({n} pessoas)");
    if (payload.value === "") return tn(count, "Salvo: nenhum papel ({n} pessoa)", "Salvo: nenhum papel ({n} pessoas)");
    return tn(count, "Papel definido: {role} ({n} pessoa)", "Papel definido: {role} ({n} pessoas)", { role: ROLE_LABEL[payload.value] || payload.value });
  }
  if (payload.action === "dnc") {
    return payload.value
      ? tn(count, "Marcado como não contatar ({n} pessoa)", "Marcado como não contatar ({n} pessoas)")
      : tn(count, "Removido de não contatar ({n} pessoa)", "Removido de não contatar ({n} pessoas)");
  }
  if (payload.action === "kind") {
    return payload.value === "organizacao"
      ? tn(count, "Marcado como empresa ({n} pessoa)", "Marcado como empresa ({n} pessoas)")
      : tn(count, "Marcado como outro ({n} pessoa)", "Marcado como outro ({n} pessoas)");
  }
  if (payload.action === "list") {
    return tn(count, "{n} pessoa posta na lista “{name}”", "{n} pessoas postas na lista “{name}”", { name: payload.name || "" });
  }
  if (payload.action === "circle_remove") {
    return tn(count, "Tirada do círculo", "{n} tiradas do círculo");
  }
  return t("Salvo");
}

function options(list, selected) {
  return list.map(([v, label]) => html`<option value="${v}" ${v === selected ? "selected" : ""}>${label}</option>`);
}

function row(p, isSelected) {
  const flags = [p.not_person ? html`<span class="flag warn">${t("não é pessoa")}</span>` : "",
    p.dnc ? html`<span class="flag bad" title="${renderMsg(p.shut_reason) || t("marcado por você como não contatar")}">${icon("ban")}${t("não contatar")}</span>` : ""];
  const dupLabel = p.duplicate
    ? (p.duplicate.other
      ? (p.duplicate.n > 1
        ? t("possível duplicata de {name} (+{more})", { name: p.duplicate.other, more: num(p.duplicate.n - 1) })
        : t("possível duplicata de {name}", { name: p.duplicate.other }))
      : (p.duplicate.n > 1
        ? t("revisar par (+{more})", { more: num(p.duplicate.n - 1) })
        : t("revisar par")))
    : "";
  const dup = p.duplicate
    ? html`<div class="dup-line"><a class="dup-badge" href="#/review/duplicates?pair=${p.duplicate.id}"
        title="${t("Abrir este par em Revisar")}">${icon("merge")}${dupLabel}</a></div>`
    : "";
  return html`<tr data-uid="${p.uid}" class="${isSelected ? "row-selected" : ""}">
    <td class="col-check"><input type="checkbox" class="row-check" data-check="${p.uid}" ${isSelected ? "checked" : ""} aria-label="${p.name ? t("Selecionar {name}", { name: p.name }) : t("Selecionar pessoa")}"></td>
    <td><div class="person-cell">${avatar(p.name || p.hint, p.main_role, "", p)}
      <div><div class="name">${p.name || html`<span class="muted">${t("(sem nome)")}</span>`} ${flags}</div>
      ${p.hint ? html`<div class="hint">${p.hint}</div>` : ""}${dup}</div></div></td>
    <td><span class="score">${tempBar(p.today, p.peak, p.circle)}<b>${score(p.today)}</b></span></td>
    <td class="num">${p.peak != null ? html`<b>${score(p.peak)}</b> <span class="muted">${p.peak_year || ""}</span>` : html`<span class="muted">–</span>`}</td>
    <td class="col-last" title="${date(p.last)}">${p.last ? ago(p.last) : html`<span class="muted">–</span>`}</td>
    <td><div class="chips">${p.roles.slice(0, 3).map((r) => roleChip(r, { showP: false }))}</div></td>
    <td><div class="channels">${p.channels.slice(0, 6).map(channelIcon)}</div></td>
    <td class="col-act-cell">${p.email_status ? statusBadge(p.email_status) : ""}${rowActionsHtml(p)}</td>
  </tr>`;
}

function listParams(state) {
  return {
    q: state.q,
    scope: state.scope === "all" ? "all" : "",
    view: state.view,
    circle: state.circle,
    gender: state.gender,
    role: state.role,
    channel: state.channel,
    email: state.email,
    layer: state.layer,
    lang: state.lang,
    country: state.country,
    city: state.city,
    place_sure: state.place_sure,
    word: state.word,
    list: state.list,
    list_out: state.list && state.list_out ? "1" : "",
    sort: state.sort === "rank" ? "" : state.sort,
    dir: state.dir,
    page: state.page > 1 ? state.page : "",
  };
}

function listHash(state) {
  return link("/people", listParams(state));
}

function stripDrawerParam(hash) {
  if (!hash || !hash.startsWith("#/people")) return hash || "";
  const i = hash.indexOf("?");
  if (i < 0) return "#/people";
  const q = new URLSearchParams(hash.slice(i + 1));
  q.delete("p");
  const qs = q.toString();
  return `#/people${qs ? "?" + qs : ""}`;
}

function readState(q) {
  return {
    q: q.get("q") || "",
    scope: q.get("scope") === "all" ? "all" : "",
    view: q.get("view") || "",
    circle: q.get("circle") || "",
    gender: q.get("gender") || "",
    role: q.get("role") || "",
    channel: q.get("channel") || "",
    email: q.get("email") || "",
    layer: q.get("layer") || "",
    lang: q.get("lang") || "",
    country: q.get("country") || "",
    city: q.get("city") || "",
    place_sure: q.get("place_sure") || "",
    word: q.get("word") || "",
    list: q.get("list") || "",
    list_out: q.get("list") && q.get("list_out") === "1" ? "1" : "",
    sort: q.get("sort") || "rank",
    dir: q.get("dir") || "",
    page: Number(q.get("page") || 1),
  };
}

export async function render(el, _params, ctx) {
  const state = readState(hashQuery());
  const layers = (ctx.meta?.layers || []).map((l) => [l.key, t(l.label)]);
  const channels = (ctx.meta?.channels || []).map((c) => [c, CHANNEL_LABEL[c] || c]);
  const roles = [...ROLES.filter((r) => r !== "nao_pessoa").map((r) => [r, ROLE_LABEL[r]]), ["sem_papel", t("sem papel definido")]];
  const statuses = Object.entries(STATUS).map(([k, v]) => [k, v.label]);
  const langs = (ctx.meta?.person_langs || []).map((c) => [c, languageName(c)]);
  const labelOf = {
    role: Object.fromEntries(roles),
    channel: Object.fromEntries(channels),
    email: Object.fromEntries(statuses),
    layer: Object.fromEntries(layers),
    lang: Object.fromEntries(langs),
    country: { none: t("Sem lugar conhecido") },
    city: { none: t("Sem cidade conhecida") },
    place_sure: { likely: t("só provável"), sure: t("confirmado") },
    list: {},
  };
  let placeFilters = { countries: [], cities: [] };
  let moreOpen = false;
  let listModeOut = Boolean(state.list_out);
  let everyonePref = Boolean(ctx.meta?.people_list_everyone);
  let storedOut = 0;
  let storedIn = 0;

  const defaultLayerLabel = () => (
    everyonePref || state.scope === "all" || state.q.trim()
      ? t("Todas as camadas")
      : t("Com mensagem direta (padrão)")
  );

  mount(el, html`<div class="page">
    <div class="page-head"><div><h1>${t("Pessoas")}</h1><p class="sub" id="count">&nbsp;</p><p class="tag-note people-scope" id="scope-note" hidden></p></div>
      <div class="actions"><a class="btn ghost sm" href="#/companies" title="${t("empresas, lojas e serviços ficam fora desta lista")}">${icon("orgs")}${t("Empresas")}</a></div></div>
    <div class="saved-views" id="saved-views" role="group" aria-label="${t("Visões prontas")}"></div>
    <div class="people-controls">
      <div class="filters">
        <label class="search">${icon("search")}<input type="search" id="q" placeholder="${t("Nome, e-mail ou telefone")}" value="${state.q}" autocomplete="off" aria-label="${t("Buscar")}"></label>
        <div class="filter-chips" id="circle-chips" role="group" aria-label="${t("Proximidade")}"></div>
        <div class="filter-chips" id="gender-chips" role="group" aria-label="${t("Gênero")}" ${ctx.meta?.gender_enabled === false ? "hidden" : ""}></div>
        <button class="btn sm" id="more-filters" type="button" aria-expanded="false" aria-controls="more-filters-panel">${icon("settings")}<span id="more-filters-label">${t("Mais filtros")}</span></button>
      </div>
      <div class="more-filters" id="more-filters-panel" hidden>
        <label class="field">${t("Papel")}<select id="role" aria-label="${t("Papel")}">${options([["", t("Qualquer papel")], ...roles], state.role)}</select></label>
        <label class="field">${t("Canal")}<select id="channel" aria-label="${t("Canal")}">${options([["", t("Qualquer canal")], ...channels], state.channel)}</select></label>
        <label class="field">${t("E-mail")}<select id="email" aria-label="${t("E-mail")}">${options([["", t("Qualquer e-mail")], ...statuses], state.email)}</select></label>
        ${layers.length ? html`<label class="field">${t("Conversa")}<select id="layer" aria-label="${t("Conversa")}">${options([["", defaultLayerLabel()], ...layers], state.layer)}</select></label>` : ""}
        ${langs.length ? html`<label class="field">${t("Língua")}<select id="lang" aria-label="${t("Língua em que vocês conversam")}">${options([["", t("Qualquer língua")], ...langs], state.lang)}</select></label>` : ""}
        <label class="field">${t("País")}<select id="country" aria-label="${t("País")}">${options([["", t("Qualquer país")], ["none", t("Sem lugar conhecido")]], state.country)}</select></label>
        <label class="field">${t("Cidade")}<select id="city" aria-label="${t("Cidade")}">${options([["", t("Qualquer cidade")], ["none", t("Sem cidade conhecida")]], state.city)}</select></label>
        <div class="field list-filter-field" id="list-field" hidden>
          <label for="list">${t("Lista")}</label>
          <div class="list-filter-row">
            <select id="list" aria-label="${t("Uma das suas listas")}"></select>
            <div class="seg list-mode-seg" role="group" aria-label="${t("Filtro da lista")}">
              <button type="button" id="list-in" data-list-mode="in" class="${!listModeOut ? "on" : ""}" aria-pressed="${!listModeOut}">${t("Na lista")}</button>
              <button type="button" id="list-out" data-list-mode="out" class="${listModeOut ? "on" : ""}" aria-pressed="${listModeOut}">${t("Fora da lista")}</button>
            </div>
          </div>
        </div>
        <label class="field">${t("Citou nas conversas")}<input type="search" id="word" value="${state.word}" placeholder="${t("Ex.: vipassana")}" autocomplete="off"
          aria-label="${t("Palavras ditas nas conversas com você")}" title="${t("Quem escreveu estas palavras nas conversas com você (todas elas; acentos não importam)")}"></label>
      </div>
      <div class="active-chips" id="active-chips"></div>
    </div>
    <section class="card flush"><div class="table-wrap" id="table"></div><div class="pager" id="pager"></div></section>
    <div id="batch-wrap"></div>
  </div>`);

  const newestList = latestOnly(el);
  const newestPlaces = latestOnly(el);
  let rows = [];
  let total = 0;
  let genderCounts = ctx.meta?.gender_enabled === false ? null : undefined;
  const selected = new Set();
  let lastCheckedIdx = null;
  let scrollReady = false;

  function saveScroll() {
    if (!scrollReady) return;
    try {
      sessionStorage.setItem(STATE_KEY, JSON.stringify({ hash: listHash(state), scroll: window.scrollY }));
    } catch { /* storage off */ }
  }
  const debouncedSaveScroll = debounce(saveScroll, 100);

  function drawFilterControls() {
    mount($("#saved-views", el), html`<span class="filter-group-label">${t("Visão")}</span>${VIEWS.map(([k, label]) => html`<button type="button"
      class="filter-chip view-chip ${state.view === k ? "on" : ""}" data-view="${k}" aria-pressed="${state.view === k}">${t(label)}</button>`)}`);
    mount($("#circle-chips", el), html`<span class="filter-group-label">${t("Proximidade")}</span>${CIRCLES.map(([k, label]) => {
      const hasDot = k !== "ranking";
      const tempCls = hasDot ? ` temp-pill temp-${k}` : "";
      return html`<button type="button"
        class="filter-chip${tempCls} ${state.circle === k ? "on" : ""}" data-circle="${k}" aria-pressed="${state.circle === k}">${hasDot ? html`<i class="dot temp-dot temp-${k}"></i>` : ""}${t(label)}</button>`;
    })}`);
    const gBox = $("#gender-chips", el);
    if (gBox) {
      if (genderCounts === null) {
        gBox.hidden = true;
        mount(gBox, "");
      } else {
        gBox.hidden = false;
        mount(gBox, html`<span class="filter-group-label">${t("Gênero")}</span>${GENDERS.map(([k, label]) => html`<button type="button"
          class="filter-chip ${state.gender === k ? "on" : ""}" data-gender="${k}" aria-pressed="${state.gender === k}">${t(label)}${genderCounts && genderCounts[k] != null ? html` <span class="chip-count">${num(genderCounts[k])}</span>` : ""}</button>`)}`);
      }
    }
    const secondary = [
      ["role", t("Papel"), state.role],
      ["channel", t("Canal"), state.channel],
      ["email", t("E-mail"), state.email],
      ["layer", t("Conversa"), state.layer],
      ["lang", t("Língua"), state.lang],
      ["country", t("País"), state.country],
      ["city", t("Cidade"), state.city],
      ["place_sure", t("Lugar"), state.place_sure],
      ["word", t("Citou"), state.word],
      ["list", state.list_out ? t("Fora da lista") : t("Lista"), state.list],
    ].filter(([, , v]) => Boolean(v));
    const inBtn = $("#list-in", el);
    const outBtn = $("#list-out", el);
    if (inBtn && outBtn) {
      inBtn.classList.toggle("on", !listModeOut);
      inBtn.setAttribute("aria-pressed", String(!listModeOut));
      outBtn.classList.toggle("on", listModeOut);
      outBtn.setAttribute("aria-pressed", String(listModeOut));
    }
    const moreBtn = $("#more-filters", el);
    const moreLabel = $("#more-filters-label", el);
    if (moreLabel) moreLabel.textContent = secondary.length ? t("Mais filtros · {n}", { n: num(secondary.length) }) : t("Mais filtros");
    if (moreBtn) {
      moreBtn.classList.toggle("on", moreOpen || secondary.length > 0);
      moreBtn.setAttribute("aria-expanded", String(moreOpen));
    }
    const panel = $("#more-filters-panel", el);
    if (panel) panel.hidden = !moreOpen;
    const layerFirstOpt = $("#layer option[value='']", el);
    if (layerFirstOpt) layerFirstOpt.textContent = defaultLayerLabel();

    const anyActive = Boolean(state.q || state.view || state.circle || state.gender || secondary.length);
    mount($("#active-chips", el), secondary.length || anyActive ? html`
      ${secondary.map(([key, name, val]) => html`<button type="button" class="chip active-filter-chip" data-drop-filter="${key}" title="${t("Remover filtro")}">
        <span>${name}: <b>${labelOf[key]?.[val] || val}</b></span>${icon("x")}</button>`)}
      ${anyActive ? html`<button class="btn ghost sm" id="clear" type="button">${t("Limpar filtros")}</button>` : ""}
    ` : "");
  }

  function drawBatchBar() {
    const wrap = $("#batch-wrap", el);
    if (wrap) mount(wrap, batchBarHtml(selected.size, { list: true }));
  }

  function syncChecks() {
    const allBox = $("#check-all", el);
    const boxes = $$("input.row-check", el);
    for (const box of boxes) {
      const on = selected.has(box.dataset.check);
      box.checked = on;
      box.closest("tr")?.classList.toggle("row-selected", on);
    }
    if (allBox) {
      allBox.checked = rows.length > 0 && rows.every((r) => selected.has(r.uid));
      allBox.indeterminate = !allBox.checked && rows.some((r) => selected.has(r.uid));
    }
    drawBatchBar();
  }

  function drawScopeNote() {
    const note = $("#scope-note", el);
    if (!note) return;
    if (everyonePref || state.layer) {
      note.hidden = true;
      mount(note, "");
      return;
    }
    if (state.q.trim()) {
      if (storedIn > 0) {
        note.hidden = false;
        mount(note, html`${tn(
          storedIn,
          "Inclui {n} pessoa guardada sem conversa direta.",
          "Inclui {n} pessoas guardadas sem conversa direta.",
        )}`);
      } else {
        note.hidden = true;
        mount(note, "");
      }
      return;
    }
    if (state.scope === "all") {
      note.hidden = false;
      const lead = storedIn > 0
        ? tn(
          storedIn,
          "Incluindo {n} pessoa guardada sem conversa:",
          "Incluindo {n} pessoas guardadas sem conversa:",
        )
        : t("Mostrando todas as pessoas da base:");
      mount(note, html`${lead} <button type="button" class="link-btn" data-set-scope="">${t("mostrar só quem trocou mensagem")}</button>`);
      return;
    }
    if (storedOut > 0) {
      note.hidden = false;
      mount(note, html`${tn(
        storedOut,
        "Mostrando quem já trocou mensagem direta com você. Outra {n} pessoa está guardada sem conversa:",
        "Mostrando quem já trocou mensagem direta com você. Outras {n} pessoas estão guardadas sem conversa:",
      )} <button type="button" class="link-btn" data-set-scope="all">${t("mostrar todas")}</button>`);
      return;
    }
    note.hidden = true;
    mount(note, "");
  }

  function drawTable() {
    $("#count", el).textContent = tn(total, "{n} pessoa", "{n} pessoas");
    $("#table", el).dataset.loadedScope = state.scope === "all" ? "all" : "known";
    drawScopeNote();
    const head = COLUMNS.map(([key, label]) => {
      const on = state.sort === key;
      const arrow = on ? ((state.dir || (key === "name" ? "asc" : "desc")) === "asc" ? "▲" : "▼") : "";
      return html`<th class="${on ? "sorted" : ""}"><button data-sort="${key}">${t(label)} <span class="arrow">${arrow}</span></button></th>`;
    });
    const allChecked = rows.length > 0 && rows.every((r) => selected.has(r.uid));
    mount($("#table", el), rows.length ? html`<table class="data">
      <thead><tr><th class="col-check"><input type="checkbox" id="check-all" ${allChecked ? "checked" : ""} aria-label="${t("Selecionar todas desta página")}"></th>${head}<th>${t("Papéis")}</th><th>${t("Canais")}</th><th>${t("E-mail")}</th></tr></thead>
      <tbody>${rows.map((r) => row(r, selected.has(r.uid)))}</tbody></table>`
      : empty(t("Ninguém com esses filtros."), t("Tente tirar algum filtro ou buscar outro nome.")));
    mount($("#pager", el), pagerHtml({ page: state.page, size: SIZE, total, count: rows.length }));
    drawBatchBar();
    refreshDrawerNav();
  }

  async function load() {
    if (!el.isConnected) return;   // typed just before leaving: the address is another screen's now
    drawFilterControls();
    const p = activeDrawerUid() || hashQuery().get("p") || "";
    setHashQuery("/people", { ...listParams(state), p });
    const dir = state.dir || (state.sort === "name" ? "asc" : "desc");
    const data = await newestList(api.get("/api/people", {
      ...state,
      scope: state.scope === "all" ? "all" : "",
      list_out: state.list && state.list_out ? "1" : "",
      dir,
      size: SIZE,
    }));
    if (!data) return;  // a newer search already answered, or the screen is gone
    rows = data.rows;
    total = data.total;
    storedOut = Number(data.stored_out || 0);
    storedIn = Number(data.stored_in || 0);
    everyonePref = Boolean(data.everyone_pref);
    genderCounts = data.genders ?? null;
    if (ctx.meta) {
      ctx.meta.gender_enabled = genderCounts !== null;
      ctx.meta.people_list_everyone = everyonePref;
    }
    selected.clear();
    lastCheckedIdx = null;
    drawFilterControls();
    drawTable();
    saveScroll();
  }

  const refresh = () => load().catch((err) => toast(err.message, "bad"));

  async function applyAction(uids, payload) {
    if (!uids.length) return;
    try {
      const r = await api.post("/api/people/batch", { uids, ...payload, name: undefined });
      if (!r.count) return;
      const byUid = new Map(r.updated.map((u) => [u.uid, u]));
      const gone = new Set();
      if (payload.action === "list" && state.list && state.list_out && String(payload.value) === String(state.list)) {
        for (const u of r.updated) gone.add(u.uid);
      }
      for (const item of payload.action === "list" ? [] : rows) {
        const u = byUid.get(item.uid);
        if (!u) continue;
        if (u.kind && u.kind !== "pessoa") {
          gone.add(item.uid);
          continue;
        }
        item.roles = u.roles;
        item.main_role = u.main_role;
        item.not_person = u.not_person;
        item.dnc = u.dnc;
        if (u.dnc_owner !== undefined) item.dnc_owner = u.dnc_owner;
        if (u.shut !== undefined) item.shut = u.shut;
        if (u.shut_reason !== undefined) item.shut_reason = u.shut_reason;
        const leavesRole = ((state.role === "sem_papel" || state.view === "sem_papel") && (u.roles.length > 0 || (payload.action === "role" && payload.value === "")))
          || (state.role && state.role !== "sem_papel" && !u.roles.some((x) => roleKey(x.tag) === state.role));
        if (leavesRole || u.not_person) gone.add(item.uid);
      }
      if (gone.size) {
        rows = rows.filter((x) => !gone.has(x.uid));
        total = Math.max(0, total - gone.size);
        if (gone.has(activeDrawerUid())) closeDrawer();
      }
      selected.clear();
      lastCheckedIdx = null;
      drawTable();
      const keepY = window.scrollY;
      const stillShut = payload.action === "dnc" && !payload.value && r.updated.length === 1 && r.updated[0].shut;
      const label = stillShut
        ? t("Sua marca foi retirada, mas continua como não contatar ({reason})", { reason: renderMsg(r.updated[0].shut_reason) || t("bloqueado num app") })
        : batchToastLabel(payload, r.count);
      toast(label, "", r.undo?.length ? {
        label: t("Desfazer"),
        run: async () => {
          try {
            await api.post("/api/people/batch-undo", { undo: r.undo });
            await load();
            window.scrollTo(0, keepY);
            toast(t("Desfeito"));
          } catch (err) {
            toast(err.message, "bad");
          }
        },
      } : null);
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  function toggleRowSelection(uid, checked, shiftKey) {
    const idx = rows.findIndex((r) => r.uid === uid);
    if (idx < 0) return;
    if (shiftKey && lastCheckedIdx != null) {
      const a = Math.min(lastCheckedIdx, idx);
      const b = Math.max(lastCheckedIdx, idx);
      for (let i = a; i <= b; i++) {
        if (checked) selected.add(rows[i].uid);
        else selected.delete(rows[i].uid);
      }
    } else if (checked) {
      selected.add(uid);
    } else {
      selected.delete(uid);
    }
    lastCheckedIdx = idx;
    syncChecks();
  }

  function syncPlaceSelects() {
    const countrySel = $("#country", el);
    const citySel = $("#city", el);
    if (!countrySel || !citySel) return;
    const countryOpts = [
      ["", t("Qualquer país")],
      ["none", t("Sem lugar conhecido")],
      ...placeFilters.countries.map((c) => [c.country, `${c.name} (${num(c.count)})`]),
    ];
    if (state.country && !countryOpts.some(([v]) => v === state.country)) {
      countryOpts.push([state.country, labelOf.country[state.country] || state.country]);
    }
    mount(countrySel, options(countryOpts, state.country));

    const filteredCities = state.country && state.country !== "none"
      ? placeFilters.cities.filter((c) => c.country === state.country)
      : placeFilters.cities;
    const cityOpts = [
      ["", t("Qualquer cidade")],
      ["none", t("Sem cidade conhecida")],
      ...filteredCities.map((c) => [
        c.city,
        state.country ? `${c.name} (${num(c.count)})` : `${c.name}, ${c.country_name} (${num(c.count)})`,
      ]),
    ];
    if (state.city && !cityOpts.some(([v]) => v === state.city)) {
      cityOpts.push([state.city, labelOf.city[state.city] || state.city]);
    }
    mount(citySel, options(cityOpts, state.city));
    citySel.disabled = state.country === "none";
  }

  function refreshPlaceFilters() {
    newestPlaces(api.get("/api/places/filters", { scope: state.scope === "all" ? "all" : "known" })).then((r) => {
      if (!r) return;
      placeFilters = { countries: r.countries || [], cities: r.cities || [] };
      labelOf.country = {
        none: t("Sem lugar conhecido"),
        ...Object.fromEntries(placeFilters.countries.map((c) => [c.country, c.name])),
      };
      labelOf.city = {
        none: t("Sem cidade conhecida"),
        ...Object.fromEntries(placeFilters.cities.map((c) => [c.city, c.name])),
      };
      syncPlaceSelects();
      drawFilterControls();
    }).catch(() => {});
  }

  const reload = () => { if (!el.isConnected) return; state.page = 1; window.scrollTo(0, 0); refresh(); };
  $("#q", el).addEventListener("input", debounce((e) => { state.q = e.target.value; reload(); }, 220));
  $("#word", el)?.addEventListener("input", debounce((e) => { state.word = e.target.value.trim(); reload(); }, 400));
  refreshPlaceFilters();
  // The owner's lists, asked apart: made on any screen, they are not in the page's meta.
  api.get("/api/lists").then((r) => {
    if (!el.isConnected || !r.lists.length) return;
    labelOf.list = Object.fromEntries(r.lists.map((l) => [String(l.id), l.name]));
    mount($("#list", el), options([["", t("Qualquer lista")], ...r.lists.map((l) => [String(l.id), l.name])], state.list));
    $("#list-field", el).hidden = false;
    drawFilterControls();
  }).catch(() => {});
  for (const id of ["role", "channel", "email", "layer", "lang"]) {
    $(`#${id}`, el)?.addEventListener("change", (e) => { state[id] = e.target.value; reload(); });
  }
  $("#country", el)?.addEventListener("change", (e) => {
    state.country = e.target.value;
    if (state.country === "none" || (state.country && state.city && state.city !== "none"
        && !placeFilters.cities.some((c) => c.country === state.country && c.city === state.city))) {
      state.city = "";
    }
    syncPlaceSelects();
    reload();
  });
  $("#city", el)?.addEventListener("change", (e) => {
    state.city = e.target.value;
    reload();
  });
  $("#list", el)?.addEventListener("change", (e) => {
    state.list = e.target.value;
    state.list_out = state.list && listModeOut ? "1" : "";
    if (!state.list) listModeOut = false;
    reload();
  });
  bindPager(el, {
    getPage: () => state.page,
    getTotal: () => total,
    size: SIZE,
    onPage: (p) => { state.page = p; window.scrollTo(0, 0); refresh(); },
  });

  el.addEventListener("click", (e) => {
    const modeBtn = e.target.closest("[data-list-mode]");
    if (modeBtn) {
      listModeOut = modeBtn.dataset.listMode === "out";
      const nextOut = state.list && listModeOut ? "1" : "";
      if (nextOut !== state.list_out) {
        state.list_out = nextOut;
        reload();
      } else {
        drawFilterControls();
      }
      return;
    }
    const viewBtn = e.target.closest("[data-view]");
    if (viewBtn) {
      const v = viewBtn.dataset.view;
      state.view = state.view === v ? "" : v;
      reload();
      return;
    }
    const circleBtn = e.target.closest("[data-circle]");
    if (circleBtn) {
      const c = circleBtn.dataset.circle;
      state.circle = state.circle === c ? "" : c;
      reload();
      return;
    }
    const genderBtn = e.target.closest("[data-gender]");
    if (genderBtn) {
      const g = genderBtn.dataset.gender;
      state.gender = state.gender === g ? "" : g;
      reload();
      return;
    }
    if (e.target.closest("#more-filters")) {
      moreOpen = !moreOpen;
      drawFilterControls();
      return;
    }
    const drop = e.target.closest("[data-drop-filter]");
    if (drop) {
      const k = drop.dataset.dropFilter;
      state[k] = "";
      if (k === "list") { state.list_out = ""; listModeOut = false; }
      const sel = $(`#${k}`, el);
      if (sel) sel.value = "";
      if (k === "country" || k === "city") syncPlaceSelects();
      reload();
      return;
    }
    const scopeBtn = e.target.closest("[data-set-scope]");
    if (scopeBtn) {
      state.scope = scopeBtn.dataset.setScope === "all" ? "all" : "";
      refreshPlaceFilters();
      reload();
      return;
    }
    if (e.target.closest("#clear")) {
      Object.assign(state, { q: "", scope: "", view: "", circle: "", gender: "", role: "", channel: "", email: "", layer: "", lang: "", country: "", city: "", place_sure: "", word: "", list: "", list_out: "", sort: "rank", dir: "", page: 1 });
      listModeOut = false;
      for (const id of ["q", "role", "channel", "email", "layer", "lang", "country", "city", "word", "list"]) { const f = $(`#${id}`, el); if (f) f.value = ""; }
      syncPlaceSelects();
      refreshPlaceFilters();
      reload();
      return;
    }

    const checkAll = e.target.closest("#check-all");
    if (checkAll) {
      if (checkAll.checked) rows.forEach((r) => selected.add(r.uid));
      else selected.clear();
      lastCheckedIdx = null;
      syncChecks();
      return;
    }
    const rowCheck = e.target.closest("input.row-check");
    if (rowCheck) {
      toggleRowSelection(rowCheck.dataset.check, rowCheck.checked, e.shiftKey);
      return;
    }
    const checkCell = e.target.closest("td.col-check");
    if (checkCell) {
      const box = $("input.row-check", checkCell);
      if (box) {
        box.checked = !box.checked;
        toggleRowSelection(box.dataset.check, box.checked, e.shiftKey);
      }
      return;
    }

    // Quick row actions
    const qRole = e.target.closest("[data-quick-role]");
    if (qRole) {
      e.stopPropagation();
      const uid = qRole.dataset.quickRole;
      const item = rows.find((r) => r.uid === uid);
      openRoleMenu(qRole, item?.main_role || null, (picked) => applyAction([uid], { action: "role", value: picked }));
      return;
    }
    const qDnc = e.target.closest("[data-quick-dnc]");
    if (qDnc) {
      e.stopPropagation();
      const uid = qDnc.dataset.quickDnc;
      const item = rows.find((r) => r.uid === uid);
      handleQuickDnc(item, (val) => applyAction([uid], { action: "dnc", value: val }));
      return;
    }
    const qKind = e.target.closest("[data-quick-kind]");
    if (qKind) {
      e.stopPropagation();
      applyAction([qKind.dataset.uidAct], { action: "kind", value: qKind.dataset.quickKind });
      return;
    }

    // Batch bar actions
    const bRole = e.target.closest("[data-batch-role]");
    if (bRole) {
      e.stopPropagation();
      const uids = [...selected];
      openRoleMenu(bRole, null, (picked) => applyAction(uids, { action: "role", value: picked }));
      return;
    }
    const bList = e.target.closest("[data-batch-list]");
    if (bList) {
      e.stopPropagation();
      const uids = [...selected];
      openListMenu(bList, (listId, name) => applyAction(uids, { action: "list", value: listId, name }));
      return;
    }
    const bDnc = e.target.closest("[data-batch-dnc]");
    if (bDnc) {
      applyAction([...selected], { action: "dnc", value: bDnc.dataset.batchDnc === "1" });
      return;
    }
    const bKind = e.target.closest("[data-batch-kind]");
    if (bKind) {
      applyAction([...selected], { action: "kind", value: bKind.dataset.batchKind });
      return;
    }
    if (e.target.closest("[data-batch-clear]")) {
      selected.clear();
      lastCheckedIdx = null;
      syncChecks();
      return;
    }

    const sort = e.target.closest("[data-sort]");
    if (sort) {
      const key = sort.dataset.sort;
      const natural = key === "name" ? "asc" : "desc";
      if (state.sort === key) state.dir = (state.dir || natural) === "asc" ? "desc" : "asc";
      else { state.sort = key; state.dir = ""; }
      if (state.dir === natural) state.dir = "";
      return reload();
    }
    const tr = e.target.closest("tr[data-uid]");
    if (tr && !e.target.closest("a, button, input, select")) {
      if (e.shiftKey) {
        e.preventDefault();
        window.getSelection?.()?.removeAllRanges();
        toggleRowSelection(tr.dataset.uid, !selected.has(tr.dataset.uid), true);
        return;
      }
      if (e.ctrlKey || e.metaKey) {
        window.open(`#/p/${tr.dataset.uid}`, "_blank", "noopener");
        return;
      }
      openDrawer(tr.dataset.uid);
    }
  });

  const onKey = (e) => {
    if (e.key === "Escape" && selected.size && !activeDrawerUid() && !document.querySelector(".role-popover")) {
      selected.clear();
      lastCheckedIdx = null;
      syncChecks();
    }
  };
  document.addEventListener("keydown", onKey);
  window.addEventListener("scroll", debouncedSaveScroll, { passive: true });
  window.addEventListener("pagehide", saveScroll);

  // Capture any saved scroll before load() writes anything.
  const myHash = listHash(state);
  let targetScroll = 0;
  try {
    const back = JSON.parse(sessionStorage.getItem("voltar") || "null");
    if (back && stripDrawerParam(back.hash) === myHash) {
      targetScroll = Number(back.scroll || 0);
      sessionStorage.removeItem("voltar");
    } else {
      const saved = JSON.parse(sessionStorage.getItem(STATE_KEY) || "null");
      if (saved && saved.hash === myHash) targetScroll = Number(saved.scroll || 0);
    }
  } catch { /* storage off */ }

  await load();   // always fresh from the server: roles or names changed in a dossier show up here
  let unbindDrawer = () => {};
  if (el.isConnected) {   // left meanwhile: the side panel belongs to the next screen
    if (targetScroll > 0) {
      window.scrollTo(0, targetScroll);
      requestAnimationFrame(() => { if (el.isConnected) window.scrollTo(0, targetScroll); });
    } else if (!state.q && !hashQuery().get("p")) {
      $("#q", el).focus({ preventScroll: true });
    }
    scrollReady = true;
    unbindDrawer = bindDrawer({
      path: "/people",
      param: "p",
      ctx,
      label: N_("Pessoas"),
      getList: () => rows.map((r) => r.uid),
    });
  }
  const onPersonChanged = (e) => {
    const det = e.detail || {};
    const idx = rows.findIndex((r) => r.uid === det.uid);
    if (idx < 0) return;
    const r = rows[idx];
    if (det.kind && det.kind !== "pessoa") {
      rows.splice(idx, 1);
      total = Math.max(0, total - 1);
      selected.delete(det.uid);
      drawTable();
      return;
    }
    if (det.roles) {
      r.roles = det.roles;
      r.main_role = det.roles[0]?.tag || null;
      if (det.not_person !== undefined) r.not_person = det.not_person;
      const leavesRole = ((state.role === "sem_papel" || state.view === "sem_papel") && (r.roles.length > 0 || det.owner_said?.none))
        || (state.role && state.role !== "sem_papel" && !r.roles.some((x) => roleKey(x.tag) === state.role));
      if (leavesRole || r.not_person) {
        rows.splice(idx, 1);
        total = Math.max(0, total - 1);
        selected.delete(det.uid);
        drawTable();
        return;
      }
    }
    if (det.dnc !== undefined) {
      r.dnc_owner = det.dnc;
      r.dnc = Boolean(det.dnc || r.shut);
    }
    if (det.name !== undefined) {
      if (state.q || state.sort === "name") { refresh(); return; }
      r.name = det.name;
      if (det.name) r.hint = "";
    }
    if (det.email_changed || det.gender !== undefined || det.place !== undefined) { refresh(); return; }
    drawTable();
  };
  const onHashChange = () => {
    const path = (location.hash.slice(1) || "").split("?")[0];
    if (path !== "/people") return;
    const next = readState(hashQuery());
    if (listHash(next) === listHash(state)) return;
    const scopeChanged = next.scope !== state.scope;
    Object.assign(state, next);
    listModeOut = Boolean(state.list_out);
    for (const id of ["q", "role", "channel", "email", "layer", "lang", "country", "city", "word", "list"]) {
      const f = $(`#${id}`, el);
      if (f) f.value = state[id];
    }
    syncPlaceSelects();
    if (scopeChanged) refreshPlaceFilters();
    refresh();
  };
  window.addEventListener("hashchange", onHashChange);
  window.addEventListener("person-changed", onPersonChanged);
  return () => {
    saveScroll();
    closeRoleMenu();
    unbindDrawer();
    document.removeEventListener("keydown", onKey);
    window.removeEventListener("scroll", debouncedSaveScroll);
    window.removeEventListener("pagehide", saveScroll);
    window.removeEventListener("hashchange", onHashChange);
    window.removeEventListener("person-changed", onPersonChanged);
  };
}
