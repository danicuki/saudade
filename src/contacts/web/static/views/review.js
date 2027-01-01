// Review: (1) pairs that may be one person, side by side, one at a time; (2) the most present
// people whose roles the model is unsure about; (3) people joined on weak evidence, both sides
// shown, to keep or undo; (4) quality: how many of the system's answers the owner marked;
// (5) how two people close to the owner relate to each other, where the system is in doubt.
import {
  $, ago, api, CHANNEL_LABEL, copyText, date, empty, hashQuery, html, icon, latestOnly, monthYear, mount, N_, num, pct,
  renderMsg, ROLE_LABEL, ROLES, score, SCREEN_LABEL, screenKey, setBadge, SOURCE_LABEL, t, tempChip, tHtml, tn, toast, tx, unavailable, vocab,
} from "../lib.js";
import { personAvatar, profileLinks, reviewGlance, workLines } from "../context.js";
import { avatar } from "./people.js";
import { applyNow, identLink, relPicker, relPickerClick, shownValue } from "./person.js";

const EVIDENCE = vocab({
  written: N_("a pessoa escreveu o contato da outra"),
  name: N_("nomes parecidos"),
  names: N_("nomes parecidos"),
  first_only: N_("só primeiro nome"),
  local_part: N_("nome no e-mail"),
  handle: N_("@ do X igual ao endereço"),
  judge: N_("o modelo local comparou"),
  context: N_("contexto em comum"),
  mutual: N_("contatos em comum"),
  phone: N_("telefone"),
  email: N_("e-mail"),
});

function evidenceItems(rawFacts, pCal, calReason, fallbackP = null) {
  const items = (rawFacts || []).map((f) => html`<li>${renderMsg(f)}</li>`);
  const detail = renderMsg(calReason);
  const prob = pCal ?? (detail ? fallbackP : null);
  if (prob != null && (pCal != null || detail)) {
    items.push(html`<li data-calib-fact ${detail ? html`title="${detail}"` : ""}>${t("Em casos parecidos que você já decidiu, a chance era {p}", { p: pct(prob) })}</li>`);
  } else if (detail) {
    items.push(html`<li data-calib-fact title="${detail}">${t("Calibrado em casos parecidos que você já decidiu")}</li>`);
  }
  return items;
}

/** One identity, clickable where it leads somewhere (mail, phone, app, profile), as in the dossier. */
function identLine(i, all) {
  const link = identLink(i, all);
  const ch = html`<span class="ch ch-${i.kind}" title="${CHANNEL_LABEL[i.kind] || i.kind}">${icon(i.kind)}</span>`;
  return html`<div class="line">${ch}${link
    ? html`<a class="value ident-link" href="${link}" target="_blank" rel="noreferrer noopener" title="${t("abrir")}">${shownValue(i)}</a>`
    : html`<span class="value">${shownValue(i)}</span>`}</div>`;
}

function side(s, sideLabel, opts = {}) {
  const cards = s.cards || [];
  const cities = [...new Set(cards.map((c) => c.city).filter(Boolean))];
  const work = workLines(s, { maxWork: 3, maxDomains: 2 });
  const head = opts.title || t("pessoa {label}", { label: sideLabel });
  return html`<section class="card side-card">
    <div class="spread"><span class="section-title">${head}</span><a class="small" href="#/p/${s.uid}" target="_blank" rel="noopener">${t("abrir dossiê")} ${icon("external")}</a></div>
    <h2 style="margin:6px 0 8px">${personAvatar(s, s.name, null)}${s.name || html`<span class="muted">${t("(sem nome)")}</span>`}</h2>
    ${work}
    ${cities.length ? html`<div class="line">${icon("map")}<span>${cities.slice(0, 2).join("; ")}</span></div>` : ""}
    <div class="line">${icon("refresh")}<span>${s.first ? `${s.first.slice(0, 4)}–${(s.last || "").slice(0, 4)}` : t("sem conversa registrada")}
      ${s.n_mail ? ` · ${tn(s.n_mail, "{n} e-mail", "{n} e-mails")}` : ""}${s.n_chat ? ` · ${tn(s.n_chat, "{n} mensagem", "{n} mensagens")}` : ""}${s.n_groups ? ` · ${tn(s.n_groups, "{n} grupo", "{n} grupos")}` : ""}</span></div>
    ${s.today != null ? html`<div class="line">${icon("heart")}<span>${t("hoje {today} · auge {peak}", { today: score(s.today), peak: score(s.peak) })}</span></div>` : ""}
    <div style="margin-top:8px">${(s.identities || []).map((i) => identLine(i, s.identities))}</div>
    ${profileLinks(s, { noTab: true, max: 4 })}
    ${opts.hideKind ? "" : html`<div class="chips" style="margin-top:8px"><span class="muted small">${t("não é pessoa?")}</span>
      <button class="btn sm ghost" data-kind-of="${s.uid}" data-kind="organizacao" type="button">${icon("building")}${t("É empresa")}</button>
      <button class="btn sm ghost" data-kind-of="${s.uid}" data-kind="outro" type="button" title="${t("robô, agente de IA, serviço automático")}">${icon("bot")}${t("Outro")}</button></div>`}
    ${cards.length ? html`<p class="tag-note" style="margin-top:8px">${t("fichas: {cards}", { cards: [...new Set(cards.map((c) => SOURCE_LABEL[c.origin] || c.origin))].join(", ") })}</p>` : ""}
    <div class="glance" data-glance="${s.uid}"><p class="muted small">${t("carregando grupos e mensagens…")}</p></div>
  </section>`;
}

// What the owner shares with each side: email subjects, groups, and latest messages with Gmail
// links. Loaded after the pair is on screen, once per person in this session.
const GLANCE_GROUPS = 8, GLANCE_MESSAGES = 5;
const glances = new Map();   // uid -> Promise of /api/person/<uid>/preview

function loadGlance(uid) {
  if (!glances.has(uid)) {
    glances.set(uid, api.get(`/api/person/${uid}/preview`, { n: GLANCE_MESSAGES })
      .catch((err) => { glances.delete(uid); throw err; }));
  }
  return glances.get(uid);
}

/** Fill each side's glance in `root`; whatever pair is on screen when the answer comes. */
function fillGlances(root, uids) {
  const into = (uid, content) => root.querySelectorAll(`[data-glance="${CSS.escape(uid)}"]`).forEach((el) => mount(el, content));
  return Promise.allSettled([...new Set(uids)].map((uid) => loadGlance(uid)
    .then((r) => into(uid, reviewGlance(r, { maxGroups: GLANCE_GROUPS, maxMessages: GLANCE_MESSAGES })))
    .catch((err) => into(uid, html`<p class="muted small">${t("Não deu para carregar: {error}", { error: err.message })}</p>`))));
}

/** "Aplicar minhas decisões agora": rebuild people with every decision saved so far (the same
 *  job as the dossier's "Aplicar agora"), with how many are waiting. */
function applyBar(waiting) {
  const n = waiting || 0;
  return html`<div class="apply-bar" id="apply-bar">
    <button class="btn sm ${n ? "primary" : ""}" id="apply-decisions" type="button">${icon("refresh")}${t("Aplicar minhas decisões agora")}${n ? html` <span class="count">${num(n)}</span>` : ""}</button>
    <span class="muted small">${n
      ? tn(n, "{n} decisão sua ainda não vale: aplicar reconstrói as pessoas (cerca de 1 minuto)", "{n} decisões suas ainda não valem: aplicar reconstrói as pessoas (cerca de 1 minuto)")
      : t("as pessoas já seguem todas as suas decisões de identidade")}</span></div>`;
}

/** The click on the apply button, if it was one; the screen redraws when the rebuild ends. */
function applyClick(e, busy = false) {
  const go = e.target.closest("#apply-decisions");
  if (!go) return false;
  if (busy) { toast(t("Espere a decisão em andamento e tente de novo"), "bad"); return true; }
  go.disabled = true;
  go.textContent = t("Aplicando…");
  glances.clear();   // the people change: their groups and messages are asked again
  applyNow([]).finally(() => glances.clear());
  return true;
}

/** Put the new count on the apply button, where it is on screen. */
function setWaiting(root, n) {
  const bar = root.querySelector("#apply-bar");
  if (bar && n != null && !bar.querySelector("#apply-decisions").disabled) bar.outerHTML = applyBar(n).toString();
}

