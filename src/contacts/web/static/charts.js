// Small inline-SVG charts. Colors come from CSS classes (light and dark themes),
// never from attributes, so the stylesheet stays the single place for them.
import { CHANNEL_LABEL, date, esc, html, monthShort, monthYear, N_, num, raw, score, t, tn } from "./lib.js";

// Stack order = palette order, so every pair of neighbours stays distinguishable.
export const CHANNEL_ORDER = ["email", "whatsapp", "signal", "telegram", "linkedin", "facebook", "twitter", "instagram", "icq", "calls"];

function niceMax(v) {
  if (v <= 4) return 4;
  const p = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

/** Bar with a rounded data end (top) and a square baseline. */
function topRounded(x, y, w, h, r) {
  r = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

/** Monotone cubic Bezier SVG path through x-ordered points [{x, y}] without overshoot. */
function smoothCurvePath(pts) {
  const n = pts.length;
  if (n < 2) return "";
  const m = [];
  for (let i = 0; i < n - 1; i++) {
    const dx = pts[i + 1].x - pts[i].x;
    m.push(dx ? (pts[i + 1].y - pts[i].y) / dx : 0);
  }
  const tan = new Array(n);
  tan[0] = m[0];
  tan[n - 1] = m[n - 2];
  for (let i = 1; i < n - 1; i++) {
    if (m[i - 1] * m[i] <= 0) tan[i] = 0;
    else {
      const avg = (m[i - 1] + m[i]) / 2;
      const cap = 3 * Math.min(Math.abs(m[i - 1]), Math.abs(m[i]));
      tan[i] = Math.sign(avg) * Math.min(Math.abs(avg), cap);
    }
  }
  const f = (v) => v.toFixed(1);
  let d = `M${f(pts[0].x)},${f(pts[0].y)}`;
  for (let i = 0; i < n - 1; i++) {
    const dx = (pts[i + 1].x - pts[i].x) / 3;
    d += `C${f(pts[i].x + dx)},${f(pts[i].y + tan[i] * dx)} ${f(pts[i + 1].x - dx)},${f(pts[i + 1].y - tan[i + 1] * dx)} ${f(pts[i + 1].x)},${f(pts[i + 1].y)}`;
  }
  return d;
}

/** What the closeness line is, and how it differs from the "auge" band (title of its legend; a msgid). */
export const CURVE_HELP = N_("A mesma conta do “hoje”, no fim de cada ano: conversa dos dois lados vale inteiro, dia sem resposta vale menos e mensagem longa não vale mais que uma média. O último ponto é o “hoje”. O auge olha só os 2 anos com mais contato, por isso a linha pode passar dele.");

/**
 * Contacts per year, stacked by channel, with an optional closeness curve (0-100) overlaid.
 * `timeline` follows the dossier contract: [{year, email, whatsapp, ..., calls, words}].
 * `curve`: optional [{year, score}], one point at the end of each year and the last one today;
 * the years run on to the curve's last one (empty bars after the last contact), so a
 * relationship that cooled shows it. Returns {svg, legend, keys, rows}.
 */
export function yearsChart(timeline, { peakFrom, peakTo, curve } = {}) {
  if (!timeline?.length) return null;
  const extra = new Set();
  // (No variable is called "t" here: t() translates.)
  for (const e of timeline) for (const k of Object.keys(e)) if (!["year", "words"].includes(k) && !CHANNEL_ORDER.includes(k)) extra.add(k);
  const keys = [...CHANNEL_ORDER, ...extra].filter((k) => timeline.some((e) => (e[k] || 0) > 0));
  const byYear = new Map(timeline.map((e) => [e.year, e]));
  const curveByYear = new Map((curve || []).filter((p) => p && p.score != null).map((p) => [p.year, p.score]));
  const years = [...timeline.map((e) => e.year), ...curveByYear.keys()];
  const y0 = Math.min(...years);
  const y1 = Math.max(...years);
  const lastCurveYear = curveByYear.size ? Math.max(...curveByYear.keys()) : null;
  const rows = [];
  for (let y = y0; y <= y1; y++) {
    const e = byYear.get(y) || { year: y };
    rows.push({
      year: y,
      parts: keys.map((k) => [k, e[k] || 0]),
      total: keys.reduce((s, k) => s + (e[k] || 0), 0),
      words: e.words || 0,
      closeness: curveByYear.has(y) ? curveByYear.get(y) : null,
      closenessLabel: y === lastCurveYear ? t("Proximidade hoje") : t("Proximidade no fim do ano"),
    });
  }
  const hasCurve = rows.some((r) => r.closeness != null);
  const W = 760, H = 190, L = 40, R = hasCurve ? 28 : 8, T = 18, B = 22;
  const top = niceMax(Math.max(...rows.map((r) => r.total), 1));
  const band = (W - L - R) / rows.length;
  const bw = Math.max(3, Math.min(24, band * 0.68));
  const sy = (v) => T + (H - T - B) * (1 - v / top);
  const scy = (s) => T + (H - T - B) * (1 - Math.max(0, Math.min(100, s)) / 100);
  let out = "";
  if (peakFrom) {
    const a = Number(peakFrom.slice(0, 4)), b = Number((peakTo || peakFrom).slice(0, 4));
    if (b >= y0 && a <= y1) {
      const xa = L + (Math.max(a, y0) - y0) * band, xb = L + (Math.min(b, y1) - y0 + 1) * band;
      out += `<rect class="peak-band" x="${xa}" y="${T - 14}" width="${xb - xa}" height="${H - B - T + 14}" rx="4"><title>${esc(t("auge: os 2 anos com mais contato"))}</title></rect>`;
      out += `<text class="peak-label" x="${xa + 6}" y="${T - 4}">${esc(t("auge"))}</text>`;
    }
  }
  for (let i = 0; i <= 4; i++) {
    const v = (top / 4) * i, y = sy(v);
    out += `<line class="${i ? "gridline" : "baseline"}" x1="${L}" x2="${W - R}" y1="${y}" y2="${y}"/>`;
    out += `<text x="${L - 6}" y="${y + 4}" text-anchor="end">${num(v)}</text>`;
    if (hasCurve && i % 2 === 0) {
      out += `<text class="curve-axis" x="${W - R + 5}" y="${y + 4}" text-anchor="start">${i * 25}</text>`;
    }
  }
  const every = rows.length > 24 ? 5 : rows.length > 12 ? 2 : 1;
  const cx = (i) => L + i * band + band / 2;
  const ticks = new Set([0, rows.length - 1]);
  rows.forEach((r, i) => {
    if (r.year % every !== 0) return;
    if ([...ticks].some((j) => Math.abs(cx(i) - cx(j)) < 38)) return;
    ticks.add(i);
  });
  rows.forEach((r, i) => {
    const x = L + i * band + (band - bw) / 2;
    let base = H - B;
    const visible = r.parts.filter(([, v]) => v > 0);
    visible.forEach(([k, v], j) => {
      const h = (H - T - B) * (v / top);
      const gap = j < visible.length - 1 && h > 3 ? 2 : 0;  // 2px surface gap between stacked parts
      const yTop = base - h;
      const cls = CHANNEL_ORDER.includes(k) ? `seg-${k}` : "seg-other";
      out += j === visible.length - 1
        ? `<path class="${cls}" d="${topRounded(x, yTop, bw, h, 3)}"/>`
        : `<rect class="${cls}" x="${x}" y="${yTop + gap}" width="${bw}" height="${Math.max(0, h - gap)}"/>`;
      base = yTop;
    });
    if (ticks.has(i)) {
      out += `<text x="${cx(i)}" y="${H - 6}" text-anchor="middle">${r.year}</text>`;
    }
  });
  if (hasCurve) {
    const pts = [];
    rows.forEach((r, i) => {
      if (r.closeness != null) pts.push({ x: L + i * band + band / 2, y: scy(r.closeness) });
    });
    if (pts.length >= 2) {
      const dPath = smoothCurvePath(pts);
      out += `<path class="curve-halo" d="${dPath}"/>`;
      out += `<path class="curve-line" d="${dPath}"/>`;
    }
    const dotR = rows.length > 20 ? 2.4 : 3;
    for (const p of pts) {
      out += `<circle class="curve-dot" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${dotR}"/>`;
    }
  }
  rows.forEach((_r, i) => {
    out += `<rect class="hit" data-i="${i}" x="${L + i * band}" y="${T}" width="${band}" height="${H - T - B}"/>`;
  });
  const legend = html`<div class="legend">${keys.map((k) => html`<span><i class="k-${CHANNEL_ORDER.includes(k) ? k : "other"}"></i>${CHANNEL_LABEL[k] || k}</span>`)}${hasCurve ? html`<span data-legend="curve" title="${t(CURVE_HELP)}"><i class="k-curve"></i>${t("Proximidade no fim de cada ano")}</span>` : ""}</div>`;
  const what = hasCurve ? t("Contatos por ano e canal e curva de proximidade") : t("Contatos por ano e canal");
  return { svg: raw(`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(what)}">${out}</svg>`), legend, rows, keys };
}

/** Tooltip for a chart drawn by yearsChart: hover a year to see its parts and closeness score. */
export function attachYearsTooltip(wrap, rows) {
  const tip = document.createElement("div");
  tip.className = "tooltip";
  document.body.append(tip);
  wrap.addEventListener("mousemove", (e) => {
    const hit = e.target.closest(".hit");
    if (!hit) { tip.style.display = "none"; return; }
    const r = rows[Number(hit.dataset.i)];
    const parts = r.parts.filter(([, v]) => v > 0).map(([k, v]) => `<div class="spread"><span>${esc(CHANNEL_LABEL[k] || k)}</span><b>${num(v)}</b></div>`).join("");
    const closeLine = r.closeness != null ? `<div class="spread curve-tip"><span>${esc(r.closenessLabel)}</span><b>${esc(score(r.closeness))}</b></div>` : "";
    const none = `<span class="muted">${esc(t("nenhum contato"))}</span>`;
    const words = r.words ? `<div class="muted">${esc(tn(r.words, "~{n} palavra", "~{n} palavras"))}</div>` : "";
    tip.innerHTML = `<strong>${r.year}</strong>${parts || none}${closeLine}${words}`;
    tip.style.display = "block";
    const x = Math.max(8, Math.min(window.innerWidth - tip.offsetWidth - 12, e.clientX + 14));
    tip.style.left = `${x}px`;
    tip.style.top = `${e.clientY + 14}px`;
  });
  wrap.addEventListener("mouseleave", () => { tip.style.display = "none"; });
  return () => tip.remove();
}

/**
 * Interactive messages-per-year histogram for a circle (`{year: count}`).
 * Hand-drawn inline SVG matching the app's light/dark CSS variables; clicking a bar filters members.
 */
export function circleYearsChart(years, { selectedYear = null } = {}) {
  const entries = Object.entries(years || {})
    .map(([y, n]) => [Number(y), Number(n) || 0])
    .filter(([y]) => Number.isFinite(y))
    .sort((a, b) => a[0] - b[0]);
  if (!entries.length) return null;
  const lo = entries[0][0], hi = entries.at(-1)[0];
  const by = Object.fromEntries(entries);
  const rows = [];
  for (let y = lo; y <= hi; y++) rows.push({ year: y, total: by[y] || 0 });

  const W = 760, H = 122, L = 42, R = 8, T = 10, B = 22;
  const top = niceMax(Math.max(...rows.map((r) => r.total), 1));
  const band = (W - L - R) / rows.length;
  const bw = Math.max(4, Math.min(24, band * 0.72));
  const sy = (v) => T + (H - T - B) * (1 - v / top);
  let out = "";
  for (let i = 0; i <= 2; i++) {
    const v = (top / 2) * i, y = sy(v);
    out += `<line class="${i ? "gridline" : "baseline"}" x1="${L}" x2="${W - R}" y1="${y}" y2="${y}"/>`;
    out += `<text x="${L - 6}" y="${y + 4}" text-anchor="end">${num(v)}</text>`;
  }
  const every = rows.length > 24 ? 5 : rows.length > 12 ? 2 : 1;
  const cx = (i) => L + i * band + band / 2;
  const ticks = new Set([0, rows.length - 1]);
  const activeIdx = selectedYear != null ? rows.findIndex((r) => r.year === selectedYear) : -1;
  if (activeIdx >= 0) ticks.add(activeIdx);
  rows.forEach((r, i) => {
    if (r.year % every !== 0) return;
    if ([...ticks].some((j) => Math.abs(cx(i) - cx(j)) < 38)) return;
    ticks.add(i);
  });
  rows.forEach((r, i) => {
    const x = L + i * band + (band - bw) / 2;
    const active = selectedYear === r.year;
    const dim = selectedYear != null && !active;
    if (r.total > 0) {
      const h = Math.max(3, (H - T - B) * (r.total / top));
      const yTop = H - B - h;
      const cls = `year-bar${active ? " selected" : dim ? " dim" : ""}`;
      out += `<path class="${cls}" d="${topRounded(x, yTop, bw, h, 3)}"/>`;
    }
    if (ticks.has(i)) {
      out += `<text class="${active ? "year-tick-on" : ""}" x="${cx(i)}" y="${H - 6}" text-anchor="middle">${r.year}</text>`;
    }
    out += `<rect class="hit year-hit" data-i="${i}" data-year="${r.year}" tabindex="0" role="button" aria-pressed="${active}" aria-label="${r.year}: ${esc(tn(r.total, "{n} mensagem", "{n} mensagens"))}" x="${L + i * band}" y="${T}" width="${band}" height="${H - T - B}"/>`;
  });
  return {
    svg: raw(`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(t("Mensagens por ano de {from} a {to}; clique num ano para filtrar", { from: lo, to: hi }))}">${out}</svg>`),
    rows,
  };
}

/** Attach hover tooltip and click/keyboard filtering to a chart drawn by `circleYearsChart`. */
export function attachCircleYearsChart(wrap, rows, onSelect) {
  const tip = document.createElement("div");
  tip.className = "tooltip";
  document.body.append(tip);
  wrap.addEventListener("mousemove", (e) => {
    const hit = e.target.closest(".year-hit");
    if (!hit) { tip.style.display = "none"; return; }
    const r = rows[Number(hit.dataset.i)];
    if (!r) return;
    tip.innerHTML = `<strong>${r.year}</strong><div>${esc(tn(r.total, "{n} mensagem", "{n} mensagens"))}</div><div class="muted small">${esc(t("clique para filtrar"))}</div>`;
    tip.style.display = "block";
    const x = Math.min(window.innerWidth - tip.offsetWidth - 12, e.clientX + 14);
    tip.style.left = `${Math.max(8, x)}px`;
    tip.style.top = `${e.clientY + 14}px`;
  });
  wrap.addEventListener("mouseleave", () => { tip.style.display = "none"; });
  wrap.addEventListener("click", (e) => {
    const hit = e.target.closest(".year-hit");
    if (!hit) return;
    tip.style.display = "none";
    onSelect(Number(hit.dataset.year));
  });
  wrap.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const hit = e.target.closest(".year-hit");
    if (!hit) return;
    e.preventDefault();
    tip.style.display = "none";
    onSelect(Number(hit.dataset.year));
  });
  return () => tip.remove();
}

