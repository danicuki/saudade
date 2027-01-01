// Companies: organisations, apart from the people. A list (search, order, pages) and one
// organisation's page: its addresses, the messages each way, your people who work there, and
// two actions: "é uma pessoa" (back to the people, your word, kept) and "não contatar".
import { $, ApiError, ago, api, bindPager, BRAND, date, debounce, empty, hashQuery, html, icon, latestOnly, mount, N_, num, pagerHtml, pageTitle, setHashQuery, t, tn, toast, vocab } from "../lib.js";

const SIZE = 50;
const COLUMNS = [["name", N_("Empresa ou serviço"), "asc"], ["volume", N_("Mensagens"), "desc"], ["last", N_("Último contato"), "desc"]];
const KIND_LABEL = vocab({
  email: N_("e-mail"), phone: N_("telefone"), whatsapp: "WhatsApp", signal: "Signal", telegram: "Telegram",
  linkedin: "LinkedIn", facebook: "Facebook", instagram: "Instagram", twitter: "Twitter/X",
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

  const newest = latestOnly(el);
  let total = 0;
  async function load() {
    if (!el.isConnected) return;   // typed just before leaving: the address is another screen's now
    setHashQuery("/companies", { ...state, page: state.page > 1 ? state.page : "", sort: state.sort === "volume" ? "" : state.sort });
    const dir = state.dir || (state.sort === "name" ? "asc" : "desc");
    const d = await newest(api.get("/api/companies", { ...state, dir, size: SIZE }));
    if (!d) return;
    total = d.total;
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
        state.q
          ? t("Tente outro nome ou domínio.")
          : t("Abra a tela Fontes e clique em Atualizar tudo (ou na etapa Empresas, com o modelo local) para separar as empresas."),
      ));
    mount($("#pager", el), pagerHtml({ page: d.page, size: d.size, total: d.total, count: d.rows.length }));
  }

  const refresh = () => load().catch((err) => toast(err.message, "bad"));
  const reload = () => { state.page = 1; refresh(); };
  $("#q", el).addEventListener("input", debounce((e) => { state.q = e.target.value; reload(); }, 220));
  bindPager(el, {
    getPage: () => state.page,
    getTotal: () => total,
    size: SIZE,
    onPage: (p) => { state.page = p; window.scrollTo(0, 0); refresh(); },
  });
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
    const tr = e.target.closest("tr[data-uid]");
    if (tr) location.hash = `#/companies/${tr.dataset.uid}`;
  });
  await load();
  if (!state.q && el.isConnected) $("#q").focus({ preventScroll: true });
}

