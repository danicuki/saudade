// Places (#/places): offline world map drawn from embedded Natural Earth 1:110m outlines
// and GeoNames cities — zero network requests, country choropleth shading, area-proportional
// city circles, zoom/pan + region shortcuts, and direct links into #/people with matching scope.
import {
  $, api, debounce, esc, hashQuery, html, icon, latestOnly, link, mount, N_, num, NX_, raw, remount, ROLE_LABEL, ROLES, setHashQuery, t, tn, toast,
} from "../lib.js";

const MAP_W = 960;
const MAP_H = 500;
const MIN_ZOOM = 1;
const MAX_ZOOM = 10;

const CIRCLES = [
  ["ranking", N_("Com proximidade")],
  ["proximos", NX_("círculo", "Próximos")],
  ["presentes", NX_("círculo", "Presentes")],
  ["passado", NX_("círculo", "Passado")],
  ["distantes", NX_("círculo", "Distantes")],
  ["fora", N_("Sem proximidade")],
];

const REGIONS = [
  ["world", N_("Mundo"), 0, 0, 1],
  ["sa", N_("América do Sul"), -16, -58, 2.7],
  ["na", N_("América do Norte"), 39, -97, 2.5],
  ["eu", N_("Europa"), 49, 11, 4.1],
  ["af", N_("África"), 3, 20, 2.4],
  ["as", N_("Ásia e Oceania"), 14, 114, 2.1],
];

// Natural Earth I pseudocylindrical projection (Tom Patterson polynomial coefficients).
const A0 = 0.8707;
const A1 = -0.131979;
const A2 = -0.013791;
const A3 = 0.003971;
const A4 = -0.001529;
const B0 = 1.007226;
const B1 = 0.015085;
const B2 = -0.044475;
const B3 = 0.028874;
const B4 = -0.005916;

function project(latDeg, lonDeg) {
  const lat = Math.max(-89.5, Math.min(89.5, Number(latDeg) || 0));
  const lon = Math.max(-180, Math.min(180, Number(lonDeg) || 0));
  const phi = (lat * Math.PI) / 180;
  const lam = (lon * Math.PI) / 180;
  const phi2 = phi * phi;
  const phi4 = phi2 * phi2;
  const x = lam * (A0 + phi2 * (A1 + phi2 * (A2 + phi4 * (A3 + phi2 * A4))));
  const y = phi * (B0 + phi2 * (B1 + phi2 * (B2 + phi4 * (B3 + phi2 * B4))));
  return [
    MAP_W * 0.5 + (x / 2.7354) * (MAP_W * 0.475),
    MAP_H * 0.52 - (y / 1.425) * (MAP_H * 0.455),
  ];
}

let cachedWorld = null;

async function loadWorldPaths() {
  if (cachedWorld) return cachedWorld;
  const world = await api.get("/api/places/world");
  const shapes = (world?.countries || []).map((c) => {
    const parts = [];
    for (const poly of c.p || []) {
      for (const ring of poly || []) {
        let prevLon = null;
        for (let i = 0; i < ring.length; i++) {
          const [lon, lat] = ring[i];
          const [sx, sy] = project(lat, lon);
          const cmd = i === 0 || (prevLon !== null && Math.abs(lon - prevLon) > 170) ? "M" : "L";
          parts.push(`${cmd}${sx.toFixed(1)},${sy.toFixed(1)}`);
          prevLon = lon;
        }
        if (ring.length > 2) parts.push("Z");
      }
    }
    return { id: c.id, d: parts.join("") };
  });
  // Soft graticule + globe outline in Natural Earth projection
  const outlinePts = [];
  for (let lat = -90; lat <= 90; lat += 3) {
    const [sx, sy] = project(lat, -180);
    outlinePts.push(`${lat === -90 ? "M" : "L"}${sx.toFixed(1)},${sy.toFixed(1)}`);
  }
  for (let lat = 90; lat >= -90; lat -= 3) {
    const [sx, sy] = project(lat, 180);
    outlinePts.push(`L${sx.toFixed(1)},${sy.toFixed(1)}`);
  }
  outlinePts.push("Z");

  const gratParts = [];
  for (const lat of [-60, -30, 0, 30, 60]) {
    const [x0, y0] = project(lat, -180);
    const [x1, y1] = project(lat, 180);
    gratParts.push(`M${x0.toFixed(1)},${y0.toFixed(1)}L${x1.toFixed(1)},${y1.toFixed(1)}`);
  }
  for (const lon of [-120, -60, 0, 60, 120]) {
    for (let lat = -84; lat <= 84; lat += 6) {
      const [sx, sy] = project(lat, lon);
      gratParts.push(`${lat === -84 ? "M" : "L"}${sx.toFixed(1)},${sy.toFixed(1)}`);
    }
  }
  cachedWorld = { shapes, sphereD: outlinePts.join(""), graticuleD: gratParts.join("") };
  return cachedWorld;
}

