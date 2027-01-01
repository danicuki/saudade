// Map: everyone with a closeness score as a dot in concentric circles.
// Distance from the centre = how present the person is (or was); the angle groups
// people by their main role; color = role; size = how close they were at the peak.
// Drawn on a canvas so thousands of dots stay fast; hover and click via a grid index.
import { $, api, CIRCLE_HINT, CIRCLE_LABEL, cssVar, debounce, esc, html, icon, mount, N_, num, ROLE_LABEL, roleKey, runLangRewrite, score, t, tn } from "../lib.js";
import { bindDrawer, openDrawer, refreshDrawerNav } from "../drawer.js";

const RINGS = ["proximos", "presentes", "passado", "distantes"];           // centre outwards
const EDGES = { proximos: [0, 0.2], presentes: [0.2, 0.42], passado: [0.42, 0.62], distantes: [0.62, 1] };
const ORDER = ["familia", "romance", "amigo", "socio", "equipe", "colega", "academico", "negocios", "prestador", "conhecido", "none"];

function hash(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 16777619); }
  return ((h >>> 0) % 100000) / 100000;
}

function ringOf(today, peak, c) {
  if (today >= c.close) return "proximos";
  if (today >= c.present) return "presentes";
  return peak >= c.past_peak ? "passado" : "distantes";
}

/** Parse people and count each role once. */
function buildPeople(points, circles) {
  const people = points.map(([uid, name, today, peak, year, role, topics]) => ({
    uid, name, today, peak, year, role: ORDER.includes(role) ? role : role ? "conhecido" : "none", rawRole: role, topics,
    ring: ringOf(today, peak, circles),
  }));
  const counts = Object.fromEntries(ORDER.map((r) => [r, 0]));
  for (const p of people) counts[p.role] += 1;
  return { people, counts };
}

/** Positions in unit coordinates (radius 0-1, angle in radians), redistributed over visible roles. */
function place(people, counts, hideUntagged) {
  const activeOrder = ORDER.filter((r) => !(hideUntagged && r === "none"));
  // Sectors: share of the circle per role, strongly softened so a role with a dozen people
  // still gets room next to thousands without one. "sem papel" (when shown) is centred at the bottom;
  // when hidden, the remaining roles expand across the full 360° circle.
  const soft = activeOrder.map((r) => (counts[r] ? counts[r] ** 0.4 : 0));
  const sum = soft.reduce((a, b) => a + b, 0) || 1;
  const weights = soft.map((w) => (w ? Math.max(0.05, w / sum) : 0));
  const total = weights.reduce((a, b) => a + b, 0) || 1;
  const sectors = {};
  const noneIdx = activeOrder.indexOf("none");
  const noneWeight = !hideUntagged && noneIdx >= 0 ? weights[noneIdx] : 0;
  let start = -1.5 * Math.PI + (Math.PI * noneWeight) / total;
  activeOrder.forEach((r, i) => {
    const span = (2 * Math.PI * weights[i]) / total;
    sectors[r] = [start, start + span];
    start += span;
  });
  const drawn = hideUntagged ? people.filter((p) => p.role !== "none") : people;
  for (const ring of RINGS) {
    const inRing = drawn.filter((p) => p.ring === ring);
    if (!inRing.length) continue;
    const key = ring === "passado" ? (p) => p.peak : (p) => Math.max(p.today, p.peak * 0.6);
    inRing.sort((a, b) => key(b) - key(a));
    const [r0, r1] = EDGES[ring];
    inRing.forEach((p, i) => {
      const f = (i + 0.5) / inRing.length;
      p.r = Math.sqrt(r0 ** 2 + f * (r1 ** 2 - r0 ** 2)) * 0.97 + 0.015;  // area-even spread inside the band
      const [a0, a1] = sectors[p.role];
      const pad = Math.min(0.04, (a1 - a0) * 0.12);
      p.a = a0 + pad + hash(p.uid) * Math.max(0, a1 - a0 - 2 * pad);
    });
  }
  return sectors;
}

