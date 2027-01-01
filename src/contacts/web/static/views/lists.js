// Your lists (#/lists, #/lists/<id>): groups the owner gathers himself ("fizeram Vipassana"),
// kept as his word. The index makes a list; one list shows who may belong, closest first, to
// answer one at a time (S yes, N no, → skip), the people already in it, and someone added by
// name. What is decided leaves the screen at once, with "Desfazer". Imported addresses nobody
// has wait in their own card: each with the people it may belong to and a search, to link it
// to its person (the address becomes theirs, so they are in the list) or set it aside.
import {
  $, ApiError, ago, api, BRAND, CHANNEL_LABEL, debounce, empty, html, icon, latestOnly, mount, num, pageTitle, score, t, timestamp, tn, toast,
} from "../lib.js";
import { activeDrawerUid, bindDrawer, openDrawer, refreshDrawerNav } from "../drawer.js";
import { avatar } from "./people.js";

const REFILL = 8;   // fewer suggestions than this on screen: ask for more
const UNMATCHED = 10;      // addresses without a person shown at first
const UNMATCHED_MORE = 20; // ... and how many more "Mostrar mais" brings
const UNMATCHED_REFILL = 4;
const UNMATCHED_MAX = 100; // the most the server sends: the rest comes as these are answered

export async function render(el, [id], ctx) {
  if (id) return one(el, Number(id), ctx);
  return index(el);
}

// ---------------------------------------------------------------- every list

function newListForm(lists) {
  return html`<section class="card">
    <div class="card-head"><h2>${t("Nova lista")}</h2></div>
    <form id="new-list" class="list-form">
      <label class="field">${t("Nome")}<input type="text" name="name" maxlength="60" required autocomplete="off"
        placeholder="${t("Ex.: Fizeram Vipassana")}"></label>
      <label class="field">${t("Palavras que ajudam a achar (opcional)")}<input type="text" name="words" maxlength="400" autocomplete="off"
        placeholder="${t("Ex.: vipassana, dhamma, goenka")}"></label>
      <label class="field">${t("E-mails de quem faz parte (opcional)")}
        <textarea name="emails" id="new-list-emails" rows="3" placeholder="${t("Ex.: ana@exemplo.com, beto@exemplo.com ou as linhas de um CSV…")}"></textarea></label>
      <div class="import-controls">
        <label class="btn sm import-file-label">
          ${icon("upload")}<span id="new-list-file-name">${t("Escolher .csv ou .txt")}</span>
          <input type="file" id="new-list-file" accept=".csv,.txt,text/csv,text/plain">
        </label>
        <button class="btn ${lists.length ? "" : "primary"}" type="submit">${icon("plus")}${t("Criar lista")}</button>
      </div>
    </form>
    <p class="tag-note">${t("O sistema sugere quem disse uma dessas palavras nas conversas com você ou está num círculo com ela no nome, os mais próximos primeiro. Sem palavras, vale o nome da lista.")}</p>
    <p class="tag-note">${t("Com e-mails (por exemplo, os assinantes exportados da sua newsletter), quem tiver algum deles já entra na lista. Depois, em Pessoas, dá para ver quem está fora dela.")}</p>
  </section>`;
}

async function index(el) {
  const d = await api.get("/api/lists");
  mount(el, html`<div class="page">
    <div class="page-head"><div><h1>${t("Suas listas")}</h1>
      <p class="sub">${d.lists.length ? tn(d.lists.length, "{n} lista feita por você", "{n} listas feitas por você")
        : t("Grupos que você mesmo junta, com sugestões de quem pode entrar.")}</p></div></div>
    ${d.lists.length ? html`<section class="card flush"><div class="table-wrap"><table class="data lists-table">
      <thead><tr><th>${t("Lista")}</th><th class="num">${t("Pessoas")}</th><th>${t("Palavras")}</th></tr></thead>
      <tbody>${d.lists.map((l) => html`<tr data-list="${l.id}">
        <td><a href="#/lists/${l.id}"><b>${l.name}</b></a></td><td class="num">${num(l.n)}</td>
        <td class="muted small">${(l.words.length ? l.words : [l.name]).join(", ")}</td></tr>`)}</tbody>
    </table></div></section>` : ""}
    ${newListForm(d.lists)}
  </div>`);
  el.addEventListener("submit", async (e) => {
    const form = e.target.closest("#new-list");
    if (!form) return;
    e.preventDefault();
    try {
      const made = await api.post("/api/lists", { name: form.elements.name.value, words: form.elements.words.value });
      const emails = form.elements.emails.value;
      if (emails.trim()) {
        const r = await api.post(`/api/lists/${made.id}/addresses`, { text: emails, mode: "add" });
        toast(importSummaryText(r));
      }
      location.hash = `#/lists/${made.id}`;
    } catch (err) { toast(err.message, "bad"); }
  });
  el.addEventListener("change", (e) => {
    if (e.target.id !== "new-list-file") return;
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      $("#new-list-emails", el).value = String(reader.result || "");
      $("#new-list-file-name", el).textContent = file.name;
    };
    reader.onerror = () => toast(t("Não consegui ler o arquivo."), "bad");
    reader.readAsText(file);
  });
  el.addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-list]");
    if (tr && !e.target.closest("a")) location.hash = `#/lists/${tr.dataset.list}`;
  });
}

