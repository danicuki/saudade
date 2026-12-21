// Small inline-SVG charts. Colors come from CSS classes (light and dark themes),
// never from attributes, so the stylesheet stays the single place for them.
import { CHANNEL_LABEL, esc, html, N_, num, raw, score, t, tn } from "./lib.js";

// Stack order = palette order, so every pair of neighbours stays distinguishable.
export const CHANNEL_ORDER = ["email", "whatsapp", "signal", "telegram", "linkedin", "facebook", "twitter", "icq", "calls"];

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
export const CURVE_HELP = N_("A mesma conta do “hoje”, no fim de cada ano: todo o contato até ali, cada dia valendo metade a cada 2 anos. O último ponto é o “hoje”. O auge conta só os 2 anos com mais contato, por isso a linha pode passar dele.");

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