async function matches(body, uncertain) {
  const par = hashQuery().get("pair") || "";
  let data = await api.get("/api/review/matches", { limit: 40, ...(par ? { pair: par } : {}) });
  if (data.available === false) return mount(body, unavailable(t("A revisão de duplicatas")));
  const asked = hashQuery().get("mode");   // #/review/duplicates?mode=batch opens a mode
  let mode = ["estrelas", "homonimos", "lote"].includes(asked) ? asked : "pares";
  let i = 0, done = 0;
  let busy = false;  // a decision is being saved: no second decision on the same pair, no skipping ahead
  let starsData = null, si = 0;
  let starPicked = new Set(); // selected candidate identity_ids for current star
  let homData = null, hi = 0;
  let piles = new Map(); // homonym identity_id -> 1-based pile number
  let stalePairs = false;
  let likelyData = null;
  let likelyChoice = new Map(); // candidate id -> "same" | "diff" | "skip"
  const newestMode = latestOnly(body);
  let reading = false;   // the way of reviewing just chosen is still being read: no pair on screen

  const setTabCount = (n) => {
    if (n == null) return;
    setBadge("review", n + (uncertain || 0));
    setCount(body, n);
  };

  function modeBar() {
    const sg = starsData ? starsData.items.length - si : (data.stars?.groups || 0);
    const sp = starsData ? starsData.items.slice(si).reduce((a, x) => a + x.n_pairs, 0) : (data.stars?.pairs || 0);
    const hg = homData ? homData.items.length - hi : (data.homonyms?.groups || 0);
    const hp = homData ? homData.items.slice(hi).reduce((a, x) => a + x.n_pairs, 0) : (data.homonyms?.pairs || 0);
    const lk = likelyData ? likelyData.total : (data.likely || 0);
    if (!sg && !hg && !lk && mode === "pares") return "";
    return html`<div class="row review-modes" role="group" aria-label="${t("modo de revisão")}">
      <button type="button" class="btn sm ${mode === "pares" ? "on" : ""}" data-mode="pares" aria-pressed="${mode === "pares"}">${t("Pares · {n}", { n: num(data.pending) })}</button>
      ${lk > 0 || mode === "lote" ? html`<button type="button" class="btn sm ${mode === "lote" ? "on" : ""}" data-mode="lote" aria-pressed="${mode === "lote"}" title="${t("os pares em que o sistema está quase certo, numa lista para confirmar de uma vez")}">${t("Em lote · {n}", { n: num(Math.max(0, lk)) })}</button>` : ""}
      ${sg > 0 || mode === "estrelas" ? html`<button type="button" class="btn sm ${mode === "estrelas" ? "on" : ""}" data-mode="estrelas" aria-pressed="${mode === "estrelas"}">${sp > 0
        ? tn(sp, "Quem é esta? · {groups} ({n} par)", "Quem é esta? · {groups} ({n} pares)", { groups: num(Math.max(0, sg)) })
        : t("Quem é esta? · {groups}", { groups: num(Math.max(0, sg)) })}</button>` : ""}
      ${hg > 0 || mode === "homonimos" ? html`<button type="button" class="btn sm ${mode === "homonimos" ? "on" : ""}" data-mode="homonimos" aria-pressed="${mode === "homonimos"}">${hp > 0
        ? tn(hp, "Homônimos · {groups} ({n} par)", "Homônimos · {groups} ({n} pares)", { groups: num(Math.max(0, hg)) })
        : t("Homônimos · {groups}", { groups: num(Math.max(0, hg)) })}</button>` : ""}
    </div>`;
  }

  function sessionBar(showKeys = false) {
    const todayN = Math.max(data.decided_today || 0, done);
    const leftN = Math.max(0, data.pending || 0);
    return html`<div class="session-bar spread">
      <span class="session-progress num">${todayN === 1
        ? tHtml("<strong>{today}</strong> decidido hoje · faltam <strong>{left}</strong>", { today: num(todayN), left: num(leftN) })
        : tHtml("<strong>{today}</strong> decididos hoje · faltam <strong>{left}</strong>", { today: num(todayN), left: num(leftN) })}</span>
      ${showKeys ? html`<span class="shortcut-legend muted small" aria-label="${t("atalhos de teclado")}">${tHtml("Atalhos: {s} mesma pessoa · {d} diferentes · {skip} pular", {
        s: html`<span class="kbd">S</span>`, d: html`<span class="kbd">D</span>`, skip: html`<span class="kbd">→</span>`,
      })}</span>` : ""}
    </div>`;
  }

  function showPair() {
    const item = data.items[i];
    if (!item) {
      mount(body, html`<div class="stack">${applyBar(data.waiting)}${sessionBar(false)}${modeBar()}
        ${empty(done ? tn(done, "Pronto: {n} decisão gravada.", "Pronto: {n} decisões gravadas.") : t("Nenhum par para revisar."),
          data.pending > done ? t("Aplique suas decisões ou recarregue para ver os próximos.") : t("Quando houver pares incertos, eles aparecem aqui."))}</div>`);
      return;
    }
    const judged = item.p_judge != null;
    const cal = item.p_calibrated != null;
    const probSub = cal
      ? (judged ? t("calibrado nas suas decisões · modelo {p}", { p: pct(item.p_judge) }) : t("calibrado nas suas decisões"))
      : (judged ? t("regras {prior} · modelo {judge}", { prior: pct(item.prior), judge: pct(item.p_judge) }) : t("regras {prior} · modelo ainda não leu", { prior: pct(item.prior) }));
    const evItems = evidenceItems(item.facts, item.p_calibrated, item.calib_reason, item.p);
    mount(body, html`<div class="stack">
      ${applyBar(data.waiting)}
      ${sessionBar(true)}
      ${modeBar()}
      <p class="muted">${data.pending > data.items.length
        ? t("Par {cur} de {shown} ({total} no total). Os mais incertos primeiro.", { cur: num(i + 1), shown: num(data.items.length), total: num(data.pending) })
        : t("Par {cur} de {shown}. Os mais incertos primeiro.", { cur: num(i + 1), shown: num(data.items.length) })}</p>
      <div class="pair">
        ${side(item.a, "A")}
        <section class="card verdict">
          <div class="prob"><span class="section-title">${t("chance de ser a mesma")}</span><div class="v">${pct(item.p)}</div>
            <span class="muted small" title="${t("regras {p}", { p: pct(item.prior) })}">${probSub}</span></div>
          <button class="btn primary lg" data-same="1">${icon("check")}${t("Mesma pessoa")} <span class="kbd">S</span></button>
          <button class="btn lg" data-same="0">${icon("x")}${t("Pessoas diferentes")} <span class="kbd">D</span></button>
          <button class="btn ghost" data-skip>${t("Pular")} <span class="kbd">→</span></button>
        </section>
        ${side(item.b, "B")}
      </div>
      ${evItems.length ? html`<section class="card"><div class="card-head"><h2>${t("Por que podem ser a mesma")}</h2>${item.evidence ? html`<span class="hint">${t("evidência principal: {ev}", { ev: EVIDENCE[item.evidence] || item.evidence })}</span>` : ""}</div>
        <ul class="evidence">${evItems}</ul>
        <p class="tag-note" style="margin-top:10px">${tHtml("Sua decisão fica gravada por identidade na hora e vale quando você clicar em <b>Aplicar minhas decisões agora</b>.")}</p>
      </section>` : ""}
    </div>`);
    // The groups and messages of both sides, then (quietly) those of the next pair.
    fillGlances(body, [item.a.uid, item.b.uid]).then(() => {
      const next = data.items[i + 1];
      if (next) [next.a.uid, next.b.uid].forEach((uid) => loadGlance(uid).catch(() => {}));
    });
  }

  // The pick bar (count + "Confirmar escolha") stays at the bottom of the screen while cards are
  // marked; with marks, "É esta pessoa" steps aside so one click never drops the marked ones.
  const starBar = () => html`<span class="star-pickbar-text">${tn(starPicked.size, "{n} ficha marcada como esta pessoa", "{n} fichas marcadas como esta pessoa")}</span>
    <button type="button" class="btn ghost sm" data-star-clear>${t("Limpar")}</button>
    <button type="button" class="btn primary" data-star-confirm ${busy ? "disabled" : ""}>${icon("check")}${t("Confirmar escolha ({n})", { n: num(starPicked.size) })}</button>`;

  function syncStarSelection() {
    const bar = body.querySelector("[data-star-bar]");
    if (bar) {
      bar.hidden = starPicked.size === 0;
      if (starPicked.size) mount(bar, starBar());
    }
    body.querySelectorAll("[data-star-card]").forEach((card) => {
      const id = Number(card.dataset.starCard);
      const on = starPicked.has(id);
      card.classList.toggle("selected", on);
      const pick = card.querySelector("[data-star-pick]");
      if (pick) pick.hidden = starPicked.size > 0;
      const btn = card.querySelector("[data-star-toggle]");
      if (btn) {
        btn.classList.toggle("primary", on);
        btn.classList.toggle("ghost", !on);
        btn.setAttribute("aria-pressed", String(on));
        mount(btn, html`${icon(on ? "check" : "plus")}${on ? t("Marcada") : t("Marcar")}`);
      }
    });
  }

  function showStar() {
    const item = starsData?.items?.[si];
    if (!item) {
      mount(body, html`<div class="stack">${applyBar(data.waiting)}${sessionBar(false)}${modeBar()}
        ${empty(t("Nenhum perfil de um nome só com vários candidatos."), t("Quando houver, eles aparecem juntos aqui para resolver em um clique."))}</div>`);
      return;
    }
    const candCard = (c) => {
      const on = starPicked.has(c.identity_id);
      return html`<section class="card side-card star-cand ${on ? "selected" : ""}" data-star-card="${c.identity_id}">
        <div class="spread">
          <span class="pill">${pct(c.p)}</span>
          <a class="small" href="#/p/${c.uid}" target="_blank" rel="noopener">${t("abrir dossiê")} ${icon("external")}</a>
        </div>
        <h3 style="margin:6px 0">${personAvatar(c, c.name, null)} ${c.name || html`<span class="muted">${t("(sem nome)")}</span>`}</h3>
        ${workLines(c, { maxWork: 2, maxDomains: 2 })}
        <div class="line">${icon("refresh")}<span>${c.first ? `${c.first.slice(0, 4)}–${(c.last || "").slice(0, 4)}` : t("sem conversa")}${c.n_mail ? ` · ${tn(c.n_mail, "{n} e-mail", "{n} e-mails")}` : ""}${c.n_chat ? ` · ${tn(c.n_chat, "{n} msg", "{n} msgs")}` : ""}</span></div>
        ${c.today != null ? html`<div class="line">${icon("heart")}<span>${t("hoje {today} · auge {peak}", { today: score(c.today), peak: score(c.peak) })}</span></div>` : ""}
        <div style="margin-top:6px">${(c.identities || []).slice(0, 5).map((id) => identLine(id, c.identities))}</div>
        ${profileLinks(c, { noTab: true, max: 4 })}
        ${(c.facts || []).length ? html`<p class="tag-note" style="margin-top:6px">${c.facts.slice(0, 2).map(renderMsg).join(" ")}</p>` : ""}
        <div class="glance" data-glance="${c.uid}"><p class="muted small">${t("carregando…")}</p></div>
        <div class="row star-cand-actions">
          <button type="button" class="btn primary sm" data-star-pick="${c.identity_id}" ${starPicked.size ? "hidden" : ""}>${icon("check")}${t("É esta pessoa")}</button>
          <button type="button" class="btn sm ${on ? "primary" : "ghost"}" data-star-toggle="${c.identity_id}" aria-pressed="${on}" title="${t("Marque mais de uma ficha quando forem da mesma pessoa")}">${icon(on ? "check" : "plus")}${on ? t("Marcada") : t("Marcar")}</button>
        </div>
      </section>`;
    };
    mount(body, html`<div class="stack">
      ${applyBar(data.waiting)}
      ${sessionBar(false)}
      ${modeBar()}
      <div class="star-head">
        <div>
          <p class="muted">${tHtml('<b>Quem é "{name}"?</b>', { name: item.hub.name || t("(sem nome)") })} ${tn(item.n_pairs, "Perfil {cur} de {total} · resolve {n} par de uma vez.", "Perfil {cur} de {total} · resolve {n} pares de uma vez.", { cur: num(si + 1), total: num(starsData.items.length) })}</p>
          <p class="tag-note">${t('Mais de uma ficha é desta pessoa? Use "Marcar" em cada uma e confirme; as outras ficam como diferentes.')}</p>
        </div>
        <div class="row star-actions">
          <button type="button" class="btn" data-star-pick="none">${icon("x")}${t("Nenhum destes")}</button>
          <button type="button" class="btn ghost sm" data-star-skip>${t("Pular")}</button>
        </div>
      </div>
      <div class="star-layout">
        ${side(item.hub, "Perfil", { title: t("perfil de um nome só"), hideKind: false })}
        <div class="star-candidates">${item.candidates.map(candCard)}</div>
      </div>
      <div class="star-pickbar" data-star-bar role="status" ${starPicked.size ? "" : "hidden"}>${starPicked.size ? starBar() : ""}</div>
    </div>`);
    fillGlances(body, [item.hub.uid, ...item.candidates.map((c) => c.uid)]);
  }

  function initPiles(grp) {
    piles = new Map();
    if (!grp) return;
    grp.profiles.forEach((p, idx) => piles.set(p.identity_id, idx + 1));
  }

  function pileSummary(grp) {
    const groups = new Map();
    for (const p of grp.profiles) {
      const k = piles.get(p.identity_id) || 1;
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(p.identity_id);
    }
    const list = [...groups.values()];
    let sameN = 0, diffN = 0;
    for (const g of list) sameN += (g.length * (g.length - 1)) / 2;
    for (let a = 0; a < list.length; a++) for (let b = a + 1; b < list.length; b++) diffN += list[a].length * list[b].length;
    return { list, sameN, diffN };
  }

  function showHomonym() {
    const grp = homData?.items?.[hi];
    if (!grp) {
      mount(body, html`<div class="stack">${applyBar(data.waiting)}${modeBar()}
        ${empty(t("Nenhum grupo de homônimos pendente."), t("Quando 3 ou mais perfis tiverem o mesmo nome completo, eles aparecem juntos aqui."))}</div>`);
      return;
    }
    if (!grp.profiles.every((p) => piles.has(p.identity_id))) initPiles(grp);
    const used = [...new Set(grp.profiles.map((p) => piles.get(p.identity_id)))].sort((a, b) => a - b);
    const maxPile = Math.max(...used, 1);
    const { list, sameN, diffN } = pileSummary(grp);
    const profCard = (p) => {
      const cur = piles.get(p.identity_id);
      const cards = p.cards || [];
      const pileBtns = [...used, ...(used.length < grp.profiles.length ? [maxPile + 1] : [])];
      return html`<section class="card side-card hom-card pile-${((cur - 1) % 6) + 1}">
        <div class="spread">
          <span class="pill pile-badge">${t("Pessoa {n}", { n: cur })}</span>
          <a class="small" href="#/p/${p.uid}" target="_blank" rel="noopener">${t("dossiê")} ${icon("external")}</a>
        </div>
        ${workLines(p, { maxWork: 2, maxDomains: 2 })}
        <div class="line">${icon("refresh")}<span>${p.first ? `${p.first.slice(0, 4)}–${(p.last || "").slice(0, 4)}` : t("sem conversa")}${p.n_mail ? ` · ${tn(p.n_mail, "{n} e-mail", "{n} e-mails")}` : ""}${p.n_chat ? ` · ${tn(p.n_chat, "{n} msg", "{n} msgs")}` : ""}</span></div>
        ${p.today != null ? html`<div class="line">${icon("heart")}<span>${t("hoje {today} · auge {peak}", { today: score(p.today), peak: score(p.peak) })}</span></div>` : ""}
        <div style="margin-top:6px">${(p.identities || []).slice(0, 5).map((id) => identLine(id, p.identities))}</div>
        ${cards.length ? html`<p class="tag-note" style="margin-top:6px">${t("fichas: {cards}", { cards: [...new Set(cards.map((c) => SOURCE_LABEL[c.origin] || c.origin))].join(", ") })}</p>` : ""}
        <div class="glance" data-glance="${p.uid}"><p class="muted small">${t("carregando…")}</p></div>
        <div class="row pile-picks" style="margin-top:10px" role="group" aria-label="${t("escolher pessoa")}">
          ${pileBtns.map((n) => html`<button type="button" class="btn sm ${cur === n ? "on" : ""}" data-pile-id="${p.identity_id}" data-pile="${n}" aria-pressed="${cur === n}">${n > maxPile ? t("+ Nova") : t("Pessoa {n}", { n })}</button>`)}
        </div>
      </section>`;
    };
    mount(body, html`<div class="stack">
      ${applyBar(data.waiting)}
      ${sessionBar(false)}
      ${modeBar()}
      <div class="spread">
        <div>
          <h2>${tn(grp.n_profiles, '{n} perfil chamado "{name}"', '{n} perfis chamados "{name}"', { name: grp.name || t("(sem nome)") })}</h2>
          <p class="muted small">${tn(grp.n_pairs, "Grupo {cur} de {total} · separa em pilhas no lugar de {n} par.", "Grupo {cur} de {total} · separa em pilhas no lugar de {n} pares.", { cur: num(hi + 1), total: num(homData.items.length) })}</p>
        </div>
        <div class="row">
          <button type="button" class="btn sm" data-hom-split>${t("Cada um é uma pessoa")}</button>
          <button type="button" class="btn sm" data-hom-all>${t("Todos são a mesma pessoa")}</button>
          <button type="button" class="btn ghost sm" data-hom-skip>${t("Pular")}</button>
        </div>
      </div>
      <div class="homonym-grid">${grp.profiles.map(profCard)}</div>
      <div class="row" style="justify-content:flex-end">
        <button type="button" class="btn primary lg" data-hom-save>${icon("check")}${t("Salvar pilhas ({people} · {same} iguais, {diff} diferentes)", {
          people: tn(list.length, "{n} pessoa", "{n} pessoas"), same: num(sameN), diff: num(diffN),
        })}</button>
      </div>
    </div>`);
    fillGlances(body, grp.profiles.map((p) => p.uid));
  }

  // "Em lote": the surest pairs in a list, each already marked with the system's answer (very
  // likely: same person; very unlikely: different people); the owner flips the few that are
  // wrong and saves the page at once.
  function likelyLine(sd) {
    const cards = sd.cards || [];
    const keys = new Set([...cards.map((c) => c.origin), ...(sd.identities || []).map((i) => i.kind)]);
    const where = [...new Set([...keys].map((k) => SOURCE_LABEL[k] || CHANNEL_LABEL[k] || k))].slice(0, 4).join(", ");
    const job = cards.find((c) => c.org || c.title);
    const [from, to] = [(sd.first || "").slice(0, 4), (sd.last || "").slice(0, 4)];
    const years = !from ? t("sem conversa") : from === to || !to ? from : `${from}–${to}`;
    return html`<div class="likely-side">
      <div class="likely-name">${personAvatar(sd, sd.name, null)}<a href="#/p/${sd.uid}" target="_blank" rel="noopener">${sd.name || t("(sem nome)")}</a></div>
      <div class="muted small">${where}${where ? " · " : ""}${years}</div>
      ${job ? html`<div class="muted small">${[job.org, job.title].filter(Boolean).join(" · ")}</div>` : ""}
    </div>`;
  }

  function showLikely() {
    const items = likelyData?.items || [];
    if (!items.length) {
      mount(body, html`<div class="stack">${applyBar(data.waiting)}${sessionBar(false)}${modeBar()}
        ${empty(t("Nenhum par em que o sistema esteja quase certo."), t("Os pares em que o sistema está quase certo aparecem aqui para você confirmar de uma vez."))}</div>`);
      return;
    }
    const count = (what) => items.filter((it) => likelyChoice.get(it.id) === what).length;
    const sameN = count("same"), diffN = count("diff");
    const seg = (it, what, label) => html`<button type="button" class="btn sm ${likelyChoice.get(it.id) === what ? "on" : "ghost"}" data-likely-id="${it.id}" data-likely="${what}" aria-pressed="${likelyChoice.get(it.id) === what}">${label}</button>`;
    mount(body, html`<div class="stack">
      ${applyBar(data.waiting)}
      ${sessionBar(false)}
      ${modeBar()}
      <p class="muted">${t("{shown} de {total} pares em que o sistema está quase certo, os mais certos primeiro. Cada um começa com a resposta do sistema: mude só os que estiverem errados e grave.", { shown: num(items.length), total: num(likelyData.total) })}</p>
      <ol class="likely-list">${items.map((it) => html`<li class="likely-row ${likelyChoice.get(it.id) === "diff" ? "is-diff" : likelyChoice.get(it.id) === "skip" ? "is-skip" : ""}">
        ${likelyLine(it.a)}
        <div class="likely-p num" title="${t("chance de ser a mesma")}">${pct(it.p)}</div>
        ${likelyLine(it.b)}
        <div class="row likely-pick" role="group" aria-label="${t("decisão")}">
          ${seg(it, "same", t("Mesma"))}${seg(it, "diff", t("Diferentes"))}${seg(it, "skip", t("Pular"))}
        </div>
      </li>`)}</ol>
      <div class="row" style="justify-content:flex-end">
        <button type="button" class="btn primary lg" data-likely-save ${sameN + diffN ? "" : "disabled"}>${icon("check")}${t("Gravar ({same} mesma pessoa, {diff} diferentes)", { same: num(sameN), diff: num(diffN) })}</button>
      </div>
    </div>`);
  }

  const readLikely = () => api.get("/api/review/likely", { limit: 30 });
  function takeLikely(got) {
    likelyData = got;
    likelyChoice = new Map(got.items.map((it) => [it.id, it.start === "diff" ? "diff" : "same"]));
  }
  const loadLikely = async () => takeLikely(await readLikely());

  async function decideLikely() {
    if (busy || !likelyData) return;
    const decisions = likelyData.items
      .filter((it) => likelyChoice.get(it.id) !== "skip")
      .map((it) => ({ id: it.id, same: likelyChoice.get(it.id) === "same", idents: [it.a.identity_id, it.b.identity_id] }));
    if (!decisions.length) return;
    lock(true);
    try {
      const r = await api.post("/api/review/matches/batch", { decisions });
      done += decisions.length;
      if (r.pending != null) { data.pending = r.pending; setTabCount(r.pending); }
      if (r.waiting != null) data.waiting = r.waiting;
      if (r.decided_today != null) data.decided_today = r.decided_today;
      stalePairs = true; starsData = null; homData = null;
      toast(t("Gravado: {same} e {diff}.", {
        same: tn(r.same, "{n} par como a mesma pessoa", "{n} pares como a mesma pessoa"),
        diff: tn(r.different, "{n} como pessoas diferentes", "{n} como pessoas diferentes"),
      }), "", r.undo?.length ? { label: t("Desfazer"), run: () => undoLast(r.undo, "lote", 0) } : null);
      mount(body, html`<div class="loading">${t("Carregando os próximos…")}</div>`);
      await loadLikely();
    } catch (err) {
      lock(false);
      return toast(err.message, "bad");
    }
    busy = false;
    show();
  }

  function show() {
    if (mode === "lote") return showLikely();
    if (mode === "estrelas") return showStar();
    if (mode === "homonimos") return showHomonym();
    return showPair();
  }

  /** What a way of reviewing still has to read before it can be drawn: what to say meanwhile,
   *  the request, and what to do with the answer. Null when it is all here. */
  function missing(what) {
    if (what === "estrelas" && !starsData) {
      return [t("Carregando perfis de um nome só…"), () => api.get("/api/review/stars", { limit: 30 }),
        (got) => { starsData = got; si = 0; starPicked.clear(); }];
    }
    if (what === "homonimos" && !homData) {
      return [t("Carregando grupos de homônimos…"), () => api.get("/api/review/homonyms", { limit: 30 }),
        (got) => { homData = got; hi = 0; initPiles(got.items[0]); }];
    }
    if (what === "lote" && !likelyData) return [t("Carregando os pares em lote…"), readLikely, takeLikely];
    if (what === "pares" && stalePairs) {
      return [t("Atualizando pares…"), () => api.get("/api/review/matches", { limit: 40 }),
        (got) => { data = got; i = 0; stalePairs = false; }];
    }
    return null;
  }

  async function switchMode(next) {
    if (busy) return;
    const before = mode;
    mode = next;
    const [message, ask, take] = missing(next) || [];
    reading = Boolean(ask);
    if (ask) mount(body, html`<div class="loading">${message}</div>`);
    try {
      const got = await newestMode(ask ? ask() : data);   // one chosen before and still on its way is dropped
      if (!got) return;
      take?.(got);
    } catch (err) {
      mode = before;   // back to what can be reviewed
      reading = false;
      show();
      throw err;
    }
    reading = false;
    show();
  }

  const lock = (on) => {
    busy = on;
    body.querySelectorAll(".verdict button, [data-star-pick], [data-star-toggle], [data-star-confirm], [data-hom-save], [data-likely], [data-likely-save]").forEach((b) => { b.disabled = on; });
  };

  async function decide(same) {
    if (busy) return;
    const item = data.items[i];  // the pair on screen now, whatever happens while saving
    if (!item) return;
    lock(true);
    try {
      const r = await api.post(`/api/review/matches/${item.id}`, { same, idents: [item.a.identity_id, item.b.identity_id] });
      done += 1;
      if (r.pending != null) { data.pending = r.pending; setTabCount(r.pending); }
      if (r.waiting != null) data.waiting = r.waiting;
      if (r.decided_today != null) data.decided_today = r.decided_today;
      starsData = null; homData = null; likelyData = null;
      const at = i;   // the last decision can be taken back: the pair comes back on screen
      const message = renderMsg(r.message) || t("Gravado.");
      toast(same ? t("Mesma pessoa. {message}", { message }) : t("Pessoas diferentes. {message}", { message }), "",
        r.undo?.length ? { label: t("Desfazer"), run: () => undoLast(r.undo, "pares", at) } : null);
    } catch (err) {
      lock(false);
      return toast(err.message, "bad");
    }
    busy = false;
    i += 1;
    show();
  }

  async function decideStar(pickVal) {
    if (busy) return;
    const item = starsData?.items?.[si];
    if (!item) return;
    const chosen = pickVal === "none" ? null : (pickVal === "selected" ? [...starPicked] : [Number(pickVal)]);
    if (Array.isArray(chosen) && !chosen.length) return;
    lock(true);
    const pairs = item.candidates.map((c) => [c.hub_identity_id, c.identity_id]);
    try {
      const r = await api.post("/api/review/stars", { pairs, chosen });
      done += r.decided || pairs.length;
      if (r.pending != null) { data.pending = r.pending; setTabCount(r.pending); }
      if (r.waiting != null) data.waiting = r.waiting;
      if (r.decided_today != null) data.decided_today = r.decided_today;
      stalePairs = true; homData = null; likelyData = null;
      const at = si;
      const msg = chosen == null
        ? tn(r.rejected, "Nenhum destes: {n} par rejeitado.", "Nenhum destes: {n} pares rejeitados.")
        : chosen.length > 1
          ? (r.rejected
            ? t("{confirmed} como a mesma pessoa e {rejected}.", {
              confirmed: tn(chosen.length, "{n} ficha confirmada", "{n} fichas confirmadas"),
              rejected: tn(r.rejected, "{n} outro par rejeitado", "{n} outros pares rejeitados"),
            })
            : tn(chosen.length, "{n} ficha confirmada como a mesma pessoa.", "{n} fichas confirmadas como a mesma pessoa."))
          : tn(r.rejected, "Confirmado e {n} outro par rejeitado.", "Confirmado e {n} outros pares rejeitados.");
      toast(msg, "", r.undo?.length ? { label: t("Desfazer"), run: () => undoLast(r.undo, "estrelas", at) } : null);
    } catch (err) {
      lock(false);
      return toast(err.message, "bad");
    }
    busy = false;
    si += 1;
    starPicked.clear();
    show();
  }

  async function decideHomonym() {
    if (busy) return;
    const grp = homData?.items?.[hi];
    if (!grp) return;
    const { list } = pileSummary(grp);
    lock(true);
    try {
      const r = await api.post("/api/review/homonyms", { piles: list });
      done += r.decided || grp.n_pairs;
      if (r.pending != null) { data.pending = r.pending; setTabCount(r.pending); }
      if (r.waiting != null) data.waiting = r.waiting;
      if (r.decided_today != null) data.decided_today = r.decided_today;
      stalePairs = true; starsData = null; likelyData = null;
      const at = hi;
      toast(t("Pilhas gravadas ({same}, {diff}).", {
        same: tn(r.same_pairs, "{n} par igual", "{n} pares iguais"),
        diff: tn(r.diff_pairs, "{n} diferente", "{n} diferentes"),
      }), "", r.undo?.length ? { label: t("Desfazer"), run: () => undoLast(r.undo, "homonimos", at) } : null);
    } catch (err) {
      lock(false);
      return toast(err.message, "bad");
    }
    busy = false;
    hi += 1;
    initPiles(homData.items[hi]);
    show();
  }

  async function undoLast(pairs, fromMode, at) {
    if (busy) return toast(t("Espere a decisão em andamento e tente de novo"), "bad");
    try {
      const r = await api.post("/api/review/undo", { pairs });
      if (r.pending != null) { data.pending = r.pending; setTabCount(r.pending); }
      if (r.waiting != null) data.waiting = r.waiting;
      if (r.decided_today != null) data.decided_today = r.decided_today;
      done = Math.max(0, done - pairs.length);
      mode = fromMode;
      if (fromMode === "pares") i = at;
      else if (fromMode === "lote") await loadLikely();
      else if (fromMode === "estrelas") { si = at; starPicked.clear(); }
      else if (fromMode === "homonimos") { hi = at; initPiles(homData?.items?.[hi]); }
      busy = false;
      show();
      toast(t("Desfeito: voltou para revisão"));
    } catch (err) {
      toast(err.message, "bad");
    }
  }
  const skip = () => {
    if (busy || !data.items[i]) return;
    i += 1;
    show();
  };

  // One side is not a person: say so, and every pair with it leaves the queue (no S/D needed).
  async function notPerson(uid, kind) {
    if (busy) return;
    lock(true);
    try {
      await api.post(`/api/person/${uid}/kind`, { kind });
      const gone = (it) => it.a.uid === uid || it.b.uid === uid;
      const before = data.items.length;
      data.items = data.items.filter((it, n) => n < i || !gone(it));
      if (starsData?.items?.[si]?.hub?.uid === uid) si += 1;
      done += 1;
      const left = before - data.items.length;
      toast(kind === "outro"
        ? tn(left, "Gravado: nem pessoa nem empresa. {n} par saiu da fila.", "Gravado: nem pessoa nem empresa. {n} pares saíram da fila.")
        : tn(left, "Gravado: é empresa. {n} par saiu da fila.", "Gravado: é empresa. {n} pares saíram da fila."));
    } catch (err) {
      toast(err.message, "bad");
    }
    busy = false;
    show();
  }

  body.addEventListener("click", (e) => {
    if (applyClick(e, busy)) return;
    const m = e.target.closest("[data-mode]");
    if (m) return switchMode(m.dataset.mode).catch((err) => toast(err.message, "bad"));
    const k = e.target.closest("[data-kind-of]");
    if (k) return notPerson(k.dataset.kindOf, k.dataset.kind);
    const b = e.target.closest("[data-same]");
    if (b) return decide(b.dataset.same === "1");
    if (e.target.closest("[data-skip]")) return skip();
    const st = e.target.closest("[data-star-toggle]");
    if (st) {
      const id = Number(st.dataset.starToggle);
      if (starPicked.has(id)) starPicked.delete(id);
      else starPicked.add(id);
      syncStarSelection();
      return;
    }
    if (e.target.closest("[data-star-confirm]")) return decideStar("selected");
    if (e.target.closest("[data-star-clear]")) { starPicked.clear(); syncStarSelection(); return; }
    const sp = e.target.closest("[data-star-pick]");
    if (sp) return decideStar(sp.dataset.starPick);
    if (e.target.closest("[data-star-skip]")) { si += 1; starPicked.clear(); return show(); }
    const pb = e.target.closest("[data-pile-id]");
    if (pb) {
      piles.set(Number(pb.dataset.pileId), Number(pb.dataset.pile));
      // Compact pile numbers to 1..k so labels stay clean.
      const grp = homData?.items?.[hi];
      if (grp) {
        const order = [...new Set(grp.profiles.map((p) => piles.get(p.identity_id)))].sort((a, b) => a - b);
        const remap = new Map(order.map((v, idx) => [v, idx + 1]));
        for (const p of grp.profiles) piles.set(p.identity_id, remap.get(piles.get(p.identity_id)));
      }
      return showHomonym();
    }
    if (e.target.closest("[data-hom-split]")) { initPiles(homData?.items?.[hi]); return showHomonym(); }
    if (e.target.closest("[data-hom-all]")) {
      const grp = homData?.items?.[hi];
      if (grp) grp.profiles.forEach((p) => piles.set(p.identity_id, 1));
      return showHomonym();
    }
    if (e.target.closest("[data-hom-skip]")) { hi += 1; initPiles(homData?.items?.[hi]); return showHomonym(); }
    if (e.target.closest("[data-hom-save]")) return decideHomonym();
    const lp = e.target.closest("[data-likely-id]");
    if (lp && !busy) { likelyChoice.set(Number(lp.dataset.likelyId), lp.dataset.likely); return showLikely(); }
    if (e.target.closest("[data-likely-save]")) return decideLikely();
  });
  const keys = (e) => {
    if (mode !== "pares" || reading || !data.items[i]) return;
    const key = screenKey(e);
    if (key === "s") decide(true);
    else if (key === "d") decide(false);
    else if (key === "arrowright") skip();
  };
  document.addEventListener("keydown", keys);
  if (mode !== "pares") await switchMode(mode);
  else show();
  return () => document.removeEventListener("keydown", keys);
}