export async function render(el, _params, ctx) {
  const data = await api.get("/api/map");
  if (!el.isConnected) return;   // left meanwhile: the side panel belongs to the next screen
  if (!data.points.length) {
    mount(el, html`<div class="page"><h1>${t("Mapa")}</h1><div class="card">${html`<div class="empty"><p>${t("Ainda não há proximidade calculada.")}</p><p class="muted">${t("Atualize a base para calcular a proximidade das pessoas.")}</p></div>`}</div></div>`);
    return;
  }
  const { people, counts } = buildPeople(data.points, data.circles);
  const ringCounts = Object.fromEntries(RINGS.map((r) => [r, people.filter((p) => p.ring === r).length]));
  const topics = data.topics || [];
  const state = { role: null, topic: "", query: "", hover: null, hideUntagged: false };
  let sectors = place(people, counts, state.hideUntagged);

  mount(el, html`<div class="page">
    <div class="page-head"><div><h1>${t("Mapa")}</h1>
      <p class="sub" id="map-sub"></p></div>
      <label class="search">${icon("search")}<input type="search" id="find" placeholder="${t("Achar alguém no mapa")}" autocomplete="off" aria-label="${t("Achar alguém")}"></label>
    </div>
    <div class="map-layout">
      <section class="card map-box" id="box"><canvas id="canvas" aria-label="${t("Mapa de proximidade")}"></canvas></section>
      <aside class="stack">
        <section class="card" id="map-roles-card">
          <div class="card-head"><h2>${t("Papéis")}</h2><span class="hint">${t("clique para destacar")}</span></div>
          <div id="map-role-tools"></div>
          <div class="map-legend" id="legend"></div>
          ${topics.length ? html`<div class="map-topic"><label class="field">${t("Tema")}
            <select id="topic"><option value="">${t("Todos os temas")}</option>${topics.map((topic) => html`<option value="${topic.id}">${topic.label}</option>`)}</select></label>
            <div id="map-topics-lang">${data.topics_other_language ? html`<div class="lang-rewrite-bar" data-lang-rewrite="topics">
              <span class="flag warn">${icon("alert")}${tn(data.topics_other_language, "{n} tema em outra língua", "{n} temas em outra língua")}</span>
              <button type="button" class="btn sm" id="rewrite-map-topics">${icon("refresh")}${t("Reescrever")}</button>
            </div>
            <div class="lang-rewrite-status" id="map-topics-status"></div>` : ""}</div></div>` : ""}
        </section>
        <section class="card"><div class="card-head"><h2>${t("Círculos")}</h2></div>
          <div class="ring-key">${RINGS.map((r) => html`<span class="ring-label"><i class="dot temp-dot temp-${r}"></i><b>${CIRCLE_LABEL[r]}</b></span><span class="muted">${CIRCLE_HINT[r]}</span><a class="num temp-link temp-${r}" href="#/people?circle=${r}">${num(ringCounts[r])}</a>`)}</div>
        </section>
      </aside>
    </div>
  </div>`);

  const included = (p) => !(state.hideUntagged && p.role === "none");
  const visible = (p) => included(p) && (!state.role || p.role === state.role) && (!state.topic || p.topics.includes(Number(state.topic)));
  const found = (p) => state.query && p.name.toLowerCase().includes(state.query);

  function updateSubtitle() {
    const sub = $("#map-sub", el);
    if (!sub) return;
    if (state.hideUntagged && counts.none) {
      const tagged = people.length - counts.none;
      sub.textContent = t("{tagged} ({hidden}). Mais perto do centro, mais presente hoje; cor = papel principal; tamanho = proximidade no auge.", {
        tagged: tn(tagged, "{n} pessoa com papel", "{n} pessoas com papel"),
        hidden: tn(counts.none, "{n} sem papel escondida", "{n} sem papel escondidas"),
      });
    } else {
      sub.textContent = tn(
        people.length,
        "{n} pessoa. Mais perto do centro, mais presente hoje; cor = papel principal; tamanho = proximidade no auge.",
        "{n} pessoas. Mais perto do centro, mais presente hoje; cor = papel principal; tamanho = proximidade no auge.",
      );
    }
  }

  function renderRoleTools() {
    const wrap = $("#map-role-tools", el);
    if (!wrap) return;
    if (!counts.none) { mount(wrap, ""); return; }
    mount(wrap, html`<button type="button" id="toggle-untagged" data-hide-untagged
      class="btn sm map-untagged-btn ${state.hideUntagged ? "on" : ""}" aria-pressed="${state.hideUntagged ? "true" : "false"}">
      ${icon(state.hideUntagged ? "eye" : "eyeOff")}${state.hideUntagged ? t("Mostrando só com papel") : t("Esconder sem papel")}</button>`);
  }

  const legend = () => mount($("#legend", el), ORDER.filter((r) => counts[r]).map((r) => {
    const isHidden = r === "none" && state.hideUntagged;
    const cls = isHidden ? "off is-hidden" : state.role === r ? "on" : state.role ? "off" : "";
    return html`<button type="button" data-role="${r}" class="${cls}"${isHidden ? html` title="${t("escondidas no mapa — clique para mostrar")}"` : ""}>
      <i class="dot r-${r}"></i><span>${r === "none" ? t("sem papel") : ROLE_LABEL[r]}</span><span class="n">${num(counts[r])}</span></button>`;
  }));
  updateSubtitle();
  renderRoleTools();
  legend();

  const canvas = $("#canvas", el);
  const box = $("#box", el);
  const tip = document.createElement("div");
  tip.className = "tooltip";
  document.body.append(tip);
  let colors = {}, geo = null, grid = new Map();

  function readColors() {
    colors = Object.fromEntries(ORDER.map((r) => [r, cssVar(`--r-${r}`)]));
    Object.assign(colors, {
      surface: cssVar("--surface"), band: cssVar("--surface-2"), border: cssVar("--border"),
      muted: cssVar("--muted"), text: cssVar("--text"), accent: cssVar("--accent"), text2: cssVar("--text-2"),
      band_proximos: cssVar("--map-proximos"), band_presentes: cssVar("--map-presentes"),
      band_passado: cssVar("--map-passado"), band_distantes: cssVar("--map-distantes"),
      font: cssVar("--font-sans") || "sans-serif",
    });
  }

  function project() {
    if (!geo) return;
    const { cx, cy, R } = geo;
    grid = new Map();
    for (const p of people) {
      if (!included(p)) continue;
      p.x = cx + Math.cos(p.a) * p.r * R;
      p.y = cy + Math.sin(p.a) * p.r * R;
      p.size = 1.6 + 5.4 * Math.sqrt(Math.max(0, p.peak) / 100);
      const key = `${Math.floor(p.x / 16)},${Math.floor(p.y / 16)}`;
      if (!grid.has(key)) grid.set(key, []);
      grid.get(key).push(p);
    }
  }

  function size(force = false) {
    const w = Math.round(box.clientWidth);
    const h = Math.round(Math.max(420, Math.min(w * 0.82, window.innerHeight - 150)));
    const dpr = window.devicePixelRatio || 1;
    if (!force && geo && Math.abs(w - geo.w) < 1 && Math.abs(h - geo.h) < 1 && dpr === geo.dpr) return false;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.height = `${h}px`;
    const R = Math.min(w, h) / 2 - 26;
    geo = { w, h, dpr, cx: w / 2, cy: h / 2 + 4, R };
    project();
    return true;
  }

  function draw() {
    const g = canvas.getContext("2d");
    const { dpr, cx, cy, R } = geo;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, geo.w, geo.h);
    for (const ring of [...RINGS].reverse()) {  // bands, outermost first
      g.beginPath();
      g.arc(cx, cy, EDGES[ring][1] * R, 0, 2 * Math.PI);
      g.fillStyle = colors["band_" + ring] || colors.surface;
      g.fill();
      g.strokeStyle = colors.border;
      g.lineWidth = 1;
      g.stroke();
    }
    g.save();  // sector guides and labels
    g.strokeStyle = colors.border;
    g.fillStyle = colors.muted;
    g.font = `11px ${colors.font}`;
    g.textAlign = "center";
    g.textBaseline = "middle";
    for (const r of ORDER) {
      if (!counts[r] || (state.hideUntagged && r === "none")) continue;
      const [a0, a1] = sectors[r];
      g.beginPath();
      g.moveTo(cx + Math.cos(a0) * EDGES.proximos[1] * R, cy + Math.sin(a0) * EDGES.proximos[1] * R);
      g.lineTo(cx + Math.cos(a0) * R, cy + Math.sin(a0) * R);
      g.stroke();
      if (a1 - a0 > 0.14) {
        const mid = (a0 + a1) / 2;
        g.fillText(r === "none" ? t("sem papel") : ROLE_LABEL[r], cx + Math.cos(mid) * (R + 14), cy + Math.sin(mid) * (R + 14));
      }
    }
    g.restore();
    const dim = [], lit = [];
    for (const p of people) {
      if (!included(p)) continue;
      (visible(p) ? lit : dim).push(p);
    }
    g.globalAlpha = 0.16;
    for (const p of dim) dot(g, p, p.size);
    g.globalAlpha = state.query ? 0.35 : 0.88;
    for (const p of lit) dot(g, p, p.size);
    g.globalAlpha = 1;
    for (const p of lit) if (found(p)) ring(g, p, colors.text);
    // Ring names on top of the dots, with a halo in the band color so they stay legible.
    g.font = `600 10.5px ${colors.font}`;
    g.textAlign = "center";
    g.lineJoin = "round";
    for (const r of RINGS) {
      const y = cy - EDGES[r][1] * R + 13;
      g.lineWidth = 4;
      g.strokeStyle = colors["band_" + r] || colors.surface;
      g.strokeText(CIRCLE_LABEL[r].toUpperCase(), cx, y);
      g.fillStyle = colors.text2;
      g.fillText(CIRCLE_LABEL[r].toUpperCase(), cx, y);
    }
    if (!lit.length && !dim.length) {
      g.fillStyle = colors.muted;
      g.font = `12.5px ${colors.font}`;
      g.fillText(t("Nenhuma pessoa com papel definido"), cx, cy);
    }
    if (state.hover && included(state.hover)) ring(g, state.hover, colors.text);
  }

  function relayout() {
    if (!counts.none && state.hideUntagged) state.hideUntagged = false;
    sectors = place(people, counts, state.hideUntagged);
    project();
    updateSubtitle();
    renderRoleTools();
    legend();
    draw();
    refreshDrawerNav();
  }

  function dot(g, p, r) {
    g.beginPath();
    g.arc(p.x, p.y, r, 0, 2 * Math.PI);
    g.fillStyle = colors[p.role];
    g.fill();
  }

  function ring(g, p, color) {
    g.beginPath();
    g.arc(p.x, p.y, p.size + 2, 0, 2 * Math.PI);
    g.fillStyle = colors.surface;
    g.fill();
    dot(g, p, p.size + 0.5);
    g.beginPath();
    g.arc(p.x, p.y, p.size + 3.5, 0, 2 * Math.PI);
    g.strokeStyle = color;
    g.lineWidth = 1.5;
    g.stroke();
  }

  function nearest(x, y) {
    let best = null, bestD = Infinity;
    const gx = Math.floor(x / 16), gy = Math.floor(y / 16);
    for (let i = -1; i <= 1; i++) for (let j = -1; j <= 1; j++) {
      for (const p of grid.get(`${gx + i},${gy + j}`) || []) {
        const d = (p.x - x) ** 2 + (p.y - y) ** 2;
        if (visible(p) && d < bestD && d <= (p.size + 6) ** 2) { best = p; bestD = d; }
      }
    }
    return best;
  }

  canvas.addEventListener("mousemove", (e) => {
    const rect = canvas.getBoundingClientRect();
    const p = nearest(e.clientX - rect.left, e.clientY - rect.top);
    if (p !== state.hover) { state.hover = p; draw(); }
    canvas.classList.toggle("pointing", !!p);
    if (!p) { tip.style.display = "none"; return; }
    const role = p.role === "none" ? t("sem papel definido") : ROLE_LABEL[p.rawRole] || ROLE_LABEL[p.role];
    const peakText = p.year ? t("{peak} em {year}", { peak: score(p.peak), year: p.year }) : score(p.peak);
    tip.innerHTML = `<strong>${esc(p.name || t("(sem nome)"))}</strong>${esc(role)} · ${esc(CIRCLE_LABEL[p.ring])}<br>
      <span class="muted">${esc(t("hoje"))}</span> ${esc(score(p.today))} · <span class="muted">${esc(t("auge"))}</span> ${esc(peakText)}`;
    tip.style.display = "block";
    tip.style.left = `${Math.min(window.innerWidth - tip.offsetWidth - 12, e.clientX + 14)}px`;
    tip.style.top = `${e.clientY + 14}px`;
  });
  canvas.addEventListener("mouseleave", () => { state.hover = null; tip.style.display = "none"; draw(); });
  canvas.addEventListener("click", (e) => {
    const rect = canvas.getBoundingClientRect();
    const p = state.hover || nearest(e.clientX - rect.left, e.clientY - rect.top);
    if (p) openDrawer(p.uid);
  });
  $("#map-role-tools", el).addEventListener("click", (e) => {
    if (!e.target.closest("#toggle-untagged")) return;
    state.hideUntagged = !state.hideUntagged;
    if (state.hideUntagged && state.role === "none") state.role = null;
    if (state.hover && !included(state.hover)) { state.hover = null; tip.style.display = "none"; }
    relayout();
  });
  $("#legend", el).addEventListener("click", (e) => {
    const b = e.target.closest("[data-role]");
    if (!b) return;
    const picked = b.dataset.role;
    if (picked === "none" && state.hideUntagged) {
      state.hideUntagged = false;
      state.role = "none";
      relayout();
      return;
    }
    state.role = state.role === picked ? null : picked;
    legend();
    draw();
    refreshDrawerNav();
  });
  $("#topic", el)?.addEventListener("change", (e) => { state.topic = e.target.value; draw(); refreshDrawerNav(); });
  $("#map-topics-lang", el)?.addEventListener("click", async (e) => {
    const btn = e.target.closest("#rewrite-map-topics");
    if (!btn) return;
    await runLangRewrite({
      button: btn,
      box: $("#map-topics-status", el),
      path: "/api/topics/rewrite",
      failedResult: (res) => res.failed > 0 && res.other_language > 0,
      doneToast: t("Temas reescritos"),
      onDone: async () => {
        const fresh = await api.get("/api/map");
        if (!el.isConnected) return;
        const sel = $("#topic", el);
        if (sel && fresh.topics?.length) {
          const cur = state.topic;
          mount(sel, html`<option value="">${t("Todos os temas")}</option>${fresh.topics.map((tp) => html`<option value="${tp.id}">${tp.label}</option>`)}`);
          sel.value = cur;
        }
        const wrap = $("#map-topics-lang", el);
        if (wrap) {
          mount(wrap, fresh.topics_other_language ? html`<div class="lang-rewrite-bar" data-lang-rewrite="topics">
            <span class="flag warn">${icon("alert")}${tn(fresh.topics_other_language, "{n} tema em outra língua", "{n} temas em outra língua")}</span>
            <button type="button" class="btn sm" id="rewrite-map-topics">${icon("refresh")}${t("Reescrever")}</button>
          </div><div class="lang-rewrite-status" id="map-topics-status"></div>` : "");
        }
      },
    });
  });
  $("#find", el).addEventListener("input", debounce((e) => { state.query = e.target.value.trim().toLowerCase(); draw(); }, 150));

  readColors();
  size(true);
  draw();
  const unbindDrawer = bindDrawer({
    path: "/map",
    param: "p",
    ctx,
    label: N_("Mapa"),
    getList: () => people.filter(visible).sort((a, b) => Math.max(b.today, b.peak * 0.6) - Math.max(a.today, a.peak * 0.6)).map((p) => p.uid),
  });
  const onPersonChanged = (e) => {
    const det = e.detail || {};
    const idx = people.findIndex((p) => p.uid === det.uid);
    if (idx < 0) return;
    const p = people[idx];
    if (det.kind && det.kind !== "pessoa") {
      counts[p.role] = Math.max(0, (counts[p.role] || 1) - 1);
      people.splice(idx, 1);
      relayout();
      return;
    }
    if (det.name !== undefined) {
      p.name = det.name;
      draw();
    }
    if (det.roles) {
      const top = det.roles[0]?.tag || null;
      const next = top ? (ORDER.includes(roleKey(top)) ? roleKey(top) : "conhecido") : "none";
      if (next !== p.role) {
        counts[p.role] = Math.max(0, (counts[p.role] || 1) - 1);
        p.role = next;
        p.rawRole = top;
        counts[next] = (counts[next] || 0) + 1;
        relayout();
      }
    }
  };
  window.addEventListener("person-changed", onPersonChanged);
  // Defer canvas resizing to the next frame so mutating canvas height never triggers a ResizeObserver loop.
  let resizeRaf = 0;
  const observer = new ResizeObserver(() => {
    if (resizeRaf) return;
    resizeRaf = requestAnimationFrame(() => {
      resizeRaf = 0;
      if (!box.isConnected || box.clientWidth <= 60) return;
      if (size()) draw();
    });
  });
  observer.observe(box);
  const scheme = window.matchMedia("(prefers-color-scheme: dark)");
  const recolor = () => { readColors(); draw(); };
  scheme.addEventListener("change", recolor);
  return () => {
    unbindDrawer();
    window.removeEventListener("person-changed", onPersonChanged);
    if (resizeRaf) { cancelAnimationFrame(resizeRaf); resizeRaf = 0; }
    observer.disconnect();
    scheme.removeEventListener("change", recolor);
    tip.remove();
  };
}