function shadeTier(count, maxCount) {
  if (!count || count <= 0) return 0;
  if (maxCount <= 1) return 3;
  const ratio = Math.log1p(count) / Math.log1p(maxCount);
  if (ratio >= 0.82) return 4;
  if (ratio >= 0.54) return 3;
  if (ratio >= 0.28) return 2;
  return 1;
}

function options(list, selected) {
  return list.map(([v, lbl]) => html`<option value="${v}" ${v === selected ? "selected" : ""}>${lbl}</option>`);
}

function readState(q) {
  return {
    scope: q.get("scope") === "all" ? "all" : "",
    circle: q.get("circle") || "",
    role: q.get("role") || "",
  };
}

function stateParams(state) {
  return {
    scope: state.scope === "all" ? "all" : "",
    circle: state.circle,
    role: state.role,
  };
}

export async function render(el, _params, ctx) {
  const state = readState(hashQuery());
  const roles = [...ROLES.filter((r) => r !== "nao_pessoa").map((r) => [r, ROLE_LABEL[r]]), ["sem_papel", t("sem papel definido")]];

  let activeRegion = "world";
  let zoom = 1;
  let cx = MAP_W * 0.5;
  let cy = MAP_H * 0.5;
  let listFilter = "";
  let worldData = null;
  let placesData = null;
  const newest = latestOnly(el);

  function peopleHref(extra = {}) {
    return link("/people", {
      scope: state.scope === "all" ? "all" : "",
      circle: state.circle,
      role: state.role,
      ...extra,
    });
  }

  mount(el, html`<div class="page places-page">
    <div class="page-head">
      <div>
        <h1>${t("Lugares")}</h1>
        <p class="sub" id="places-sub">&nbsp;</p>
        <p class="tag-note people-scope" id="places-scope-note" hidden></p>
      </div>
    </div>

    <div class="people-controls places-controls">
      <div class="filters">
        <div class="filter-chips" id="places-circle-chips" role="group" aria-label="${t("Proximidade")}"></div>
        <label class="field places-role-field">
          <span class="sr-only">${t("Papel")}</span>
          <select id="places-role" aria-label="${t("Papel")}">${options([["", t("Qualquer papel")], ...roles], state.role)}</select>
        </label>
        <button class="btn ghost sm" id="places-clear" type="button" hidden>${t("Limpar filtros")}</button>
      </div>
    </div>

    <div class="places-summary" id="places-summary" aria-live="polite"></div>

    <div class="places-layout">
      <section class="card flush places-map-card">
        <div class="places-toolbar">
          <div class="filter-chips places-regions" id="places-regions" role="group" aria-label="${t("Atalhos de região")}"></div>
          <div class="places-zoom" role="group" aria-label="${t("Zoom do mapa")}">
            <button type="button" class="btn sm" id="places-zoom-in" title="${t("Aproximar")}" aria-label="${t("Aproximar")}">${icon("plus")}</button>
            <button type="button" class="btn sm" id="places-zoom-out" title="${t("Afastar")}" aria-label="${t("Afastar")}">${icon("minus")}</button>
            <button type="button" class="btn sm" id="places-zoom-reset" title="${t("Visão do mundo inteiro")}">${t("1×")}</button>
          </div>
        </div>
        <div class="places-stage" id="places-stage">
          <div class="places-canvas" id="places-canvas"></div>
          <div class="places-tip" id="places-tip" hidden></div>
        </div>
        <div class="places-map-foot">
          <div class="places-legend" id="places-legend"></div>
          <p class="places-attrib" id="places-attribution">${t("Dados geográficos offline: GeoNames (CC BY 4.0) e Natural Earth 1:110m (domínio público). Nenhum pedido de rede é feito.")}</p>
        </div>
      </section>

      <aside class="places-side">
        <label class="search places-search">${icon("search")}<input type="search" id="places-q" placeholder="${t("Filtrar país ou cidade")}" autocomplete="off" aria-label="${t("Filtrar país ou cidade")}"></label>
        <section class="card places-list-card" id="places-countries-card">
          <div class="card-head"><h2>${t("Países")}</h2><span class="hint num" id="places-countries-count"></span></div>
          <div class="places-list-scroll" id="places-countries"></div>
        </section>
        <section class="card places-list-card" id="places-cities-card">
          <div class="card-head"><h2>${t("Cidades")}</h2><span class="hint num" id="places-cities-count"></span></div>
          <div class="places-list-scroll" id="places-cities"></div>
        </section>
      </aside>
    </div>
  </div>`);

  function clampCenter() {
    const halfW = MAP_W / (2 * zoom);
    const halfH = MAP_H / (2 * zoom);
    cx = Math.max(halfW, Math.min(MAP_W - halfW, cx));
    cy = Math.max(halfH, Math.min(MAP_H - halfH, cy));
  }

  function currentViewBox() {
    clampCenter();
    const w = MAP_W / zoom;
    const h = MAP_H / zoom;
    const x = cx - w / 2;
    const y = cy - h / 2;
    return `${x.toFixed(1)} ${y.toFixed(1)} ${w.toFixed(1)} ${h.toFixed(1)}`;
  }

  function updateViewportOnly() {
    const svg = $("#places-svg", el);
    if (!svg) return;
    svg.setAttribute("viewBox", currentViewBox());
    const scale = Math.pow(zoom, 0.58);
    svg.querySelectorAll("circle[data-base-r]").forEach((c) => {
      const br = Number(c.dataset.baseR) || 4;
      c.setAttribute("r", (br / scale).toFixed(2));
      c.setAttribute("stroke-width", (1.25 / Math.pow(zoom, 0.7)).toFixed(2));
    });
    const outBtn = $("#places-zoom-out", el);
    const inBtn = $("#places-zoom-in", el);
    if (outBtn) outBtn.disabled = zoom <= MIN_ZOOM + 0.01;
    if (inBtn) inBtn.disabled = zoom >= MAX_ZOOM - 0.01;
  }

  function drawControls() {
    remount($("#places-circle-chips", el), html`<span class="filter-group-label">${t("Proximidade")}</span>${CIRCLES.map(([k, lbl]) => {
      const hasDot = k !== "ranking";
      const tempCls = hasDot ? ` temp-pill temp-${k}` : "";
      return html`<button type="button" class="filter-chip${tempCls} ${state.circle === k ? "on" : ""}" data-circle="${k}" aria-pressed="${state.circle === k}">${hasDot ? html`<i class="dot temp-dot temp-${k}"></i>` : ""}${t(lbl)}</button>`;
    })}`);
    const roleSel = $("#places-role", el);
    if (roleSel) roleSel.value = state.role;
    const clr = $("#places-clear", el);
    if (clr) clr.hidden = !(state.circle || state.role || state.scope === "all");

    remount($("#places-regions", el), REGIONS.map(([key, lbl]) => html`<button type="button"
      class="filter-chip ${activeRegion === key ? "on" : ""}" data-region="${key}" aria-pressed="${activeRegion === key}">${t(lbl)}</button>`));
  }

  function drawScopeAndSummary() {
    if (!placesData) return;
    const d = placesData;
    $("#places-sub", el).textContent = tn(
      d.with_place,
      "{n} pessoa com lugar em {countries} países",
      "{n} pessoas com lugar em {countries} países",
      { countries: num(d.countries.length) },
    );

    const note = $("#places-scope-note", el);
    if (note) {
      if (d.everyone_pref) {
        note.hidden = true;
        mount(note, "");
      } else if (state.scope === "all") {
        note.hidden = false;
        const lead = d.stored_in > 0
          ? tn(d.stored_in, "Incluindo {n} pessoa guardada sem conversa:", "Incluindo {n} pessoas guardadas sem conversa:")
          : t("Mostrando todas as pessoas da base:");
        mount(note, html`${lead} <button type="button" class="link-btn" data-set-scope="">${t("mostrar só quem trocou mensagem")}</button>`);
      } else if (d.stored_out > 0) {
        note.hidden = false;
        mount(note, html`${tn(
          d.stored_out,
          "Mostrando quem já trocou mensagem direta com você. Outra {n} pessoa está guardada sem conversa:",
          "Mostrando quem já trocou mensagem direta com você. Outras {n} pessoas estão guardadas sem conversa:",
        )} <button type="button" class="link-btn" data-set-scope="all">${t("mostrar todas")}</button>`);
      } else {
        note.hidden = true;
        mount(note, "");
      }
    }

    $("#places-summary", el).dataset.loadedScope = d.scope || (state.scope === "all" ? "all" : "known");
    mount($("#places-summary", el), html`
      <div class="card places-stat">
        <span class="k">${t("Com lugar no mapa")}</span>
        <strong class="value num">${num(d.with_place)}</strong>
        <span class="muted small">${t("{countries} países · {cities} cidades", { countries: num(d.countries.length), cities: num(d.cities.length) })}</span>
      </div>
      <a class="card places-stat places-stat-link" id="places-likely-link" href="${peopleHref({ place_sure: "likely" })}">
        <span class="k">${t("Só provável")}</span>
        <strong class="value num">${num(d.likely_count)}</strong>
        <span class="muted small">${t("ex.: só pelo país ou DDD do telefone")}</span>
      </a>
      <a class="card places-stat places-stat-link" id="places-unknown-link" href="${peopleHref({ country: "none" })}">
        <span class="k">${t("Sem lugar conhecido")}</span>
        <strong class="value num">${tn(d.unknown_count, "{n} pessoa sem lugar conhecido", "{n} pessoas sem lugar conhecido")}</strong>
        <span class="muted small">${t("abrir na lista de pessoas")}</span>
      </a>
    `);
  }

  function drawMap() {
    if (!worldData || !placesData) return;
    const byCountry = new Map(placesData.countries.map((c) => [c.country, c]));
    const maxCountry = Math.max(1, ...placesData.countries.map((c) => c.count));
    const maxCity = Math.max(1, ...placesData.cities.map((c) => c.count));
    const scale = Math.pow(zoom, 0.58);
    const strokeW = (1.25 / Math.pow(zoom, 0.7)).toFixed(2);

    const countryPaths = worldData.shapes.map((s) => {
      const info = byCountry.get(s.id);
      const tier = info ? shadeTier(info.count, maxCountry) : 0;
      const tip = info
        ? (info.likely > 0
          ? tn(info.count, "{place}: {n} pessoa ({likely} só provável)", "{place}: {n} pessoas ({likely} só provável)", { place: info.name, likely: num(info.likely) })
          : tn(info.count, "{place}: {n} pessoa", "{place}: {n} pessoas", { place: info.name }))
        : "";
      if (!info) {
        return `<path class="pl-land tier-0" d="${s.d}"/>`;
      }
      return `<path class="pl-land tier-${tier} is-active" data-country="${esc(s.id)}" data-tip="${esc(tip)}" tabindex="0" role="link" aria-label="${esc(tip)}" d="${s.d}"/>`;
    }).join("");

    // Draw largest city circles first so smaller nearby cities sit on top and stay clickable.
    const sortedCities = [...placesData.cities].sort((a, b) => b.count - a.count);
    const cityCircles = sortedCities.map((c) => {
      const [sx, sy] = project(c.lat, c.lon);
      const baseR = Math.max(3.4, Math.sqrt(c.count / maxCity) * 17.5 + 2.4);
      const r = (baseR / scale).toFixed(2);
      const onlyLikely = c.sure === 0;
      const tip = c.likely > 0
        ? tn(c.count, "{place}: {n} pessoa ({likely} só provável)", "{place}: {n} pessoas ({likely} só provável)", { place: c.label, likely: num(c.likely) })
        : tn(c.count, "{place}: {n} pessoa", "{place}: {n} pessoas", { place: c.label });
      const escCity = esc(c.city);
      const escTip = esc(tip);
      return `<circle class="pl-city${onlyLikely ? " is-likely" : ""}" cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="${r}" data-base-r="${baseR.toFixed(2)}" stroke-width="${strokeW}" data-city="${escCity}" data-country="${esc(c.country)}" data-tip="${escTip}" tabindex="0" role="link" aria-label="${escTip}"/>`;
    }).join("");

    const svgMarkup = `<svg id="places-svg" viewBox="${currentViewBox()}" role="img" aria-label="${esc(t("Mapa-múndi com a distribuição das pessoas"))}">
      <path class="pl-sphere" d="${worldData.sphereD}"/>
      <path class="pl-graticule" d="${worldData.graticuleD}"/>
      <g class="pl-countries">${countryPaths}</g>
      <g class="pl-cities">${cityCircles}</g>
    </svg>`;
    mount($("#places-canvas", el), raw(svgMarkup));

    mount($("#places-legend", el), html`
      <span class="places-leg-item"><i class="pl-swatch tier-1"></i><i class="pl-swatch tier-2"></i><i class="pl-swatch tier-3"></i><i class="pl-swatch tier-4"></i>${t("pessoas por país")}</span>
      <span class="places-leg-item"><i class="pl-dot-key"></i>${t("cidade (área proporcional)")}</span>
      <span class="places-leg-item"><i class="pl-dot-key is-likely"></i>${t("só provável")}</span>
    `);
    updateViewportOnly();
  }

  function drawLists() {
    if (!placesData) return;
    const qNorm = listFilter.trim().toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    const matchText = (s) => !qNorm || String(s || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").includes(qNorm);

    const fCountries = placesData.countries.filter((c) => matchText(c.name) || matchText(c.country));
    const fCities = placesData.cities.filter((c) => matchText(c.name) || matchText(c.country_name) || matchText(c.label));

    $("#places-countries-count", el).textContent = num(fCountries.length);
    $("#places-cities-count", el).textContent = num(fCities.length);

    mount($("#places-countries", el), fCountries.length ? html`<ul class="list-plain places-ul">${fCountries.map((c) => html`<li>
      <a class="places-row-link" data-country-link="${c.country}" href="${peopleHref({ country: c.country })}">
        <span class="places-row-name">${c.name}</span>
        <span class="places-row-meta num">
          ${c.likely > 0 ? html`<small class="muted">${t("{n} provável", { n: num(c.likely) })}</small>` : ""}
          <b>${num(c.count)}</b>
        </span>
      </a>
    </li>`)}</ul>` : html`<p class="muted small">${t("Nenhum país com esses filtros.")}</p>`);

    mount($("#places-cities", el), fCities.length ? html`<ul class="list-plain places-ul">${fCities.slice(0, 120).map((c) => html`<li>
      <a class="places-row-link" data-city-link="${c.country}:${c.city}" href="${peopleHref({ country: c.country, city: c.city })}">
        <span class="places-row-name">${c.name} <small class="muted">· ${c.country_name}</small></span>
        <span class="places-row-meta num">
          ${c.likely > 0 ? html`<small class="muted">${t("{n} provável", { n: num(c.likely) })}</small>` : ""}
          <b>${num(c.count)}</b>
        </span>
      </a>
    </li>`)}</ul>` : html`<p class="muted small">${t("Nenhuma cidade com esses filtros.")}</p>`);
  }

  async function load() {
    drawControls();
    if (placesData) drawScopeAndSummary();
    setHashQuery("/places", stateParams(state));
    const got = await newest(Promise.all([
      loadWorldPaths(),
      api.get("/api/places", {
        scope: state.scope === "all" ? "all" : "known",
        circle: state.circle,
        role: state.role,
      }),
    ]));
    if (!got) return;
    [worldData, placesData] = got;
    if (ctx.meta) ctx.meta.people_list_everyone = Boolean(placesData.everyone_pref);
    drawControls();
    drawScopeAndSummary();
    drawMap();
    drawLists();
  }
  const refresh = () => load().catch((err) => toast(err.message, "bad"));

  // Interactive zoom, pan, hover tooltip, and keyboard navigation on the SVG stage
  const stage = $("#places-stage", el);
  const tipEl = $("#places-tip", el);
  let drag = null;
  let suppressClickUntil = 0;

  function showTip(target, clientX, clientY) {
    if (!tipEl || !stage) return;
    const text = target?.dataset?.tip;
    if (!text) {
      tipEl.hidden = true;
      return;
    }
    tipEl.textContent = text;
    tipEl.hidden = false;
    const rect = stage.getBoundingClientRect();
    const x = Math.min(Math.max(10, clientX - rect.left + 12), Math.max(10, rect.width - 210));
    const y = Math.max(8, clientY - rect.top - 34);
    tipEl.style.left = `${x}px`;
    tipEl.style.top = `${y}px`;
  }

  stage.addEventListener("pointermove", (e) => {
    if (drag) {
      const dx = e.clientX - drag.startX;
      const dy = e.clientY - drag.startY;
      if (Math.hypot(dx, dy) > 5) drag.moved = true;
      const rect = stage.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        cx = drag.startCx - (dx / rect.width) * (MAP_W / zoom);
        cy = drag.startCy - (dy / rect.height) * (MAP_H / zoom);
        activeRegion = "";
        updateViewportOnly();
      }
      if (tipEl) tipEl.hidden = true;
      return;
    }
    const hit = e.target.closest?.("[data-tip]");
    showTip(hit, e.clientX, e.clientY);
  });

  stage.addEventListener("pointerleave", () => {
    if (tipEl) tipEl.hidden = true;
  });

  stage.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    drag = { id: e.pointerId, startX: e.clientX, startY: e.clientY, startCx: cx, startCy: cy, moved: false };
    stage.classList.add("is-dragging");
  });

  const endDrag = () => {
    if (!drag) return;
    if (drag.moved) {
      suppressClickUntil = Date.now() + 180;
      drawControls();
    }
    drag = null;
    stage.classList.remove("is-dragging");
  };
  window.addEventListener("pointerup", endDrag);
  window.addEventListener("pointercancel", endDrag);

  stage.addEventListener("wheel", (e) => {
    e.preventDefault();
    const factor = e.deltaY < 0 ? 1.28 : 1 / 1.28;
    const nextZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, zoom * factor));
    if (Math.abs(nextZoom - zoom) < 0.005) return;
    const rect = stage.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      const fx = (e.clientX - rect.left) / rect.width - 0.5;
      const fy = (e.clientY - rect.top) / rect.height - 0.5;
      const worldX = cx + fx * (MAP_W / zoom);
      const worldY = cy + fy * (MAP_H / zoom);
      zoom = nextZoom;
      cx = worldX - fx * (MAP_W / zoom);
      cy = worldY - fy * (MAP_H / zoom);
    } else {
      zoom = nextZoom;
    }
    activeRegion = zoom <= 1.02 ? "world" : "";
    drawControls();
    updateViewportOnly();
  }, { passive: false });

  function goToTarget(target) {
    const city = target.dataset.city;
    const country = target.dataset.country;
    if (city && country) {
      location.hash = peopleHref({ country, city });
    } else if (country) {
      location.hash = peopleHref({ country });
    }
  }

  stage.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const hit = e.target.closest?.("[data-city], [data-country]");
    if (!hit) return;
    e.preventDefault();
    goToTarget(hit);
  });

  $("#places-q", el).addEventListener("input", debounce((e) => {
    listFilter = e.target.value;
    drawLists();
  }, 120));

  $("#places-role", el).addEventListener("change", (e) => {
    state.role = e.target.value;
    refresh();
  });

  el.addEventListener("click", (e) => {
    const mapHit = e.target.closest("[data-city], [data-country]");
    if (mapHit && stage.contains(mapHit)) {
      if (Date.now() < suppressClickUntil) return;
      goToTarget(mapHit);
      return;
    }
    const regBtn = e.target.closest("[data-region]");
    if (regBtn) {
      const found = REGIONS.find((r) => r[0] === regBtn.dataset.region);
      if (!found) return;
      activeRegion = found[0];
      zoom = found[4];
      if (found[0] === "world") {
        cx = MAP_W * 0.5;
        cy = MAP_H * 0.5;
      } else {
        const [px, py] = project(found[2], found[3]);
        cx = px;
        cy = py;
      }
      drawControls();
      updateViewportOnly();
      return;
    }
    if (e.target.closest("#places-zoom-in")) {
      zoom = Math.min(MAX_ZOOM, zoom * 1.45);
      activeRegion = "";
      drawControls();
      updateViewportOnly();
      return;
    }
    if (e.target.closest("#places-zoom-out")) {
      zoom = Math.max(MIN_ZOOM, zoom / 1.45);
      activeRegion = zoom <= 1.02 ? "world" : "";
      drawControls();
      updateViewportOnly();
      return;
    }
    if (e.target.closest("#places-zoom-reset")) {
      activeRegion = "world";
      zoom = 1;
      cx = MAP_W * 0.5;
      cy = MAP_H * 0.5;
      drawControls();
      updateViewportOnly();
      return;
    }
    const circleBtn = e.target.closest("[data-circle]");
    if (circleBtn) {
      const c = circleBtn.dataset.circle;
      state.circle = state.circle === c ? "" : c;
      refresh();
      return;
    }
    const scopeBtn = e.target.closest("[data-set-scope]");
    if (scopeBtn) {
      state.scope = scopeBtn.dataset.setScope === "all" ? "all" : "";
      refresh();
      return;
    }
    if (e.target.closest("#places-clear")) {
      Object.assign(state, { scope: "", circle: "", role: "" });
      refresh();
    }
  });

  const onHashChange = () => {
    const path = (location.hash.slice(1) || "").split("?")[0];
    if (path !== "/places") return;
    const next = readState(hashQuery());
    if (JSON.stringify(next) === JSON.stringify(state)) return;
    Object.assign(state, next);
    refresh();
  };
  window.addEventListener("hashchange", onHashChange);

  await load();

  return () => {
    window.removeEventListener("pointerup", endDrag);
    window.removeEventListener("pointercancel", endDrag);
    window.removeEventListener("hashchange", onHashChange);
  };
}