// (3) people already joined automatically (weak evidence or calibration): both sides of each link, to keep or undo.
const MERGED_WHY = vocab({
  calib: N_("calibração nas suas decisões"),
  name: N_("mesmo nome completo"),
  approx: N_("nome parecido, telefone de um lado e e-mail do outro"),
  judge: N_("o modelo local comparou os dois"),
  written: N_("a pessoa escreveu o contato da outra"),
  signature: N_("telefone escrito na assinatura dos e-mails"),
});

function sidePeriodLine(per) {
  if (!per || !per.n) return "";
  const from = monthYear(per.first);
  const to = monthYear(per.last);
  const text = from === to
    ? tn(per.n, "conversas em {when} · {n} mensagem", "conversas em {when} · {n} mensagens", { when: from })
    : tn(per.n, "conversas de {from} a {to} · {n} mensagem", "conversas de {from} a {to} · {n} mensagens", { from, to });
  return html`<div class="line muted" data-side-period>${icon("refresh")}<span>${text}</span></div>`;
}

function mergedSide(s, sideLabel) {
  const cards = s?.cards || [];
  const names = s?.names || [];
  const profs = s?.profile_names || [];
  const shownNames = names.length ? names : [...new Set(profs.map((p) => p.name).filter(Boolean))];
  const jobs = [...new Set(cards.map((c) => [c.title, c.org].filter(Boolean).join(" · ")).filter(Boolean))];
  return html`<div class="merged-side"><span class="section-title">${t("lado {label}", { label: sideLabel })}</span>
    <p><strong>${shownNames.join(" · ") || html`<span class="muted">${t("(sem nome)")}</span>`}</strong></p>
    ${profs.slice(0, 3).map((p) => html`<p class="tag-note" data-profile-name><i>${t('se apresenta como "{name}" no {app}', { name: p.name, app: SOURCE_LABEL[p.origin] || p.origin })}</i></p>`)}
    ${jobs.length ? html`<div class="line">${icon("people")}<span>${jobs.slice(0, 2).join("; ")}</span></div>` : ""}
    ${(s?.identities || []).slice(0, 10).map((i) => identLine(i, s.identities))}
    ${(s?.identities || []).length > 10 ? html`<p class="muted small">${t("e mais {n}", { n: num(s.identities.length - 10) })}</p>` : ""}
    ${sidePeriodLine(s?.period)}
    ${cards.length ? html`<p class="tag-note">${t("fichas: {cards}", { cards: [...new Set(cards.map((c) => SOURCE_LABEL[c.origin] || c.origin))].join(", ") })}</p>` : ""}
  </div>`;
}