// ---------------------------------------------------------------- Rewind (#/rewind)
// These charts are drawn one unit per pixel, at the width the page measured: stretched by
// `width: 100%` on a phone, an 11 px label would shrink to half its size.

/** A round axis top, close above `v`, whose half is a whole number: the middle label is exact. */
function evenMax(v) {
  if (v <= 4) return 4;
  const p = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 1.2, 1.6, 2, 3, 4, 5, 6, 8, 10]) {
    const top = Math.round(m * p * 10) / 10;
    if (top >= v && top % 2 === 0) return top;
  }
  return 10 * p;
}

/** A tooltip that goes where it is told and stays inside the window. */
function floatingTip() {
  const tip = document.createElement("div");
  tip.className = "tooltip";
  document.body.append(tip);
  return {
    show(markup, x, y) {
      tip.innerHTML = markup;
      tip.style.display = "block";
      tip.style.left = `${Math.max(8, Math.min(window.innerWidth - tip.offsetWidth - 12, x + 14))}px`;
      const below = y + 14;
      tip.style.top = `${below + tip.offsetHeight > window.innerHeight - 8 ? Math.max(8, y - tip.offsetHeight - 10) : below}px`;
    },
    hide() { tip.style.display = "none"; },
    remove() { tip.remove(); },
  };
}

