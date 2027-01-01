// Shared helpers: safe HTML templates, the API client, formatting, icons and labels.
// Everything here is local: no request ever leaves 127.0.0.1.
// Text the owner reads goes through t() / tn() (i18n.js, re-exported here): whole sentences,
// with {params}; tables of labels keep msgids and translate when read.
import {
  currentLang, date, esc, isRaw, langDecided, N_, num, NX_, pct, raw, renderMsg, t, tHtml, tn,
} from "./i18n.js";
import { link, linkQuery } from "./links.js";

export {
  ago, compact, currentLang, currentTag, date, dayMonth, esc, join, languageName, monthShort, monthYear, N_, num, NX_, pct,
  raw, renderMsg, score, setLocale, storedLang, t, tHtml, tn, tx,
} from "./i18n.js";
export { link };

export const BRAND = "Saudade";
export const pageTitle = (name = "") => (name ? `${name} · ${BRAND}` : BRAND);

// ---------------------------------------------------------------- HTML

function render(v) {
  if (isRaw(v)) return v.toString();
  if (Array.isArray(v)) return v.map(render).join("");
  if (v === null || v === undefined || v === false) return "";
  return esc(v);
}

/** Tagged template: interpolated values are escaped unless wrapped in raw() or produced by html``. */
export function html(strings, ...values) {
  let out = strings[0];
  values.forEach((v, i) => { out += render(v) + strings[i + 1]; });
  return raw(out);
}

export function mount(el, content) {
  el.innerHTML = render(content);
  return el;
}

/** Draw `content` in `box` again under someone who is using it: the same control (by id, or by
 *  its data-* marks) has the focus again, and a text being typed stays with its cursor. */
export function remount(box, content) {
  const held = box.contains(document.activeElement) && document.activeElement !== box ? document.activeElement : null;
  const marks = held ? Object.entries(held.dataset) : [];
  const same = held?.id ? `#${CSS.escape(held.id)}` : marks.map(([k, v]) =>
    `[data-${k.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}="${CSS.escape(v)}"]`).join("");
  const field = held?.matches("input[type=text], input[type=search]");
  const typed = field && held.value !== held.defaultValue ? held.value : null;   // not read by the page yet
  const caret = field ? [held.selectionStart, held.selectionEnd] : null;
  mount(box, content);
  const now = same && $(same, box);
  if (!now) return box;
  if (typed != null) now.value = typed;
  now.focus({ preventScroll: true });
  if (caret) now.setSelectionRange(...caret);
  return box;
}

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// ---------------------------------------------------------------- API

/** A request the server refused: `message` to show, `code` to act on ("unknown_route", "busy"...). */
export class ApiError extends Error {
  constructor(status, message, code = "", data = null) {
    super(message);
    this.status = status;
    this.code = code;
    this.data = data;
  }
}

async function request(method, path, body, signal = null, lang = true) {
  const init = { method, headers: { Accept: "application/json" } };
  // The server answers in the page's language (once the page chose it: not while it boots).
  if (lang && langDecided()) init.headers["X-Contatos-Lang"] = currentLang();
  if (signal) init.signal = signal;
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const res = await fetch(path, init);  // same origin: the key's HttpOnly cookie goes along
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.status === 401) window.dispatchEvent(new Event("needkey"));
  if (!res.ok) throw new ApiError(res.status, (data && data.error) || t("erro {status}", { status: res.status }), (data && data.code) || "", data);
  return data;
}

/** `opts.lang === false`: let the server pick the language (the preference), as at the start. */
export const api = {
  get: (path, params, opts = {}) => {
    const q = params ? new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString() : "";
    return request("GET", q ? `${path}?${q}` : path, undefined, opts.signal || null, opts.lang !== false);
  },
  post: (path, body = {}, opts = {}) => request("POST", path, body, opts.signal || null, opts.lang !== false),
};

/** For what is asked again at each click or keystroke (a list, a search): answers can arrive out
 *  of order, and only the last question asked may draw. `ask(answer)` gives the answer, or null
 *  when it no longer matters: something newer was asked meanwhile, or the screen `el` was left.
 *  A failure that no longer matters is dropped the same way; the one still wanted is thrown. */
export function latestOnly(el) {
  let asked = 0;
  return async (answer) => {
    const mine = ++asked;
    const wanted = () => mine === asked && el.isConnected;
    try {
      const got = await answer;
      return wanted() ? got : null;
    } catch (err) {
      if (wanted()) throw err;
      return null;
    }
  };
}

/** The key pressed for the screen itself, in lower case ("S" with Shift or Caps Lock is "s"), or
 *  "" when it is not the screen's: typed in a field, held down, part of a shortcut of the browser,
 *  or pressed while a dialog (the comment form) is open over the screen. */
export function screenKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || $("dialog[open]")) return "";
  if (e.target instanceof Element && e.target.closest("input, textarea, select, [contenteditable]")) return "";
  return e.key.toLowerCase();
}

const activePolls = new Map();

/** Poll a background job until it ends; onTick(job) on every answer.
 *  At most one network loop runs per job id; passing `{ signal }` cancels that subscriber
 *  cleanly (resolving to null) and stops the loop as soon as no subscriber remains. So does an
 *  onTick that returns false: nobody is looking at it any more. */
