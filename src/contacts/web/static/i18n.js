// The interface language in the page (docs/I18N.md): translated text, plurals, safe markup
// and formats, the same rules as contacts/i18n.py.
//
// The Portuguese text is the key (gettext style): t("Pessoas"), t("Gravado: {label}", { label }).
// Portuguese is the identity; another language's catalog comes from GET /api/i18n (static
// texts, no data), flat: {"Pessoas": "People", "pessoa|pessoas": {"one": "person", "other":
// "people"}, "círculo\u0004presentes": "present"}. A msgid is always a string literal at the
// call (t, tx, tn, tHtml, N_, NX_), so tests/test_i18n.py finds them all; never a template
// literal. Nothing is translated when a module loads: tables keep msgids (N_) and translate
// when shown, so setLocale() switches the whole page at once, without a reload.
//
// This module imports nothing; lib.js re-exports all of it.

const CTX = "\u0004";
const TAGS = { pt: "pt-BR", en: "en", it: "it", es: "es" };
const STORE = "contatos.lang";

let lang = "pt";
let tag = "pt-BR";
let catalog = {};
let decided = false;   // a language was chosen (the page asks the server in it from then on)

/** The interface language now ("pt", "en", ...) and its locale tag ("pt-BR", "en"). */
export const currentLang = () => lang;
export const currentTag = () => tag;
/** Whether the page already chose its language (api requests then say it: X-Contatos-Lang). */
export const langDecided = () => decided;

/** Marks a msgid kept in a table: translated where it is shown. */
export const N_ = (msgid) => msgid;
/** Marks a msgid with a context kept in a table: N_ for a short ambiguous word. */
export const NX_ = (context, msgid) => `${context}${CTX}${msgid}`;

const bare = (key) => key.slice(key.lastIndexOf(CTX) + 1);

// Plain parameters keep returning a plain string; a Raw parameter (made by html`` or tHtml)
// escapes the surrounding text and any plain sibling parameters and returns Raw markup.
function fill(text, params) {
  if (!params) return text;
  if (Object.values(params).some(isRaw)) {
    return raw(esc(text).replace(/\{(\w+)\}/g, (all, name) => {
      const v = params[name];
      if (v === undefined || v === null) return all;
      return v instanceof Raw ? v.s : esc(v);
    }));
  }
  return text.replace(/\{(\w+)\}/g, (all, name) => (params[name] === undefined || params[name] === null ? all : String(params[name])));
}

/** The text in the current language, with {name} filled from `params`. */
export function t(msgid, params) {
  const hit = lang === "pt" ? null : catalog[msgid];
  return fill(typeof hit === "string" && hit ? hit : bare(String(msgid)), params);
}

/** t() for a short word that means different things ("presentes" as a circle). */
export const tx = (context, msgid, params) => t(`${context}${CTX}${msgid}`, params);

/** The "one" form: n == 1 in Portuguese, English, Italian and Spanish (so "0 pessoas"). */
export const pluralOne = (n) => Number(n) === 1;

/** The singular or plural sentence for `n`; {n} is the number, formatted. */
export function tn(n, one, other, params) {
  const form = pluralOne(n) ? "one" : "other";
  const hit = lang === "pt" ? null : catalog[`${one}|${other}`];
  const text = (hit && typeof hit === "object" && hit[form]) || (form === "one" ? one : other);
  return fill(text, { n: num(n), ...(params || {}) });
}

// ---------------------------------------------------------------- safe markup

class Raw {
  constructor(s) { this.s = s; }
  toString() { return this.s; }
}
/** Markup already safe (made by html`` or tHtml): never escaped again. */
export const raw = (s) => new Raw(String(s));
export const isRaw = (v) => v instanceof Raw;

export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

/** The tags a translation may carry, the same ones as its msgid (a test checks it). */
const MARKUP = /<(\/?)(b|i|strong|code)>|<br\s*\/?>/g;