/** One bar per year: people talked with, the part new that year on top. Drawn one unit per pixel.
 *  The strip is one stop for the Tab key: the bar of `stop` (a year), else the selected year,
 *  else the newest; the arrow keys move along the bars (`attachLifeStrip`). */
export function lifeStrip(years, { width = 760, selected = null, stop = null } = {}) {
  if (!years?.length) return null;
  const rows = years.map((y) => ({
    year: y.year, people: y.people || 0, fresh: y.new || 0, back: y.back || 0, messages: (y.n_in || 0) + (y.n_out || 0),
  }));
  const W = Math.max(200, Math.round(width));
  const H = W < 520 ? 110 : 132;
  const top = evenMax(Math.max(...rows.map((r) => r.people), 1));
  const axis = [0, top / 2, top].map((v) => num(v));
  const L = Math.max(34, 12 + Math.ceil(6.4 * Math.max(...axis.map((s) => s.length))));   // long numbers get their room
  const R = 8, T = 10, B = 22;
  const plot = H - T - B;
  const band = (W - L - R) / rows.length;
  const bw = Math.max(2, Math.min(24, band * 0.72));
  const f = (v) => v.toFixed(1);
  let out = "";
  axis.forEach((text, i) => {
    const y = T + plot * (1 - i / 2);
    out += `<line class="${i ? "gridline" : "baseline"}" x1="${L}" x2="${W - R}" y1="${y}" y2="${y}"/>`;
    out += `<text x="${L - 6}" y="${y + 4}" text-anchor="end">${esc(text)}</text>`;
  });
  const cx = (i) => L + i * band + band / 2;
  const on = selected == null ? -1 : rows.findIndex((r) => r.year === selected);
  const held = stop == null ? -1 : rows.findIndex((r) => r.year === stop);
  const tabStop = held >= 0 ? held : on >= 0 ? on : rows.length - 1;
  const ticks = new Set([0, rows.length - 1]);
  if (on >= 0) {   // the selected year always shows its label: an end label that would touch it gives way
    for (const j of [...ticks]) if (j !== on && Math.abs(cx(j) - cx(on)) < 34) ticks.delete(j);
    ticks.add(on);
  }
  const every = rows.length > 24 ? 5 : rows.length > 12 ? 2 : 1;
  rows.forEach((r, i) => {
    if (r.year % every !== 0) return;
    if ([...ticks].some((j) => Math.abs(cx(i) - cx(j)) < 34)) return;
    ticks.add(i);
  });
  let hits = "";
  rows.forEach((r, i) => {
    const x = L + i * band + (band - bw) / 2;
    const active = i === on;
    if (active) out += `<rect class="life-band" x="${f(L + i * band)}" y="${T - 4}" width="${f(band)}" height="${plot + 6}" rx="4"/>`;
    if (r.people > 0) {
      const all = Math.max(2, plot * (r.people / top));
      const fresh = r.fresh > 0 ? Math.min(all, Math.max(2, all * (r.fresh / r.people))) : 0;
      const known = all - fresh;
      const base = H - B;
      if (known > 0.05) {
        out += fresh
          ? `<rect class="life-known" x="${f(x)}" y="${f(base - known)}" width="${f(bw)}" height="${f(known)}"/>`
          : `<path class="life-known" d="${topRounded(x, base - known, bw, known, 3)}"/>`;
      }
      if (fresh) out += `<path class="life-new" d="${topRounded(x, base - all, bw, fresh, 3)}"/>`;
    }
    if (ticks.has(i)) {
      out += `<text class="${active ? "year-tick-on" : ""}" x="${f(cx(i))}" y="${H - 6}" text-anchor="middle">${r.year}</text>`;
    }
    hits += `<rect class="hit year-hit" data-i="${i}" data-year="${r.year}" tabindex="${i === tabStop ? 0 : -1}" role="button" aria-pressed="${active}" aria-label="${r.year}: ${esc(tn(r.people, "{n} pessoa", "{n} pessoas"))}" x="${f(L + i * band)}" y="${T - 4}" width="${f(band)}" height="${plot + 6}"/>`;
  });
  const what = t("Pessoas com quem você conversou em cada ano, de {from} a {to}", { from: rows[0].year, to: rows.at(-1).year });
  const legend = html`<div class="legend"><span><i class="k-life-known"></i>${t("já conhecidas")}</span><span><i class="k-life-new"></i>${t("novas no ano")}</span></div>`;
  return {
    svg: raw(`<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="group" aria-label="${esc(what)}">${out}${hits}</svg>`),
    legend,
    rows,
  };
}