export function waitJob(id, onTick, everyOrOpts = 1500, maybeOpts = {}) {
  const opts = (typeof everyOrOpts === "object" && everyOrOpts !== null) ? everyOrOpts : (maybeOpts || {});
  const every = Math.max(100, Number(typeof everyOrOpts === "number" ? everyOrOpts : (opts.every ?? 1500)) || 1500);
  const signal = opts.signal || null;
  if (signal?.aborted) return Promise.resolve(null);

  return new Promise((resolve, reject) => {
    let poll = activePolls.get(id);
    if (!poll) {
      poll = { subscribers: new Set(), timer: null, abortFetch: null, latest: null, stopped: false };
      activePolls.set(id, poll);
    }

    const sub = { onTick, resolve, reject, every, cleanup: () => {}, leave: () => onAbort() };
    const onAbort = () => {
      poll.subscribers.delete(sub);
      sub.cleanup();
      if (!poll.subscribers.size && !poll.stopped) {
        poll.stopped = true;
        if (poll.timer) { clearTimeout(poll.timer); poll.timer = null; }
        poll.abortFetch?.abort();
        poll.abortFetch = null;
        if (activePolls.get(id) === poll) activePolls.delete(id);
      }
      resolve(null);
    };
    if (signal) {
      signal.addEventListener("abort", onAbort, { once: true });
      sub.cleanup = () => signal.removeEventListener("abort", onAbort);
    }
    poll.subscribers.add(sub);

    if (poll.latest && poll.latest.status === "running") {
      try { onTick?.(poll.latest); } catch { /* ignore */ }
    }
    if (poll.started) return;
    poll.started = true;

    const tick = async () => {
      if (poll.stopped || !poll.subscribers.size) return;
      const fetchAc = new AbortController();
      poll.abortFetch = fetchAc;
      try {
        const job = await request("GET", `/api/jobs/${id}`, undefined, fetchAc.signal);
        poll.abortFetch = null;
        if (poll.stopped || !poll.subscribers.size) return;
        poll.latest = job;
        for (const s of [...poll.subscribers]) {
          try { if (s.onTick?.(job) === false) s.leave(); } catch { /* ignore */ }
        }
        if (job.status !== "running") {
          poll.stopped = true;
          if (activePolls.get(id) === poll) activePolls.delete(id);
          const done = [...poll.subscribers];
          poll.subscribers.clear();
          for (const s of done) { s.cleanup(); s.resolve(job); }
          return;
        }
        if (poll.stopped || !poll.subscribers.size) return;
        const delay = Math.min(...[...poll.subscribers].map((s) => s.every));
        poll.timer = setTimeout(() => { poll.timer = null; tick(); }, delay);
      } catch (err) {
        poll.abortFetch = null;
        if (poll.stopped || fetchAc.signal.aborted || !poll.subscribers.size) return;
        poll.stopped = true;
        if (activePolls.get(id) === poll) activePolls.delete(id);
        const failed = [...poll.subscribers];
        poll.subscribers.clear();
        for (const s of failed) { s.cleanup(); s.reject(err); }
      }
    };
    tick();
  });
}

/** The background job running now (one at a time on the server), or null. */
export async function runningJob() {
  try {
    return (await api.get("/api/jobs/current"))?.job || null;
  } catch {
    return null;   // an older server without the route: nothing to pick up
  }
}

// ---------------------------------------------------------------- formatting
// num, compact, pct, score, date, dayMonth, monthShort, monthYear, ago and languageName follow the interface language
// (i18n.js); in Portuguese they write what they always wrote.

export function timestamp(ts) {
  if (!ts) return "–";
  return date(new Date(ts * 1000).toISOString());
}
export function initials(name) {
  const parts = String(name || "?").replace(/[^\p{L}\s]/gu, " ").split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] || "?") + (parts.length > 1 ? parts.at(-1)[0] : "")).toUpperCase();
}
/** "3 pessoas": the number and the word (one and many are msgids: "pessoa", "pessoas"). A
 *  sentence with a count is better written whole: tn(n, "{n} pessoa ...", "{n} pessoas ..."). */
export const plural = (n, one, many) => `${num(n)} ${tn(n, one, many)}`;

