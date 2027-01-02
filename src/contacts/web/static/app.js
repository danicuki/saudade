// The single-page app: navigation, hash routing, the "Comentar" button on every screen, the
// language switch, and an in-page error reporter (errors go to the local server's terminal,
// nowhere else).
import {
  $, api, BRAND, currentLang, html, icon, inDesktop, mount, N_, openOutside, pageTitle, ROLE_LABEL, SCREEN_LABEL, seenDesktop,
  setCircleThresholds, setDesktop, setLocale, storedLang, t, tHtml, toast,
} from "./lib.js";
import { activeDrawerUid, closeDrawer } from "./drawer.js";
import { adoptOldLink } from "./links.js";
import * as home from "./views/home.js";
import * as news from "./views/news.js";
import * as people from "./views/people.js";
import * as person from "./views/person.js";
import * as messages from "./views/messages.js";
import * as map from "./views/map.js";
import * as places from "./views/places.js";
import * as rewind from "./views/rewind.js";
import * as circles from "./views/circles.js";
import * as lists from "./views/lists.js";
import * as ties from "./views/ties.js";
import * as orgs from "./views/orgs.js";
import * as review from "./views/review.js";
import * as share from "./views/share.js";
import * as sources from "./views/sources.js";
import * as welcome from "./views/welcome.js";
import * as ask from "./views/ask.js";
import * as prefs from "./views/settings.js";
import { demoMarkText, demoScaledText, switchBase } from "./views/demo_card.js";

function report(message, where) {
  fetch("/api/client-log", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message: String(message).slice(0, 300), where: String(where || "").slice(0, 200) }),
  }).catch(() => {});
}
window.addEventListener("error", (e) => report(e.message, `${(e.filename || "").split("/").pop()}:${e.lineno}`));
window.addEventListener("unhandledrejection", (e) => report(e.reason?.message || e.reason, "promise"));

// Inside the desktop app's window (lib.js setDesktop): a link that leaves the app opens in the
// user's own browser, mail program or messenger; "open in a new tab" stays in this window.
document.addEventListener("click", (e) => {
  if (!inDesktop() || e.defaultPrevented) return;
  const a = e.target.closest?.("a[href]");
  if (!a || a.hasAttribute("download")) return;
  if (openOutside(a.href)) e.preventDefault();
  else if (a.target === "_blank") {
    e.preventDefault();
    location.href = a.href;
  }
}, true);
const browserOpen = window.open.bind(window);
window.open = (url, ...rest) => {
  if (!inDesktop()) return browserOpen(url, ...rest);
  if (!openOutside(url)) location.href = new URL(url, location.href).href;
  return null;
};
// In a browser (no window of its own) the app leaves when the page stops giving signs of life.
setInterval(() => {
  if (inDesktop()) api.get("/api/desktop/ping", null, { lang: false }).catch(() => {});
}, 60000);

const ROUTES = [
  [/^\/?$/, home, "home"],
  [/^\/news$/, news, "news"],
  [/^\/people$/, people, "people"],
  [/^\/p\/([\w-]+)$/, person, "people"],
  [/^\/messages$/, messages, "messages"],
  [/^\/map$/, map, "map"],
  [/^\/places$/, places, "places"],
  [/^\/rewind$/, rewind, "rewind"],
  [/^\/circles(?:\/([\w-]+))?$/, circles, "circles"],
  [/^\/lists(?:\/(\d+))?$/, lists, "list"],
  [/^\/ties$/, ties, "ties"],
  [/^\/companies(?:\/([\w-]+))?$/, orgs, "orgs"],
  [/^\/review(?:\/(duplicates|roles|merged|relations|quality))?$/, review, "review"],
  [/^\/outreach(?:\/(\d+|new))?$/, share, "share"],
  [/^\/sources$/, sources, "sources"],
  [/^\/sources\/add$/, welcome, "sources"],
  [/^\/welcome$/, welcome, "welcome"],
  [/^\/ask$/, ask, "ask"],
  [/^\/preferences$/, prefs, "settings"],
];
const NAV = [
  ["#/", "home", N_("Início")], ["#/news", "news", N_("Novidades")],
  ["#/people", "people", N_("Pessoas")], ["#/messages", "messages", N_("Mensagens")], ["#/map", "map", N_("Mapa")], ["#/places", "places", N_("Lugares")],
  ["#/rewind", "rewind", N_("Retrospectiva")],
  ["#/circles", "circles", N_("Círculos")], ["#/lists", "list", N_("Listas")], ["#/ties", "ties", N_("Laços")], ["#/companies", "orgs", N_("Empresas")],
  ["#/review", "review", N_("Revisar")], ["#/outreach", "share", N_("Divulgar")], ["#/ask", "ask", N_("Perguntar")],
  ["#/sources", "sources", N_("Fontes")], ["#/preferences", "settings", N_("Preferências")],
];
// Before /api/meta answers (the page without its key): the languages the interface offers.
const LANGS = [{ code: "pt", name: "Português" }, { code: "en", name: "English" }];

