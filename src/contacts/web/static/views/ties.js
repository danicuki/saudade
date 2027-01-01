// Ties (#/ties, #/ties?c=<circle>, #/ties?p=<uid>): the people of the owner's life and how
// tied they are to each other, as his archive shows them (ties.py): the same group chats, e-mail
// lists, small e-mail threads, organisations, and the relations named between two people.
// A force-directed layout, computed once (fixed seed, fixed number of steps) and then still:
// strongly tied people end up close. Size = closeness to the owner today; line = tie strength;
// color = the person's main circle. A click opens the person's strongest ties and where the
// owner stands among them; Shift+click (or "medir até…") a second person shows how the two are tied.
import { $, api, ApiError, calcNow, calcNowCard, cssVar, currentLang, debounce, empty, esc, hashQuery, html, icon, join, latestOnly, mount, N_, num, pct, runningJob, score, setHashQuery, t, tHtml, tn, tx } from "../lib.js";
import { bindDrawer, openDrawer, refreshDrawerNav } from "../drawer.js";

const PALETTE = 8;            // circles with their own color; the others share a neutral one
const STEPS = 320;            // layout iterations
const SIZES = [100, 150, 250, 300];
const LABELS = 14;            // names always written: the closest people

/** The same number for the same text: positions do not change between visits. */
function hash(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 16777619); }
  return (h >>> 0) / 4294967296;
}

/** Fruchterman–Reingold, with gravity so separate groups stay in view. Mutates nodes (x, y). */
export function layout(nodes, edges, steps = STEPS) {
  const n = nodes.length;
  if (!n) return;
  const W = 1000;
  const k = Math.min(160, (W / Math.sqrt(n)) * 0.75);
  const x = new Float64Array(n), y = new Float64Array(n), dx = new Float64Array(n), dy = new Float64Array(n);
  nodes.forEach((p, i) => {   // a disc, by a fixed hash of each person
    const a = 2 * Math.PI * hash(p.uid), r = (W / 2) * Math.sqrt(hash(p.uid + "·"));
    x[i] = Math.cos(a) * r;
    y[i] = Math.sin(a) * r;
  });
  const index = new Map(nodes.map((p, i) => [p.uid, i]));
  const maxW = Math.max(1e-9, ...edges.map((e) => e.w));
  const links = edges.map((e) => [index.get(e.a), index.get(e.b), 0.15 + 0.85 * (e.w / maxW)]).filter(([a, b]) => a != null && b != null);
  // A member of a big group has many ties: each pulls less, so a group is a cloud, not a dot.
  const degree = new Float64Array(n).fill(1);
  for (const [a, b] of links) { degree[a] += 1; degree[b] += 1; }
  const pull = Array.from(degree, (d) => 1 / Math.sqrt(d));
  // Gravity against the push of everyone at half the width: separate groups stay in view.
  const gravity = 2.2 * (n * k * k) / ((W / 2) ** 2);
  for (let step = 0; step < steps; step++) {
    const temp = (W / 10) * (1 - step / steps) + 1;
    dx.fill(0);
    dy.fill(0);
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        let ex = x[i] - x[j], ey = y[i] - y[j];
        let d2 = ex * ex + ey * ey;
        if (d2 < 0.01) { ex = 0.1 * (hash(`${i}:${j}`) - 0.5); ey = 0.1; d2 = 0.01; }
        const f = (k * k) / d2;
        dx[i] += ex * f; dy[i] += ey * f;
        dx[j] -= ex * f; dy[j] -= ey * f;
      }
    }
    for (const [a, b, s] of links) {
      const ex = x[a] - x[b], ey = y[a] - y[b];
      const d = Math.sqrt(ex * ex + ey * ey) || 0.01;
      const f = (d / k) * s;
      dx[a] -= ex * f * pull[a]; dy[a] -= ey * f * pull[a];
      dx[b] += ex * f * pull[b]; dy[b] += ey * f * pull[b];
    }
    for (let i = 0; i < n; i++) {
      dx[i] -= x[i] * gravity;
      dy[i] -= y[i] * gravity;
      const d = Math.sqrt(dx[i] * dx[i] + dy[i] * dy[i]) || 1;
      const move = Math.min(d, temp);
      x[i] += (dx[i] / d) * move;
      y[i] += (dy[i] / d) * move;
    }
  }
  nodes.forEach((p, i) => { p.x = x[i]; p.y = y[i]; });
}

// ---------------------------------------------------------------- words

/** "muito forte", "forte"...: a tie's place among all the ties of the archive. */
export function strengthWord(share) {
  if (share == null) return "";
  return share >= 0.95 ? t("muito forte") : share >= 0.8 ? t("forte") : share >= 0.5 ? t("médio") : t("fraco");
}

/** What two people share, in words: "3 grupos e 12 conversas de e-mail em comum". */
export function sharedWords(tie) {
  const parts = [];
  if (tie.places) parts.push(tn(tie.places, "{n} grupo", "{n} grupos"));
  if (tie.threads) parts.push(tn(tie.threads, "{n} conversa de e-mail", "{n} conversas de e-mail"));
  const common = parts.length ? t("{what} em comum", { what: join(parts) }) : "";
  const rel = tie.relation_label ? (tie.relation === "mesmo_grupo" ? t("no mesmo grupo") : tie.relation_label) : "";
  if (rel && common) return `${rel} · ${common}`;
  return rel || common || t("os dois são da sua família");
}