async function one(el, uid) {
  let o;
  try {
    o = await api.get(`/api/companies/${uid}`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      mount(el, html`<div class="page">
        <a class="back" href="#/companies">${icon("arrowLeft")}${t("Empresas")}</a>
        ${empty(t("Empresa não encontrada."), t("Ela pode ter sido removida ou juntada a outra numa reconstrução."))}
      </div>`);
      return;
    }
    throw err;
  }
  let nameEdit = null;
  function drawOne() {
    if (!el.isConnected) return;   // left meanwhile: the title is another screen's now
    document.title = pageTitle(o.name || t("Empresas"));
    const isOrg = o.kind !== "pessoa";
    const other = o.kind === "outro";
    const dncExplicit = o.dnc_explicit ?? Boolean(o.dnc);
    const dncFlag = o.shut ? t("não contatar · {reason}", { reason: o.shut_reason }) : o.dnc ? t("não contatar") : "";
    const nInfo = o.name_info || {};
    const ownerNamed = Boolean(nInfo.owner_said);
    const origName = nInfo.name_auto ?? "";
    mount(el, html`<div class="page">
      <a class="back" href="#/companies">${icon("arrowLeft")}${t("Empresas")}</a>
      <div class="page-head"><div>
        ${nameEdit
          ? html`<form class="name-edit-form" id="name-edit-form" novalidate>
              <div class="name-edit-row">
                <input type="text" id="name-edit-input" name="name" maxlength="200" autocomplete="off"
                  placeholder="${origName || t("Nome")}" aria-label="${t("Nome")}"
                  value="${nameEdit.value ?? ""}" ${nameEdit.saving ? "disabled" : ""}>
                <button type="submit" class="btn primary sm" id="name-edit-save" ${nameEdit.saving ? "disabled" : ""}>${t("Salvar")}</button>
                <button type="button" class="btn ghost sm" id="name-edit-cancel" ${nameEdit.saving ? "disabled" : ""}>${t("Cancelar")}</button>
              </div>
              ${nameEdit.error ? html`<div class="place-edit-error" role="alert">${icon("alert")}<span>${nameEdit.error}</span></div>` : ""}
            </form>`
          : html`<div class="person-title-row">
              <h1>${o.name || t("(sem nome)")}</h1>
              <button type="button" class="btn ghost sm name-edit-btn" id="name-edit-open"
                title="${t("renomear")}" aria-label="${t("Renomear")}">${icon("edit")}</button>
            </div>`}
        ${ownerNamed ? html`<p class="owner-name-note small muted" data-owner-name-note>
          <span>${t("Nome dado por você · original: {name}", { name: origName || t("(sem nome)") })}</span>
          <button type="button" class="rel-opt rel-quiet" id="name-reset-orig">${t("voltar ao original")}</button>
        </p>` : ""}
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
  }

  async function saveOrgName(value, undoing = false) {
    if (nameEdit) {
      nameEdit = { ...nameEdit, saving: true, error: null };
      drawOne();
    }
    try {
      const r = await api.post(`/api/person/${o.uid}/name`, { name: value });
      o.name = r.name || "";
      o.name_info = {
        name: r.name || "",
        name_auto: r.name_auto ?? "",
        source: r.source || null,
        owner_said: r.owner_said ?? null,
      };
      nameEdit = null;
      drawOne();
      if (undoing) return toast(t("Desfeito"));
      toast(r.owner_said ? t("Nome salvo") : t("Voltou ao nome original"), "", {
        label: t("Desfazer"),
        run: () => saveOrgName(r.previous ?? null, true).catch((err) => toast(err.message, "bad")),
      });
    } catch (err) {
      if (nameEdit) {
        nameEdit = { ...nameEdit, saving: false, error: err.message };
        drawOne();
        $("#name-edit-input", el)?.focus();
      } else {
        toast(err.message, "bad");
      }
    }
  }

  async function kind(value) {
    try {
      await api.post(`/api/person/${o.uid}/kind`, { kind: value });
      toast(t(KIND_TOAST[value]));
      window.dispatchEvent(new Event("reroute"));
    } catch (err) { toast(t("Não gravou ({error})", { error: err.message }), "bad"); }
  }

  drawOne();
  el.addEventListener("submit", async (e) => {
    if (e.target.id !== "name-edit-form" || !nameEdit || nameEdit.saving) return;
    e.preventDefault();
    await saveOrgName($("#name-edit-input", el)?.value ?? nameEdit.value ?? "");
  });
  el.addEventListener("input", (e) => {
    if (e.target.id === "name-edit-input" && nameEdit) {
      nameEdit.value = e.target.value;
      nameEdit.error = null;
    }
  });
  el.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && nameEdit) {
      e.preventDefault();
      e.stopPropagation();
      nameEdit = null;
      drawOne();
      $("#name-edit-open", el)?.focus();
    }
  });
  el.addEventListener("click", async (e) => {
    if (e.target.closest("#name-edit-open")) {
      nameEdit = { value: o.name || "", error: null, saving: false };
      drawOne();
      const inp = $("#name-edit-input", el);
      if (inp) { inp.focus(); try { inp.select(); } catch { /* ignore */ } }
      return;
    }
    if (e.target.closest("#name-edit-cancel")) {
      nameEdit = null;
      drawOne();
      $("#name-edit-open", el)?.focus();
      return;
    }
    if (e.target.closest("#name-reset-orig")) {
      await saveOrgName(null);
      return;
    }
    if (e.target.closest("#is-person")) return kind("pessoa");
    if (e.target.closest("#is-org")) return kind("organizacao");
    if (e.target.closest("#is-other")) return kind("outro");
    if (e.target.closest("#dnc")) {
      const dncExplicit = o.dnc_explicit ?? Boolean(o.dnc);
      try {
        const r = await api.post(`/api/person/${o.uid}/dnc`, { value: !dncExplicit, reason: "code:orgs" });
        if (r.available === false) return toast(t("Ainda não disponível"), "bad");
        toast(r.dnc ? t("Gravado: não contatar.") : t("Gravado: pode contatar."));
        window.dispatchEvent(new Event("reroute"));
      } catch (err) { toast(t("Não gravou ({error})", { error: err.message }), "bad"); }
    }
  });
  return () => { document.title = BRAND; };
}

export async function render(el, params) {
  return params[0] ? one(el, params[0]) : list(el);
}