// ---------------------------------------------------------------- one list

function why(s, opened) {
  const parts = [];
  const near = Math.max(s.today ?? 0, s.peak ?? 0);
  if (near > 0) {
    parts.push((s.peak ?? 0) > (s.today ?? 0) + 1
      ? t("proximidade {today} (auge {peak})", { today: score(s.today), peak: score(s.peak) })
      : t("proximidade {today}", { today: score(s.today) }));
  }
  if (s.mentions) {
    const said = tn(s.mentions, "citou {words} {n} vez", "citou {words} {n} vezes",
      { words: s.words.map((w) => `“${w}”`).join(", ") });
    parts.push(html`<button type="button" class="link-btn" data-evidence="${s.uid}" aria-expanded="${opened ? "true" : "false"}"
      title="${t("Ver as mensagens (V)")}">${said} ${icon(opened ? "minus" : "plus")}</button>`);
  }
  for (const c of s.circles || []) parts.push(t("no círculo “{circle}”", { circle: c }));
  return parts.map((p, i) => html`${i ? " · " : ""}${p}`);
}

/** The messages behind a suggestion: the words around the list's word, newest first. */
function evidenceBox(ev, name) {
  if (!ev || ev.loading) return html`<div class="evidence muted small">${t("procurando…")}</div>`;
  if (!ev.items.length) return html`<div class="evidence muted small">${t("Nenhuma mensagem com essas palavras.")}</div>`;
  return html`<div class="evidence"><ul>${ev.items.map((m) => html`<li>
      <span class="ev-meta">${timestamp(m.ts)} · ${CHANNEL_LABEL[m.channel] || m.channel} · ${m.group
        ? t("{name} no grupo “{group}”", { name: name || t("Pessoa"), group: m.group })
        : m.mine ? t("você escreveu") : t("{name} escreveu", { name: name || t("Pessoa") })}
        ${m.url ? html` · <a href="${m.url}" target="_blank" rel="noopener noreferrer">${t("abrir no Gmail")}</a>` : ""}</span>
      <span class="ev-text">${m.snippet.before}<mark>${m.snippet.word}</mark>${m.snippet.after}</span></li>`)}</ul>
    ${ev.total > ev.items.length ? html`<p class="muted small">${tn(ev.total - ev.items.length, "e mais {n} mensagem, mais antiga", "e mais {n} mensagens, mais antigas")}</p>` : ""}
  </div>`;
}

function suggestionRow(s, current, ev) {
  return html`<li class="suggest-row ${current ? "current" : ""}" data-uid="${s.uid}">
    <span class="person-cell">${avatar(s.name, s.main_role, "", s)}<span class="who">
      <a class="name" href="#/p/${s.uid}">${s.name || html`<span class="muted">${t("(sem nome)")}</span>`}</a>
      ${s.dnc ? html`<span class="flag bad">${icon("ban")}${t("não contatar")}</span>` : ""}
      <span class="why">${why(s, Boolean(ev))}</span></span></span>
    <span class="acts"><button class="btn sm ${current ? "primary" : ""}" type="button" data-yes="${s.uid}" title="${t("Está na lista (S)")}">${icon("check")}${t("Sim")}</button>
      <button class="btn sm" type="button" data-no="${s.uid}" title="${t("Não está, e não sugerir de novo (N)")}">${icon("x")}${t("Não")}</button></span>
    ${ev ? evidenceBox(ev, s.name) : ""}
  </li>`;
}

function memberRow(p) {
  return html`<li data-uid="${p.uid}">
    <span class="person-cell">${avatar(p.name, p.main_role, "", p)}<span class="who">
      <a class="name" href="#/p/${p.uid}">${p.name || p.hint || html`<span class="muted">${t("(sem nome)")}</span>`}</a>
      <span class="why">${p.today != null ? t("hoje {score}", { score: score(p.today) }) : ""}${p.last ? ` · ${ago(p.last)}` : ""}</span></span></span>
    <button class="btn ghost sm" type="button" data-out="${p.uid}" title="${t("Tirar da lista")}">${icon("x")}</button>
  </li>`;
}

function listSubtitle(d) {
  const parts = [tn(d.n, "{n} pessoa na lista", "{n} pessoas na lista")];
  if (d.n_addresses) parts.push(tn(d.n_addresses, "{n} e-mail importado", "{n} e-mails importados"));
  if (d.n_unmatched) parts.push(t("{n} sem pessoa", { n: num(d.n_unmatched) }));
  return parts.join(" · ");
}

// ---------------------------------------------------------------- addresses without a person

const CANDIDATE_WHY = {
  file: () => t("mesmo nome"),
  name: () => t("nome parecido com o endereço"),
  address: () => t("outro e-mail com o mesmo começo"),
};