/** t() for a sentence with a little markup: only <b> <i> <strong> <code> <br> are kept, any
 *  other text is escaped, and so are the params (unless made by html`` or tHtml). */
export function tHtml(msgid, params) {
  const hit = lang === "pt" ? null : catalog[msgid];
  const text = typeof hit === "string" && hit ? hit : bare(String(msgid));
  let out = "";
  let at = 0;
  for (const m of text.matchAll(MARKUP)) {
    out += esc(text.slice(at, m.index)) + (m[2] ? `<${m[1]}${m[2]}>` : "<br>");
    at = m.index + m[0].length;
  }
  out += esc(text.slice(at));
  return raw(out.replace(/\{(\w+)\}/g, (all, name) => {
    const v = params?.[name];
    if (v === undefined || v === null) return all;
    return v instanceof Raw ? v.s : esc(v);
  }));
}

// ---------------------------------------------------------------- messages from the server

/** The text of a message the server sent as {k, a} (a plain string is already text). */
export function renderMsg(m) {
  if (m === null || m === undefined) return "";
  if (typeof m !== "object" || !("k" in m)) return String(m);
  const args = {};
  for (const [k, v] of Object.entries(m.a || {})) args[k] = v && typeof v === "object" && "k" in v ? renderMsg(v) : v;
  if (Array.isArray(m.k) && m.k.length === 2) {
    const { n = 0, ...rest } = args;
    return tn(n, m.k[0], m.k[1], rest);
  }
  return t(String(m.k), args);
}

// ---------------------------------------------------------------- formats

let nf, compactNf, pctNf, dateNf, monthNf, dayMonthNf, monthShortNf, listNf, names, decimal;

function buildFormats() {
  nf = new Intl.NumberFormat(tag);
  compactNf = new Intl.NumberFormat(tag, { notation: "compact", maximumFractionDigits: 1 });
  pctNf = new Intl.NumberFormat(tag, { style: "percent", maximumFractionDigits: 0 });
  dateNf = new Intl.DateTimeFormat(tag, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  monthNf = new Intl.DateTimeFormat(tag, { month: "short", year: "numeric", timeZone: "UTC" });
  dayMonthNf = new Intl.DateTimeFormat(tag, { day: "numeric", month: "long", timeZone: "UTC" });
  monthShortNf = new Intl.DateTimeFormat(tag, { month: "short", timeZone: "UTC" });
  decimal = new Intl.NumberFormat(tag).formatToParts(1.5).find((p) => p.type === "decimal")?.value || ".";
  try { names = new Intl.DisplayNames([tag], { type: "language" }); } catch { names = null; }
}
buildFormats();

// Portuguese keeps the page's own short forms ("3 mar 2015", "mar 2015"): Intl says "3 de mar. de 2015".
const MONTHS_PT = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];

/** 1234 -> "1.234" (pt), "1,234" (en); null -> "–". */
export const num = (n) => (n == null ? "–" : nf.format(Math.round(n)));
export const compact = (n) => (n == null ? "–" : compactNf.format(n));
/** 0.42 -> "42%". */
export const pct = (p) => (p == null ? "–" : lang === "pt" ? `${Math.round(p * 100)}%` : pctNf.format(Math.round(p * 100) / 100));
/** A score 0-100: whole from 10 up, one decimal below ("4,5" in Portuguese). */
export const score = (v) => (v == null ? "–" : v >= 10 ? Math.round(v).toString() : v.toFixed(1).replace(".", decimal));

const utc = (y, m, d) => new Date(Date.UTC(Number(y), Number(m) - 1, Number(d || 1)));

/** An ISO day as "3 mar 2015" (pt), "Mar 3, 2015" (en); a month alone, a year alone. */
export function date(iso) {
  if (!iso) return "–";
  const [y, m, d] = String(iso).slice(0, 10).split("-");
  if (!m) return y;
  if (!d) return monthYear(`${y}-${m}`);
  return lang === "pt" ? `${Number(d)} ${MONTHS_PT[Number(m) - 1]} ${y}` : dateNf.format(utc(y, m, d));
}