function mergedCard(it) {
  const how = it.evidence || it.merged_by;
  const c = it.candidate;
  const doubt = Boolean(it.calib_doubt || c?.calib_doubt);
  const calReason = renderMsg(it.calib_reason || c?.calib_reason);
  const evItems = evidenceItems(c?.facts, it.p_calibrated ?? c?.p_calibrated, it.calib_reason || c?.calib_reason, c?.p);
  const sharedGroups = (it.shared_groups || []).filter(Boolean).slice(0, 3);
  const whyText = MERGED_WHY[how] || EVIDENCE[how] || how;
  const whyLine = c?.p != null
    ? t("juntadas porque: {why} · chance {p}", { why: whyText, p: pct(c.p) })
    : t("juntadas porque: {why}", { why: whyText });
  return html`<section class="card merged-card ${doubt ? "merged-doubt" : ""}" data-key="${it.key}">
    <div class="spread"><span>${avatar(it.name, null, "", it)} <a href="#/p/${it.uid}"><strong>${it.name || t("(sem nome)")}</strong></a>
      ${it.circle ? html` ${tempChip(it.circle, { dataAttr: true })}` : ""}
      ${doubt ? html` <span class="flag warn" data-calib-doubt title="${calReason || t("a calibração nas suas decisões acha provável serem pessoas diferentes")}">${icon("alert")}${t("calibração duvida · provav. diferentes")}</span>` : ""}
      <span class="tag-note">${whyLine}</span></span>
      <a class="small" href="#/p/${it.uid}">${t("abrir dossiê")} ${icon("arrowRight")}</a></div>
    <div class="merged-sides">${mergedSide(it.a, "A")}${mergedSide(it.b, "B")}</div>
    ${sharedGroups.length ? html`<p class="tag-note" data-shared-groups>${icon("circles")} ${tn(sharedGroups.length, "grupo em comum: {groups}", "grupos em comum: {groups}", { groups: sharedGroups.join(" · ") })}</p>` : ""}
    ${evItems.length ? html`<ul class="evidence">${evItems}</ul>` : ""}
    <div class="row merged-buttons">
      <button class="btn primary sm" data-merged="${it.ident_a}-${it.ident_b}" data-same="1">${icon("check")}${t("Mesma pessoa")}</button>
      <button class="btn sm" data-merged="${it.ident_a}-${it.ident_b}" data-same="0">${icon("x")}${t("São pessoas diferentes")}</button></div>
  </section>`;
}

