// Companies: organisations, apart from the people. A list (search, order, pages) and one
// organisation's page: its addresses, the messages each way, your people who work there, and
// two actions: "é uma pessoa" (back to the people, your word, kept) and "não contatar".
import { $, ApiError, ago, api, BRAND, date, debounce, empty, hashQuery, html, icon, mount, N_, num, pageTitle, setHashQuery, t, tn, toast, vocab } from "../lib.js";

const SIZE = 50;
const COLUMNS = [["name", N_("Empresa ou serviço"), "asc"], ["volume", N_("Mensagens"), "desc"], ["last", N_("Último contato"), "desc"]];
const KIND_LABEL = vocab({
  email: N_("e-mail"), phone: N_("telefone"), whatsapp: "WhatsApp", signal: "Signal", telegram: "Telegram",
  linkedin: "LinkedIn", facebook: "Facebook", twitter: "Twitter/X",
});
const KIND_TOAST = {
  pessoa: N_("Gravado: é uma pessoa. Volta para Pessoas e para as contagens."),
  organizacao: N_("Gravado: é uma empresa."),
  outro: N_("Gravado: nem pessoa nem empresa."),
};

function period(o) {
  if (!o.first && !o.last) return html`<span class="muted">${t("sem mensagens")}</span>`;
  const a = (o.first || "").slice(0, 4), b = (o.last || "").slice(0, 4);
  return a === b ? a : `${a}–${b}`;
}

function messages(o) {
  return html`<span title="${t("eles escreveram / você escreveu")}">${num(o.n_in)} <span class="muted">${t("recebidas")}</span> · ${num(o.n_out)} <span class="muted">${t("enviadas")}</span></span>`;
}

function row(o) {
  return html`<tr data-uid="${o.uid}">
    <td><div class="name">${o.name || html`<span class="muted">${t("(sem nome)")}</span>`}
      ${o.dnc ? html`<span class="flag bad">${icon("ban")}${t("não contatar")}</span>` : ""}</div>
      <div class="hint">${o.domains.join(", ")}</div></td>
    <td>${messages(o)}</td>
    <td class="col-last" title="${date(o.last)}">${o.last ? ago(o.last) : html`<span class="muted">–</span>`} <span class="muted">${period(o)}</span></td>
    <td class="num">${o.n_people ? tn(o.n_people, "{n} pessoa", "{n} pessoas") : html`<span class="muted">–</span>`}</td>
    <td><span class="muted small">${o.why}</span></td>
  </tr>`;
}

