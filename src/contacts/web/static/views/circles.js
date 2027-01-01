// Circles (#/circles, #/circles/<key>): the large groups of the owner's life (a community, a
// university, a company, the parents at school), each a set of groups, e-mail lists, domains and
// organisations that hold the same people (circles.py). A big one is split into sub-circles (its
// groups, its teams). The owner renames or hides each one; that is kept.
import { attachCircleYearsChart, circleYearsChart } from "../charts.js";
import { $, $$, ago, api, ApiError, bar, BRAND, calcNow, calcNowCard, date, debounce, empty, html, icon, mount, N_, num, pageTitle, runningJob, runLangRewrite, score, t, tempBar, tHtml, tn, toast } from "../lib.js";
import { activeDrawerUid, bindDrawer, closeDrawer, openDrawer, refreshDrawerNav } from "../drawer.js";
import { avatar, batchBarHtml, batchToastLabel, closeRoleMenu, handleQuickDnc, openRoleMenu, rowActionsHtml } from "./people.js";
import { copyEmails, downloadCsv } from "./ask.js";

const KIND = {
  whatsapp: [N_("grupo de WhatsApp"), "whatsapp"], telegram: [N_("grupo de Telegram"), "telegram"], signal: [N_("grupo de Signal"), "signal"],
  facebook: [N_("grupo do Facebook"), "facebook"], linkedin: [N_("conversa no LinkedIn"), "linkedin"], twitter: [N_("grupo no Twitter/X"), "twitter"],
  instagram: [N_("grupo do Instagram"), "instagram"], list: [N_("lista de e-mail"), "list"], domain: [N_("domínio de e-mail"), "at"],
  org: [N_("empresa nas fichas"), "building"],
};
const SORTS = [
  ["hoje", N_("Mais presentes hoje")], ["tamanho", N_("Maiores")], ["recentes", N_("Mais recentes")], ["antigos", N_("Mais antigos")],
];
const MEMBERS_PAGE = 100;

const kindLabel = (k) => (KIND[k] ? t(KIND[k][0]) : k);
const kindIcon = (k) => icon((KIND[k] || [null, "group"])[1]);
const nameOf = (c) => c.name || t("Círculo sem nome");

function period(c) {
  if (!c.first_year) return t("sem datas");
  return c.first_year === c.last_year ? String(c.first_year) : `${c.first_year}–${c.last_year}`;
}

/** The old server (started before this screen existed) does not know the route. */
const oldServer = (err) => err instanceof ApiError && err.status === 404 && err.code === "unknown_route";
const restartEmpty = () => empty(
  t("Os círculos ainda não aparecem nesta interface."),
  t("Reinicie a interface para carregar esta tela."),
);

function sourceChip(s) {
  const title = tn(s.n, "{kind}: {inCount} de {n} pessoa está neste círculo", "{kind}: {inCount} de {n} pessoas estão neste círculo", {
    kind: kindLabel(s.kind), inCount: num(s.n_in),
  });
  return html`<span class="chip src-chip" title="${title}">${kindIcon(s.kind)}<span class="t">${s.title || html`<i>${t("(sem título)")}</i>`}</span></span>`;
}

function meta(c) {
  return html`<span>${tn(c.size, "{n} pessoa", "{n} pessoas")}</span><span>${period(c)}</span>${c.n_sub
    ? html`<span>${tn(c.n_sub, "{n} subcírculo", "{n} subcírculos")}</span>` : ""}${c.n_close
    ? html`<span class="close-n temp-inline temp-proximos"><i class="dot temp-dot temp-proximos"></i>${tn(c.n_close, "{n} próxima hoje", "{n} próximas hoje")}</span>`
    : c.n_present ? html`<span class="present-n temp-inline temp-presentes"><i class="dot temp-dot temp-presentes"></i>${tn(c.n_present, "{n} presente hoje", "{n} presentes hoje")}</span>` : html`<span class="muted">${t("ninguém próximo hoje")}</span>`}`;
}

function nameForm(c) {
  return html`<form class="rename" data-rename-form="${c.key}">
    <input type="text" name="name" maxlength="80" value="${c.renamed ? c.name : ""}" placeholder="${c.auto_name || t("Nome do círculo")}"
      aria-label="${t("Novo nome do círculo")}" autocomplete="off">
    <button class="btn primary sm" type="submit">${t("Salvar")}</button>
    <button class="btn ghost sm" type="button" data-rename-cancel>${t("Cancelar")}</button>
  </form>
  <p class="tag-note">${c.auto_name
    ? tHtml("Vazio volta ao nome automático (<b>{name}</b>).", { name: c.auto_name })
    : t("Vazio volta ao nome automático.")}</p>`;
}