// The kinds of evidence, to review one band at a time (closest people come first in every band).
const MERGED_BAND = vocab({
  calib: N_("calibração"),
  judge: N_("o modelo comparou"),
  approx: N_("nome parecido"),
  name: N_("mesmo nome"),
  written: N_("contato escrito"),
  signature: N_("assinatura"),
});

async function merged(body, total) {
  let evidence = "";   // "" = every kind of person merge, closest first; "org" = left-out company merges
  let orgsLeft = 0;
  const newest = latestOnly(body);
  async function load() {
    const got = await newest(Promise.all([api.get("/api/review/merged", { limit: 40, evidence }),
      api.get("/api/decisions/pending").catch(() => ({ waiting: null }))]));
    if (!got) return;
    const [data, pending] = got;
    if (data.available === false) return mount(body, unavailable(t("A revisão de junções fracas")));
    const bands = Object.entries(data.bands || {});
    orgsLeft = data.orgs_left_out || 0;
    const showOrgBand = orgsLeft > 0 || evidence === "org";
    mount(body, html`<div class="stack">
      ${applyBar(pending.waiting)}
      <p class="muted">${t("Pessoas que o sistema juntou sozinho (calibração ou evidência fraca). Confirme ou separe: a decisão fica gravada na hora e vale ao aplicar acima.")}</p>
      ${bands.length || showOrgBand ? html`<div class="row" role="group" aria-label="${t("tipo de evidência")}">
        <button type="button" class="btn sm ${evidence ? "" : "on"}" data-band="" aria-pressed="${!evidence}">${t("todas")}</button>
        ${bands.map(([ev, n]) => html`<button type="button" class="btn sm ${evidence === ev ? "on" : ""}" data-band="${ev}"
          aria-pressed="${evidence === ev}" ${n || evidence === ev ? "" : "disabled"}>${MERGED_BAND[ev] || ev} · ${num(n)}</button>`)}
        ${showOrgBand ? html`<button type="button" class="btn sm ${evidence === "org" ? "on" : "ghost"}" data-band="org"
          aria-pressed="${evidence === "org"}" ${orgsLeft || evidence === "org" ? "" : "disabled"}>${t("com empresa · {n}", { n: num(orgsLeft) })}</button>` : ""}</div>` : ""}
      ${orgsLeft > 0 && evidence !== "org" ? html`<p class="muted small" data-orgs-left-out>${tn(orgsLeft, "{n} junção com empresa ficou fora desta lista", "{n} junções com empresa ficaram fora desta lista")}</p>` : ""}
      ${data.items.length ? data.items.map(mergedCard)
        : empty(evidence ? t("Nenhuma junção com esta evidência para revisar.") : t("Nenhuma junção fraca para revisar."),
          t("Pessoas juntadas só pelo nome aparecem aqui."))}</div>`);
  }
  async function undoMerged(pairs) {
    try {
      await api.post("/api/review/undo", { pairs });
      setCount(body, (await api.get("/api/review/counts")).merged);   // load() below counts the waiting ones again
      toast(t("Desfeito: a junção voltou para revisão"));
      await load();
    } catch (err) {
      toast(err.message, "bad");
    }
  }
  body.addEventListener("click", async (e) => {
    if (applyClick(e)) return;
    const band = e.target.closest("[data-band]");
    if (band) {
      evidence = band.dataset.band;
      return load().catch((err) => toast(err.message, "bad"));
    }
    const b = e.target.closest("[data-merged]");
    if (!b) return;
    const card = b.closest(".merged-card");
    card.querySelectorAll("button").forEach((x) => { x.disabled = true; });
    try {
      const r = await api.post(`/api/review/merged/${b.dataset.merged}`, { same: b.dataset.same === "1" });
      card.remove();
      setCount(body, r.merged);
      setWaiting(body, r.waiting);
      if (evidence === "org" && orgsLeft > 0) {
        orgsLeft -= 1;
        const orgBtn = body.querySelector('[data-band="org"]');
        if (orgBtn) orgBtn.textContent = t("com empresa · {n}", { n: num(orgsLeft) });
      }
      const message = renderMsg(r.message) || t("Gravado.");
      toast(b.dataset.same === "1" ? t("Mantida. {message}", { message }) : t("Separadas. {message}", { message }), "",
        r.undo?.length ? { label: t("Desfazer"), run: () => undoMerged(r.undo) } : null);
      if (!body.querySelector(".merged-card")) await load();
    } catch (err) {
      card.querySelectorAll("button").forEach((x) => { x.disabled = false; });
      toast(err.message, "bad");
    }
  });
  setCount(body, total);
  await load();
}