function ordinal(n) {
  if (currentLang() === "en") {
    const mod100 = n % 100;
    const suffix = mod100 >= 11 && mod100 <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th");
    return `${num(n)}${suffix}`;
  }
  return `${num(n)}º`;
}
const percent = (share) => pct(share || 0);
const personName = (p) => p.name || t("(sem nome)");
const short = (name) => { const s = String(name || t("(sem nome)")); return s.length > 24 ? `${s.slice(0, 23)}…` : s; };

const oldServer = (err) => err instanceof ApiError && err.status === 404 && err.code === "unknown_route";
const restartEmpty = () => empty(
  t("Os laços ainda não aparecem nesta interface."),
  t("Reinicie a interface para carregar esta tela."),
);

// ---------------------------------------------------------------- the screen

function circleOptions(circles, chosen) {
  if (!circles?.length) return "";
  const known = new Set();
  const groups = circles.map((c) => {
    known.add(c.key);
    (c.subs || []).forEach((s) => known.add(s.key));
    return html`<option value="${c.key}" ${chosen === c.key ? "selected" : ""}>${c.name || t("Círculo sem nome")} (${num(c.size)})</option>
      ${(c.subs || []).map((s) => html`<option value="${s.key}" ${chosen === s.key ? "selected" : ""}>  · ${s.name || t("subcírculo sem nome")} (${num(s.size)})</option>`)}`;
  });
  return html`<optgroup label="${t("Por círculo")}">${chosen && !known.has(chosen) ? html`<option value="${chosen}" selected>${t("este círculo")}</option>` : ""}${groups}</optgroup>`;
}

function intro() {
  return html`<div class="card-head"><h2>${t("Uma pessoa")}</h2></div>
    <p class="muted">${t("Clique numa pessoa para ver os laços mais fortes dela, a proximidade com você e se ela parece mais ligada a outra pessoa do que a você.")}</p>`;
}

function personPanel(d, inGraph) {
  const o = d.owner;
  const above = d.ties.filter((tie) => tie.above_owner);
  const you = html`<li class="ties-you"><span><b>${t("Você")}</b> <span class="muted small">${t("proximidade hoje {score}", { score: score(d.today) })}</span></span><span class="meta">${o ? t("{rank} laço", { rank: ordinal(o.rank) }) : ""}</span></li>`;
  const rows = d.ties.map((tie, i) => html`${o && i === o.above ? you : ""}<li>
    <div class="ties-who"><a href="#/ties?p=${tie.uid}" data-pick="${tie.uid}" title="${inGraph(tie.uid) ? t("mostrar no grafo") : t("ver os laços desta pessoa")}">${personName(tie)}</a>
      ${tie.above_owner ? html`<span class="flag warn" title="${t("mais ligada a esta pessoa do que a você")}">${t("antes de você")}</span>` : ""}
      <div class="small muted">${sharedWords(tie)}</div></div>
    <span class="meta" title="${t("mais forte que {pct} dos laços do arquivo", { pct: percent(tie.share) })}">${strengthWord(tie.share)}<br><span class="small">${t("hoje {score}", { score: score(tie.today) })}</span></span>
  </li>`);
  const youAfter = o && o.above >= d.ties.length;
  let verdict = "";
  if (o?.more_tied) {
    const names = above.slice(0, 3).map((tie) => personName(tie));
    const rest = o.above - names.length;
    const msg = rest > 0
      ? tHtml("Parece mais ligada a <b>{names}</b> e mais {rest} do que a você. Para ela, você vem em <b>{rank}</b> entre os laços que o seu arquivo mostra.",
        { names: names.join(", "), rest: num(rest), rank: ordinal(o.rank) })
      : tHtml("Parece mais ligada a <b>{names}</b> do que a você. Para ela, você vem em <b>{rank}</b> entre os laços que o seu arquivo mostra.",
        { names: names.join(", "), rank: ordinal(o.rank) });
    verdict = html`<p class="flag-note">${icon("link")}<span>${msg}</span></p>`;
  } else if (o) {
    verdict = html`<p class="tag-note ties-ok">${icon("check")}${t("Pelo seu arquivo, você é o laço mais forte desta pessoa.")}</p>`;
  }
  return html`<div class="card-head"><h2><a href="#/p/${d.uid}">${personName(d)}</a></h2><a class="btn sm" href="#/p/${d.uid}" title="${t("abrir o dossiê")}">${icon("arrowRight")}${t("Dossiê")}</a></div>
    <p class="ties-close">${tHtml("Proximidade com você: hoje <b>{today}</b> · no auge <b>{peak}</b>", { today: score(d.today), peak: score(d.peak) })}</p>
    ${verdict}
    ${d.ties.length ? html`<h3 class="ties-h">${t("Laços mais fortes")} <span class="muted small">${d.n_ties > d.ties.length ? t("{shown} de {total}", { shown: num(d.ties.length), total: num(d.n_ties) }) : ""}</span></h3>
      <ul class="list-plain ties-list">${rows}${youAfter ? you : ""}</ul>` : html`<p class="muted">${t("Nenhum laço com outra pessoa aparece no seu arquivo.")}</p>`}
    <div class="row" style="margin-top:10px">
      <button class="btn sm" type="button" data-measure>${icon("arrowRight")}${t("Medir distância até…")}</button>
      <a class="btn sm ghost" href="#/ties?p=${d.uid}">${icon("circles")}${t("Só os laços desta pessoa")}</a>
    </div>
    ${o ? html`<details class="ties-how"><summary>${t("Como comparamos com você")}</summary>
      <p class="tag-note">${t("A proximidade com você e o laço entre duas pessoas são medidas diferentes: você vê as suas conversas com cada um, mas só os lugares em comum entre os outros. Por isso comparamos posições. Esta pessoa está mais perto de você do que {pct} das pessoas com laços; o seu laço com ela vale o que vale, na mesma posição, o laço mais forte de cada pessoa. Quem tem um laço com ela acima disso aparece antes de você.", { pct: percent(o.near_share) })}</p></details>` : ""}`;
}