/** Tooltip, click and keyboard for a strip drawn by `lifeStrip`: Enter or Space opens the year,
 *  the arrows move the focus, and the strip's one Tab stop, to the year beside. Returns what
 *  undoes it all. */
export function attachLifeStrip(wrap, rows, onSelect) {
  const tip = floatingTip();
  const ac = new AbortController();
  const opts = { signal: ac.signal };
  const markup = (r) => `<strong>${r.year}</strong><div>${esc(tn(r.people, "{n} pessoa", "{n} pessoas"))}</div>`
    + (r.fresh ? `<div>${esc(tn(r.fresh, "{n} nova", "{n} novas"))}</div>` : "")
    + (r.back ? `<div>${esc(tn(r.back, "{n} de volta", "{n} de volta"))}</div>` : "")
    + `<div class="muted">${esc(tn(r.messages, "{n} mensagem", "{n} mensagens"))}</div>`;
  wrap.addEventListener("mousemove", (e) => {
    const r = rows[Number(e.target.closest(".year-hit")?.dataset.i)];
    if (r) tip.show(markup(r), e.clientX, e.clientY);
    else tip.hide();
  }, opts);
  wrap.addEventListener("mouseleave", () => tip.hide(), opts);
  // Reached with the keyboard: the same numbers, under the bar.
  wrap.addEventListener("focusin", (e) => {
    const hit = e.target.closest(".year-hit");
    const r = rows[Number(hit?.dataset.i)];
    if (!r || !hit.matches(":focus-visible")) return;
    const box = hit.getBoundingClientRect();
    tip.show(markup(r), box.left + box.width / 2, box.bottom - 8);
  }, opts);
  wrap.addEventListener("focusout", () => tip.hide(), opts);
  wrap.addEventListener("click", (e) => {
    const hit = e.target.closest(".year-hit");
    if (!hit) return;
    tip.hide();
    onSelect(Number(hit.dataset.year));
  }, opts);
  wrap.addEventListener("keydown", (e) => {
    const hit = e.target.closest(".year-hit");
    if (!hit) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      tip.hide();
      onSelect(Number(hit.dataset.year));
    } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      const next = wrap.querySelector(`.year-hit[data-i="${Number(hit.dataset.i) + (e.key === "ArrowLeft" ? -1 : 1)}"]`);
      if (!next) return;
      e.preventDefault();
      hit.setAttribute("tabindex", "-1");   // Shift+Tab and Tab come back to the bar the reader left
      next.setAttribute("tabindex", "0");
      next.focus();
    }
  }, opts);
  return () => { ac.abort(); tip.remove(); };
}