async function list(el) {
  const q = hashQuery();
  const state = { q: q.get("q") || "", sort: q.get("sort") || "volume", dir: q.get("dir") || "", page: Number(q.get("page") || 1) };
  mount(el, html`<div class="page">
    <div class="page-head"><div><h1>${t("Empresas")}</h1>
      <p class="sub" id="count">&nbsp;</p></div></div>
    <p class="tag-note">${t("Empresas, lojas, bancos, instituições e serviços ficam aqui, fora das pessoas: não entram na contagem, no mapa, nos círculos, na revisão nem nas campanhas. Se alguém aqui é uma pessoa, abra e diga.")}</p>
    <div class="filters">
      <label class="search">${icon("search")}<input type="search" id="q" placeholder="${t("Nome, e-mail ou domínio")}" value="${state.q}" autocomplete="off" aria-label="${t("Buscar")}"></label>
    </div>
    <section class="card flush"><div class="table-wrap" id="table"></div><div class="pager" id="pager"></div></section>
  </div>`);

  let seq = 0;
  async function load() {
    const mine = ++seq;
    setHashQuery("/empresas", { ...state, page: state.page > 1 ? state.page : "", sort: state.sort === "volume" ? "" : state.sort });
    const dir = state.dir || (state.sort === "name" ? "asc" : "desc");
    const d = await api.get("/api/empresas", { ...state, dir, size: SIZE });
    if (mine !== seq || !el.isConnected) return;
    const base = tn(d.all, "{n} empresa ou serviço, {msgs} com mensagens trocadas", "{n} empresas e serviços, {msgs} com mensagens trocadas", {
      msgs: num(d.with_messages),
    });
    const listsPart = d.lists ? `; ${tn(d.lists, "{n} lista de e-mail fica à parte", "{n} listas de e-mail ficam à parte")}` : "";
    const foundPart = state.q ? ` · ${tn(d.total, "{n} encontrada", "{n} encontradas")}` : "";
    $("#count").textContent = base + listsPart + foundPart;
    const head = COLUMNS.map(([key, label]) => {
      const on = state.sort === key;
      const arrow = on ? ((state.dir || (key === "name" ? "asc" : "desc")) === "asc" ? "▲" : "▼") : "";
      return html`<th class="${on ? "sorted" : ""}"><button data-sort="${key}">${t(label)} <span class="arrow">${arrow}</span></button></th>`;
    });
    mount($("#table"), d.rows.length ? html`<table class="data orgs">
      <thead><tr>${head}<th>${t("Suas pessoas lá")}</th><th>${t("Por quê")}</th></tr></thead>
      <tbody>${d.rows.map(row)}</tbody></table>`
      : empty(
        state.q ? t("Nada com essa busca.") : t("Nenhuma empresa separada das pessoas."),
        state.q ? t("Tente outro nome ou domínio.") : t("Rode contacts orgs (ou contacts atualizar) para o sistema separar as empresas."),
      ));
    const first = (d.page - 1) * d.size + 1;
    const last = Math.min(d.total, d.page * d.size);
    mount($("#pager"), html`<span>${d.total ? t("{first}–{last} de {total}", { first: num(first), last: num(last), total: num(d.total) }) : ""}</span>
      <span class="row"><button class="btn sm" id="prev" ${d.page <= 1 ? "disabled" : ""}>${icon("arrowLeft")}${t("Anterior")}</button>
      <button class="btn sm" id="next" ${last >= d.total ? "disabled" : ""}>${t("Próxima")}${icon("arrowRight")}</button></span>`);
  }

  const reload = () => { state.page = 1; load(); };
  $("#q").addEventListener("input", debounce((e) => { state.q = e.target.value; reload(); }, 220));
  el.addEventListener("click", (e) => {
    const sort = e.target.closest("[data-sort]");
    if (sort) {
      const key = sort.dataset.sort;
      const natural = key === "name" ? "asc" : "desc";
      if (state.sort === key) state.dir = (state.dir || natural) === "asc" ? "desc" : "asc";
      else { state.sort = key; state.dir = ""; }
      if (state.dir === natural) state.dir = "";
      return reload();
    }
    if (e.target.closest("#prev")) { state.page -= 1; window.scrollTo(0, 0); return load(); }
    if (e.target.closest("#next")) { state.page += 1; window.scrollTo(0, 0); return load(); }
    const tr = e.target.closest("tr[data-uid]");
    if (tr) location.hash = `#/empresas/${tr.dataset.uid}`;
  });
  await load();
  if (!state.q && el.isConnected) $("#q").focus({ preventScroll: true });
}