/** Duration in seconds as "0:42" or "1:05:02"; "" when unknown. */
export function formatVoiceDuration(seconds) {
  if (seconds == null || typeof seconds === "boolean") return "";
  const total = Math.round(Number(seconds));
  if (!Number.isFinite(total) || total < 0) return "";
  const hrs = Math.floor(total / 3600);
  const mins = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

/** Preview label for a voice message in conversation lists and dossiers ("mensagem de voz · 0:42"). */
export function voiceSampleLabel(seconds) {
  const duration = formatVoiceDuration(seconds);
  return duration ? t("mensagem de voz · {duration}", { duration }) : t("mensagem de voz");
}

// ---------------------------------------------------------------- vocabulary

/** A table of labels kept as msgids (N_) and translated when read, so a language switch shows
 *  at once: ROLE_LABEL.familia is "família" or "family", whichever the page speaks now. */
export function vocab(table) {
  return new Proxy(table, {
    get(target, key, receiver) {
      const v = Reflect.get(target, key, receiver);
      return typeof v === "string" ? t(v) : v;
    },
  });
}

// The server's names (tags.ROLE_LABEL) replace these at start (app.js), so every screen says the same.
/** The name of each screen, by its code (the code is what a comment keeps). */
export const SCREEN_LABEL = vocab({
  home: N_("Início"), news: N_("Novidades"), people: N_("Pessoas"), person: N_("Dossiê"), messages: N_("Mensagens"), map: N_("Mapa"),
  places: N_("Lugares"), rewind: N_("Retrospectiva"), circles: N_("Círculos"),
  list: N_("Listas"), ties: N_("Laços"), orgs: N_("Empresas"), review: N_("Revisar"), share: N_("Divulgar"),
  sources: N_("Fontes"), welcome: N_("Trazer dados"), ask: N_("Perguntar"), settings: N_("Preferências"),
});

export const ROLE_LABEL = vocab({
  familia: N_("família"), amigo: N_("amigo"), romance: N_("relacionamento"), socio: N_("sócio"), equipe: N_("equipe"),
  colega: N_("colega"), academico: N_("acadêmico"), negocios: N_("relação de negócios"), prestador: N_("prestador de serviço"),
  conhecido: N_("conhecido"), nao_pessoa: N_("empresa / não é pessoa"), colega_de_trabalho: N_("colega de trabalho"),
  colega_de_estudo: N_("colega de estudo"), cliente: N_("cliente"), organizacao: N_("organização"),
  conjuge_ou_namoro: N_("relacionamento"), prestador_de_servico: N_("prestador de serviço"),
});
// The page's roles, in its order (web/data.py ROLES): equipe worked for you, colega with you.
export const ROLES = ["familia", "amigo", "romance", "socio", "equipe", "colega", "academico", "negocios", "prestador", "conhecido", "nao_pessoa"];
export const roleKey = (tag) => ({
  conjuge_ou_namoro: "romance", prestador_de_servico: "prestador", organizacao: "nao_pessoa",
  colega_de_trabalho: "colega", cliente: "negocios",
})[tag] || tag;

export const CHANNEL_LABEL = vocab({
  email: N_("E-mail"), gmail: "Gmail", phone: N_("Telefone"), whatsapp: "WhatsApp", signal: "Signal", telegram: "Telegram",
  linkedin: "LinkedIn", facebook: "Facebook", twitter: "Twitter/X", calls: N_("Ligações"), instagram: "Instagram",
  icq: "ICQ",
});
export const CIRCLE_LABEL = vocab({
  proximos: NX_("círculo", "próximos"), presentes: NX_("círculo", "presentes"), passado: NX_("círculo", "passado"),
  distantes: NX_("círculo", "distantes"),
});
export const CIRCLE_HINT = vocab({
  proximos: N_("muito presentes hoje"), presentes: N_("em contato regular"), passado: N_("já foram próximos, hoje não"),
  distantes: N_("contato leve, nunca muito próximo"),
});
// When a role holds (tags.py): "hoje", "passado", "sempre".
export const WHEN_LABEL = vocab({ hoje: NX_("quando", "hoje"), passado: NX_("quando", "passado"), sempre: NX_("quando", "sempre") });

const status = (msgid, icon, cls) => ({ msgid, icon, cls, get label() { return t(this.msgid); } });
export const STATUS = {
  active: status(N_("ativo"), "check", "good"),
  valid: status(N_("válido"), "check", "ok"),
  unknown: status(N_("incerto"), "help", "muted"),
  stale: status(N_("velho"), "alert", "warn"),
  dead: status(N_("morto"), "x", "bad"),
  none: status(N_("sem e-mail"), "minus", "muted"),
};

export const FIELD_LABEL = vocab({
  org: N_("Organização"), title: N_("Cargo"), location: N_("Lugar"), birthday: N_("Aniversário"), language: N_("Idioma"),
  gender: N_("Gênero"), website: N_("Site"), education: N_("Formação"), bio: N_("Sobre"), name: N_("Nome"),
  account: N_("Conta"), photo: N_("Foto"),
});
export const SOURCE_LABEL = vocab({
  linkedin: "LinkedIn", agenda: N_("agenda"), signature: N_("assinatura"), phone: N_("telefone"), model: N_("modelo"),
  facebook: "Facebook", twitter: "Twitter", owner: N_("você"), messages: N_("mensagens"), email: N_("e-mail"),
  whatsapp: "WhatsApp", signal: "Signal", telegram: "Telegram", gmail: "Gmail", domain: N_("domínio"),
  github: "GitHub", website: N_("site"), gravatar: "Gravatar", instagram: "Instagram", icq: "ICQ",
  name: N_("nome"), name_ending: N_("terminação do nome"), greeting: N_("saudação"), kinship: N_("parentesco"),
});

const DOMAINS = {
  role: ROLE_LABEL, channel: CHANNEL_LABEL, circle: CIRCLE_LABEL, circle_hint: CIRCLE_HINT, when: WHEN_LABEL,
  field: FIELD_LABEL, source: SOURCE_LABEL,
};
/** The name of a code the server sent, in the interface language: label("role", "familia");
 *  an unknown code is shown as it is. Domains: role, channel, circle, circle_hint, when, field,
 *  source, status. */
export function label(domain, code) {
  const found = domain === "status" ? STATUS[code]?.label : DOMAINS[domain]?.[code];
  return found ?? String(code ?? "");
}

/** A web address the page may link to (http or https only), or null. */
export function webUrl(value) {
  try {
    const u = new URL(String(value || ""));
    return u.protocol === "http:" || u.protocol === "https:" ? u : null;
  } catch { return null; }
}

// ---------------------------------------------------------------- icons (inline SVG, stroke = currentColor)

const PATHS = {
  home: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
  news: '<path d="M11 3.5c.6 3.6 2 5 5.6 5.6-3.6.6-5 2-5.6 5.6-.6-3.6-2-5-5.6-5.6 3.6-.6 5-2 5.6-5.6Z"/><path d="M18.2 14.5c.3 1.7.9 2.3 2.6 2.6-1.7.3-2.3.9-2.6 2.6-.3-1.7-.9-2.3-2.6-2.6 1.7-.3 2.3-.9 2.6-2.6Z"/>',
  people: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-3.6 3.4-5.5 6.5-5.5s5.7 1.9 6.5 5.5"/><circle cx="17" cy="9" r="2.6"/><path d="M16.5 14.6c2.6.1 4.4 1.8 5 5.4"/>',
  messages: '<path d="M3 5.5A1.5 1.5 0 0 1 4.5 4h11A1.5 1.5 0 0 1 17 5.5v7a1.5 1.5 0 0 1-1.5 1.5H9l-4 3.5V14h-.5A1.5 1.5 0 0 1 3 12.5Z"/><path d="M17 8.5h2.5A1.5 1.5 0 0 1 21 10v6.5a1.5 1.5 0 0 1-1.5 1.5H19v3l-3.5-3H11.5a1.5 1.5 0 0 1-1.4-1"/>',
  map: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5.5"/><circle cx="12" cy="12" r="2"/>',
  places: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3c2.8 2.6 4.2 5.6 4.2 9s-1.4 6.4-4.2 9c-2.8-2.6-4.2-5.6-4.2-9s1.4-6.4 4.2-9Z"/>',
  rewind: '<path d="M4 12a8 8 0 1 0 2.3-5.7"/><path d="M4 5v5h5"/><path d="M12 8v4.5l3 1.8"/>',
  ties: '<circle cx="5.5" cy="6.5" r="2.5"/><circle cx="18.5" cy="8" r="2.5"/><circle cx="11" cy="18" r="2.5"/><path d="M7.9 7 16 7.7"/><path d="m6.8 8.7 3 7.1"/><path d="m17 10.1-4.6 5.9"/>',
  circles: '<circle cx="8.5" cy="9" r="5.5"/><circle cx="15.5" cy="9" r="5.5"/><circle cx="12" cy="15" r="5.5"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16Z"/><path d="m13.5 6.5 4 4"/>',
  eye: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z"/><circle cx="12" cy="12" r="3"/>',
  eyeOff: '<path d="M3 3l18 18"/><path d="M10.6 6A9.6 9.6 0 0 1 12 5.5c6 0 9.5 6.5 9.5 6.5a17 17 0 0 1-3 3.7"/><path d="M6.5 7.6A16.5 16.5 0 0 0 2.5 12S6 18.5 12 18.5a9 9 0 0 0 4.3-1.1"/><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
  list: '<path d="M8 6h12"/><path d="M8 12h12"/><path d="M8 18h12"/><path d="M4 6h.01"/><path d="M4 12h.01"/><path d="M4 18h.01"/>',
  orgs: '<rect x="5" y="3" width="14" height="18" rx="1"/><path d="M9 7h.01"/><path d="M15 7h.01"/><path d="M9 11h.01"/><path d="M15 11h.01"/><path d="M9 15h.01"/><path d="M15 15h.01"/><path d="M10 21v-3h4v3"/>',
  building: '<rect x="5" y="3" width="14" height="18" rx="1"/><path d="M9 7h.01"/><path d="M15 7h.01"/><path d="M9 11h.01"/><path d="M15 11h.01"/><path d="M9 15h.01"/><path d="M15 15h.01"/><path d="M10 21v-3h4v3"/>',
  at: '<circle cx="12" cy="12" r="4"/><path d="M16 8v5a3 3 0 0 0 6 0v-1a10 10 0 1 0-4 8"/>',
  review: '<path d="M4 5h11"/><path d="M4 12h8"/><path d="M4 19h8"/><path d="m15 17 2.5 2.5L22 15"/>',
  share: '<path d="M3 11v2a1 1 0 0 0 1 1h2l5 4V6L6 10H4a1 1 0 0 0-1 1Z"/><path d="M15 8.5a5 5 0 0 1 0 7"/><path d="M18 6a8.5 8.5 0 0 1 0 12"/>',
  sources: '<ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/><path d="M4 11.5v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
  email: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 6.5 8.5 6.5 8.5-6.5"/>',
  phone: '<path d="M5 3h3l2 5-2.5 1.5a11 11 0 0 0 5 5L14 12l5 2v3a2 2 0 0 1-2 2A15 15 0 0 1 3 5a2 2 0 0 1 2-2Z"/>',
  whatsapp: '<path d="M4 20l1.3-3.9A8 8 0 1 1 8 19Z"/><path d="M9 9.5c.3 2 1.8 3.8 4 4.6l1-1 1.8.8"/>',
  signal: '<path d="M12 3.5a8.5 8.5 0 0 0-7.3 12.8L3.5 20.5l4.2-1.2A8.5 8.5 0 1 0 12 3.5Z"/>',
  telegram: '<path d="m21 4-18 7.5 6 2L19 7l-8 8.5 7 5Z"/>',
  linkedin: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M8 10v7"/><path d="M8 7v.01"/><path d="M12 17v-4a2 2 0 0 1 4 0v4"/><path d="M12 10v7"/>',
  facebook: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M15.5 8H14a2 2 0 0 0-2 2v11"/><path d="M9.5 13h5"/>',
  instagram: '<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.5" cy="6.5" r="1" fill="currentColor" stroke="none"/>',
  twitter: '<path d="M4 4l16 16"/><path d="M20 4 4 20"/>',
  icq: '<circle cx="12" cy="12" r="2.2"/><circle cx="12" cy="5.8" r="2.6"/><circle cx="17.9" cy="10.1" r="2.6"/><circle cx="15.6" cy="17" r="2.6"/><circle cx="8.4" cy="17" r="2.6"/><circle cx="6.1" cy="10.1" r="2.6"/>',
  calls: '<path d="M5 3h3l2 5-2.5 1.5a11 11 0 0 0 5 5L14 12l5 2v3a2 2 0 0 1-2 2A15 15 0 0 1 3 5a2 2 0 0 1 2-2Z"/>',
  gmail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 6.5 8.5 6.5 8.5-6.5"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  download: '<path d="M12 4v11"/><path d="m7 10 5 5 5-5"/><path d="M5 20h14"/>',
  external: '<path d="M14 4h6v6"/><path d="M20 4 11 13"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  x: '<path d="M6 6l12 12"/><path d="M18 6 6 18"/>',
  alert: '<path d="M12 4 2.5 20h19Z"/><path d="M12 10v4.5"/><path d="M12 17.5v.01"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .9-1 1.6v.6"/><path d="M12 17v.01"/>',
  minus: '<path d="M6 12h12"/>',
  plus: '<path d="M12 6v12"/><path d="M6 12h12"/>',
  ban: '<circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/>',
  bot: '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 8V4"/><circle cx="9" cy="14" r="1"/><circle cx="15" cy="14" r="1"/>',
  note: '<path d="M5 4h10l4 4v12H5Z"/><path d="M14 4v5h5"/><path d="M8 13h8"/><path d="M8 17h5"/>',
  arrowRight: '<path d="M5 12h14"/><path d="m13 6 6 6-6 6"/>',
  arrowLeft: '<path d="M19 12H5"/><path d="m11 6-6 6 6 6"/>',
  arrowUp: '<path d="M12 19V5"/><path d="m6 11 6-6 6 6"/>',
  arrowDown: '<path d="M12 5v14"/><path d="m6 13 6 6 6-6"/>',
  firstPage: '<path d="M6 6v12"/><path d="M17 7l-5 5 5 5"/>',
  lastPage: '<path d="M18 6v12"/><path d="M7 7l5 5-5 5"/>',
  upload: '<path d="M12 15V4"/><path d="m7 9 5-5 5 5"/><path d="M5 20h14"/>',
  download: '<path d="M12 4v11"/><path d="m7 10 5 5 5-5"/><path d="M5 20h14"/>',
  sparkle: '<path d="M12 3v4"/><path d="M12 17v4"/><path d="M3 12h4"/><path d="M17 12h4"/><path d="m6 6 2.5 2.5"/><path d="m15.5 15.5 2.5 2.5"/><path d="m6 18 2.5-2.5"/><path d="m15.5 8.5 2.5-2.5"/>',
  merge: '<circle cx="6" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="12" r="2.5"/><path d="M6 8.5v7"/><path d="M8.3 7c4 1 5 3 7.2 4"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 5v6h-6"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
  settings: '<path d="M4 6h10"/><path d="M18 6h2"/><circle cx="16" cy="6" r="2"/><path d="M4 12h4"/><path d="M12 12h8"/><circle cx="10" cy="12" r="2"/><path d="M4 18h12"/><circle cx="18" cy="18" r="2"/>',
  group: '<circle cx="12" cy="8" r="3"/><circle cx="5" cy="10" r="2.2"/><circle cx="19" cy="10" r="2.2"/><path d="M7 19c.6-3 2.6-4.5 5-4.5s4.4 1.5 5 4.5"/><path d="M2 18c.4-2 1.5-3 3-3.2"/><path d="M22 18c-.4-2-1.5-3-3-3.2"/>',
  heart: '<path d="M12 20s-7.5-4.6-7.5-10A4.3 4.3 0 0 1 12 7.4 4.3 4.3 0 0 1 19.5 10c0 5.4-7.5 10-7.5 10Z"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="M2 12h2"/><path d="M20 12h2"/>',
  comment: '<path d="M4 5h16v11H9l-5 4Z"/><path d="M8 9.5h8"/><path d="M8 12.5h5"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v3"/><path d="M8.5 21h7"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/>',
};

export function icon(name, cls = "") {
  const d = PATHS[name] || PATHS.help;
  return raw(`<svg class="icon ${cls}" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`);
}

// ---------------------------------------------------------------- small components

export function roleChip(role, { showP = true } = {}) {
  const key = roleKey(role.tag);
  const name = ROLE_LABEL[role.tag] || (role.label ? t(role.label) : role.tag);
  const shown = role.when === "passado" ? t("ex-{role}", { role: name }) : name;
  const p = showP && role.source === "model" ? html` <span class="chip-p">${pct(role.p)}</span>` : "";
  const mine = role.source === "owner" ? html`<span class="chip-owner" title="${t("você disse")}">●</span>` : "";
  // An estimate (rules or the fast classifier) looks tentative: "provável", dashed, with its reason.
  if (role.source === "estimado") {
    const why = role.reason
      ? t("estimativa: {reason} · confirme no dossiê", { reason: renderMsg(role.reason) })
      : t("estimativa · confirme no dossiê");
    return html`<span class="chip role-chip estimated" style="border-style:dashed;opacity:.85" title="${why}"><i class="dot r-${key}"></i>${t("provável {role}", { role: shown })}</span>`;
  }
  const who = role.source === "owner" ? t("você disse") : t("modelo");
  return html`<span class="chip role-chip" title="${who}${role.when ? " · " + label("when", role.when) : ""}"><i class="dot r-${key}"></i>${shown}${p}${mine}</span>`;
}

export function channelIcon(ch) {
  return html`<span class="ch ch-${ch}" title="${CHANNEL_LABEL[ch] || ch}">${icon(PATHS[ch] ? ch : "help")}</span>`;
}

export function statusBadge(status, reason) {
  const s = STATUS[status] || STATUS.unknown;
  return html`<span class="status s-${s.cls}" title="${reason || ""}">${icon(s.icon)}${s.label}</span>`;
}

export function bar(value, max = 100, cls = "") {
  const w = Math.max(0, Math.min(100, (100 * (value || 0)) / max));
  return html`<span class="meter ${cls}"><span style="width:${w.toFixed(1)}%"></span></span>`;
}

// ---------------------------------------------------------------- relationship temperature

const TEMP_KEYS = new Set(["proximos", "presentes", "passado", "distantes", "fora"]);
let circleThresholds = { close: 20, present: 8, past_peak: 12 };

export function setCircleThresholds(circles) {
  if (circles && Number.isFinite(circles.close) && Number.isFinite(circles.present) && Number.isFinite(circles.past_peak)) {
    circleThresholds = { close: circles.close, present: circles.present, past_peak: circles.past_peak };
  }
}

/** 5-step relationship temperature ('proximos' | 'presentes' | 'passado' | 'distantes' | 'fora'),
 *  following closeness.CIRCLES from /api/meta thresholds. */
export function tempKey(personOrCircle) {
  if (!personOrCircle) return "fora";
  if (typeof personOrCircle === "string") return TEMP_KEYS.has(personOrCircle) ? personOrCircle : "fora";
  if (personOrCircle.circle && TEMP_KEYS.has(personOrCircle.circle)) return personOrCircle.circle;
  const today = personOrCircle.today;
  const peak = personOrCircle.peak;
  if (today != null && Number.isFinite(Number(today))) {
    const tVal = Number(today);
    const pVal = Number(peak || 0);
    if (tVal >= circleThresholds.close) return "proximos";
    if (tVal >= circleThresholds.present) return "presentes";
    return pVal >= circleThresholds.past_peak ? "passado" : "distantes";
  }
  if (peak != null && Number(peak) >= circleThresholds.past_peak) return "passado";
  if (personOrCircle.tier === "proximos") return "proximos";
  if (personOrCircle.tier === "reconectar") return "passado";
  if (personOrCircle.tier === "relevantes") return "distantes";
  return "fora";
}

export function tempChip(circle, { dataAttr = false } = {}) {
  const k = tempKey(circle);
  if (!CIRCLE_LABEL[k]) return "";
  return html`<span class="chip temp-chip temp-${k}"${dataAttr ? html` data-circle="${k}"` : ""} title="${CIRCLE_HINT[k] || ""}"><i class="dot temp-dot temp-${k}"></i>${CIRCLE_LABEL[k]}</span>`;
}

export function tempBar(today, peak = 0, circle = null) {
  const k = circle ? tempKey(circle) : tempKey({ today, peak });
  return bar(today ?? 0, 100, `temp-meter temp-${k}`);
}

export function empty(text, sub = "") {
  return html`<div class="empty"><p>${text}</p>${sub ? html`<p class="muted">${sub}</p>` : ""}</div>`;
}

export function unavailable(what) {
  return html`<div class="empty unavailable">${icon("lock")}<p>${tHtml("<strong>{what}</strong> ainda não disponível.", { what })}</p>
    <p class="muted">${t("O módulo que faz isso não está instalado ou não rodou nesta base.")}</p></div>`;
}

let toastTimer;
/** A short message at the bottom. With `action` ({label, run}) it carries a button (e.g. "Desfazer")
 * and stays longer; the button works once. */
export function toast(message, kind = "", action = null) {
  let el = $("#toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "toast";
    el.setAttribute("role", "status");
    document.body.append(el);
  }
  el.replaceChildren(document.createTextNode(message));
  if (action) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = action.label;
    button.addEventListener("click", () => {
      button.disabled = true;
      el.className = "";
      action.run();
    }, { once: true });
    el.append(button);
  }
  el.className = `show ${kind} ${action ? "has-action" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = ""; }, action ? 9000 : 2600);
}

// How the pages are being shown: null in a browser, {mode} inside the desktop app (from /api/meta).
let desktop = null;

const DESKTOP_SEEN = "saudade.desktop";

// `answered`: the server really said so. Without its answer (no key) what was seen last stays.
export function setDesktop(state, answered = true) {
  desktop = state && typeof state === "object" ? state : null;
  if (!answered) return;
  try {   // remembered for the one screen drawn before the server answers (the missing key)
    if (desktop) localStorage.setItem(DESKTOP_SEEN, "1");
    else localStorage.removeItem(DESKTOP_SEEN);
  } catch { /* storage switched off: the screen falls back to the browser's wording */ }
}

export const inDesktop = () => Boolean(desktop);
// The app keeps the data in a folder of its own, which the Preferences screen may show and erase.
export const ownsData = () => Boolean(desktop && desktop.own_data);

// Whether these pages were last served by the desktop app (known even before the first answer).
export function seenDesktop() {
  if (desktop) return true;
  try { return localStorage.getItem(DESKTOP_SEEN) === "1"; } catch { return false; }
}

/** Save a text file the page built (a list as CSV). In a browser it is a download; in the
 *  desktop app's window, which has no downloads of its own, the local server writes it to
 *  the Downloads folder. */
export async function saveFile(name, text, type = "text/csv;charset=utf-8") {
  if (desktop) {
    try {
      const r = await api.post("/api/desktop/save", { name, text });
      toast(t("Salvo na pasta {folder}: {name}", { folder: r.folder, name: r.name }));
      return;
    } catch {
      // too large for one request, or the folder refused: the plain download below may still work
    }
  }
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

/** In the desktop app's window a link to another site, to a mail address or to a messenger
 *  must open in the user's own programs, not replace the app; a page of the app asked for in
 *  a new tab opens in the same window, the only one there is. */
export function openOutside(href) {
  let url;
  try {
    url = new URL(href, location.href);
  } catch {
    return false;
  }
  if (url.origin === location.origin) return false;
  api.post("/api/desktop/open", { url: url.href }).catch((err) => toast(err.message, "bad"));
  return true;
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast(t("Copiado"));
}

/** Read a CSS custom property (colors for canvas and SVG drawn by script). */
export const cssVar = (name, el = document.documentElement) => getComputedStyle(el).getPropertyValue(name).trim();

export function debounce(fn, ms = 250) {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
}

/** Hash routes carry their own query ("#/people?circle=past"); here it is, in the codes the server uses. */
export const hashQuery = () => linkQuery(location.hash);
export function setHashQuery(path, params, replace = true) {
  const target = link(path, params);
  if (replace) history.replaceState(history.state, "", target);
  else location.hash = target;
}

/** Show a count next to a section in the navigation (0 hides it). */
export function setBadge(section, n) {
  window.dispatchEvent(new CustomEvent("badge", { detail: { section, n } }));
}

// ---------------------------------------------------------------- sorted tables, pager

// A table sorted by a click on a column: `state.sort` is the column, `state.dir` "asc", "desc" or
// "" (the column's own order: names from A, numbers from the largest).
const ownOrder = (key) => (key === "name" ? "asc" : "desc");
export const sortDir = (state) => state.dir || ownOrder(state.sort);

/** The header cells; `columns` is [[key, label]]. */
export function sortHead(columns, state) {
  return columns.map(([key, label]) => {
    const on = state.sort === key;
    const arrow = on ? (sortDir(state) === "asc" ? "▲" : "▼") : "";
    return html`<th class="${on ? "sorted" : ""}"><button data-sort="${key}">${t(label)} <span class="arrow">${arrow}</span></button></th>`;
  });
}

/** Click on a header: sort by it, or the other way round when it already is. True when it was one. */
export function sortClick(e, state) {
  const key = e.target.closest("[data-sort]")?.dataset.sort;
  if (!key) return false;
  const other = sortDir(state) === "asc" ? "desc" : "asc";
  state.dir = state.sort === key && other !== ownOrder(key) ? other : "";
  state.sort = key;
  return true;
}

/** Draw the table again; the header pressed keeps the focus (not a row: it may be another person now). */
export function mountSorted(box, content) {
  return (document.activeElement?.closest("thead") ? remount : mount)(box, content);
}

/** Shared table pager: "{first}–{last} de {total}" plus first, previous, editable "page N of M", next, last. */
export function pagerHtml({ page, size, total, count }) {
  if (!total) return "";
  const pages = Math.max(1, Math.ceil(total / size));
  const cur = Math.max(1, Math.min(pages, page || 1));
  const first = (cur - 1) * size + 1;
  const shown = count != null ? first + count - 1 : cur * size;
  const last = Math.max(first, Math.min(total, shown));
  const atStart = cur <= 1;
  const atEnd = cur >= pages;
  const input = html`<input type="number" id="page-input" class="pager-input" min="1" max="${pages}" value="${cur}"
    inputmode="numeric" aria-label="${t("Número da página")}">`;
  return html`<span class="pager-range">${t("{first}–{last} de {total}", { first: num(first), last: num(last), total: num(total) })}</span>
    <div class="pager-nav" role="navigation" aria-label="${t("Paginação")}">
      <button class="btn sm pager-btn pager-edge" type="button" id="first" ${atStart ? "disabled" : ""}
        title="${t("Primeira página")}" aria-label="${t("Primeira página")}">${icon("firstPage")}<span class="pager-edge-label">${t("Primeira")}</span></button>
      <button class="btn sm pager-btn" type="button" id="prev" ${atStart ? "disabled" : ""}
        title="${t("Página anterior")}" aria-label="${t("Página anterior")}">${icon("arrowLeft")}<span class="pager-step-label">${t("Anterior")}</span></button>
      <span class="pager-pos">${tHtml("página {page} de {pages}", { page: input, pages: num(pages) })}</span>
      <button class="btn sm pager-btn" type="button" id="next" ${atEnd ? "disabled" : ""}
        title="${t("Próxima página")}" aria-label="${t("Próxima página")}"><span class="pager-step-label">${t("Próxima")}</span>${icon("arrowRight")}</button>
      <button class="btn sm pager-btn pager-edge" type="button" id="last" ${atEnd ? "disabled" : ""}
        title="${t("Última página")}" aria-label="${t("Última página")}"><span class="pager-edge-label">${t("Última")}</span>${icon("lastPage")}</button>
    </div>`;
}

/** Delegate first/prev/next/last clicks and page-input Enter/blur/Escape on `root`. */
export function bindPager(root, { getPage, getTotal, size, onPage }) {
  const maxPages = () => Math.max(1, Math.ceil((getTotal() || 0) / size));
  const go = (target) => {
    const clamped = Math.max(1, Math.min(maxPages(), Math.trunc(target)));
    if (clamped !== getPage()) onPage(clamped);
  };
  const commitInput = (input) => {
    const rawVal = input.value.trim();
    if (!rawVal || !Number.isFinite(Number(rawVal))) {
      input.value = String(getPage());
      return;
    }
    const clamped = Math.max(1, Math.min(maxPages(), Math.trunc(Number(rawVal))));
    input.value = String(clamped);
    if (clamped !== getPage()) onPage(clamped);
  };
  root.addEventListener("click", (e) => {
    if (e.target.closest("#first")) return go(1);
    if (e.target.closest("#prev")) return go(getPage() - 1);
    if (e.target.closest("#next")) return go(getPage() + 1);
    if (e.target.closest("#last")) return go(maxPages());
  });
  root.addEventListener("keydown", (e) => {
    const input = e.target instanceof HTMLInputElement && e.target.id === "page-input" ? e.target : null;
    if (!input) return;
    if (e.key === "Enter") {
      e.preventDefault();
      commitInput(input);
    } else if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      input.value = String(getPage());
      input.blur();
    }
  });
  root.addEventListener("blur", (e) => {
    const input = e.target instanceof HTMLInputElement && e.target.id === "page-input" ? e.target : null;
    if (!input || !input.isConnected) return;
    commitInput(input);
  }, true);
}

// ---------------------------------------------------------------- "Calcular agora"

/** The empty state of a screen whose data a rebuild computes (Circles, Ties), with its button
 * and the box where the job's progress goes. */
export function calcNowCard({ iconName, title, sub, buttonId, boxId }) {
  return html`<div class="empty">
    ${icon(iconName)}
    <p><strong>${title}</strong></p>
    <p class="muted">${sub}</p>
    <p class="empty-actions"><button class="btn primary" type="button" id="${buttonId}">${icon("refresh")}${t("Calcular agora")}</button></p>
    <div class="empty-job" id="${boxId}"></div>
  </div>`;
}

function calcJobMarkup(job, errText = "") {
  if (errText) return html`<div class="jobbar bad" role="status">${icon("alert")}<span class="jobbar-text">${errText}</span></div>`;
  const ours = job?.meta?.kind === "rebuild";
  const step = ours ? job?.detail || t("Calculando…") : t("Esperando outro trabalho terminar: {label}", { label: job?.label || t("trabalho") });
  const frac = job?.total ? Math.max(0, Math.min(1, (job.done || 0) / job.total)) : null;
  return html`<div class="jobbar" role="status">
    <span class="spin" aria-hidden="true"></span>
    <span class="jobbar-text">${step}${job?.total ? ` (${num(job.done || 0)}/${num(job.total)})` : ""}</span>
    ${frac != null ? html`<span class="meter"><span style="width:${(100 * frac).toFixed(1)}%"></span></span>` : ""}
  </div>`;
}

/**
 * "Calcular agora" on a screen that is still empty. The button starts the rebuild
 * (POST /api/people/rebuild, which also computes circles and ties). A job already running
 * (`running`, from runningJob() before the screen was drawn: an earlier visit, another screen)
 * is followed instead, so the button never asks for a second job the server would refuse.
 * A rebuild that ends with circles and ties computed redraws the screen ("reroute"); one that
 * ends without them says so (`what`: "os círculos"). Another kind of job holds the button
 * until it ends, then the screen redraws. Returns a function that stops following; leaving the
 * screen (the button goes out of the page) stops it too.
 */
export function calcNow({ button, box, what, running = null }) {
  let stopped = false;
  const live = () => !stopped && button.isConnected;
  const show = (job, errText = "") => {
    if (!live()) return false;   // nobody is looking any more: stop asking about the job
    mount(box, calcJobMarkup(job, errText));
  };
  const fail = (text) => {
    if (!live()) return;
    show(null, text);
    toast(text, "bad");
    button.disabled = false;
  };

  async function follow(job) {
    button.disabled = true;
    show(job);
    let finished;
    try {
      finished = await waitJob(job.id, show, 600);
    } catch (err) {
      fail(err.message);
      return;
    }
    if (!live()) return;
    if (finished.meta?.kind !== "rebuild") {   // someone else's job ended: look again
      window.dispatchEvent(new Event("reroute"));
      return;
    }
    if (finished.status !== "done") {
      fail(t("Não concluiu: {error}", { error: finished.error || t("erro") }));
      return;
    }
    if (finished.result?.circles_built === false) {
      fail(t("Não consegui calcular {what}. Abra a tela Fontes e rode a etapa Círculos: o motivo aparece lá.", { what }));
      return;
    }
    toast(renderMsg(finished.result?.message) || t("Pronto."));
    window.dispatchEvent(new Event("reroute"));
  }

  button.addEventListener("click", async () => {
    if (button.disabled) return;
    button.disabled = true;
    const starting = { done: 0, total: 4, detail: t("Iniciando cálculo…"), meta: { kind: "rebuild" } };
    show(starting);
    try {
      const { job } = await api.post("/api/people/rebuild", {});
      if (live()) follow({ ...starting, id: job });
    } catch (err) {
      if (!live()) return;
      const other = await runningJob();   // one started in between: follow it instead of failing
      if (!live()) return;
      if (other) follow(other);
      else fail(err.message);
    }
  });
  if (running) follow(running);
  return () => { stopped = true; };
}

/** Run an on-demand language rewrite job (story, topics, circles) with inline progress. */
export async function runLangRewrite({ button, box, path, body = {}, runningText = null, failedResult = null, doneToast = null, onDone = null }) {
  if (!button || button.disabled) return;
  button.disabled = true;
  const live = () => button.isConnected;
  const show = (text, cls = "", done = null, total = null) => {
    if (!live() || !box) return;
    const hasCount = total != null && total > 1;
    const frac = hasCount ? Math.max(0, Math.min(1, (done || 0) / total)) : null;
    mount(box, html`<div class="jobbar ${cls}" role="status">
      ${cls ? icon(cls === "bad" ? "alert" : "check") : html`<span class="spin" aria-hidden="true"></span>`}
      <span class="jobbar-text">${text}${hasCount ? ` (${num(done || 0)}/${num(total)})` : ""}</span>
      ${frac != null && !cls ? html`<span class="meter"><span style="width:${(100 * frac).toFixed(1)}%"></span></span>` : ""}
    </div>`);
  };
  show(t("Iniciando…"));
  let started;
  try {
    started = await api.post(path, body);
  } catch (err) {
    show(err.message, "bad");
    toast(err.message, "bad");
    if (live()) button.disabled = false;
    return;
  }
  const job = await waitJob(started.job, (j) => {
    if (!live()) return false;
    if (j.status !== "running") return;
    show(j.detail || runningText || t("Reescrevendo…"), "", j.done, j.total);
  }, 500).catch((err) => ({ status: "error", error: err.message }));
  if (!live()) return;
  if (!job || job.status !== "done") {
    const msg = t("Não concluiu: {error}", { error: job?.error || t("erro") });
    show(msg, "bad");
    toast(msg, "bad");
    button.disabled = false;
    return;
  }
  if (failedResult && failedResult(job.result || {})) {
    const msg = t("O modelo local não respondeu; o texto atual foi mantido.");
    show(msg, "bad");
    toast(msg, "bad");
    button.disabled = false;
    return;
  }
  if (box) mount(box, "");
  if (doneToast) toast(doneToast);
  if (onDone) await onDone(job.result || {});
}