/** The sub-circles of a circle, as links (the hidden ones only when asked). */
function subChips(c, showHidden) {
  const subs = (c.subs || []).filter((s) => showHidden || !s.hidden);
  if (!subs.length) return "";
  return html`<div class="chips circle-chips"><span class="k">${t("Subcírculos")}</span>${subs.slice(0, 6).map((s) => html`<a
    class="chip circle-chip ${s.hidden ? "weak" : ""}" href="#/circles/${s.key}" title="${s.hidden
      ? tn(s.size, "{n} pessoa · oculto", "{n} pessoas · oculto")
      : tn(s.size, "{n} pessoa", "{n} pessoas")}">${icon("circles")}${nameOf(s)}</a>`)}${subs.length > 6
    ? html`<a class="chip circle-chip weak" href="#/circles/${c.key}">+${num(subs.length - 6)}</a>` : ""}</div>`;
}

function card(c, editing, showHidden) {
  const more = c.size - c.faces.length;
  return html`<article class="card circle-card ${c.hidden ? "is-hidden" : ""}" data-key="${c.key}">
    <div class="circle-head">
      ${editing ? nameForm(c) : html`<a class="circle-name" href="#/circles/${c.key}"><h2>${nameOf(c)}</h2></a>
        <button class="btn ghost sm" type="button" data-rename="${c.key}" title="${t("renomear")}" aria-label="${t("renomear {name}", { name: nameOf(c) })}">${icon("edit")}</button>`}
    </div>
    <p class="circle-meta">${meta(c)}${c.other_language ? html`<span class="flag warn">${t("outra língua")}</span>` : ""}${c.hidden ? html`<span class="flag">${icon("eyeOff")}${t("oculto")}</span>` : ""}</p>
    ${c.sources.length ? html`<div class="chips">${c.sources.slice(0, 4).map(sourceChip)}</div>` : ""}
    ${subChips(c, showHidden)}
    <div class="circle-faces">${c.faces.map((p) => {
      const faceName = p.name || t("(sem nome)");
      const faceTitle = p.today != null ? t("{name} · hoje {score}", { name: faceName, score: score(p.today) }) : faceName;
      return html`<a href="#/p/${p.uid}" title="${faceTitle}">${avatar(p.name, p.main_role, "", p)}</a>`;
    })}
      ${more > 0 ? html`<a class="more" href="#/circles/${c.key}">+${num(more)}</a>` : ""}</div>
  </article>`;
}

function sortBy(list, how) {
  const out = [...list];
  if (how === "tamanho") out.sort((a, b) => b.size - a.size);
  else if (how === "recentes") out.sort((a, b) => (b.last_year || 0) - (a.last_year || 0) || b.size - a.size);
  else if (how === "antigos") out.sort((a, b) => (a.first_year || 9999) - (b.first_year || 9999) || b.size - a.size);
  return out;   // "hoje": the server's order (presence today)
}

const plainText = (s) => String(s || "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

async function save(key, body) {
  const r = await api.post(`/api/circles/${key}`, body);
  toast("name" in body ? (r.renamed ? t("Nome salvo") : t("Voltou ao nome automático")) : r.hidden ? t("Círculo oculto") : t("Círculo visível de novo"));
  return r;
}

async function renderList(el) {
  let data;
  try {
    data = await api.get("/api/circles", { hidden: "1" });
  } catch (err) {
    if (oldServer(err)) return mount(el, html`<div class="page">${restartEmpty()}</div>`);
    throw err;
  }
  // The module did not load: a rebuild cannot fix that, a restart can.
  if (data.available === false) return mount(el, html`<div class="page">${restartEmpty()}</div>`);
  if (!data.built || !((data.circles || []).length || data.n_hidden)) {
    const running = await runningJob();   // a rebuild already on its way: follow it, do not offer a second
    const card = data.built
      ? { title: t("Nenhum círculo encontrado."), sub: t("É preciso ter grupos, listas ou domínios em comum com várias pessoas. Você pode recalcular agora.") }
      : { title: t("Os círculos ainda não foram calculados."), sub: t("Calcule agora para agrupar grupos de conversa, listas, domínios e empresas desta base.") };
    mount(el, html`<div class="page">
      <div class="page-head"><div><h1>${t("Círculos")}</h1></div></div>
      <section class="card">${calcNowCard({ iconName: "circles", ...card, buttonId: "calc-circles", boxId: "circles-job" })}</section>
    </div>`);
    return calcNow({ button: $("#calc-circles", el), box: $("#circles-job", el), what: t("os círculos"), running });
  }
  const state = { q: "", sort: "hoje", hidden: false, editing: null };
  mount(el, html`<div class="page">
    <div class="page-head"><div><h1>${t("Círculos")}</h1><p class="sub" id="circles-sub">&nbsp;</p></div></div>
    <div class="filters">
      <label class="search">${icon("search")}<input type="search" id="circles-q" placeholder="${t("Nome, grupo, lista ou domínio")}" autocomplete="off" aria-label="${t("Buscar círculo")}"></label>
      <select id="circles-sort" aria-label="${t("Ordem")}">${SORTS.map(([v, label]) => html`<option value="${v}">${t(label)}</option>`)}</select>
      ${data.n_hidden ? html`<label class="check"><input type="checkbox" id="circles-hidden"> ${tn(data.n_hidden, "mostrar {n} oculto", "mostrar {n} ocultos")}</label>` : ""}
    </div>
    <div id="circles-lang-wrap"></div>
    <div id="circles-list"></div>
    <details class="how-it-works" id="circles-how">
      <summary>${t("Como funciona")}</summary>
      <div class="how-body">
        <p class="tag-note">${t("Cada círculo junta os grupos de conversa, listas de e-mail, domínios e empresas que têm as mesmas pessoas; um grupo enorme não cola dois mundos. Os maiores se dividem em subcírculos (os grupos de uma comunidade, os times de uma empresa). Uma pessoa pode estar em mais de um. O nome vem do grupo mais típico (ou do modelo local, só a partir dos títulos), e você pode trocar; seus nomes e ocultos ficam em todas as atualizações.")}</p>
      </div>
    </details>
  </div>`);

  function draw() {
    const words = plainText(state.q).split(/\s+/).filter(Boolean);
    const shown = sortBy(data.circles.filter((c) => (state.hidden || !c.hidden)
      && words.every((w) => plainText([c.name, c.auto_name, ...c.sources.map((s) => s.title),
        ...(c.subs || []).filter((s) => state.hidden || !s.hidden).map((s) => s.name)].join(" ")).includes(w))), state.sort);
    const visible = data.circles.filter((c) => !c.hidden);
    const subs = visible.reduce((n, c) => n + (c.subs || []).filter((s) => !s.hidden).length, 0);
    const people = data.n_people ?? visible.reduce((s, c) => s + c.size, 0);   // n_people: each person once
    const circlesText = tn(visible.length, "{n} círculo", "{n} círculos");
    const peopleText = tn(people, "{n} pessoa", "{n} pessoas");
    $("#circles-sub", el).textContent = subs
      ? t("{circles} (e {subs}) · {people}", { circles: circlesText, subs: tn(subs, "{n} subcírculo", "{n} subcírculos"), people: peopleText })
      : `${circlesText} · ${peopleText}`;
    const noneShown = words.length ? empty(t("Nenhum círculo com essa busca.")) : empty(t("Todos os círculos estão ocultos."), t("Marque a opção acima para vê-los."));
    const langWrap = $("#circles-lang-wrap", el);
    if (langWrap) {
      mount(langWrap, data.n_other_language > 0 ? html`<div class="lang-rewrite-bar" data-lang-rewrite="circles">
        <span class="flag warn">${icon("alert")}${tn(data.n_other_language, "{n} nome em outra língua", "{n} nomes em outra língua")}</span>
        <button type="button" class="btn sm" id="rewrite-circles">${icon("refresh")}${t("Reescrever")}</button>
      </div>
      <div class="lang-rewrite-status" id="circles-rewrite-status"></div>` : "");
    }
    mount($("#circles-list", el), shown.length ? html`<div class="circle-grid">${shown.map((c) => card(c, state.editing === c.key, state.hidden))}</div>` : noneShown);
    if (state.editing) $(`[data-rename-form="${state.editing}"] input`, el)?.focus();
  }
  draw();

  $("#circles-q", el).addEventListener("input", debounce((e) => { state.q = e.target.value; draw(); }, 150));
  $("#circles-sort", el).addEventListener("change", (e) => { state.sort = e.target.value; draw(); });
  $("#circles-hidden", el)?.addEventListener("change", (e) => { state.hidden = e.target.checked; draw(); });
  el.addEventListener("click", async (e) => {
    const rewriteBtn = e.target.closest("#rewrite-circles");
    if (rewriteBtn) {
      await runLangRewrite({
        button: rewriteBtn,
        box: $("#circles-rewrite-status", el),
        path: "/api/circles/rewrite",
        failedResult: (res) => res.model_down,
        doneToast: t("Nomes dos círculos reescritos"),
        onDone: async () => {
          const fresh = await api.get("/api/circles", { hidden: "1" });
          if (!el.isConnected) return;
          Object.assign(data, fresh);
          draw();
        },
      });
      return;
    }
    const rename = e.target.closest("[data-rename]");
    if (rename) { state.editing = rename.dataset.rename; return draw(); }
    if (e.target.closest("[data-rename-cancel]")) { state.editing = null; return draw(); }
  });
  el.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && state.editing) { state.editing = null; draw(); }
  });
  el.addEventListener("submit", async (e) => {
    const form = e.target.closest("[data-rename-form]");
    if (!form) return;
    e.preventDefault();
    const key = form.dataset.renameForm;
    try {
      const r = await save(key, { name: form.elements.name.value });
      Object.assign(data.circles.find((c) => c.key === key), r);
      state.editing = null;
      draw();
    } catch (err) {
      toast(err.message, "bad");
    }
  });
}

function hasConversation(m) {
  return m.today != null || m.peak != null || Boolean(m.last);
}

function memberRow(p, isSelected = false) {
  return html`<tr data-uid="${p.uid}" class="${isSelected ? "row-selected" : ""}">
    <td class="col-check"><input type="checkbox" class="row-check" data-check="${p.uid}" ${isSelected ? "checked" : ""} aria-label="${t("Selecionar {name}", { name: p.name || t("pessoa") })}"></td>
    <td><div class="person-cell">${avatar(p.name, p.main_role, "", p)}<div><div class="name"><a href="#/p/${p.uid}">${p.name || html`<span class="muted">${t("(sem nome)")}</span>`}</a>${p.dnc ? html` <span class="flag bad" title="${p.shut_reason || t("marcado por você como não contatar")}">${icon("ban")}${t("não contatar")}</span>` : ""}</div></div></div></td>
    <td><span class="score">${tempBar(p.today, p.peak, p.circle)}<b>${score(p.today)}</b></span></td>
    <td class="num">${p.peak != null ? html`<b>${score(p.peak)}</b> <span class="muted">${p.peak_year || ""}</span>` : html`<span class="muted">–</span>`}</td>
    <td class="col-act-cell" title="${date(p.last)}">${p.last ? ago(p.last) : html`<span class="muted">–</span>`}${rowActionsHtml(p, { circle: true })}</td>
  </tr>`;
}

function sourcesCard(c) {
  return html`<section class="card">
    <div class="card-head"><h2>${t("O que define este círculo")}</h2><span class="hint">${t("quantos do grupo estão aqui")}</span></div>
    ${c.sources.length ? html`<ul class="list-plain circle-sources">${c.sources.map((s) => html`<li>
      <span class="src-line">${kindIcon(s.kind)}<span><span class="t">${s.title || html`<i class="muted">${t("(sem título)")}</i>`}</span>
        <span class="muted small">${kindLabel(s.kind)}${s.first ? ` · ${s.first === s.last ? s.first : `${s.first}–${s.last}`}` : ""}</span></span></span>
      <span class="meta">${t("{shown} de {total}", { shown: num(s.n_in), total: num(s.n) })}</span></li>`)}</ul>
      ${(c.n_sources || 0) > c.sources.length ? html`<p class="tag-note" style="margin-top:6px">${tn(c.n_sources - c.sources.length, "e mais {n} grupo, lista ou domínio menor.", "e mais {n} grupos, listas ou domínios menores.")}</p>` : ""}`
      : html`<p class="muted">${t("Nenhum grupo, lista ou domínio com título está neste círculo.")}</p>`}
  </section>`;
}

function subsCard(c) {
  if (!(c.subs || []).length) return "";
  return html`<section class="card">
    <div class="card-head"><h2>${t("Subcírculos")}</h2><span class="hint">${num(c.subs.length)}</span></div>
    <p class="tag-note" style="margin-bottom:8px">${t("As partes deste círculo: grupos que se misturam pouco entre si. Uma pessoa pode estar em mais de uma.")}</p>
    <ul class="list-plain">${c.subs.map((s) => html`<li><a href="#/circles/${s.key}">${nameOf(s)}</a>
      <span class="meta">${tn(s.size, "{n} pessoa", "{n} pessoas")}${s.n_close ? ` · ${tn(s.n_close, "{n} próxima hoje", "{n} próximas hoje")}` : ""}${s.hidden ? ` · ${t("oculto")}` : ""}</span></li>`)}</ul>
  </section>`;
}

function nearbyCard(c) {
  if (!c.nearby.length) return "";
  return html`<section class="card">
    <div class="card-head"><h2>${t("Também nos grupos deste círculo")}</h2><span class="hint">${num(c.nearby.length)}</span></div>
    <p class="tag-note" style="margin-bottom:8px">${t("Estão em grupos ou listas deste círculo, mas convivem mais em outros.")}</p>
    <ul class="list-plain">${c.nearby.slice(0, 30).map((p) => html`<li><a href="#/p/${p.uid}">${p.name || t("(sem nome)")}</a>
      <span class="meta">${p.today != null ? t("hoje {score}", { score: score(p.today) }) : ""}</span>
      <button class="btn sm ghost" type="button" data-member="1" data-uid-member="${p.uid}" title="${t("é deste círculo")}">${icon("check")}${t("pôr")}</button></li>`)}</ul>
    ${c.nearby.length > 30 ? html`<p class="tag-note" style="margin-top:6px">${t("e mais {n}", { n: num(c.nearby.length - 30) })}.</p>` : ""}
  </section>`;
}

function takenOutCard(c) {
  if (!(c.taken_out || []).length) return "";
  return html`<section class="card">
    <div class="card-head"><h2>${t("Você tirou deste círculo")}</h2><span class="hint">${num(c.taken_out.length)}</span></div>
    <p class="tag-note" style="margin-bottom:8px">${t("Ficam fora em todas as atualizações. Quem só veio pelos mesmos grupos que eles sai junto.")}</p>
    <ul class="list-plain">${c.taken_out.map((p) => html`<li><a href="#/p/${p.uid}">${p.name || t("(sem nome)")}</a>
      <button class="btn sm ghost" type="button" data-member="" data-uid-member="${p.uid}">${icon("undo")}${t("desfazer")}</button></li>`)}</ul>
  </section>`;
}

async function renderOne(el, key, ctx) {
  let c;
  try {
    c = await api.get(`/api/circles/${key}`);
  } catch (err) {
    if (oldServer(err)) return mount(el, html`<div class="page">${restartEmpty()}</div>`);
    if (err instanceof ApiError && err.status === 404) {
      return mount(el, html`<div class="page"><a class="back" href="#/circles">${icon("arrowLeft")}${t("Círculos")}</a>
        ${empty(t("Círculo não encontrado."), t("Ele pode ter mudado no último cálculo dos círculos."))}</div>`);
    }
    throw err;
  }
  if (c.available === false) return mount(el, html`<div class="page">${restartEmpty()}</div>`);
  if (!el.isConnected) return;   // left meanwhile: title and side panel belong to the next screen
  let editing = false;
  let all = false;
  let selectedYear = null;
  let showQuiet = false;
  let chartCleanup = null;
  const selected = new Set();
  let lastCheckedIdx = null;
  document.title = pageTitle(nameOf(c));

  function memberSets() {
    const filtered = selectedYear != null
      ? c.members.filter((m) => (m.years || []).includes(selectedYear))
      : c.members;
    const active = filtered.filter(hasConversation);
    const quiet = filtered.filter((m) => !hasConversation(m));
    const mainShown = all ? active : active.slice(0, MEMBERS_PAGE);
    const shown = showQuiet ? [...mainShown, ...quiet] : mainShown;
    return { filtered, active, quiet, mainShown, shown };
  }

  const visibleMembers = () => memberSets().shown;

  function drawBatchBar() {
    const wrap = $("#circle-batch-wrap", el);
    if (wrap) mount(wrap, batchBarHtml(selected.size, { circle: true }));
  }

  function syncChecks() {
    const list = visibleMembers();
    const allBox = $("#circle-check-all", el);
    for (const box of $$("input.row-check", el)) {
      const on = selected.has(box.dataset.check);
      box.checked = on;
      box.closest("tr")?.classList.toggle("row-selected", on);
    }
    if (allBox) {
      allBox.checked = list.length > 0 && list.every((r) => selected.has(r.uid));
      allBox.indeterminate = !allBox.checked && list.some((r) => selected.has(r.uid));
    }
    drawBatchBar();
  }

  function toggleRowSelection(uid, checked, shiftKey) {
    const list = visibleMembers();
    const idx = list.findIndex((r) => r.uid === uid);
    if (idx < 0) return;
    if (shiftKey && lastCheckedIdx != null) {
      const a = Math.min(lastCheckedIdx, idx);
      const b = Math.max(lastCheckedIdx, idx);
      for (let i = a; i <= b; i++) {
        if (checked) selected.add(list[i].uid);
        else selected.delete(list[i].uid);
      }
    } else if (checked) {
      selected.add(uid);
    } else {
      selected.delete(uid);
    }
    lastCheckedIdx = idx;
    syncChecks();
  }

  async function applyCircleBatch(uids, payload) {
    if (!uids.length) return;
    try {
      const r = await api.post("/api/people/batch", { uids, ...payload });
      if (!r.count) return;
      const byUid = new Map(r.updated.map((u) => [u.uid, u]));
      const gone = new Set();
      for (const m of c.members) {
        const u = byUid.get(m.uid);
        if (!u) continue;
        if (u.removed_from_circle || (u.kind && u.kind !== "pessoa") || u.not_person) {
          gone.add(m.uid);
          continue;
        }
        if (u.main_role !== undefined) m.main_role = u.main_role;
        if (u.dnc !== undefined) m.dnc = u.dnc;
        if (u.dnc_owner !== undefined) m.dnc_owner = u.dnc_owner;
        if (u.shut !== undefined) m.shut = u.shut;
        if (u.shut_reason !== undefined) m.shut_reason = u.shut_reason;
      }
      if (gone.size) {
        c.members = c.members.filter((m) => !gone.has(m.uid));
        c.size = Math.max(0, (c.size || gone.size) - gone.size);
        if (gone.has(activeDrawerUid())) closeDrawer();
      }
      const freshEmails = await api.get(`/api/circles/${key}/emails`).catch(() => null);
      if (freshEmails?.emails) c.emails = freshEmails.emails;
      else if (gone.size) c.emails = (c.emails || []).filter((m) => !gone.has(m.uid));
      selected.clear();
      lastCheckedIdx = null;
      draw();
      const keepY = window.scrollY;
      const stillShut = payload.action === "dnc" && !payload.value && r.updated.length === 1 && r.updated[0].shut;
      const label = stillShut
        ? t("Sua marca foi retirada, mas continua como não contatar ({reason})", { reason: r.updated[0].shut_reason || t("bloqueado num app") })
        : batchToastLabel(payload, r.count);
      toast(label, "", r.undo?.length ? {
        label: t("Desfazer"),
        run: async () => {
          try {
            await api.post("/api/people/batch-undo", { undo: r.undo });
            Object.assign(c, await api.get(`/api/circles/${key}`));
            draw();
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

  function csvFilename() {
    const slug = plainText(nameOf(c)).replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60) || c.key || "circulo";
    return `${slug}-${new Date().toISOString().slice(0, 10)}.csv`;
  }

  function draw() {
    if (chartCleanup) { chartCleanup(); chartCleanup = null; }
    const { filtered, active, quiet, mainShown, shown } = memberSets();
    const allChecked = shown.length > 0 && shown.every((m) => selected.has(m.uid));
    const from = c.name_kind ? kindLabel(c.name_kind) : null;
    const chart = circleYearsChart(c.years, { selectedYear });
    const emails = c.emails || [];
    const hasEmails = emails.length > 0;
    const noEmailTitle = t("Nenhuma pessoa deste círculo tem e-mail disponível para contato");
    const csvTitle = hasEmails
      ? t("Um arquivo .csv com nome e e-mail de cada pessoa da lista, salvo nesta máquina")
      : noEmailTitle;
    const emailsBar = c.members.length ? html`<div class="row" id="circle-emails" style="padding:0 18px 10px">
      <button type="button" class="btn sm" data-copy="lines" ${hasEmails ? "" : html`disabled title="${noEmailTitle}"`}>${icon("copy")}${t("copiar e-mails (um por linha)")}</button>
      <button type="button" class="btn sm" data-copy="comma" ${hasEmails ? "" : html`disabled title="${noEmailTitle}"`}>${icon("copy")}${t("copiar separados por vírgula")}</button>
      <button type="button" class="btn sm" data-csv ${hasEmails ? "" : "disabled"} title="${csvTitle}">${icon("download")}${t("baixar CSV")}</button>
      <span class="muted small">${tn(emails.length, "{n} de {total} pessoas tem e-mail", "{n} de {total} pessoas têm e-mail", { total: num(c.members.length) })}</span>
    </div>` : "";
    const quietBtn = quiet.length ? html`<div class="pager quiet-bar">
      <button class="btn ghost sm" type="button" id="circle-toggle-quiet">${showQuiet
        ? t("ocultar {n} sem conversa", { n: num(quiet.length) })
        : t("mais {n} sem conversa", { n: num(quiet.length) })}</button></div>` : "";
    mount(el, html`<div class="page">
      <section class="card">
        <a class="back" href="#/circles">${icon("arrowLeft")}${t("Círculos")}</a>${c.parent ? html` <a class="back" href="#/circles/${c.parent.key}">· ${tHtml("parte de <b>{name}</b>", { name: nameOf(c.parent) })}</a>` : ""}
        <div class="circle-top">
          <div class="who">
            ${editing ? nameForm(c) : html`<h1>${nameOf(c)}</h1>`}
            <p class="tag-note">${c.renamed
              ? t("nome seu · automático: {name}", { name: c.auto_name || t("nenhum") })
              : c.model_name
                ? t("nome do modelo local · dos dados: {name}", { name: c.auto_name || t("nenhum") })
                : from ? t("nome tirado de: {from}", { from }) : t("sem grupo com título: dê um nome")}</p>
            ${c.other_language ? html`<div class="lang-rewrite-bar" data-lang-rewrite="circle">
              <span class="flag warn">${icon("alert")}${t("Em outra língua")}</span>
              <button type="button" class="btn sm" id="rewrite-circle-one">${icon("refresh")}${t("Reescrever")}</button>
            </div>
            <div class="lang-rewrite-status" id="circle-rewrite-status"></div>` : ""}
            ${c.hidden ? html`<p class="flag" style="margin-top:6px">${icon("eyeOff")}${t("oculto: não aparece na lista nem nos dossiês")}</p>` : ""}
            <div class="row" style="margin-top:10px">
              ${editing ? "" : html`<button class="btn sm" type="button" id="circle-rename">${icon("edit")}${t("Renomear")}</button>`}
              <button class="btn sm ${c.hidden ? "on" : ""}" type="button" id="circle-hide">${icon(c.hidden ? "eye" : "eyeOff")}${c.hidden ? t("Mostrar de novo") : t("Ocultar")}</button>
              <a class="btn sm" href="#/ties?c=${c.key}">${icon("ties")}${t("Ver como grafo")}</a>
            </div>
          </div>
          <div class="figures">
            <span class="k">${t("pessoas")}</span><span class="k">${t("período")}</span><span class="k">${t("próximas hoje")}</span><span class="k">${t("presentes hoje")}</span>
            <span class="v">${num(c.size)}</span><span class="v">${period(c)}</span><span class="v ${c.n_close ? "temp-inline temp-proximos" : ""}">${num(c.n_close)}</span><span class="v ${c.n_present ? "temp-inline temp-presentes" : ""}">${num(c.n_present)}</span>
          </div>
        </div>
        ${chart ? html`<div class="chart-wrap circle-years-chart" id="circle-years">${chart.svg}</div>` : ""}
      </section>
      <div class="grid cols-main">
        <section class="card flush">
          <div class="card-head">
            <div class="row"><h2>${t("Pessoas")}</h2>${selectedYear != null ? html`<button type="button" class="chip active-filter-chip" id="circle-clear-year" title="${t("Limpar filtro de ano")}"><span>${tHtml("Ano: <b>{year}</b>", { year: selectedYear })}</span>${icon("x")}</button>` : ""}</div>
            <span class="hint">${selectedYear != null ? tn(filtered.length, "{n} pessoa ativa em {year}", "{n} pessoas ativas em {year}", { year: selectedYear }) : t("da mais próxima hoje para a mais distante")}</span>
          </div>
          ${emailsBar}
          ${shown.length ? html`<div class="table-wrap"><table class="data">
            <thead><tr><th class="col-check"><input type="checkbox" id="circle-check-all" ${allChecked ? "checked" : ""} aria-label="${t("Selecionar todas")}"></th><th>${t("Pessoa")}</th><th title="${t("conversa dos dois lados vale inteiro; dia sem resposta vale menos; mensagem longa não vale mais que uma média")}">${t("Hoje")}</th><th title="${t("os 2 anos de conversa mais presente, com a mesma regra de resposta e limite por mensagem")}">${t("Auge")}</th><th>${t("Último contato")}</th></tr></thead>
            <tbody>${shown.map((m) => memberRow(m, selected.has(m.uid)))}</tbody></table></div>
            ${active.length > mainShown.length ? html`<div class="pager"><span>${t("{shown} de {total}", { shown: num(mainShown.length), total: num(active.length) })}</span>
              <button class="btn sm" type="button" id="circle-all">${t("mostrar todas")}</button></div>` : ""}
            ${quietBtn}`
            : filtered.length ? html`<p class="muted" style="padding:12px 18px 8px">${t("Nenhuma conversa individual registrada com estas pessoas.")}</p>${quietBtn}`
            : selectedYear != null ? html`<div class="empty"><p>${t("Ninguém deste círculo com atividade registrada em {year}.", { year: selectedYear })}</p>
                <p><button class="btn sm" type="button" id="circle-clear-year">${t("Mostrar todos os anos")}</button></p></div>`
            : html`<p class="muted" style="padding:0 18px 16px">${t("Ninguém deste círculo está na base de pessoas atual.")}</p>`}
        </section>
        <div class="stack">${subsCard(c)}${sourcesCard(c)}${nearbyCard(c)}${takenOutCard(c)}</div>
      </div>
      <div id="circle-batch-wrap">${batchBarHtml(selected.size, { circle: true })}</div>
    </div>`);
    if (chart) {
      const wrap = $("#circle-years", el);
      if (wrap) {
        chartCleanup = attachCircleYearsChart(wrap, chart.rows, (year) => {
          selectedYear = selectedYear === year ? null : year;
          all = false;
          showQuiet = false;
          selected.clear();
          lastCheckedIdx = null;
          draw();
        });
      }
    }
    if (editing) $(".rename input", el)?.focus();
    refreshDrawerNav();
  }
  draw();

  const unbindDrawer = bindDrawer({
    path: `/circles/${key}`,
    param: "p",
    ctx,
    label: c.name || N_("Círculo sem nome"),
    getList: () => visibleMembers().map((m) => m.uid),
  });
  const onPersonChanged = (e) => {
    const det = e.detail || {};
    const idx = c.members.findIndex((m) => m.uid === det.uid);
    if (idx < 0) return;
    if (det.kind && det.kind !== "pessoa") {
      c.members.splice(idx, 1);
      c.size = Math.max(0, (c.size || 1) - 1);
      c.emails = (c.emails || []).filter((m) => m.uid !== det.uid);
      selected.delete(det.uid);
      draw();
      return;
    }
    if (det.roles) c.members[idx].main_role = det.roles[0]?.tag || null;
    if (det.name !== undefined) c.members[idx].name = det.name;
    if (det.dnc !== undefined) {
      c.members[idx].dnc_owner = det.dnc;
      c.members[idx].dnc = Boolean(det.dnc || c.members[idx].shut);
    }
    draw();
    api.get(`/api/circles/${key}/emails`).then((r) => {
      if (r?.emails && el.isConnected) { c.emails = r.emails; if (!editing) draw(); }
    }).catch(() => {});
  };
  window.addEventListener("person-changed", onPersonChanged);

  el.addEventListener("click", async (e) => {
    const copyBtn = e.target.closest("[data-copy]");
    if (copyBtn) { copyEmails(c.emails || [], copyBtn.dataset.copy); return; }
    if (e.target.closest("[data-csv]")) {
      if ((c.emails || []).length) downloadCsv(c.emails, csvFilename());
      return;
    }
    if (e.target.closest("#circle-rename")) { editing = true; return draw(); }
    const rewriteOneBtn = e.target.closest("#rewrite-circle-one");
    if (rewriteOneBtn) {
      await runLangRewrite({
        button: rewriteOneBtn,
        box: $("#circle-rewrite-status", el),
        path: "/api/circles/rewrite",
        failedResult: (res) => res.model_down,
        doneToast: t("Nomes dos círculos reescritos"),
        onDone: async () => {
          const fresh = await api.get(`/api/circles/${key}`);
          if (!el.isConnected) return;
          Object.assign(c, fresh);
          document.title = pageTitle(nameOf(c));
          draw();
        },
      });
      return;
    }
    if (e.target.closest("[data-rename-cancel]")) { editing = false; return draw(); }
    if (e.target.closest("#circle-all")) { all = true; return draw(); }
    if (e.target.closest("#circle-toggle-quiet")) { showQuiet = !showQuiet; return draw(); }
    if (e.target.closest("#circle-clear-year")) { selectedYear = null; selected.clear(); lastCheckedIdx = null; return draw(); }
    if (e.target.closest("#circle-hide")) {
      try {
        Object.assign(c, await save(c.key, { hidden: !c.hidden }));
        draw();
      } catch (err) { toast(err.message, "bad"); }
      return;
    }
    const checkAll = e.target.closest("#circle-check-all");
    if (checkAll) {
      if (checkAll.checked) visibleMembers().forEach((m) => selected.add(m.uid));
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
      const item = c.members.find((m) => m.uid === uid);
      openRoleMenu(qRole, item?.main_role || null, (picked) => applyCircleBatch([uid], { action: "role", value: picked }));
      return;
    }
    const qDnc = e.target.closest("[data-quick-dnc]");
    if (qDnc) {
      e.stopPropagation();
      const uid = qDnc.dataset.quickDnc;
      const item = c.members.find((m) => m.uid === uid);
      handleQuickDnc(item, (val) => applyCircleBatch([uid], { action: "dnc", value: val }));
      return;
    }
    const qKind = e.target.closest("[data-quick-kind]");
    if (qKind) {
      e.stopPropagation();
      applyCircleBatch([qKind.dataset.uidAct], { action: "kind", value: qKind.dataset.quickKind });
      return;
    }
    const qRemove = e.target.closest("[data-quick-remove]");
    if (qRemove) {
      e.stopPropagation();
      applyCircleBatch([qRemove.dataset.quickRemove], { action: "circle_remove", circle_key: c.key });
      return;
    }

    // Batch actions
    const bRole = e.target.closest("[data-batch-role]");
    if (bRole) {
      e.stopPropagation();
      const uids = [...selected];
      openRoleMenu(bRole, null, (picked) => applyCircleBatch(uids, { action: "role", value: picked }));
      return;
    }
    const bDnc = e.target.closest("[data-batch-dnc]");
    if (bDnc) {
      applyCircleBatch([...selected], { action: "dnc", value: bDnc.dataset.batchDnc === "1" });
      return;
    }
    const bKind = e.target.closest("[data-batch-kind]");
    if (bKind) {
      applyCircleBatch([...selected], { action: "kind", value: bKind.dataset.batchKind });
      return;
    }
    if (e.target.closest("[data-batch-circle-remove]")) {
      applyCircleBatch([...selected], { action: "circle_remove", circle_key: c.key });
      return;
    }
    if (e.target.closest("[data-batch-clear]")) {
      selected.clear();
      lastCheckedIdx = null;
      syncChecks();
      return;
    }

    const said = e.target.closest("[data-uid-member]");
    if (said) {
      const member = said.dataset.member === "" ? null : said.dataset.member === "1";
      try {
        await api.post(`/api/circles/${c.key}/member`, { uid: said.dataset.uidMember, member });
        toast(member === false ? t("Tirada do círculo. Quem só veio pelos mesmos grupos sai na próxima atualização dos círculos.")
          : member ? t("Posta no círculo.") : t("Desfeito."));
        Object.assign(c, await api.get(`/api/circles/${key}`));
        draw();
      } catch (err) { toast(err.message, "bad"); }
      return;
    }
    const personLink = e.target.closest('a[href^="#/p/"]');
    if (personLink && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
      const m = personLink.getAttribute("href").match(/^#\/p\/([\w-]+)$/);
      if (m) { e.preventDefault(); openDrawer(m[1]); return; }
    }
    const tr = e.target.closest("tr[data-uid]");
    if (tr && !e.target.closest("a, button, input, select")) {
      if (e.shiftKey) {
        e.preventDefault();
        window.getSelection?.()?.removeAllRanges();
        toggleRowSelection(tr.dataset.uid, !selected.has(tr.dataset.uid), true);
        return;
      }
      openDrawer(tr.dataset.uid);
    }
  });
  el.addEventListener("keydown", (e) => { if (e.key === "Escape" && editing) { editing = false; draw(); } });
  const onDocKey = (e) => {
    if (e.key === "Escape" && selected.size && !activeDrawerUid() && !document.querySelector(".role-popover")) {
      selected.clear();
      lastCheckedIdx = null;
      syncChecks();
    }
  };
  document.addEventListener("keydown", onDocKey);
  el.addEventListener("submit", async (e) => {
    const form = e.target.closest("[data-rename-form]");
    if (!form) return;
    e.preventDefault();
    try {
      Object.assign(c, await save(c.key, { name: form.elements.name.value }));
      if (!el.isConnected) return;
      editing = false;
      document.title = pageTitle(nameOf(c));
      draw();
    } catch (err) { toast(err.message, "bad"); }
  });
  return () => {
    if (chartCleanup) { chartCleanup(); chartCleanup = null; }
    closeRoleMenu();
    unbindDrawer();
    document.removeEventListener("keydown", onDocKey);
    window.removeEventListener("person-changed", onPersonChanged);
    document.title = BRAND;
  };
}

export async function render(el, [key], ctx) {
  return key ? renderOne(el, key, ctx) : renderList(el);
}