async function one(el, uid) {
  let o;
  try {
    o = await api.get(`/api/empresas/${uid}`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      mount(el, html`<div class="page">
        <a class="back" href="#/empresas">${icon("arrowLeft")}${t("Empresas")}</a>
        ${empty(t("Empresa não encontrada."), t("Ela pode ter sido removida ou juntada a outra numa reconstrução."))}
      </div>`);
      return;
    }
    throw err;
  }
  document.title = pageTitle(o.name || t("Empresas"));
  const isOrg = o.kind !== "pessoa";
  const other = o.kind === "outro";
  const dncExplicit = o.dnc_explicit ?? Boolean(o.dnc);
  const dncFlag = o.shut ? t("não contatar · {reason}", { reason: o.shut_reason }) : o.dnc ? t("não contatar") : "";
  mount(el, html`<div class="page">
    <a class="back" href="#/empresas">${icon("arrowLeft")}${t("Empresas")}</a>
    <div class="page-head"><div><h1>${o.name || t("(sem nome)")}</h1>
      <p class="sub">${other ? t("Nem pessoa nem empresa (robô, agente, serviço automático) · {why}", { why: o.why })
        : isOrg ? t("Empresa ou serviço · {why}", { why: o.why }) : t("Agora conta como pessoa")}
        ${dncFlag ? html` · <span class="flag bad">${icon("ban")}${dncFlag}</span>` : ""}</p></div>
      <div class="actions">
        ${isOrg
          ? html`<button class="btn" id="is-person" type="button" title="${t("volta para a lista de pessoas e para as contagens")}">${icon("people")}${t("É uma pessoa")}</button>
                 ${other ? html`<button class="btn ghost" id="is-org" type="button">${icon("building")}${t("É uma empresa")}</button>`
                   : html`<button class="btn ghost" id="is-other" type="button" title="${t("robô, agente de IA, serviço automático")}">${icon("bot")}${t("Nem pessoa nem empresa")}</button>`}`
          : html`<a class="btn" href="#/p/${o.uid}">${icon("people")}${t("Abrir como pessoa")}</a>
                 <button class="btn ghost" id="is-org" type="button">${icon("building")}${t("Voltar a ser empresa")}</button>`}
        ${o.shut && !dncExplicit ? html`<span class="flag bad">${icon("ban")}${o.shut_reason}</span>`
          : html`<button class="btn ghost" id="dnc" type="button">${icon("ban")}${dncExplicit ? t("Pode contatar") : t("Não contatar")}</button>`}
      </div>
    </div>
    <div class="grid cols-2">
      <section class="card"><div class="card-head"><h2>${t("Histórico")}</h2><span class="hint">${t("mensagens trocadas")}</span></div>
        <div class="kv">
          <span>${t("Eles escreveram")}</span><span class="v">${num(o.n_in)}</span>
          <span>${t("Você escreveu")}</span><span class="v">${num(o.n_out)}</span>
          <span>${t("Primeira mensagem")}</span><span class="v">${o.first ? date(o.first) : "–"}</span>
          <span>${t("Último contato")}</span><span class="v">${o.last ? `${date(o.last)} (${ago(o.last)})` : "–"}</span>
        </div></section>
      <section class="card"><div class="card-head"><h2>${t("Endereços")}</h2><span class="hint">${tn(o.identities.length, "{n} forma de contato", "{n} formas de contato")}</span></div>
        ${o.identities.length ? html`<div class="kv">${o.identities.map((i) => html`<span>${i.value}</span><span class="v">${KIND_LABEL[i.kind] || i.kind}</span>`)}</div>`
          : html`<p class="muted">${t("Nenhum.")}</p>`}</section>
    </div>
    <section class="card"><div class="card-head"><h2>${t("Suas pessoas lá")}</h2>
      <span class="hint">${t("mesmo domínio de e-mail da empresa, ou a empresa na ficha da pessoa")}</span></div>
      ${o.people.length ? html`<div class="faces">${o.people.map((p) => html`<a href="#/p/${p.uid}">${p.name || t("(sem nome)")}</a>`)}</div>
        ${o.n_people > o.people.length ? html`<p class="tag-note">${t("e mais {n}", { n: num(o.n_people - o.people.length) })}.</p>` : ""}`
        : html`<p class="muted">${t("Ninguém que o sistema saiba.")}</p>`}
    </section>
    <p class="tag-note">${t("Conversar com empresas e ver o histórico com cada uma é outro produto, para depois. Aqui elas só ficam fora das pessoas.")}</p>
  </div>`);

  async function kind(value) {
    try {
      await api.post(`/api/person/${o.uid}/kind`, { kind: value });
      toast(t(KIND_TOAST[value]));
      window.dispatchEvent(new Event("reroute"));
    } catch (err) { toast(t("Não gravou ({error})", { error: err.message }), "bad"); }
  }
  $("#is-person")?.addEventListener("click", () => kind("pessoa"));
  $("#is-org")?.addEventListener("click", () => kind("organizacao"));
  $("#is-other")?.addEventListener("click", () => kind("outro"));
  $("#dnc")?.addEventListener("click", async () => {
    try {
      const r = await api.post(`/api/person/${o.uid}/dnc`, { value: !dncExplicit, reason: "code:orgs" });
      if (r.available === false) return toast(t("Ainda não disponível"), "bad");
      toast(r.dnc ? t("Gravado: não contatar.") : t("Gravado: pode contatar."));
      window.dispatchEvent(new Event("reroute"));
    } catch (err) { toast(t("Não gravou ({error})", { error: err.message }), "bad"); }
  });
  return () => { document.title = BRAND; };
}

export async function render(el, params) {
  return params[0] ? one(el, params[0]) : list(el);
}