const ctx = { meta: null, badges: {} };
let cleanup = null;
let current = "";
let routeSeq = 0;
let pendingTyped = null;   // kept from a screen being drawn again, until it is back

// Views report counts for the navigation (pending reviews) through a "badge" event.
window.addEventListener("badge", (e) => {
  ctx.badges[e.detail.section] = e.detail.n;
  drawNav();
});

function titleWithDemo(base) {
  const mark = demoMarkText(ctx.meta?.demo);
  return mark ? `${base} — ${mark}` : base;
}

// A screen that names its own page (a person, a circle, a list, a company) writes the title
// itself: while the examples are open the mark goes back on, whichever screen wrote it.
const titleEl = document.querySelector("title");
if (titleEl) {
  new MutationObserver(() => {
    const mark = demoMarkText(ctx.meta?.demo);
    if (mark && !document.title.endsWith(` — ${mark}`)) document.title = titleWithDemo(document.title);
  }).observe(titleEl, { childList: true, characterData: true, subtree: true });
}

/** The page's fixed text (index.html holds it in Portuguese until the script runs). */
function drawStatic() {
  if (!started || locked) document.title = titleWithDemo(BRAND);
  const brand = $(".brand strong");
  if (brand) brand.textContent = BRAND;
  const tagline = $(".brand small");
  if (tagline) tagline.textContent = t("privado · só nesta máquina");
  $("nav.side")?.setAttribute("aria-label", t("Seções"));
}

function drawNav(active = ctx.active) {
  ctx.active = active;
  mount($("#nav"), NAV.map(([href, key, label]) => {
    const n = ctx.badges[key];
    return html`<a href="${href}" class="${key === active ? "active" : ""}" ${key === active ? html`aria-current="page"` : ""}>
      ${icon(key)}<span class="label">${t(label)}</span>${n ? html`<span class="badge">${n > 99 ? "99+" : n}</span>` : ""}</a>`;
  }));
}

// ---------------------------------------------------------------- the same screen, drawn again
// A change of language draws the open screen again. What the owner typed or picked there and
// has not saved must come back: every form control whose value is not the one the screen drew
// (a question being written, a preference not yet saved), found again by its id, or by its
// place under the nearest element with an id or a data-key. A view that holds more than its
// controls (an answer that took the local model minutes) reads ctx.relocalize, true while it
// is drawn again for a new language, and keeps that itself.

const CONTROLS = "input, textarea, select";
const CHECKABLE = new Set(["checkbox", "radio"]);
const NOT_TYPED = new Set(["button", "submit", "reset", "image", "file", "hidden"]);

function edited(el) {
  if (el.disabled || NOT_TYPED.has(el.type)) return false;
  if (CHECKABLE.has(el.type)) return el.checked !== el.defaultChecked;
  if (el.tagName === "SELECT") return [...el.options].some((o) => o.selected !== o.defaultSelected);
  return el.value !== el.defaultValue;
}

function controlKey(el, root) {
  if (el.id) return `#${CSS.escape(el.id)}`;
  const anchor = el.parentElement?.closest("[id], [data-key]");
  const inside = anchor && root.contains(anchor) ? anchor : null;
  const where = !inside ? "" : inside.id ? `#${CSS.escape(inside.id)}` : `[data-key="${CSS.escape(inside.dataset.key)}"]`;
  return `${where}|${[...(inside || root).querySelectorAll(CONTROLS)].indexOf(el)}`;
}