// (5) relations between two people (relations.py): the doubtful pairs of people both close to the
// owner, one click per answer; each answer is kept by identity and teaches the rules.
const NON_KIN = new Set(["colega", "negocios", "amigos"]);
const REL_BAND = vocab({ "provável": N_("provável"), talvez: N_("talvez"), "dúvida": N_("em dúvida") });
function relationCard(it, choices) {
  const who = (s) => html`<span class="rel-person">${avatar(s.name, null, "", s)}<a href="#/p/${s.uid}"><strong>${s.name || t("(sem nome)")}</strong></a>
    ${s.today != null ? html`<span class="muted small"> · ${t("hoje {score}", { score: score(s.today) })}</span>` : ""}</span>`;
  const key = `${it.a.uid}-${it.b.uid}`;
  const said = it.relation && it.band === "dono";
  const cardChoices = it.a.me ? (choices || []).filter((g) => g.code !== "outros") : choices;
  const pickerRel = it.a.me && it.suggest ? { ...it, suggest: it.suggest.filter((c) => !NON_KIN.has(c.relation)) } : it;
  return html`<section class="card rel-card ${said ? "done" : ""}" data-pair="${key}">
    <div class="rel-pair">${who(it.b)}<span class="muted">${t("é … de")}</span>${who(it.a)}</div>
    ${said || !it.relation ? "" : html`<p><span class="rel-chip maybe">${REL_BAND[it.band] || it.band} ${it.label}</span> <span class="muted small">${pct(it.p)}${it.source === "modelo" ? ` · ${t("modelo local")}` : ""}</span></p>
      ${it.reason ? html`<p class="tag-note">${renderMsg(it.reason)}</p>` : ""}`}
    <div class="row rel-buttons">${relPicker(pickerRel, cardChoices, key)}<button class="btn ghost sm" data-skip-pair>${t("Pular")}</button></div>
  </section>`;
}