/** "2015-03" as "mar 2015" (pt), "Mar 2015" (en). */
export function monthYear(iso) {
  if (!iso) return "–";
  const [y, m] = String(iso).split("-");
  if (!m) return y;
  return lang === "pt" ? `${MONTHS_PT[Number(m) - 1]} ${y}` : monthNf.format(utc(y, m, 1));
}

// A day without its year is read in a leap year, so 29 February is a date too.
const LEAP_YEAR = 2000;

/** A day without its year: "03-09" (or a whole ISO day) as "9 de março" (pt), "March 9" (en). */
export function dayMonth(iso) {
  if (!iso) return "–";
  const [m, d] = String(iso).slice(0, 10).split("-").slice(-2);
  return dayMonthNf.format(utc(LEAP_YEAR, m, d));
}

/** A month by its number, 1 to 12: "mar" (pt), "Mar" (en). */
export const monthShort = (m) => (lang === "pt" ? MONTHS_PT[Number(m) - 1] : monthShortNf.format(utc(LEAP_YEAR, m, 1)));

/** "há 3 anos", "há 2 meses", "esta semana" — from an ISO day. */
export function ago(iso) {
  if (!iso) return "–";
  const days = Math.floor((Date.now() - new Date(String(iso).slice(0, 10) + "T12:00:00Z").getTime()) / 86400000);
  if (days < 7) return t("esta semana");
  if (days < 30) return tn(Math.floor(days / 7), "há {n} sem.", "há {n} sem.");
  if (days < 365) return tn(Math.floor(days / 30), "há {n} mês", "há {n} meses");
  return tn(Math.floor(days / 365), "há {n} ano", "há {n} anos");
}

/** "pt" -> "português", "en-US" -> "inglês americano" (in the interface language). */
export function languageName(code) {
  const c = String(code ?? "").trim();
  if (!c) return "";
  try { return names?.of(c) || c; } catch { return c; }
}

/** ["a", "b", "c"] -> "a, b e c" (pt), "a, b and c" (en); `or`: "a, b ou c". */
export function join(items, { or = false } = {}) {
  const list = (items || []).filter((x) => x !== null && x !== undefined && x !== "").map(String);
  if (list.length < 2) return list[0] || "";
  const a = list.slice(0, -1).join(", "), b = list.at(-1);
  return or ? t("{a} ou {b}", { a, b }) : t("{a} e {b}", { a, b });
}

// ---------------------------------------------------------------- switching

/** The language this browser chose last (kept for the page without its key). */
export function storedLang() {
  try { return localStorage.getItem(STORE) || ""; } catch { return ""; }
}

/**
 * Speak `wanted` ("en", "pt-BR", or a list like navigator.languages joined by commas): fetch
 * its catalog (the server picks among the languages it offers), rebuild the formats, set
 * <html lang>, remember the choice in this browser and tell the page ("locale" event).
 * Returns the language now in use; a catalog that does not come keeps the current one.
 */
export async function setLocale(wanted, { remember = true } = {}) {
  let next = "pt";
  let entries = {};
  const asked = String(wanted || "pt");
  if (!/^pt\b/i.test(asked)) {
    try {
      const res = await fetch(`/api/i18n?lang=${encodeURIComponent(asked)}`, { headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error(String(res.status));
      const body = await res.json();
      next = body.lang || "pt";
      entries = body.catalog || {};
    } catch {
      return lang;   // the server did not answer: keep speaking as before
    }
  }
  lang = next;
  tag = TAGS[next] || next;
  catalog = entries;
  decided = true;
  buildFormats();
  document.documentElement.lang = tag;
  if (remember) {
    try { localStorage.setItem(STORE, lang); } catch { /* storage off: chosen for this visit only */ }
  }
  window.dispatchEvent(new CustomEvent("locale", { detail: { lang } }));
  return lang;
}