function findControl(key, root) {
  if (!key.includes("|")) return root.querySelector(key);
  const [where, at] = key.split("|");
  const inside = where ? root.querySelector(where) : root;
  return inside ? inside.querySelectorAll(CONTROLS)[Number(at)] || null : null;
}

/** The unsaved values on a screen (and which control had the cursor), to put back after a redraw. */
function keepTyped(root) {
  const values = [];
  for (const el of root.querySelectorAll(CONTROLS)) {
    if (!edited(el)) continue;
    const value = CHECKABLE.has(el.type) ? el.checked
      : el.tagName === "SELECT" ? [...el.options].map((o) => o.selected) : el.value;
    values.push({ key: controlKey(el, root), tag: el.tagName, type: el.type, value });
  }
  const active = document.activeElement;
  const focus = active && root.contains(active) && active.matches(CONTROLS)
    ? { key: controlKey(active, root), start: active.selectionStart, end: active.selectionEnd } : null;
  return { values, focus };
}

/** Put the kept values back, each telling the screen it changed (as typing or a click would). */
function restoreTyped(root, kept) {
  for (const { key, tag, type, value } of kept.values) {
    const el = findControl(key, root);
    if (!el || el.tagName !== tag || el.type !== type) continue;
    if (CHECKABLE.has(type)) el.checked = value;
    else if (tag === "SELECT") [...el.options].forEach((o, i) => { o.selected = Boolean(value[i]); });
    else el.value = value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    if (CHECKABLE.has(type) || tag === "SELECT") el.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const el = kept.focus && findControl(kept.focus.key, root);
  if (el) {
    el.focus({ preventScroll: true });
    try { if (kept.focus.start != null) el.setSelectionRange(kept.focus.start, kept.focus.end); } catch { /* not a text field */ }
  }
}

async function route({ keepScroll = false, keep = null } = {}) {
  const hash = location.hash.slice(1) || "/";
  const path = hash.split("?")[0];
  if (path === current) return;
  current = path;
  const mySeq = ++routeSeq;
  const scrolled = window.scrollY;
  // Switched twice before the screen came back: what was kept the first time still holds.
  const typed = keep ? (pendingTyped || keepTyped($("#view"))) : null;
  pendingTyped = typed;
  // "Back to the list" holds only while the owner goes from that list into people and back.
  if (!path.startsWith("/p/") && path !== "/people") {
    try { sessionStorage.removeItem("voltar"); } catch { /* storage off: nothing kept */ }
  }
  const view = $("#view");
  closeDrawer({ syncUrl: false });
  // The previous screen tidies up (observers, timers) before its element goes away.
  if (cleanup) { try { cleanup(); } catch { /* ignore */ } }
  cleanup = null;
  // Each screen gets a fresh element, so listeners of the previous one go away with it.
  const root = document.createElement("div");
  let inUse = false;   // a field pressed or typed in while the rest still loads: it keeps the focus
  for (const type of ["pointerdown", "keydown", "input"]) root.addEventListener(type, () => { inUse = true; }, { once: true, capture: true });
  view.replaceChildren(root);
  for (const [pattern, module, section] of ROUTES) {
    const m = path.match(pattern);
    if (!m) continue;
    drawNav(section);
    // On a short window the list scrolls: the section just opened comes into sight. Here and
    // not in drawNav, which also runs for a badge or a language while the owner may be scrolling.
    $("#nav a.active")?.scrollIntoView({ block: "nearest" });
    document.title = titleWithDemo(section === "home" ? BRAND : pageTitle(SCREEN_LABEL[section] || ""));
    if (!keepScroll) window.scrollTo(0, 0);
    mount(root, html`<div class="loading">${t("Carregando…")}</div>`);
    try {
      ctx.relocalize = Boolean(keep);   // read by the view as it starts drawing
      const fn = (await module.render(root, m.slice(1), ctx)) || null;
      if (mySeq !== routeSeq) {
        if (fn) { try { fn(); } catch { /* ignore */ } }
        return;
      }
      cleanup = fn;
      if (keepScroll) window.scrollTo(0, scrolled);
    } catch (err) {
      if (mySeq !== routeSeq) return;
      mount(root, html`<div class="empty error-box">${icon("alert")}<p>${t("Algo falhou ao montar esta tela.")}</p><p class="muted">${err.message}</p></div>`);
      report(err.message, `render ${path}`);
    }
    if (!inUse || !root.contains(document.activeElement)) view.focus({ preventScroll: true });
    if (typed) restoreTyped(root, typed);
    pendingTyped = null;
    return;
  }
  pendingTyped = null;
  document.title = titleWithDemo(BRAND);
  mount(root, html`<div class="empty"><p>${t("Página não encontrada.")}</p><p><a href="#/">${t("Voltar ao início")}</a></p></div>`);
}

// Without the key (an old tab after the key changed, or the address typed by hand) nothing loads:
// say how to get in. Over a screen already shown, the message is an overlay: the screen and what
// the owner is typing stay, and a save that failed keeps its text, so it can be retried after.
let locked = false;
let started = false;
// In the desktop app there is no terminal and no address to open: the window gets its key from
// the app itself, so starting the app again is what brings it back.
const lockText = () => (seenDesktop()
  ? html`${icon("lock")}<p><strong>${t("O Saudade perdeu a chave desta janela.")}</strong></p>
  <p class="muted">${t("Feche o Saudade e abra de novo pelo ícone: a janela volta com a chave. Nada do que está guardado se perde.")}</p>
  <p><button class="btn primary" type="button" data-unlock>${t("Tentar de novo")}</button></p>`
  : html`${icon("lock")}<p><strong>${t("Esta página precisa da chave.")}</strong></p>
  <p class="muted">${tHtml("Abra o endereço que o terminal mostrou ao rodar <code>contacts web</code> (ele termina em <code>?t=…</code>), numa aba nova. A chave fica guardada entre um início e outro; ela só muda se o arquivo da chave, ao lado da base (<code>data/contacts.db.web.key</code>), for apagado.")}</p>
  <p><button class="btn primary" type="button" data-unlock>${t("Já abri o endereço com a chave: continuar")}</button></p>`);

function drawLock() {
  if (!started) {   // nothing on screen yet: nothing to lose
    mount($("#view"), html`<div class="page"><div class="empty">${lockText()}</div></div>`);
    return;
  }
  let overlay = $("#lock");
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.id = "lock";
    overlay.setAttribute("role", "alertdialog");
    document.body.append(overlay);
  }
  overlay.setAttribute("aria-label", t("Esta página precisa da chave"));
  mount(overlay, html`<div class="lock-box empty">${lockText()}</div>`);
}
window.addEventListener("needkey", () => {
  if (locked) return;
  locked = true;
  drawLock();
});
document.addEventListener("click", (e) => {
  if (!e.target.closest("[data-unlock]")) return;
  locked = false;
  $("#lock")?.remove();
  if (!started) start();   // the first load never got in: start now (asks again if still locked)
});