const RELATIONS = 30;   // pairs in doubt on one page

async function relations(body, asked) {
  const [queue, logic] = await Promise.all([asked || api.get("/api/review/relations", { limit: RELATIONS }),
    api.get("/api/relations/deductions", { limit: 40 }).catch(() => ({ available: false, items: [], conflicts: [] }))]);
  if (queue.available === false) return mount(body, unavailable(t("A revisão de relações entre pessoas")));
  const choices = queue.choices;
  const byPair = {};
  const draw = () => {
    for (const k of Object.keys(byPair)) delete byPair[k];
    for (const it of [...(logic.items || []), ...queue.items]) byPair[`${it.a.uid}-${it.b.uid}`] ??= it;
    mount(body, html`<div class="stack">
      <p class="muted">${tHtml("Como estas pessoas se relacionam entre si? Um clique numa etiqueta grava (e ensina as regras); outro clique na mesma desfaz; <b>mais…</b> mostra todos os parentescos; <b>nenhuma relação</b> esconde a relação entre os dois.")}</p>
      <div class="row"><button type="button" class="btn sm" id="deduce">${icon("sparkle")}${t("Deduzir parentescos")}</button>
        <span class="muted small">${t("o que decorre por lógica do que você já marcou (sua sogra e sua cônjuge: a sogra é mãe dela)")}</span></div>
      ${(logic.items || []).length ? html`<h3 class="section-title">${t("Deduzidos pela lógica · {n}", { n: num(logic.total) })}</h3>
        ${logic.items.map((it) => relationCard(it, choices))}` : ""}
      ${(logic.conflicts || []).length ? html`<h3 class="section-title">${t("A lógica discorda de você")}</h3><ul class="list-plain">${logic.conflicts.map((c) => html`<li>
        <span>${tHtml("{b}: você disse {label} de {a}; {conflict}", {
          b: html`<a href="#/p/${c.b.uid}">${c.b.name || t("(sem nome)")}</a>`,
          label: c.label,
          a: c.a.name || t("(sem nome)"),
          conflict: renderMsg(c.conflict),
        })}</span></li>`)}</ul>` : ""}
      <h3 class="section-title">${t("Em dúvida entre pessoas próximas de você · {n}", { n: num(queue.total) })}</h3>
      ${queue.items.length ? queue.items.map((it) => relationCard(it, choices)) : empty(t("Nenhuma relação em dúvida entre as pessoas mais próximas de você."),
        t("Quando novas relações forem calculadas, as dúvidas aparecem aqui."))}</div>`);
  };
  draw();
  const ownerWord = (key) => (byPair[key]?.band === "dono" ? byPair[key].relation : null);
  // One click: "b é <relation> de a", saved at once (his own kinship when a is him); "Desfazer" puts back what was there.
  const answer = async (key, relation, previous, undoing = false) => {
    const it = byPair[key];
    const r = it.a.me ? await api.post(`/api/person/${it.b.uid}/parentesco`, { kind: relation })
      : await api.post("/api/relations", { a: it.a.uid, b: it.b.uid, relation });
    const now = it.a.me ? r.kin : r.relation;
    const blank = { band: null, relation: null, label: null, p: null, reason: null, source: null, conflict: null, ask_kin: false };
    Object.assign(it, blank, now || {});
    const card = body.querySelector(`.rel-card[data-pair="${key}"]`);
    const tmp = document.createElement("div");
    mount(tmp, relationCard(it, choices));
    card?.replaceWith(tmp.firstElementChild);
    if (undoing) return toast(t("Desfeito"));
    toast(relation === null ? t("Resposta retirada") : t("Gravado: {label}", { label: relation === "nenhuma" ? t("nenhuma relação") : now?.label || relation }), "",
      { label: t("Desfazer"), run: () => answer(key, previous, null, true).catch((err) => toast(err.message, "bad")) });
  };
  body.addEventListener("click", async (e) => {
    const go = e.target.closest("#deduce");
    if (go) {
      go.disabled = true;
      try {
        Object.assign(logic, await api.post("/api/relations/deduce", {}));
        toast(logic.found ? tn(logic.found, "{n} parentesco deduzido", "{n} parentescos deduzidos") : t("Nada novo a deduzir"));
        draw();
      } catch (err) { go.disabled = false; toast(err.message, "bad"); }
      return;
    }
    const card = e.target.closest(".rel-card");
    if (!card) return;
    if (e.target.closest("[data-skip-pair]")) return card.remove();
    const picked = relPickerClick(e, ownerWord);
    if (!picked || picked.toggled) return;
    picked.button.disabled = true;
    try { await answer(picked.key, picked.relation, picked.previous); } catch (err) { picked.button.disabled = false; toast(err.message, "bad"); }
  });
}

// (4) quality: counts from the owner's own marks and decisions, and the comments he wrote.
const AREA = vocab({ fact: N_("Fatos"), topic: N_("Temas"), story: N_("Histórias"), suggestion: N_("Sugestões de campanha") });
const COMMENT_KIND = vocab({ erro: N_("erro"), "dado errado": N_("dado errado"), ideia: N_("ideia"), outro: N_("outro") });
const COMMENT_STATUS = vocab({ novo: N_("novo"), visto: N_("visto"), resolvido: N_("resolvido") });

async function quality(body) {
  const s = await api.get("/api/feedback/stats");
  const d = s.decisions || {};
  const rate = (c) => (c.ok + c.errado ? ` · ${t("{pct} certos", { pct: pct(c.ok / (c.ok + c.errado)) })}` : "");
  mount(body, html`<div class="grid cols-2">
    <section class="card quality">
      <div class="card-head"><h2>${t("Suas marcas")}</h2><span class="hint">${tHtml("{ok} certo · {wrong} errado, no dossiê", { ok: icon("check"), wrong: icon("x") })}</span></div>
      <div class="kv">${Object.entries(s.items || {}).map(([area, c]) => html`<span>${AREA[area] || area}</span>
        <span class="v">${t("{ok} certos · {wrong} errados", { ok: num(c.ok), wrong: num(c.errado) })}${rate(c)}</span>`)}</div>
      <p class="tag-note" style="margin-top:10px">${t("Marque fatos, temas e a história em cada dossiê. É o gabarito para medir o sistema e comparar modelos.")}</p>
    </section>
    <section class="card quality">
      <div class="card-head"><h2>${t("Suas decisões")}</h2><span class="hint">${t("guardadas por identidade")}</span></div>
      <div class="kv">
        <span>${t("Pares de identidades: mesma pessoa")}</span><span class="v">${num(d.merges_confirmed)}</span>
        <span>${t("Pares de identidades: pessoas diferentes")}</span><span class="v">${num(d.merges_rejected)}</span>
        <span>${t("Pessoas: você confirmou os papéis do modelo")}</span><span class="v">${num(d.roles_confirmed)}</span>
        <span>${t("Pessoas: você mudou os papéis")}</span><span class="v">${num(d.roles_changed)}</span>
      </div>
    </section>
    <section class="card quality own-comments" id="own-comments"></section>
  </div>`);
  const card = $("#own-comments", body);
  redrawComments = () => (card.isConnected ? ownComments(card) : null);
  await ownComments(card);
}

// The comments written with the "Comentar" button: the person's own notes, kept on this
// computer and sent to nobody. Here they are read again, copied, marked and erased.
let redrawComments = null;
document.addEventListener("comment-saved", () => redrawComments?.());