/** One person's years as cells on the shared span; no text inside, so it stretches safely. */
export function eraLane(lane, { from, to, max, selected = null }) {
  let out = "";
  if (selected != null && selected >= from && selected <= to) {
    out += `<rect class="era-sel" x="${(selected - from) * 10}" y="0" width="10" height="26"/>`;
  }
  for (const y of lane.years || []) {
    if (!(y.days > 0) || y.year < from || y.year > to) continue;
    const h = 3 + 21 * Math.sqrt(Math.min(1, y.days / Math.max(1, max)));
    const x = (y.year - from) * 10;
    const data = `data-year="${y.year}" data-days="${y.days}" data-rank="${y.rank || ""}"`;
    out += `<rect class="era-cell${y.rank ? " top" : ""}${y.rank === 1 ? " first" : ""}" ${data} x="${x + 1}" y="${(26 - h).toFixed(1)}" width="8" height="${h.toFixed(1)}"/>`;
    out += `<rect class="era-hit" ${data} x="${x}" y="0" width="10" height="26"/>`;   // the whole column answers, however short the cell
  }
  const what = t("{name}: dias com contato por ano, de {from} a {to}", { name: lane.name || lane.hint || t("(sem nome)"), from, to });
  return raw(`<svg viewBox="0 0 ${(to - from + 1) * 10} 26" preserveAspectRatio="none" role="img" aria-label="${esc(what)}">${out}</svg>`);
}