/** One person an address may belong to (a candidate or a search result), with "Vincular". */
function pickRow(address, p, said) {
  const parts = [said, p.email || "", p.today != null ? t("hoje {score}", { score: score(p.today) }) : ""].filter(Boolean);
  return html`<li>
    <span class="person-cell">${avatar(p.name || p.hint, p.main_role, "", p)}<span class="who">
      <a class="name" href="#/p/${p.uid}">${p.name || p.hint || html`<span class="muted">${t("(sem nome)")}</span>`}</a>
      <span class="why">${parts.join(" · ")}</span></span></span>
    <button class="btn sm" type="button" data-um-link="${p.uid}" data-address="${address}">${icon("link")}${t("Vincular")}</button>
  </li>`;
}

function unmatchedRow(item, look) {
  const dead = item.linkable === false;   // not an address a person can have (add_email refuses it)
  const open = look && !item.holder && !dead;
  return html`<li class="um-row ${open ? "current" : ""}" data-address="${item.address}">
    <div class="um-head">
      <span class="um-who"><b class="um-address">${item.written}</b>
        ${item.hint ? html`<span class="um-hint">${item.hint}</span>` : ""}</span>
      <span class="acts">
        ${!open && !item.holder && !dead ? html`<button class="btn sm" type="button" data-um-open="${item.address}">${icon("search")}${t("Buscar pessoa")}</button>` : ""}
        <button class="btn ghost sm" type="button" data-um-aside="${item.address}"
          title="${t("Não é ninguém da sua base: tira da fila, sem apagar o e-mail da lista")}">${icon("x")}${t("Deixar de lado")}</button>
      </span>
    </div>
    ${item.holder ? html`<p class="um-note">${item.holder.me ? t("Este e-mail é seu.")
      : html`${t("Este e-mail já está numa ficha que não é de uma pessoa:")} <a href="#/p/${item.holder.uid}">${item.holder.name || t("(sem nome)")}</a>`}</p>` : ""}
    ${dead ? html`<p class="um-note">${t("Este endereço não é um e-mail válido: não dá para vincular a ninguém.")}</p>` : ""}
    ${item.candidates.length && !dead ? html`<ul class="um-people">${item.candidates.map((c) => pickRow(item.address, c, CANDIDATE_WHY[c.why]?.() || ""))}</ul>` : ""}
    ${open ? html`<label class="search">${icon("search")}<input type="search" data-um-q="${item.address}" value="${look.q}"
        placeholder="${t("Buscar a pessoa pelo nome, e-mail ou telefone")}" autocomplete="off"
        aria-label="${t("Buscar a pessoa de {email}", { email: item.written })}"></label>
      ${look.found.length ? html`<ul class="um-people um-found">${look.found.map((r) => pickRow(item.address, r, ""))}</ul>`
        : look.q.trim() && !look.busy ? html`<p class="muted small um-none">${t("Ninguém encontrado com esse texto.")}</p>` : ""}` : ""}
  </li>`;
}

function asideRow(item) {
  return html`<li class="um-row" data-address="${item.address}">
    <div class="um-head">
      <span class="um-who"><b class="um-address">${item.written}</b>
        ${item.hint ? html`<span class="um-hint">${item.hint}</span>` : ""}</span>
      <span class="acts"><button class="btn sm" type="button" data-um-back="${item.address}">${icon("undo")}${t("Trazer de volta")}</button></span>
    </div>
  </li>`;
}

function importSummaryText(r) {
  if (!r) return "";
  if (!r.read) {
    return r.mode === "replace"
      ? t("Endereços importados removidos da lista.")
      : t("Nenhum e-mail encontrado no texto.");
  }
  const addrs = tn(r.read, "{n} endereço", "{n} endereços");
  const matched = tn(r.people_matched, "{n} pessoa encontrada", "{n} pessoas encontradas");
  const unmatched = t("{n} sem ninguém na base", { n: num(r.unmatched) });
  const main = t("{addrs}: {matched}, {unmatched}.", { addrs, matched, unmatched });
  if (!r.already_there) return main;
  const added = tn(r.new, "{n} novo", "{n} novos");
  const kept = tn(r.already_there, "{n} já estava", "{n} já estavam");
  return `${main} ${t("({added}, {kept})", { added, kept })}`;
}