/** The day a comment was written, as the calendar of this computer has it. */
function commentDay(c) {
  const d = new Date(c.ts * 1000);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** One comment as plain text, to paste somewhere else. */
function commentLine(c) {
  return `${commentDay(c)} · ${SCREEN_LABEL[c.screen] || c.screen || "-"} · ${COMMENT_KIND[c.kind] || c.kind}\n${c.text}`;
}

async function ownComments(card) {
  const { items } = await api.get("/api/feedback/comments");
  const row = (c) => html`<li class="own-comment ${c.status === "resolvido" ? "done" : ""}" data-comment="${c.id}">
    <p class="muted small">${date(commentDay(c))} · ${SCREEN_LABEL[c.screen] || c.screen || ""} · ${COMMENT_KIND[c.kind] || c.kind}${c.uid
      ? html` · <a href="#/p/${c.uid}">${t("ver a pessoa")}</a>` : ""}${c.status === "resolvido"
      ? html` · <span class="pill aprovado">${icon("check")}${COMMENT_STATUS.resolvido}</span>` : ""}</p>
    <p class="own-comment-text">${c.text}</p>
    <div class="buttons">
      <button class="btn ghost sm" type="button" data-comment-status="${c.status === "resolvido" ? "novo" : "resolvido"}">${c.status === "resolvido"
        ? t("Reabrir") : html`${icon("check")}${t("Marcar como resolvido")}`}</button>
      <button class="btn ghost sm" type="button" data-comment-erase>${icon("x")}${t("Apagar")}</button>
    </div>
  </li>`;
  mount(card, html`
    <div class="card-head"><h2>${t("Seus comentários")}</h2><span class="hint">${t("anotações suas · ficam só neste computador")}</span>
      ${items.length ? html`<button class="btn sm" type="button" id="own-comments-copy">${icon("copy")}${t("Copiar todos")}</button>` : ""}</div>
    ${items.length
      ? html`<ul class="own-comment-list">${items.map(row)}</ul>
        <p class="tag-note">${t("Ninguém recebe estes comentários. Para mandar a alguém, copie e cole onde quiser.")}</p>`
      : html`<p class="muted small">${t("Nenhum comentário ainda. O botão Comentar, em qualquer tela, guarda uma anotação sua aqui; ela não é enviada a ninguém.")}</p>`}`);
  card.onclick = async (e) => {
    if (e.target.closest("#own-comments-copy")) return copyText(items.map(commentLine).join("\n\n"));
    const li = e.target.closest("[data-comment]");
    const mark = e.target.closest("[data-comment-status]");
    const erase = e.target.closest("[data-comment-erase]");
    if (!li || !(mark || erase)) return;
    const id = li.dataset.comment;
    (mark || erase).disabled = true;
    try {
      if (mark) {
        await api.post(`/api/feedback/comment/${id}`, { status: mark.dataset.commentStatus });
        return await ownComments(card);
      }
      const { removed } = await api.post(`/api/feedback/comment/${id}`, { delete: true });
      await ownComments(card);
      toast(t("Comentário apagado"), "", {
        label: t("Desfazer"),
        run: async () => {
          try {
            await api.post("/api/feedback/comment/restore", removed);
            if (card.isConnected) await ownComments(card);
          } catch (err) { toast(err.message, "bad"); }
        },
      });
    } catch (err) {
      (mark || erase).disabled = false;
      toast(err.message, "bad");
    }
  };
}

const NEXT = { "": "atual", atual: "passado", passado: "" };

/** One chip per role; a click cycles it: not this → this today → this in the past. */
function toggles(item, draft) {
  const model = new Map(item.tags.map((tag) => [tag.tag, tag]));
  return html`<div class="toggles">${ROLES.map((role) => {
    const m = model.get(role);
    const v = draft[role] || "";
    const doubt = item.uncertain.includes(role);
    const title = doubt
      ? (item.estimated
        ? t("estimativa em dúvida · clique para alternar: não · hoje · antes")
        : t("o modelo está em dúvida · clique para alternar: não · hoje · antes"))
      : t("clique para alternar: não · hoje · antes");
    return html`<button type="button" class="rtoggle st-${v} ${doubt ? "doubt" : ""}" data-uid="${item.uid}" data-role="${role}"
      title="${title}">
      <i class="dot r-${role}"></i>${ROLE_LABEL[role]}${doubt ? html`<span class="q">?</span>` : ""}
      ${m ? html`<span class="p">${pct(m.p)}</span>` : ""}${v ? html`<span class="st">${v === "atual" ? tx("quando", "hoje") : t("antes")}</span>` : ""}</button>`;
  })}</div>`;
}

async function roles(body) {
  const { items } = await api.get("/api/review/roles", { limit: 30 });
  if (!items.length) return mount(body, empty(t("Nenhum papel incerto entre as pessoas mais presentes."), t("O modelo está seguro, ou você já disse quem são.")));
  // Start from the model's confident guesses; the doubtful roles are left for the owner.
  const drafts = Object.fromEntries(items.map((it) => [it.uid, Object.fromEntries(it.tags
    .filter((tag) => tag.p > 0.65 && ROLES.includes(tag.tag)).map((tag) => [tag.tag, tag.when === "passado" ? "passado" : "atual"]))]));
  const card = (it, saved = false) => html`<section class="card role-card ${saved ? "done" : ""}" data-card="${it.uid}">
    <div class="who">${avatar(it.name, null, "", it)}<div style="min-width:0">
      <a href="#/p/${it.uid}"><strong>${it.name || t("(sem nome)")}</strong></a>
      <p class="muted small">${it.peak_year
        ? t("hoje {today} · auge {peak} em {year} · {last}", { today: score(it.today), peak: score(it.peak), year: it.peak_year, last: ago(it.last) })
        : t("hoje {today} · auge {peak} · {last}", { today: score(it.today), peak: score(it.peak), last: ago(it.last) })}</p></div></div>
    ${toggles(it, drafts[it.uid])}
    <div class="buttons">${saved ? html`<span class="pill aprovado">${icon("check")}${t("salvo")}</span>`
      : html`<button class="btn primary sm" data-confirm="${it.uid}">${t("Confirmar")}</button><button class="btn ghost sm" data-skip="${it.uid}">${t("Pular")}</button>`}</div>
  </section>`;
  mount(body, html`<div class="stack">
    <p class="muted">${tHtml("Clique num papel para alternar entre <b>não</b>, <b>hoje</b> e <b>antes</b>, e confirme. Ao confirmar, valem só os papéis marcados, para sempre: o que ficar em <b>não</b> deixa de valer, mesmo que o modelo tenha dado alta probabilidade. Os papéis com <b>?</b> são as dúvidas do modelo (ou da estimativa, para quem o modelo ainda não leu); o número é a probabilidade.")}</p>
    ${items.map((it) => card(it))}
  </div>`);
  const byUid = Object.fromEntries(items.map((it) => [it.uid, it]));
  const replace = (uid, saved) => {
    const tmp = document.createElement("div");
    mount(tmp, card(byUid[uid], saved));
    body.querySelector(`[data-card="${uid}"]`).replaceWith(tmp.firstElementChild);
  };
  body.addEventListener("click", async (e) => {
    const toggle = e.target.closest(".rtoggle");
    if (toggle) {
      const { uid, role } = toggle.dataset;
      const next = NEXT[drafts[uid][role] || ""];
      if (next) drafts[uid][role] = next; else delete drafts[uid][role];
      return replace(uid, false);
    }
    const ok = e.target.closest("[data-confirm]");
    if (ok) {
      const uid = ok.dataset.confirm;
      ok.disabled = true;
      try {
        // Exactly the roles marked: those left at "não" stop counting (an empty set = none of these).
        await api.post(`/api/person/${uid}/roles`, { roles: drafts[uid] });
        toast(Object.keys(drafts[uid]).length ? t("Papéis salvos") : t("Salvo: nenhum destes papéis"));
        replace(uid, true);
      } catch (err) { ok.disabled = false; toast(err.message, "bad"); }
      return;
    }
    const skip = e.target.closest("[data-skip]");
    if (skip) body.querySelector(`[data-card="${skip.dataset.skip}"]`).remove();
  });
}

/** The number on the tab this body belongs to (never on another tab opened meanwhile). */
function setCount(body, n) {
  const count = $(".tabs a.active .count", body.closest(".page"));
  if (count && n != null) count.textContent = num(n);
}

export async function render(el, [tab]) {
  tab = tab || "duplicates";
  // The relations tab only where the server has them (an older server answers 404).
  const [counts, queue] = await Promise.all([api.get("/api/review/counts"),
    api.get("/api/review/relations", { limit: tab === "relations" ? RELATIONS : 1 }).catch(() => null)]);
  const pending = counts.matches;
  const uncertain = counts.roles;
  const joined = counts.merged;  // null: the module that lists weak merges is not there
  setBadge("review", (pending || 0) + uncertain);
  const related = !queue || queue.available === false ? null : queue.total;
  mount(el, html`<div class="page">
    <div class="page-head"><div><h1>${t("Revisar")}</h1><p class="sub">${tHtml("Decisões que só você pode tomar. Cada uma fica guardada na hora e sobrevive a qualquer reprocessamento; as de identidade passam a valer quando você as aplica (<b>Aplicar minhas decisões agora</b>).")}</p></div></div>
    <nav class="tabs">
      <a href="#/review/duplicates" class="${tab === "duplicates" ? "active" : ""}">${t("Mesma pessoa?")}${pending != null ? html`<span class="count">${num(pending)}</span>` : ""}</a>
      <a href="#/review/roles" class="${tab === "roles" ? "active" : ""}">${t("Papéis incertos")}${uncertain != null ? html`<span class="count">${num(uncertain)}</span>` : ""}</a>
      ${joined != null || tab === "merged" ? html`<a href="#/review/merged" class="${tab === "merged" ? "active" : ""}">${t("O sistema juntou")}${joined != null ? html`<span class="count">${num(joined)}</span>` : ""}</a>` : ""}
      ${related != null || tab === "relations" ? html`<a href="#/review/relations" class="${tab === "relations" ? "active" : ""}">${t("Relações")}${related != null ? html`<span class="count">${num(related)}</span>` : ""}</a>` : ""}
      <a href="#/review/quality" class="${tab === "quality" ? "active" : ""}">${t("Qualidade")}</a>
    </nav>
    <div id="body"><div class="loading">${t("Carregando…")}</div></div>
  </div>`);
  const body = $("#body", el);
  return tab === "roles" ? roles(body) : tab === "merged" ? merged(body, joined) : tab === "quality" ? quality(body)
    : tab === "relations" ? relations(body, queue) : matches(body, uncertain);
}