/** One tooltip for every lane drawn by `eraLane` inside `wrap`, and a click that opens the year. */
export function attachEraLanes(wrap, onSelect) {
  const tip = floatingTip();
  const ac = new AbortController();
  const opts = { signal: ac.signal };
  wrap.addEventListener("mousemove", (e) => {
    const cell = e.target.closest("svg [data-year]");
    if (!cell) { tip.hide(); return; }
    const days = Number(cell.dataset.days);
    tip.show(`<strong>${esc(cell.dataset.year)}</strong><div>${esc(tn(days, "{n} dia com contato", "{n} dias com contato"))}</div>`
      + (cell.dataset.rank === "1" ? `<div class="muted">${esc(t("a pessoa mais presente do ano"))}</div>` : ""), e.clientX, e.clientY);
  }, opts);
  wrap.addEventListener("mouseleave", () => tip.hide(), opts);
  wrap.addEventListener("click", (e) => {
    const cell = e.target.closest("svg [data-year]");
    if (!cell) return;
    tip.hide();
    onSelect(Number(cell.dataset.year));
  }, opts);
  return () => { ac.abort(); tip.remove(); };
}

/** The year day by day: 12 month rows, 31 day columns, shade = people in contact that day.
 *  `until` (an ISO day): the days after it have not happened yet and are left blank. */