function pathResult(r, a, b) {
  if (!r) return "";
  if (!r.found) return html`<p class="muted">${t("Nenhum caminho de laços entre {a} e {b} (até 6 passos).", { a: personName(a), b: personName(b) })}</p>`;
  const direct = r.direct
    ? html`<p>${tHtml("<b>Laço direto</b> {strength}: {shared}.", { strength: strengthWord(r.direct.share), shared: sharedWords(r.direct) })}</p>`
    : html`<p>${tHtml("<b>Sem laço direto</b> no seu arquivo.")}</p>`;
  const viaOthers = r.chain.length > 2;
  const hops = r.chain.length - 2;
  const chainHead = r.direct
    ? tn(hops, "Caminho mais forte, passando por outras pessoas ({n} pessoa no meio):", "Caminho mais forte, passando por outras pessoas ({n} pessoas no meio):")
    : tn(hops, "Caminho mais forte ({n} pessoa no meio):", "Caminho mais forte ({n} pessoas no meio):");
  return html`${direct}${viaOthers ? html`<p class="ties-chain-head">${chainHead}</p>
    <ol class="ties-chain">${r.chain.map((p, i) => html`<li><a href="#/ties?p=${p.uid}" data-pick="${p.uid}">${personName(p)}</a>${i < r.links.length && r.links[i]
      ? html`<span class="small muted"> — ${strengthWord(r.links[i].share)}: ${sharedWords(r.links[i])}</span>` : ""}</li>`)}</ol>` : ""}`;
}