// ---------------------------------------------------------------- "Comentar": the owner's feedback on anything
// The kinds are codes kept with the comment; the page shows their names.
const KINDS = [
  ["erro", N_("erro"), N_("algo não funcionou")], ["dado errado", N_("dado errado"), N_("uma informação está errada")],
  ["ideia", N_("ideia"), N_("uma ideia")], ["outro", N_("outro"), N_("outro")],
];

function where() {
  const drawerUid = activeDrawerUid();
  if (drawerUid) return { screen: "person", uid: drawerUid };
  const path = (location.hash.slice(1) || "/").split("?")[0];
  const person = path.match(/^\/p\/([\w-]+)$/);
  return { screen: person ? "person" : ctx.active || "home", uid: person ? person[1] : null };
}

function openComment() {
  const { screen, uid } = where();
  let dialog = $("#comment");
  if (!dialog) {
    dialog = document.createElement("dialog");
    dialog.id = "comment";
    document.body.append(dialog);
  }
  const screenName = SCREEN_LABEL[screen] || screen;
  mount(dialog, html`<form method="dialog" class="comment-form">
    <div class="card-head"><h2>${t("Comentar")}</h2><span class="hint">${t("uma anotação sua · ninguém recebe")}</span></div>
    <p class="tag-note">${uid ? tHtml("Tela: <b>{screen}</b> · pessoa <code>{uid}</code>", { screen: screenName, uid }) : tHtml("Tela: <b>{screen}</b>", { screen: screenName })}</p>
    ${uid ? html`<label class="check"><input type="checkbox" id="comment-uid" checked> ${t("sobre esta pessoa")}</label>` : ""}
    <label class="field">${t("Tipo")}<select id="comment-kind">${KINDS.map(([k, name, hint]) => html`<option value="${k}">${t(name)} — ${t(hint)}</option>`)}</select></label>
    <label class="field">${t("O que você viu ou quer")}
      <textarea id="comment-text" rows="5" maxlength="4000" placeholder="${t("Ex.: o cargo no cabeçalho é de 2012; a pessoa saiu dessa empresa.")}"></textarea></label>
    <p class="tag-note" id="comment-where">${t("Fica guardado só neste computador e não é enviado a ninguém. Você relê, copia ou apaga os seus comentários em Revisar, na aba Qualidade.")}</p>
    <div class="row" style="justify-content:flex-end"><button class="btn" value="cancel" formnovalidate>${t("Cancelar")}</button>
      <button class="btn primary" id="comment-send" value="send">${t("Gravar")}</button></div>
  </form>`);
  dialog.onclose = async () => {
    // One "send", one save: the close event of an earlier opening can still be on its way
    // when this one is sent, and it must find nothing left to save.
    const sent = dialog.returnValue === "send";
    dialog.returnValue = "";
    if (!sent) return;
    const text = $("#comment-text", dialog).value.trim();
    if (!text) return toast(t("Comentário vazio: nada foi gravado"), "bad");
    try {
      await api.post("/api/feedback/comment", {
        screen, uid: uid && $("#comment-uid", dialog)?.checked ? uid : null, kind: $("#comment-kind", dialog).value, text,
      });
      toast(t("Comentário gravado neste computador."), "", { label: t("Ver comentários"), run: () => { location.hash = "#/review/quality"; } });
      document.dispatchEvent(new CustomEvent("comment-saved"));
    } catch (err) {
      toast(t("Não gravou ({error}). Seu texto continua no formulário.", { error: err.message }), "bad");
      dialog.showModal();   // the text is still there: try again
      dialog.returnValue = "";
    }
  };
  dialog.returnValue = "";
  dialog.showModal();
  $("#comment-text", dialog).focus();
}