async function one(el, id, ctx) {
  let d;
  let s = { total: 0, words: [], items: [] };
  try {
    d = await api.get(`/api/lists/${id}`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      mount(el, html`<div class="page"><a class="back" href="#/lists">${icon("arrowLeft")}${t("Suas listas")}</a>
        ${empty(t("Lista não encontrada."), t("Ela pode ter sido apagada."))}</div>`);
      return;
    }
    throw err;
  }
  if (!el.isConnected) return;   // left meanwhile: title and side panel belong to the next screen
  let editing = false;
  let importing = false;
  let importMode = "add";
  let importBusy = false;
  let importDraft = "";
  let importFileName = "";
  let importResult = null;
  let loadingSuggestions = true;
  let u = { total: d.n_unmatched || 0, aside: d.n_aside || 0, items: [] };   // addresses without a person
  let uLoading = true;
  const newestUnmatched = latestOnly(el);
  const newestSuggestions = latestOnly(el);
  const newestList = latestOnly(el);
  const newestFound = latestOnly(el);
  let uLimit = UNMATCHED;
  let uAside = false;                                // showing the ones set aside
  const look = { address: null, q: "", found: [], busy: false };   // the row being searched
  // Answered here: uid -> the number of the last question for suggestions asked before that
  // answer was saved (Infinity while saving). Those questions may still bring the person back.
  const answered = new Map();
  let asks = 0;
  const opened = new Map();     // uid -> the messages behind that suggestion, shown under it
  let found = [];   // people found by name, to add
  let addQ = "";    // the name being typed

  function draw() {
    if (!el.isConnected) return;
    document.title = pageTitle(d.name);
    mount(el, html`<div class="page">
      <a class="back" href="#/lists">${icon("arrowLeft")}${t("Suas listas")}</a>
      <div class="page-head"><div><h1>${d.name}</h1>
        <p class="sub" id="list-count">${listSubtitle(d)}</p></div>
        <div class="actions">
          <button class="btn ghost sm ${importing ? "on" : ""}" type="button" id="list-import">${icon("at")}${t("Importar e-mails")}</button>
          <button class="btn ghost sm ${editing ? "on" : ""}" type="button" id="list-edit">${icon("edit")}${t("Editar")}</button>
          <button class="btn ghost sm" type="button" id="list-delete">${icon("x")}${t("Apagar")}</button>
        </div></div>
      ${importing ? html`<section class="card" id="import-panel">
        <form id="import-form" class="import-form">
          <div class="card-head">
            <h2>${t("Importar e-mails")}</h2>
            ${d.n_addresses ? html`<span class="hint">${tn(d.n_addresses, "{n} e-mail na lista ({matched} na base)", "{n} e-mails na lista ({matched} na base)", { matched: num(d.n_matched || 0) })}</span>` : ""}
          </div>
          <p class="tag-note">${t("Cole uma lista de e-mails ou escolha um arquivo .csv ou .txt (por exemplo, os assinantes exportados da sua newsletter). Quem tiver algum desses e-mails entra na lista.")}</p>
          <textarea name="text" id="import-text" rows="5" placeholder="${t("Ex.: ana@exemplo.com, beto@exemplo.com ou as linhas de um CSV…")}"
            aria-label="${t("E-mails para importar")}">${importDraft}</textarea>
          <div class="import-controls">
            <label class="btn sm import-file-label">
              ${icon("upload")}<span id="import-file-name">${importFileName || t("Escolher .csv ou .txt")}</span>
              <input type="file" id="import-file" accept=".csv,.txt,text/csv,text/plain">
            </label>
            <div class="seg" role="group" aria-label="${t("Modo de importação")}">
              <button type="button" class="${importMode === "add" ? "on" : ""}" data-import-mode="add" aria-pressed="${importMode === "add"}">${t("Acrescentar")}</button>
              <button type="button" class="${importMode === "replace" ? "on" : ""}" data-import-mode="replace" aria-pressed="${importMode === "replace"}">${t("Substituir todos")}</button>
            </div>
            <span class="row import-submit-row">
              <button class="btn primary sm" type="submit" id="import-submit" ${importBusy ? "disabled" : ""}>${t("Importar")}</button>
              <button class="btn sm" type="button" id="list-import-cancel">${t("Fechar")}</button>
            </span>
          </div>
          ${importResult ? html`<p class="import-result" id="import-result" role="status">${importSummaryText(importResult)}
            ${importResult.unmatched && d.n_unmatched ? html` <button type="button" class="link-btn" id="import-see-unmatched">${t("Ver os e-mails sem pessoa")}</button>` : ""}</p>` : ""}
        </form>
      </section>` : ""}
      ${editing ? html`<section class="card"><form id="list-form" class="list-form">
        <label class="field">${t("Nome")}<input type="text" name="name" maxlength="60" required value="${d.name}" autocomplete="off"></label>
        <label class="field">${t("Palavras que ajudam a achar")}<input type="text" name="words" maxlength="400" value="${d.words.join(", ")}"
          placeholder="${t("Ex.: vipassana, dhamma, goenka")}" autocomplete="off"></label>
        <span class="row"><button class="btn primary sm" type="submit">${t("Salvar")}</button>
          <button class="btn sm" type="button" id="list-edit-cancel">${t("Cancelar")}</button></span></form></section>` : ""}
      <section class="card" id="unmatched-card" hidden></section>
      <div class="grid cols-main">
        <section class="card" id="suggest-card"></section>
        <section class="card" id="members-card"></section>
      </div>
    </div>`);
    drawUnmatched();
    drawSuggestions();
    drawMembers();
  }

  // The addresses nobody has. One row at a time is open for a search; `focus` puts the
  // cursor back in it after a redraw (never on the first one: the page did not ask).
  function drawUnmatched(focus = false) {
    const box = $("#unmatched-card", el);
    if (!box) return;
    box.hidden = !(u.total || u.aside);
    if (box.hidden) { mount(box, html``); return; }
    const free = (x) => !x.holder && x.linkable !== false;
    if (!uAside && !u.items.some((x) => x.address === look.address && free(x))) openRow(u.items.find(free)?.address || null);
    const more = u.items.length < UNMATCHED_MAX ? u.total - u.items.length : 0;
    // The cursor goes to the open row only when it is not busy elsewhere (another field of the page).
    const active = document.activeElement;
    focus = focus && (!active || active === document.body || box.contains(active));
    mount(box, uAside ? html`<div class="card-head"><h2>${t("E-mails deixados de lado")}</h2>
        <span class="hint">${num(u.aside)}</span></div>
      <p class="tag-note">${t("Continuam na lista importada, fora da fila. Traga de volta quem você quiser vincular.")}
        <button type="button" class="link-btn" id="um-aside-toggle">${t("Voltar para os e-mails sem pessoa")}</button></p>
      <ul class="list-plain unmatched">${u.items.map(asideRow)}</ul>`
      : html`<div class="card-head"><h2>${t("E-mails sem pessoa")}</h2>
        <span class="hint">${uLoading && !u.items.length ? t("procurando…") : num(u.total)}</span></div>
      <p class="tag-note">${t("Vieram na importação, mas ninguém na sua base tem esses endereços. Ache de quem é cada um e vincule: o e-mail passa a ser da pessoa e ela entra na lista.")}</p>
      ${u.items.length ? html`<ul class="list-plain unmatched">${u.items.map((x) => unmatchedRow(x, x.address === look.address ? look : null))}</ul>`
        : uLoading ? "" : html`<p class="muted small">${t("Nenhum e-mail esperando: todos têm pessoa ou foram deixados de lado.")}</p>`}
      ${more > 0 || u.aside ? html`<p class="um-foot">
        ${more > 0 ? html`<button type="button" class="btn sm" id="um-more">${tn(more, "Mostrar mais ({n} restante)", "Mostrar mais ({n} restantes)")}</button>` : ""}
        ${u.aside ? html`<button type="button" class="link-btn" id="um-aside-toggle">${tn(u.aside, "{n} deixado de lado", "{n} deixados de lado")}</button>` : ""}</p>` : ""}`);
    if (focus) {
      const input = $("[data-um-q]", box);
      if (input) { input.focus(); input.setSelectionRange(input.value.length, input.value.length); }
    }
  }

  // Opens one row for a search. A name that came with the address and found nobody by
  // itself starts the search (a first name alone, say).
  function openRow(address) {
    const item = u.items.find((x) => x.address === address);
    Object.assign(look, { address, q: "", found: [], busy: false });
    if (item && item.hint && !item.candidates.length) { look.q = item.hint; searchPerson(address, look.q); }
  }

  async function searchPerson(address, q) {
    if (!q.trim()) { look.found = []; look.busy = false; return; }
    look.busy = true;
    let rows = [];
    try { rows = (await api.get("/api/people", { q, size: 6 })).rows; } catch (err) { toast(err.message, "bad"); }
    if (look.address !== address || look.q !== q) return;   // another row, or more typing since
    const offered = new Set((u.items.find((x) => x.address === address)?.candidates || []).map((c) => c.uid));
    look.found = rows.filter((r) => !offered.has(r.uid));
    look.busy = false;
    if (el.isConnected) drawUnmatched(document.activeElement?.matches?.("[data-um-q]"));
  }
  const searchSoon = debounce((address, q) => searchPerson(address, q), 220);

  async function loadUnmatched(focus = false) {
    uLoading = true;
    try {
      const got = await newestUnmatched(api.get(`/api/lists/${id}/unmatched`, uAside ? { aside: 1 } : { limit: uLimit }));
      if (!got) return;                               // asked again since: that answer is the one to show
      u = got;
      if (uAside && !u.aside) { uAside = false; return loadUnmatched(focus); }
    } catch (err) {
      toast(err.message, "bad");
    }
    uLoading = false;
    drawUnmatched(focus);
  }

  function counts(r) {
    for (const key of ["n", "n_addresses", "n_matched", "n_unmatched", "n_aside"]) if (r[key] != null) d[key] = r[key];
    const count = $("#list-count", el);
    if (count) count.textContent = listSubtitle(d);
  }

  // The row answered leaves at once and the next one opens; the queue refills as it empties.
  function leave(address) {
    const asking = uLoading;                         // a listing on its way still has this row
    u.items = u.items.filter((x) => x.address !== address);
    drawUnmatched(true);
    if (asking || (u.items.length < UNMATCHED_REFILL && u.total > u.items.length)) loadUnmatched(true);
  }

  async function linkAddress(address, uid) {
    try {
      const r = await api.post(`/api/lists/${id}/link`, { address, uid });
      counts(r);
      u.total = r.n_unmatched;
      u.aside = r.n_aside;
      s.items = s.items.filter((x) => x.uid !== r.uid);
      leave(address);
      drawSuggestions();
      refreshList();
      const said = { email: r.email, name: r.name || t("Pessoa") };
      toast(r.in_list ? t("{email} agora é de {name}, que está na lista.", said) : t("{email} agora é de {name}.", said), "", {
        label: t("Desfazer"),
        run: async () => {
          try {
            await api.post(`/api/person/${r.uid}/remove-email`, { email: r.email });
            await Promise.all([reloadList(), loadSuggestions(), loadUnmatched()]);
            toast(t("Desfeito."));
          } catch (err) { toast(err.message, "bad"); }
        },
      });
    } catch (err) {
      toast(err.message, "bad");
      loadUnmatched();                               // the row as it is now (its button back, or who holds it)
    }
  }

  async function setAside(address, aside) {
    const item = u.items.find((x) => x.address === address);
    try {
      const r = await api.post(`/api/lists/${id}/aside`, { address, aside });
      counts(r);
      u.total = r.n_unmatched;
      u.aside = r.n_aside;
      if (uAside && !u.aside) { uAside = false; await loadUnmatched(); } else leave(address);
      if (!aside) return;
      toast(t("{email} deixado de lado.", { email: item?.written || address }), "", {
        label: t("Desfazer"),
        run: async () => {
          try {
            counts(await api.post(`/api/lists/${id}/aside`, { address, aside: false }));
            await loadUnmatched();
            toast(t("Desfeito."));
          } catch (err) { toast(err.message, "bad"); }
        },
      });
    } catch (err) {
      toast(err.message, "bad");
      drawUnmatched();
    }
  }

  function drawSuggestions() {
    const box = $("#suggest-card", el);
    if (!box) return;
    const words = (s.words.length ? s.words : d.words.length ? d.words : [d.name]).map((w) => `“${w}”`).join(", ");
    mount(box, html`<div class="card-head"><h2>${t("Quem pode entrar")}</h2>
        <span class="hint">${loadingSuggestions ? t("procurando…") : tn(s.total, "{n} sugestão", "{n} sugestões")}</span></div>
      <p class="tag-note">${t("Quem citou {words} nas conversas com você ou está num círculo com esse nome, os mais próximos primeiro.", { words })}
        <span class="keys"><span class="kbd">S</span> ${t("sim")} · <span class="kbd">N</span> ${t("não")} · <span class="kbd">V</span> ${t("ver as mensagens")} · <span class="kbd">→</span> ${t("pular")}</span></p>
      ${s.items.length ? html`<ul class="list-plain suggest">${s.items.map((x, i) => suggestionRow(x, i === 0, opened.get(x.uid)))}</ul>`
        : loadingSuggestions ? "" : html`<p class="muted small">${t("Nenhuma sugestão agora. Acrescente palavras em Editar, ou adicione pelo nome.")}</p>`}`);
    refreshDrawerNav();
  }

  // The card is made once and then filled in parts: a name being typed there, with its cursor,
  // stays while the people of the list arrive, and each letter typed draws only what it found.
  function drawMembers() {
    const box = $("#members-card", el);
    if (!box) return;
    if (!$("#add-q", box)) {
      mount(box, html`<div class="card-head"><h2>${t("Na lista")}</h2><span class="hint" id="members-n"></span></div>
        <label class="search">${icon("search")}<input type="search" id="add-q" placeholder="${t("Adicionar pelo nome, e-mail ou telefone")}"
          autocomplete="off" aria-label="${t("Adicionar pelo nome")}" value="${addQ}"></label>
        <div id="add-results"></div>
        <div id="members-list"></div>`);
      drawFound();
    }
    $("#members-n", box).textContent = num(d.n);
    mount($("#members-list", box), d.rows.length ? html`<ul class="list-plain members">${d.rows.map(memberRow)}</ul>`
      : html`<p class="muted small">${t("Ninguém ainda: responda as sugestões ou adicione pelo nome.")}</p>`);
    const count = $("#list-count", el);
    if (count) count.textContent = listSubtitle(d);
  }

  function drawFound() {
    const box = $("#add-results", el);
    if (box) mount(box, found.length ? html`<ul class="list-plain">${found.map((r) => html`<li>
      <span class="person-cell">${avatar(r.name || r.hint, r.main_role, "", r)}<span class="who"><span class="name">${r.name || r.hint}</span>
        <span class="why">${r.today != null ? t("hoje {score}", { score: score(r.today) }) : ""}</span></span></span>
      <button class="btn sm" type="button" data-add="${r.uid}">${icon("plus")}${t("Adicionar")}</button></li>`)}</ul>` : "");
  }

  async function loadSuggestions() {
    const mine = ++asks;
    loadingSuggestions = true;
    drawSuggestions();
    try {
      const got = await newestSuggestions(api.get(`/api/lists/${id}/suggestions`));
      if (!got) return;
      got.items = got.items.filter((x) => !(answered.get(x.uid) >= mine));
      s = got;
    } catch (err) { toast(err.message, "bad"); }
    loadingSuggestions = false;
    drawSuggestions();
  }

  async function reloadList() {
    const got = await newestList(api.get(`/api/lists/${id}`));
    if (!got) return;
    d = got;
    drawMembers();
  }
  const refreshList = () => reloadList().catch((err) => toast(err.message, "bad"));

  async function say(uid, member, name) {
    const r = await api.post(`/api/lists/${id}/member`, { uid, member });
    const label = member === true ? t("{name} está na lista.", { name: name || t("Pessoa") })
      : member === false ? t("{name} não está na lista e não será sugerida de novo.", { name: name || t("Pessoa") })
        : t("Desfeito.");
    toast(label, "", member === null ? null : {
      label: t("Desfazer"),
      run: async () => {
        try {
          await api.post(`/api/lists/${id}/member`, { uid: r.uid, member: r.before });
          await Promise.all([reloadList(), loadSuggestions()]);
          toast(t("Desfeito."));
        } catch (err) { toast(err.message, "bad"); }
      },
    });
    return r;
  }

  // A suggestion answered: it leaves at once (answers never wait for each other); a yes joins
  // the people of the list.
  async function decide(uid, member) {
    const i = s.items.findIndex((x) => x.uid === uid);
    if (i < 0) return;
    answered.set(uid, Infinity);
    const [item] = s.items.splice(i, 1);
    s.total = Math.max(0, s.total - 1);
    if (member) {
      d.rows = [{ ...item, last: null }, ...d.rows];
      d.n += 1;
    }
    drawSuggestions();
    drawMembers();
    try {
      await say(uid, member, item.name);
      answered.set(uid, asks);
      if (member) refreshList();
    } catch (err) {
      toast(err.message, "bad");
      answered.delete(uid);
      await Promise.all([refreshList(), loadSuggestions()]);
    }
    if (s.items.length < REFILL && s.total > s.items.length) loadSuggestions();
  }

  async function toggleEvidence(uid) {
    if (opened.has(uid)) { opened.delete(uid); drawSuggestions(); return; }
    opened.set(uid, { loading: true });
    drawSuggestions();
    try {
      const ev = await api.get(`/api/lists/${id}/evidence`, { uid });
      if (opened.has(uid)) opened.set(uid, ev);
    } catch (err) { opened.delete(uid); toast(err.message, "bad"); }
    if (el.isConnected) drawSuggestions();
  }

  function skip() {
    if (s.items.length < 2) return;
    s.items.push(s.items.shift());
    drawSuggestions();
  }

  const search = debounce(async () => {
    try {
      const r = await newestFound(addQ.trim() ? api.get("/api/people", { q: addQ, size: 8 }) : { rows: [] });
      if (!r) return;
      const inside = new Set(d.rows.map((x) => x.uid));
      found = r.rows.filter((x) => !inside.has(x.uid));
      drawFound();
    } catch (err) { toast(err.message, "bad"); }
  }, 220);

  draw();
  loadSuggestions();
  if (u.total || u.aside) loadUnmatched(); else uLoading = false;

  const unbindDrawer = bindDrawer({
    path: `/lists/${id}`,
    param: "p",
    ctx,
    label: d.name,
    getList: () => [...s.items.map((x) => x.uid), ...d.rows.map((x) => x.uid)],
  });

  el.addEventListener("input", (e) => {
    if (e.target.id === "add-q") { addQ = e.target.value; search(); }
    else if (e.target.id === "import-text") importDraft = e.target.value;
    else if (e.target.dataset.umQ) {
      look.q = e.target.value;
      if (!look.q.trim()) { look.found = []; look.busy = false; drawUnmatched(true); } else { look.busy = true; searchSoon(look.address, look.q); }
    }
  });
  el.addEventListener("change", (e) => {
    if (e.target.id !== "import-file") return;
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      importDraft = String(reader.result || "");
      importFileName = file.name;
      const area = $("#import-text", el);
      if (area) area.value = importDraft;
      const label = $("#import-file-name", el);
      if (label) label.textContent = importFileName;
    };
    reader.onerror = () => toast(t("Não consegui ler o arquivo."), "bad");
    reader.readAsText(file);
  });
  el.addEventListener("click", async (e) => {
    const modeBtn = e.target.closest("[data-import-mode]");
    if (modeBtn) {
      importMode = modeBtn.dataset.importMode;
      el.querySelectorAll("[data-import-mode]").forEach((b) => {
        const on = b.dataset.importMode === importMode;
        b.classList.toggle("on", on);
        b.setAttribute("aria-pressed", String(on));
      });
      return;
    }
    const umLink = e.target.closest("[data-um-link]");
    if (umLink) { umLink.disabled = true; return linkAddress(umLink.dataset.address, umLink.dataset.umLink); }
    const umOpen = e.target.closest("[data-um-open]");
    if (umOpen) { openRow(umOpen.dataset.umOpen); drawUnmatched(true); return; }
    const umAside = e.target.closest("[data-um-aside]");
    if (umAside) { umAside.disabled = true; return setAside(umAside.dataset.umAside, true); }
    const umBack = e.target.closest("[data-um-back]");
    if (umBack) { umBack.disabled = true; return setAside(umBack.dataset.umBack, false); }
    if (e.target.closest("#um-more")) { uLimit = Math.min(100, uLimit + UNMATCHED_MORE); return loadUnmatched(); }
    if (e.target.closest("#um-aside-toggle")) { uAside = !uAside; u.items = []; drawUnmatched(); return loadUnmatched(); }
    if (e.target.closest("#import-see-unmatched")) {
      $("#unmatched-card", el)?.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    const evBtn = e.target.closest("[data-evidence]");
    if (evBtn) return toggleEvidence(evBtn.dataset.evidence);
    const yes = e.target.closest("[data-yes]");
    if (yes) return decide(yes.dataset.yes, true);
    const no = e.target.closest("[data-no]");
    if (no) return decide(no.dataset.no, false);
    const add = e.target.closest("[data-add]");
    if (add) {
      const r = found.find((x) => x.uid === add.dataset.add);
      try {
        await say(add.dataset.add, true, r?.name || r?.hint);
        answered.set(add.dataset.add, asks);
        s.items = s.items.filter((x) => x.uid !== add.dataset.add);
        drawSuggestions();
        addQ = "";
        $("#add-q", el).value = "";
        search();
        await reloadList();
      } catch (err) { toast(err.message, "bad"); }
      return;
    }
    const out = e.target.closest("[data-out]");
    if (out) {
      const r = d.rows.find((x) => x.uid === out.dataset.out);
      d.rows = d.rows.filter((x) => x.uid !== out.dataset.out);
      d.n = Math.max(0, d.n - 1);
      drawMembers();
      try { await say(out.dataset.out, false, r?.name); } catch (err) { toast(err.message, "bad"); await reloadList(); }
      return;
    }
    if (e.target.closest("#list-import")) {
      importing = !importing;
      if (importing) editing = false;
      draw();
      if (importing) $("#import-text", el)?.focus();
      return;
    }
    if (e.target.closest("#list-import-cancel")) { importing = false; draw(); return; }
    if (e.target.closest("#list-edit")) {
      editing = !editing;
      if (editing) importing = false;
      draw();
      if (editing) $("#list-form input", el)?.focus();
      return;
    }
    if (e.target.closest("#list-edit-cancel")) { editing = false; draw(); return; }
    if (e.target.closest("#list-delete")) {
      if (!window.confirm(t("Apagar a lista “{name}”? As pessoas continuam no sistema; só a lista some.", { name: d.name }))) return;
      try {
        await api.post(`/api/lists/${id}/delete`, {});
        toast(t("Lista apagada."));
        location.hash = "#/lists";
      } catch (err) { toast(err.message, "bad"); }
      return;
    }
    const personLink = e.target.closest('a[href^="#/p/"]');
    if (personLink && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
      const m = personLink.getAttribute("href").match(/^#\/p\/([\w-]+)$/);
      if (m) { e.preventDefault(); openDrawer(m[1]); }
    }
  });
  el.addEventListener("submit", async (e) => {
    const importForm = e.target.closest("#import-form");
    if (importForm) {
      e.preventDefault();
      if (importBusy) return;
      importDraft = importForm.elements.text.value;
      importBusy = true;
      const btn = $("#import-submit", el);
      if (btn) btn.disabled = true;
      try {
        const r = await api.post(`/api/lists/${id}/addresses`, { text: importDraft, mode: importMode });
        importResult = { ...r, mode: importMode };
        if (r.read > 0 || importMode === "replace") {
          importDraft = "";
          importFileName = "";
        }
        counts(r);
        importBusy = false;
        uAside = false;
        u.total = r.n_unmatched;
        u.aside = r.n_aside;
        draw();
        await Promise.all([reloadList(), loadSuggestions(), loadUnmatched()]);
        if (el.isConnected) draw();
      } catch (err) {
        importBusy = false;
        if (btn) btn.disabled = false;
        toast(err.message, "bad");
      }
      return;
    }
    const form = e.target.closest("#list-form");
    if (!form) return;
    e.preventDefault();
    try {
      const changed = await api.post(`/api/lists/${id}`, { name: form.elements.name.value, words: form.elements.words.value });
      Object.assign(d, changed);
      editing = false;
      draw();
      loadSuggestions();
    } catch (err) { toast(err.message, "bad"); }
  });
  const keys = (e) => {
    if ((e.target instanceof Element && e.target.closest("input, textarea, select")) || activeDrawerUid()) return;
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || !s.items.length) return;
    const key = e.key.toLowerCase();   // with Shift or Caps Lock too
    if (key === "s") { e.preventDefault(); decide(s.items[0].uid, true); }
    else if (key === "n") { e.preventDefault(); decide(s.items[0].uid, false); }
    else if (key === "v") { e.preventDefault(); toggleEvidence(s.items[0].uid); }
    else if (e.key === "ArrowRight") { e.preventDefault(); skip(); }
  };
  document.addEventListener("keydown", keys);
  return () => {
    unbindDrawer();
    document.removeEventListener("keydown", keys);
    document.title = BRAND;
  };
}