export async function render(el, _params, ctx) {
  let alive = true;
  const listeners = [];
  const on = (target, type, fn, opts) => { target.addEventListener(type, fn, opts); listeners.push([target, type, fn, opts]); };
  const tip = document.createElement("div");
  tip.className = "tooltip";
  document.body.append(tip);
  let observer = null;
  let resizeRaf = 0;
  let drawRaf = 0;
  let stopCalc = () => {};   // the "Calcular agora" of the empty state, while it follows a job
  const stopObserver = () => {
    if (resizeRaf) { cancelAnimationFrame(resizeRaf); resizeRaf = 0; }
    if (drawRaf) { cancelAnimationFrame(drawRaf); drawRaf = 0; }
    observer?.disconnect();
    observer = null;
  };
  let lastGraphKey = "";
  let drawerList = [];
  const newest = latestOnly(el);
  const graphParams = () => {
    const q = hashQuery();
    return { circle: q.get("c") || "", uid: q.get("p") || "", n: q.get("n") || "" };
  };

  async function load() {
    const params = graphParams();
    lastGraphKey = JSON.stringify(params);
    const asked = lastGraphKey;
    let got;
    try {
      got = await newest(Promise.all([
        api.get("/api/ties", params),
        api.get("/api/circles").catch(() => null),
      ]));
    } catch (err) {
      if (oldServer(err)) return mount(el, html`<div class="page">${restartEmpty()}</div>`);
      if (err instanceof ApiError && err.status === 404) {
        return mount(el, html`<div class="page"><h1>${t("Laços")}</h1>${empty(t("Pessoa não encontrada."), t("Ela pode ter mudado na última reconstrução."))}
          <p><a href="#/ties">${t("Ver os mais próximos")}</a></p></div>`);
      }
      throw err;
    }
    if (!got) return;
    const [data, circles] = got;
    // The module did not load: a rebuild cannot fix that, a restart can.
    if (data.available === false) return mount(el, html`<div class="page">${restartEmpty()}</div>`);
    if (!data.built || (!params.circle && !params.uid && !(data.nodes || []).length)) {
      const running = await runningJob();   // a rebuild already on its way: follow it, do not offer a second
      if (!el.isConnected || lastGraphKey !== asked) return;
      showEmpty(data.built, running);
      return;
    }
    show(data, circles?.built ? circles.circles : [], params);
  }

  function showEmpty(built, running) {
    stopObserver();
    drawerList = [];
    const card = built
      ? { title: t("Nenhum laço encontrado nesta base."), sub: t("É preciso ter grupos, listas ou conversas em comum entre pessoas. Você pode recalcular agora.") }
      : { title: t("Os laços ainda não foram calculados nesta base."), sub: t("Calcule agora para ver quem aparece junto nos seus grupos, listas e conversas.") };
    mount(el, html`<div class="page ties-page">
      <div class="page-head"><div><h1>${t("Laços")}</h1></div></div>
      <section class="card">${calcNowCard({ iconName: "link", ...card, buttonId: "calc-ties", boxId: "ties-job" })}</section>
    </div>`);
    stopCalc = calcNow({ button: $("#calc-ties", el), box: $("#ties-job", el), what: t("os laços"), running });
  }

  function show(data, circleList, params) {
    const nodes = data.nodes.map((p) => ({ ...p }));
    const byUid = new Map(nodes.map((p) => [p.uid, p]));
    const edges = data.edges.filter((e) => byUid.has(e.a) && byUid.has(e.b));
    const maxW = Math.max(1e-9, ...edges.map((e) => e.w));
    const near = new Map(nodes.map((p) => [p.uid, new Set()]));
    for (const e of edges) { near.get(e.a).add(e.b); near.get(e.b).add(e.a); }
    layout(nodes, edges);

    // Colors: the circles most present in the picture get their own.
    const names = new Map();
    for (const c of circleList) { names.set(c.key, c.name); for (const s of c.subs || []) names.set(s.key, s.name); }
    const count = new Map();
    for (const p of nodes) if (p.circle) count.set(p.circle, (count.get(p.circle) || 0) + 1);
    const colored = [...count.entries()].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)).slice(0, PALETTE).map(([k]) => k);
    const slot = new Map(colored.map((k, i) => [k, i + 1]));
    const others = nodes.filter((p) => !slot.has(p.circle)).length;
    const labelled = new Set([...nodes].sort((a, b) => (b.today || 0) - (a.today || 0)).slice(0, LABELS).map((p) => p.uid));

    const sortedUids = [...nodes].sort((a, b) => (b.today || 0) - (a.today || 0)).map((p) => p.uid);
    drawerList = sortedUids;
    const state = { sel: null, b: null, measuring: false, hover: null, query: "", circle: null, path: null, pathUids: new Set(), pathLinks: new Set() };
    const what = params.circle ? names.get(params.circle) || t("este círculo") : data.focus ? t("os laços de {name}", { name: personName(data.focus) }) : t("as pessoas mais próximas de você");
    const flagged = nodes.filter((p) => p.more_tied).length;

    mount(el, html`<div class="page ties-page">
      <div class="page-head"><div><h1>${t("Laços")}</h1>
        <p class="sub">${t("{people} e {ties} entre elas: {what}.", {
          people: tn(nodes.length, "{n} pessoa", "{n} pessoas"),
          ties: tn(edges.length, "{n} laço", "{n} laços"),
          what,
        })}
          ${flagged ? html`<span class="ties-flag-count">${tn(flagged, "{n} parece mais ligada a outra pessoa do que a você.", "{n} parecem mais ligadas a outra pessoa do que a você.")}</span>` : ""}</p></div>
        <div class="ties-search"><label class="search">${icon("search")}<input type="search" id="ties-find" placeholder="${t("Achar alguém no grafo")}" autocomplete="off" aria-label="${t("Achar alguém no grafo")}"></label>
          <div class="ties-found" id="ties-found" hidden></div></div>
      </div>
      <div class="filters">
        <label class="field">${t("Mostrar")}<select id="ties-what" aria-label="${t("Quem mostrar")}">
          <option value="">${t("As pessoas mais próximas de você")}</option>
          ${data.focus ? html`<option value="p:${data.focus.uid}" selected>${t("Os laços de {name}", { name: personName(data.focus) })}</option>` : ""}
          ${circleOptions(circleList, params.circle)}</select></label>
        ${params.circle || data.focus ? "" : html`<label class="field">${t("Quantas")}<select id="ties-n" aria-label="${t("Quantas pessoas")}">
          ${SIZES.map((s) => html`<option value="${s}" ${s === data.n ? "selected" : ""}>${s}</option>`)}</select></label>`}
        ${params.circle ? html`<a class="btn sm ghost" href="#/circles/${params.circle}">${icon("circles")}${t("Abrir o círculo")}</a>` : ""}
      </div>
      <div class="ties-layout">
        <section class="card ties-box" id="ties-box">
          ${nodes.length ? html`<canvas id="ties-canvas" aria-label="${t("Grafo dos laços entre as pessoas")}"></canvas>
            <div class="ties-zoom"><button class="btn sm" type="button" data-zoom="1.4" aria-label="${t("aproximar")}">+</button>
              <button class="btn sm" type="button" data-zoom="0.7" aria-label="${t("afastar")}">−</button>
              <button class="btn sm" type="button" data-fit aria-label="${t("mostrar tudo")}">${icon("refresh")}</button></div>
            <p class="ties-measuring" id="ties-measuring" hidden>${t("Toque ou clique na outra pessoa.")} <button class="btn sm ghost" type="button" data-measure-off>${t("cancelar")}</button></p>`
            : empty(t("Ninguém com laços aqui."), t("Nenhuma destas pessoas aparece junto com outra no seu arquivo."))}
        </section>
        <aside class="stack">
          <section class="card" id="ties-panel">${intro()}</section>
          <section class="card" id="ties-path"><div class="card-head"><h2>${t("Distância entre duas pessoas")}</h2></div>
            <div id="ties-path-body"></div></section>
          ${count.size ? html`<section class="card"><div class="card-head"><h2>${t("Círculos")}</h2><span class="hint">${t("cor de cada pessoa")}</span></div>
            <div class="map-legend" id="ties-legend"></div></section>` : ""}
          <details class="card how-it-works" id="ties-how">
            <summary>${t("Como ler")}</summary>
            <div class="how-body">
              <p class="tag-note">${t("Cada bolinha é uma pessoa; maior, mais próxima de você hoje. Uma linha liga duas pessoas que aparecem juntas no seu arquivo: nos mesmos grupos de conversa, listas de e-mail, conversas de e-mail pequenas, na mesma empresa, ou com uma relação entre elas que você ou o modelo indicou. Mais grossa, mais forte; pessoas muito ligadas ficam perto. Contorno tracejado: parece mais ligada a outra pessoa do que a você.")}</p>
              <p class="tag-note">${t("Só aparece o que passa por você: o que duas pessoas fazem sem você não está no seu arquivo.")}</p>
            </div>
          </details>
        </aside>
      </div>
    </div>`);

    const drawPathCard = () => {
      const body = $("#ties-path-body", el);
      if (!body) return;
      const a = state.sel, b = state.b;
      mount(body, html`<div class="ties-ends">
          <span class="k">${tx("caminho", "de")}</span><span>${a ? html`<b>${personName(a)}</b>` : html`<span class="muted">${t("clique numa pessoa")}</span>`}</span>
          <span class="k">${tx("caminho", "até")}</span><span>${b ? html`<b>${personName(b)}</b>` : a ? html`<button class="btn sm" type="button" data-measure>${t("escolher a outra")}</button>` : html`<span class="muted">—</span>`}</span>
        </div>
        ${state.path ? pathResult(state.path, a, b) : html`<p class="tag-note">${t("Escolha uma pessoa e depois a outra com Shift+clique, ou com o botão \"medir distância até…\".")}</p>`}`);
    };
    drawPathCard();

    const legend = () => {
      const box = $("#ties-legend", el);
      if (!box) return;
      mount(box, html`${colored.map((k) => html`<button type="button" data-circle="${k}" class="${state.circle === k ? "on" : state.circle ? "off" : ""}">
          <i class="dot" style="background:var(--k-${slot.get(k)})"></i><span>${names.get(k) || t("círculo sem nome")}</span><span class="n">${num(count.get(k))}</span></button>`)}
        ${others ? html`<div class="ties-legend-rest"><i class="dot" style="background:var(--r-conhecido)"></i><span>${t("outros círculos ou nenhum")}</span><span class="n">${num(others)}</span></div>` : ""}`);
    };
    legend();

    const canvas = $("#ties-canvas", el);
    const box = $("#ties-box", el);
    let colors = {}, geo = { w: 1, h: 1, dpr: 1 }, view = { s: 1, tx: 0, ty: 0 };
    const radius = (p) => 3 + 9 * Math.sqrt(Math.max(0, p.today || 0) / 100);

    function readColors() {
      colors = { surface: cssVar("--surface"), text: cssVar("--text"), text2: cssVar("--text-2"), muted: cssVar("--muted"),
        accent: cssVar("--accent"), rest: cssVar("--r-conhecido"), edge: cssVar("--text-2"),
        font: cssVar("--font-sans") || "sans-serif" };
      for (let i = 1; i <= PALETTE; i++) colors[i] = cssVar(`--k-${i}`);
    }

    function fit() {
      if (!nodes.length) return;
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (const p of nodes) { x0 = Math.min(x0, p.x); y0 = Math.min(y0, p.y); x1 = Math.max(x1, p.x); y1 = Math.max(y1, p.y); }
      const padX = Math.min(80, geo.w / 6), top = 34, bottom = 48;   // room for the names under the dots
      const s = Math.min((geo.w - 2 * padX) / Math.max(1, x1 - x0), (geo.h - top - bottom) / Math.max(1, y1 - y0), 1.5);
      view = { s, tx: geo.w / 2 - ((x0 + x1) / 2) * s, ty: top + (geo.h - top - bottom) / 2 - ((y0 + y1) / 2) * s };
    }

    function size(force = false) {
      const w = Math.round(box.clientWidth);
      const h = Math.round(Math.max(Math.min(360, w * 1.1), Math.min(w * 0.78, window.innerHeight - 170)));
      const dpr = window.devicePixelRatio || 1;
      if (!force && Math.abs(w - geo.w) < 1 && Math.abs(h - geo.h) < 1 && dpr === geo.dpr) return false;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      canvas.style.height = `${h}px`;
      const first = geo.w === 1;
      geo = { w, h, dpr };
      if (first) fit();
      return true;
    }

    const sx = (p) => p.x * view.s + view.tx;
    const sy = (p) => p.y * view.s + view.ty;
    const colorOf = (p) => colors[slot.get(p.circle)] || colors.rest;
    const found = (p) => state.query && p.name.toLowerCase().includes(state.query);
    const focusSet = () => {
      if (state.pathUids.size) return state.pathUids;
      if (state.sel) return new Set([state.sel.uid, ...near.get(state.sel.uid)]);
      if (state.circle) return new Set(nodes.filter((p) => p.circle === state.circle).map((p) => p.uid));
      return null;
    };

    let queued = false;
    function draw() {
      if (queued || !canvas) return;
      queued = true;
      drawRaf = requestAnimationFrame(() => {
        drawRaf = 0;
        queued = false;
        if (alive && canvas.isConnected) paint();
      });
    }

    function paint() {
      const g = canvas.getContext("2d");
      g.setTransform(geo.dpr, 0, 0, geo.dpr, 0, 0);
      g.clearRect(0, 0, geo.w, geo.h);
      const focus = focusSet();
      const zoom = Math.sqrt(Math.max(0.4, Math.min(2.5, view.s)));
      // Ties: the weak first, so the strong stay on top.
      g.lineCap = "round";
      for (let i = edges.length - 1; i >= 0; i--) {
        const e = edges[i];
        const a = byUid.get(e.a), b = byUid.get(e.b);
        const wn = e.w / maxW;
        const key = e.a < e.b ? `${e.a}|${e.b}` : `${e.b}|${e.a}`;
        const onPath = state.pathLinks.has(key);
        const lit = onPath || (state.sel && !state.pathUids.size ? e.a === state.sel.uid || e.b === state.sel.uid : !focus || (focus.has(e.a) && focus.has(e.b)));
        g.globalAlpha = onPath ? 0.95 : lit ? (focus ? 0.25 + 0.6 * wn : 0.1 + 0.5 * wn) : 0.04;
        g.strokeStyle = onPath ? colors.accent : colors.edge;
        g.lineWidth = (onPath ? 3 : 0.6 + 3.4 * wn) * zoom;
        g.beginPath();
        g.moveTo(sx(a), sy(a));
        g.lineTo(sx(b), sy(b));
        g.stroke();
      }
      // People.
      for (const p of nodes) {
        const lit = !focus || focus.has(p.uid);
        const r = radius(p) * zoom;
        g.globalAlpha = lit ? (state.query && !found(p) ? 0.35 : 1) : 0.18;
        g.beginPath();
        g.arc(sx(p), sy(p), r, 0, 2 * Math.PI);
        g.fillStyle = colorOf(p);
        g.fill();
        g.lineWidth = 1.2;
        g.strokeStyle = colors.surface;
        g.stroke();
        if (p.more_tied && lit) {
          g.setLineDash([2.5, 2.5]);
          g.strokeStyle = colors.text2;
          g.lineWidth = 1.3;
          g.beginPath();
          g.arc(sx(p), sy(p), r + 2.5, 0, 2 * Math.PI);
          g.stroke();
          g.setLineDash([]);
        }
      }
      g.globalAlpha = 1;
      for (const p of [state.sel, state.b, state.hover, ...nodes.filter(found)]) {
        if (!p) continue;
        g.beginPath();
        g.arc(sx(p), sy(p), radius(p) * zoom + 4.5, 0, 2 * Math.PI);
        g.strokeStyle = p === state.sel || p === state.b ? colors.accent : colors.text;
        g.lineWidth = 2;
        g.stroke();
      }
      // Names: the closest people, and whoever is in focus (when not too many).
      // In order of importance; a name that would cover one already written is left out.
      const named = new Set([state.sel, state.b, state.hover].filter(Boolean).map((p) => p.uid));
      if (focus && focus.size <= 40) [...focus].sort((a, b) => (byUid.get(b)?.today || 0) - (byUid.get(a)?.today || 0)).forEach((u) => named.add(u));
      labelled.forEach((u) => named.add(u));
      const taken = [];
      g.font = `500 11.5px ${colors.font}`;
      g.textAlign = "center";
      g.textBaseline = "top";
      g.lineJoin = "round";
      for (const uid of named) {
        const p = byUid.get(uid);
        if (!p || (focus && !focus.has(uid) && p !== state.hover)) continue;
        const x = sx(p), y = sy(p) + radius(p) * zoom + 4;
        if (x < -50 || x > geo.w + 50 || y < -20 || y > geo.h + 20) continue;
        const text = short(p.name);
        const half = g.measureText(text).width / 2 + 2;
        const box = [x - half, y, x + half, y + 14];
        if (taken.some((rect) => box[0] < rect[2] && box[2] > rect[0] && box[1] < rect[3] && box[3] > rect[1])) continue;
        taken.push(box);
        g.lineWidth = 3.5;
        g.strokeStyle = colors.surface;
        g.strokeText(text, x, y);
        g.fillStyle = p === state.sel || p === state.b ? colors.text : colors.text2;
        g.fillText(text, x, y);
      }
    }

    function nearest(x, y) {
      let best = null, bestD = Infinity;
      const zoom = Math.sqrt(Math.max(0.4, Math.min(2.5, view.s)));
      for (const p of nodes) {
        const d = (sx(p) - x) ** 2 + (sy(p) - y) ** 2;
        const reach = radius(p) * zoom + 7;
        if (d < bestD && d <= reach * reach) { best = p; bestD = d; }
      }
      return best;
    }

    async function select(p, second = false) {
      if (!p) return;
      if ((second || state.measuring) && state.sel && p !== state.sel) {
        state.b = p;
        state.measuring = false;
        $("#ties-measuring", el)?.setAttribute("hidden", "");
        return measure();
      }
      state.sel = p;
      state.b = null;
      state.path = null;
      state.pathUids = new Set();
      state.pathLinks = new Set();
      draw();
      drawPathCard();
      const panel = $("#ties-panel", el);
      mount(panel, html`<div class="card-head"><h2>${personName(p)}</h2></div><p class="muted">${t("Carregando…")}</p>`);
      try {
        const d = await api.get(`/api/ties/person/${p.uid}`);
        if (!alive || state.sel !== p) return;
        drawerList = [p.uid, ...(d.ties || []).map((tie) => tie.uid)];
        mount(panel, personPanel(d, (u) => byUid.has(u)));
        refreshDrawerNav();
      } catch (err) {
        if (state.sel === p) mount(panel, html`<p class="muted">${t("Não deu para ler os laços ({error}).", { error: err.message })}</p>`);
      }
    }

    async function measure() {
      const a = state.sel, b = state.b;
      state.path = null;
      drawPathCard();
      $("#ties-path-body", el)?.insertAdjacentHTML("beforeend", `<p class="muted">${esc(t("Procurando o caminho…"))}</p>`);
      try {
        const r = await api.get("/api/ties/path", { a: a.uid, b: b.uid });
        if (!alive || state.sel !== a || state.b !== b) return;
        state.path = r;
        state.pathUids = new Set((r.chain || []).map((p) => p.uid).filter((u) => byUid.has(u)));
        state.pathLinks = new Set();
        (r.chain || []).forEach((p, i, all) => {
          if (i) { const u = all[i - 1].uid, v = p.uid; state.pathLinks.add(u < v ? `${u}|${v}` : `${v}|${u}`); }
        });
        if (state.pathUids.size) { state.pathUids.add(a.uid); state.pathUids.add(b.uid); }
      } catch (err) {
        state.path = { found: false, chain: [], links: [] };
      }
      drawPathCard();
      draw();
    }

    // ---------------------------------------------------------------- pointer: hover, click, drag, pinch
    if (canvas) {
      const pointers = new Map();
      let drag = null;
      const at = (e) => { const r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
      const zoomAt = (factor, x, y) => {
        const s = Math.max(0.15, Math.min(12, view.s * factor));
        const f = s / view.s;
        view = { s, tx: x - (x - view.tx) * f, ty: y - (y - view.ty) * f };
        draw();
      };
      on(canvas, "pointerdown", (e) => {
        canvas.setPointerCapture(e.pointerId);
        pointers.set(e.pointerId, at(e));
        drag = { start: at(e), moved: false, view: { ...view }, dist: null };
        if (pointers.size === 2) {
          const [p, q] = [...pointers.values()];
          drag.dist = Math.hypot(p[0] - q[0], p[1] - q[1]);
          drag.mid = [(p[0] + q[0]) / 2, (p[1] + q[1]) / 2];
          drag.moved = true;
        }
      });
      on(canvas, "pointermove", (e) => {
        const [x, y] = at(e);
        if (pointers.has(e.pointerId)) {
          pointers.set(e.pointerId, [x, y]);
          if (pointers.size === 2 && drag?.dist) {
            const [p, q] = [...pointers.values()];
            const dist = Math.hypot(p[0] - q[0], p[1] - q[1]);
            view = { ...drag.view };
            zoomAt(dist / drag.dist, drag.mid[0], drag.mid[1]);
            return;
          }
          if (drag && (drag.moved || Math.hypot(x - drag.start[0], y - drag.start[1]) > 5)) {
            drag.moved = true;
            view = { ...view, tx: drag.view.tx + x - drag.start[0], ty: drag.view.ty + y - drag.start[1] };
            tip.style.display = "none";
            draw();
          }
          return;
        }
        const p = nearest(x, y);
        if (p !== state.hover) { state.hover = p; draw(); }
        canvas.classList.toggle("pointing", !!p);
        if (!p || e.pointerType === "touch") { tip.style.display = "none"; return; }
        tip.innerHTML = `<strong>${esc(personName(p))}</strong><span class="muted">${esc(t("hoje"))}</span> ${esc(score(p.today))} · ${esc(tn(near.get(p.uid).size, "{n} laço aqui", "{n} laços aqui"))}${
          p.more_tied ? `<br>${esc(t("parece mais ligada a outra pessoa"))}` : ""}`;
        tip.style.display = "block";
        tip.style.left = `${Math.min(window.innerWidth - tip.offsetWidth - 12, e.clientX + 14)}px`;
        tip.style.top = `${e.clientY + 14}px`;
      });
      const release = (e) => {
        pointers.delete(e.pointerId);
        if (pointers.size) return;
        const d = drag;
        drag = null;
        if (!d || d.moved || e.type === "pointercancel") return;
        const p = nearest(...at(e));
        if (p) select(p, e.shiftKey);
      };
      on(canvas, "pointerup", release);
      on(canvas, "pointercancel", release);
      on(canvas, "pointerleave", () => { if (!pointers.size) { state.hover = null; tip.style.display = "none"; draw(); } });
      on(canvas, "wheel", (e) => {   // trackpad pinch and Ctrl+wheel zoom; a plain wheel scrolls the page
        if (!e.ctrlKey && !e.metaKey) return;
        e.preventDefault();
        zoomAt(Math.exp(-e.deltaY * 0.01), ...at(e));
      }, { passive: false });
    }

    // ---------------------------------------------------------------- controls
    on(el, "click", (e) => {
      const dossierLink = e.target.closest('#ties-panel a[href^="#/p/"]');
      if (dossierLink && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
        const m = dossierLink.getAttribute("href").match(/^#\/p\/([\w-]+)$/);
        if (m) { e.preventDefault(); openDrawer(m[1]); return; }
      }
      const z = e.target.closest("[data-zoom]");
      if (z && canvas) {
        const f = Number(z.dataset.zoom);
        view = { s: view.s * f, tx: geo.w / 2 - (geo.w / 2 - view.tx) * f, ty: geo.h / 2 - (geo.h / 2 - view.ty) * f };
        return draw();
      }
      if (e.target.closest("[data-fit]")) { fit(); return draw(); }
      if (e.target.closest("[data-measure]")) {
        if (!state.sel) return;
        state.measuring = true;
        $("#ties-measuring", el)?.removeAttribute("hidden");
        return;
      }
      if (e.target.closest("[data-measure-off]")) { state.measuring = false; $("#ties-measuring", el)?.setAttribute("hidden", ""); return; }
      const pick = e.target.closest("[data-pick]");
      if (pick && byUid.has(pick.dataset.pick) && !e.ctrlKey && !e.metaKey) {
        e.preventDefault();
        select(byUid.get(pick.dataset.pick), e.shiftKey);
        return;
      }
      const c = e.target.closest("[data-circle]");
      if (c) {
        state.circle = state.circle === c.dataset.circle ? null : c.dataset.circle;
        legend();
        draw();
        return;
      }
      const hit = e.target.closest("[data-found]");
      if (hit) { hideFound(); select(byUid.get(hit.dataset.found), e.shiftKey); }
    });
    const find = $("#ties-find", el);
    const foundBox = $("#ties-found", el);
    const hideFound = () => { foundBox.hidden = true; };
    const matches = () => nodes.filter(found).sort((a, b) => (b.today || 0) - (a.today || 0));
    on(find, "input", debounce(() => {
      state.query = find.value.trim().toLowerCase();
      const list = matches().slice(0, 6);
      foundBox.hidden = !state.query || !list.length;
      mount(foundBox, list.map((p) => html`<button type="button" data-found="${p.uid}">${personName(p)} <span class="muted small">${t("hoje {score}", { score: score(p.today) })}</span></button>`));
      draw();
    }, 120));
    on(find, "keydown", (e) => {
      if (e.key === "Escape") { find.value = ""; state.query = ""; hideFound(); draw(); }
      if (e.key !== "Enter") return;
      const first = matches()[0];
      if (first) { hideFound(); select(first, e.shiftKey); }
    });
    on($("#ties-what", el), "change", (e) => {
      const v = e.target.value;
      setHashQuery("/ties", v.startsWith("p:") ? { p: v.slice(2) } : { c: v }, false);
    });
    $("#ties-n", el) && on($("#ties-n", el), "change", (e) => setHashQuery("/ties", { n: e.target.value === "150" ? "" : e.target.value }, false));

    if (canvas) {
      stopObserver();
      readColors();
      size(true);
      draw();
      // Defer canvas resizing to the next frame so mutating canvas height never triggers a ResizeObserver loop.
      observer = new ResizeObserver(() => {
        if (resizeRaf) return;
        resizeRaf = requestAnimationFrame(() => {
          resizeRaf = 0;
          if (!alive || !box.isConnected || box.clientWidth <= 60) return;
          const before = geo.w;
          if (!size()) return;
          view.tx += (geo.w - before) / 2;
          draw();
        });
      });
      observer.observe(box);
    }
    if (data.focus && byUid.has(data.focus.uid)) select(byUid.get(data.focus.uid));
    recolor = () => { if (canvas) { readColors(); draw(); } };
  }

  let recolor = () => {};
  const scheme = window.matchMedia("(prefers-color-scheme: dark)");
  const onScheme = () => recolor();
  scheme.addEventListener("change", onScheme);
  // Another filter is another address (#/ties?c=…): the app keeps this screen, it reloads itself.
  // Opening the side-panel drawer only changes ?d=<uid> and leaves the graph intact.
  const onHash = () => {
    if ((location.hash.slice(1) || "/").split("?")[0] !== "/ties") return;
    if (JSON.stringify(graphParams()) === lastGraphKey) return;
    stopObserver();
    stopCalc();
    for (const [target, type, fn, opts] of listeners.splice(0)) target.removeEventListener(type, fn, opts);
    mount(el, html`<div class="loading">${t("Carregando…")}</div>`);
    load().catch((err) => mount(el, html`<div class="empty error-box">${icon("alert")}<p>${t("Algo falhou ao montar esta tela.")}</p><p class="muted">${err.message}</p></div>`));
  };
  window.addEventListener("hashchange", onHash);
  await load();
  const unbindDrawer = !el.isConnected ? () => {} : bindDrawer({   // left meanwhile: the panel is the next screen's
    path: "/ties",
    param: "d",
    ctx,
    label: N_("Laços"),
    getList: () => drawerList,
  });
  return () => {
    alive = false;
    unbindDrawer();
    window.removeEventListener("hashchange", onHash);
    scheme.removeEventListener("change", onScheme);
    for (const [target, type, fn, opts] of listeners.splice(0)) target.removeEventListener(type, fn, opts);
    stopObserver();
    stopCalc();
    tip.remove();
  };
}