// ---------------------------------------------------------------- the language of the interface

function langSwitch() {
  const langs = ctx.meta?.langs?.length ? ctx.meta.langs : LANGS;
  if (langs.length < 2) return "";
  const now = currentLang();
  return html`<div class="lang-switch" role="group" aria-label="${t("Língua da interface")}" title="${t("Língua da interface")}">
    ${langs.map((l) => html`<button type="button" class="${l.code === now ? "on" : ""}" data-lang="${l.code}" lang="${l.code}"
      aria-pressed="${l.code === now ? "true" : "false"}" aria-label="${l.name}"><span class="lang-name">${l.name}</span><span class="lang-code" aria-hidden="true">${l.code.toUpperCase()}</span></button>`)}
  </div>`;
}

function drawFoot() {
  const demo = ctx.meta?.demo;
  const mark = demoMarkText(demo);
  const scaled = demoScaledText(demo);
  const tag = demo
    ? html`<div class="demo-foot">
        <span class="demo-tag" title="${mark}">${icon("sparkle")}<span class="label">${mark}</span></span>
        ${scaled ? html`<span class="demo-scaled label">${scaled}</span>` : ""}
        <button class="btn sm demo-return-btn" type="button" data-demo-return>${t("Voltar aos meus dados")}</button>
      </div>`
    : html`<span class="local-tag" title="${t("servidor em 127.0.0.1, sem recursos externos")}">${icon("lock")}<span class="label">${t("nada sai desta máquina")}</span></span>`;
  mount($("#side-foot"), html`<button class="btn ghost sm comment-btn" type="button" id="comment-open" title="${t("comentar: erro, ideia, dado errado")}">
    ${icon("comment")}<span class="label">${t("Comentar")}</span></button>${langSwitch()}${tag}`);

  const bar = $("#demo-bar");
  if (bar) {
    if (!demo) {
      bar.hidden = true;
      mount(bar, "");
    } else {
      bar.hidden = false;
      mount(bar, html`<span class="demo-bar-mark">${icon("sparkle")}<span>${mark}</span></span>
        <button class="btn sm" type="button" data-demo-return>${t("Voltar aos meus dados")}</button>
        ${scaled ? html`<span class="demo-bar-scaled">${scaled}</span>` : ""}`);
    }
  }
}
document.addEventListener("click", (e) => {
  if (e.target.closest("#comment-open")) openComment();
  const ret = e.target.closest("[data-demo-return]");
  if (ret && !ret.disabled) {
    ret.disabled = true;
    switchBase("real").catch((err) => {
      ret.disabled = false;
      toast(err.message, "bad");
    });
  }
});