export function yearGrid(days, { width = 760, year, busiest = null, monthHref = null, until = null } = {}) {
  if (!year || !days?.length) return null;
  const by = new Map(days.map(([md, people, n]) => [md, { people: people || 0, n: n || 0 }]));
  const max = Math.max(...[...by.values()].map((d) => d.people), 0);
  const LABEL = 34, T = 16;
  const room = Math.floor((width - LABEL) / 31);   // what one day may take, its gap included
  const gap = room < 8 ? 1 : 2;                     // a phone: the days stand closer, nothing is scaled down
  const cell = Math.max(6, Math.min(16, room - gap));
  const pitch = cell + gap;
  const rowH = Math.max(cell, 11);   // a month label is 11 px tall: the rows never get tighter than that
  const rowPitch = rowH + gap;
  const W = LABEL + 31 * pitch - gap, H = T + 12 * rowPitch - gap;
  const two = (v) => String(v).padStart(2, "0");
  const leap = new Date(Date.UTC(year, 1, 29)).getUTCMonth() === 1;
  const lengths = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  const top = String(busiest || "").slice(-5);
  const cells = [];
  let out = "";
  let outlined = "";
  for (const d of pitch >= 12 ? [1, 5, 10, 15, 20, 25, 30] : [1, 10, 20, 30]) {
    out += `<text class="yg-day" x="${LABEL + (d - 1) * pitch + cell / 2}" y="${T - 6}" text-anchor="middle">${d}</text>`;
  }
  lengths.forEach((length, k) => {
    const m = k + 1;
    const y = T + k * rowPitch;
    const label = `<text class="yg-month" x="0" y="${y + rowH / 2 + 4}">${esc(monthShort(m))}</text>`;
    const href = monthHref ? monthHref(m) : "";
    out += href ? `<a href="${esc(href)}" aria-label="${esc(monthYear(`${year}-${two(m)}`))}">${label}</a>` : label;
    for (let d = 1; d <= length; d++) {
      const md = `${two(m)}-${two(d)}`;
      const iso = `${year}-${md}`;
      const at = `x="${LABEL + (d - 1) * pitch}" y="${y}" width="${cell}" height="${rowH}" rx="2"`;
      if (until && iso > until) {
        out += `<rect class="yg-later" ${at}/>`;
        continue;
      }
      const hit = by.get(md);
      const level = hit && max ? Math.ceil((4 * hit.people) / max) : 0;
      cells.push({ day: iso, people: hit?.people || 0, n: hit?.n || 0 });
      const rect = `<rect class="yg-cell yg-${level}${md === top ? " yg-busiest" : ""}" data-i="${cells.length - 1}" ${at}/>`;
      if (md === top) outlined += rect;   // drawn last, so no neighbour covers its outline
      else out += rect;
    }
  });
  const swatches = [];
  for (let level = 1, lo = 1; level <= 4; level++) {
    const hi = Math.floor((max * level) / 4);
    if (hi < lo) continue;
    swatches.push([level, lo === hi ? num(lo) : `${num(lo)}–${num(hi)}`]);
    lo = hi + 1;
  }
  const legend = html`<div class="legend year-grid-legend"><span>${t("pessoas por dia")}</span><span><i class="yg-0"></i>${t("nenhum contato")}</span>${swatches.map(([level, range]) => html`<span><i class="yg-${level}"></i>${range}</span>`)}</div>`;
  const what = t("Pessoas em contato em cada dia de {year}", { year });
  return {
    svg: raw(`<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="group" aria-label="${esc(what)}">${out}${outlined}</svg>`),
    legend,
    cells,
  };
}

/** Tooltip for a grid drawn by `yearGrid`: the date, the people and the messages of that day. */
export function attachYearGrid(wrap, cells) {
  const tip = floatingTip();
  const ac = new AbortController();
  const opts = { signal: ac.signal };
  wrap.addEventListener("mousemove", (e) => {
    const c = cells[Number(e.target.closest(".yg-cell")?.dataset.i)];
    if (!c) { tip.hide(); return; }
    const body = c.people
      ? `<div>${esc(tn(c.people, "{n} pessoa", "{n} pessoas"))}</div><div class="muted">${esc(tn(c.n, "{n} mensagem", "{n} mensagens"))}</div>`
      : `<span class="muted">${esc(t("nenhum contato"))}</span>`;
    tip.show(`<strong>${esc(date(c.day))}</strong>${body}`, e.clientX, e.clientY);
  }, opts);
  wrap.addEventListener("mouseleave", () => tip.hide(), opts);
  return () => { ac.abort(); tip.remove(); };
}