/** Everything on screen in the language just chosen, without a reload: the fixed text, the
 *  navigation, the footer and the current screen (where it was scrolled, with what the owner
 *  typed and has not saved; an open side panel comes back from the address). */
function relocalize() {
  drawStatic();
  drawNav();
  drawFoot();
  if (locked) drawLock();
  else if (started) { current = ""; route({ keepScroll: true, keep: true }); }
}

/** The owner chose a language in the footer: the page speaks it at once, and the preference
 *  keeps it (the next visit and the server's messages follow it). */
async function chooseLanguage(code) {
  if (!code || code === currentLang()) return;
  const now = await setLocale(code);
  relocalize();
  if (locked || now !== code) return;   // without the key the choice stays in this browser only
  try {
    await api.post("/api/preferences", { values: { interface_language: code } });
  } catch (err) {
    toast(t("A língua mudou só nesta visita: não consegui gravar a preferência ({error}).", { error: err.message }), "bad");
  }
}
document.addEventListener("click", (e) => {
  const button = e.target.closest(".lang-switch [data-lang]");
  if (button) chooseLanguage(button.dataset.lang);
});
// Another screen changed the preference (Preferences): {detail: {lang}}, or none to ask the server.
window.addEventListener("set-locale", async (e) => {
  let code = e.detail?.lang;
  if (!code || code === "auto") {
    try { code = (await api.get("/api/meta", null, { lang: false })).lang; } catch { return; }
  }
  if (code && code !== currentLang()) {
    await setLocale(code);
    relocalize();
  }
});

async function start() {
  // The language first, so the first screen is drawn in it: the preference (the server says
  // which), else what this browser chose last, else the browser's own languages.
  let meta = null;
  try {
    meta = await api.get("/api/meta", null, { lang: false });
  } catch {
    meta = null;
  }
  const wanted = meta?.lang || storedLang() || (navigator.languages || [navigator.language]).filter(Boolean).join(",");
  await setLocale(wanted || "pt", { remember: Boolean(meta?.lang) });
  ctx.meta = meta || { roles: [], channels: [], topics: [], modules: {}, demo: false };
  setCircleThresholds(ctx.meta.circles);
  setDesktop(ctx.meta.desktop, Boolean(meta));
  // A file dropped outside a place that takes files would make the window (or the tab) open
  // that file in place of the app. Places that take files handle the drop themselves first.
  for (const kind of ["dragover", "drop"]) {
    window.addEventListener(kind, (e) => {
      if (e.target?.closest?.('input[type="file"]')) return;   // the browser's own way of taking a file
      if (e.dataTransfer?.types?.includes?.("Files") && !e.defaultPrevented) {
        e.preventDefault();
        if (kind === "dragover") e.dataTransfer.dropEffect = "none";
      }
    });
  }
  drawStatic();
  drawNav(ctx.active || "home");
  drawFoot();
  if (locked) {
    drawLock();
    return;
  }
  if (started) return;
  started = true;
  Object.assign(ROLE_LABEL, ctx.meta.labels || {});  // one vocabulary: the server's role names
  adoptOldLink();
  window.addEventListener("hashchange", () => { adoptOldLink(); route(); });   // first: the screens listen too
  // A view can ask to be re-rendered (after a save) by dispatching "reroute".
  window.addEventListener("reroute", () => { current = ""; route(); });
  // A view that rewrote its own address (an old link that now opens another uid) says so.
  window.addEventListener("rehash", () => { current = (location.hash.slice(1) || "/").split("?")[0]; });
  if (ctx.meta?.setup?.first_run && (!location.hash || location.hash === "#")) {
    history.replaceState(history.state, "", "#/welcome");
  }
  route();
}

start();
