// Right-hand side-panel dossier drawer (F1): lets the owner inspect and edit a person
// without leaving People, Circles, Ties or Map. Keeps scroll and filters intact,
// syncs the URL hash query (?p=<uid>, or ?d=<uid> on Ties), and supports J/K and Esc.
import { $, hashQuery, html, icon, mount, N_, t } from "./lib.js";
import * as person from "./views/person.js";

const SESSION = Math.random().toString(36).slice(2);

let host = null;        // active view config: { path, param, ctx, label, getList, onOpen, onClose }
let activeUid = null;
let personCleanup = null;
let seq = 0;
let initialized = false;
let closingBack = false;
let backdropEl = null;
let drawerEl = null;
let headEl = null;
let bodyEl = null;

function currentPath() {
  return (location.hash.slice(1) || "/").split("?")[0];
}

function hashWithParam(param, value) {
  const raw = location.hash.slice(1) || "/";
  const i = raw.indexOf("?");
  const path = i >= 0 ? raw.slice(0, i) : raw;
  const q = new URLSearchParams(i >= 0 ? raw.slice(i + 1) : "");
  if (value) q.set(param, value);
  else q.delete(param);
  const qs = q.toString();
  return `#${path}${qs ? "?" + qs : ""}`;
}

function ensureDom() {
  if (initialized) return;
  initialized = true;
  backdropEl = document.createElement("div");
  backdropEl.id = "drawer-backdrop";
  backdropEl.className = "drawer-backdrop";
  backdropEl.hidden = true;
  drawerEl = document.createElement("aside");
  drawerEl.id = "drawer";
  drawerEl.className = "drawer";
  drawerEl.setAttribute("role", "dialog");
  drawerEl.setAttribute("aria-modal", "false");
  drawerEl.hidden = true;
  drawerEl.innerHTML = '<div class="drawer-head" id="drawer-head"></div><div class="drawer-body" id="drawer-body"></div>';
  headEl = $("#drawer-head", drawerEl);
  bodyEl = $("#drawer-body", drawerEl);
  document.body.append(backdropEl, drawerEl);

  backdropEl.addEventListener("click", () => closeDrawer());
  drawerEl.addEventListener("click", (e) => {
    if (e.target.closest("[data-drawer-close]")) { closeDrawer(); return; }
    if (e.target.closest("[data-drawer-prev]")) { step(-1); return; }
    if (e.target.closest("[data-drawer-next]")) { step(1); return; }
    const full = e.target.closest("[data-drawer-full]");
    if (full && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
      if (host) {
        try {
          // The label is kept as its msgid ("Pessoas"), translated where the back link shows it.
          sessionStorage.setItem("voltar", JSON.stringify({
            hash: hashWithParam(host.param, ""), label: host.label || N_("Voltar"), scroll: window.scrollY,
          }));
        } catch { /* storage off */ }
      }
      teardown();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (!activeUid) return;
    if (document.querySelector("dialog[open]")) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const field = e.target instanceof Element
      ? e.target.closest("input, textarea, select, [contenteditable]")
      : null;
    if (e.key === "Escape") {
      e.preventDefault();
      if (field) {
        field.blur();
        return;
      }
      closeDrawer();
      return;
    }
    if (field) return;
    const key = e.key.toLowerCase();
    if (key === "j") { e.preventDefault(); step(1); }
    else if (key === "k") { e.preventDefault(); step(-1); }
  });

  const onNav = () => syncFromUrl();
  window.addEventListener("popstate", onNav);
  window.addEventListener("hashchange", onNav);
}

function getList() {
  try {
    return (host?.getList?.() || []).filter(Boolean);
  } catch {
    return [];
  }
}

function highlightRow(uid, scroll = false) {
  document.querySelectorAll("tr.drawer-active").forEach((r) => r.classList.remove("drawer-active"));
  if (!uid) return;
  const row = document.querySelector(`tr[data-uid="${CSS.escape(uid)}"]`);
  if (row) {
    row.classList.add("drawer-active");
    if (scroll) row.scrollIntoView({ block: "nearest" });
  }
}

function drawHead() {
  if (!headEl || !activeUid) return;
  const list = getList();
  const idx = list.indexOf(activeUid);
  const hasList = list.length > 1 && idx >= 0;
  drawerEl.setAttribute("aria-label", t("Dossiê da pessoa"));
  mount(headEl, html`
    <div class="drawer-nav">
      ${hasList ? html`
        <button class="btn sm ghost" type="button" data-drawer-prev ${idx <= 0 ? "disabled" : ""} title="${t("Pessoa anterior (K)")}" aria-label="${t("Pessoa anterior")}">${icon("arrowLeft")}<span class="kbd">K</span></button>
        <span class="muted small num drawer-pos">${idx + 1} / ${list.length}</span>
        <button class="btn sm ghost" type="button" data-drawer-next ${idx >= list.length - 1 ? "disabled" : ""} title="${t("Próxima pessoa (J)")}" aria-label="${t("Próxima pessoa")}"><span class="kbd">J</span>${icon("arrowRight")}</button>
      ` : html`<span class="muted small">${t("Dossiê")}</span>`}
    </div>
    <div class="drawer-head-actions">
      <a class="btn sm ghost" href="#/p/${activeUid}" data-drawer-full title="${t("Abrir o dossiê em tela cheia")}">${icon("external")}${t("Abrir em tela cheia")}</a>
      <button class="btn sm ghost" type="button" data-drawer-close title="${t("Fechar (Esc)")}" aria-label="${t("Fechar")}">${icon("x")}</button>
    </div>`);
}

function step(delta) {
  if (!activeUid) return;
  const list = getList();
  const idx = list.indexOf(activeUid);
  if (idx < 0) return;
  const next = list[idx + delta];
  if (!next) return;
  openDrawer(next, { push: false, scrollRow: true });
}

function teardown() {
  seq += 1;
  if (personCleanup) { try { personCleanup(); } catch { /* ignore */ } }
  personCleanup = null;
  activeUid = null;
  highlightRow(null);
  if (drawerEl) {
    drawerEl.hidden = true;
    delete drawerEl.dataset.uid;
    delete drawerEl.dataset.loaded;
  }
  if (backdropEl) backdropEl.hidden = true;
  if (bodyEl) bodyEl.replaceChildren();
  document.body.classList.remove("drawer-open");
}

/** Close the drawer; removes its URL parameter unless `syncUrl` is false.
 *  When this drawer session pushed onto browser history, goes back cleanly so
 *  no stray entry remains; otherwise replaces the URL in place. */
export function closeDrawer({ syncUrl = true } = {}) {
  const wasOpen = Boolean(activeUid);
  const currentHost = host;
  teardown();
  if (syncUrl && currentHost && currentPath() === currentHost.path) {
    const target = hashWithParam(currentHost.param, "");
    const st = history.state;
    if (st && st.drawer === SESSION && st.base === target && Number(st.depth) > 0) {
      closingBack = true;
      history.go(-Number(st.depth));
    } else if (target !== location.hash) {
      history.replaceState(null, "", target);
    }
  }
  if (wasOpen) currentHost?.onClose?.();
}

/** Open the side-panel dossier for `uid` using the registered view host (or explicit opts). */
export async function openDrawer(uid, opts = {}) {
  if (!uid) return;
  ensureDom();
  closingBack = false;
  const wasClosed = !activeUid;
  const mySeq = ++seq;
  if (personCleanup) { try { personCleanup(); } catch { /* ignore */ } }
  personCleanup = null;
  activeUid = uid;

  const h = host;
  if (h && currentPath() === h.path) {
    const target = hashWithParam(h.param, uid);
    if (target !== location.hash) {
      const shouldPush = opts.push !== undefined ? opts.push : wasClosed;
      if (shouldPush) {
        const prev = history.state;
        const inSession = prev && prev.drawer === SESSION;
        const base = inSession ? prev.base : hashWithParam(h.param, "");
        const depth = inSession ? Number(prev.depth || 1) + 1 : 1;
        history.pushState({ drawer: SESSION, depth, base }, "", target);
      } else {
        history.replaceState(history.state, "", target);
      }
    }
  }

  backdropEl.hidden = false;
  drawerEl.hidden = false;
  drawerEl.dataset.uid = uid;
  drawerEl.dataset.loaded = "";
  document.body.classList.add("drawer-open");
  drawHead();
  highlightRow(uid, Boolean(opts.scrollRow));
  h?.onOpen?.(uid);

  const root = document.createElement("div");
  bodyEl.replaceChildren(root);
  bodyEl.scrollTop = 0;
  mount(root, html`<div class="loading">${t("Carregando…")}</div>`);

  try {
    const cleanup = await person.render(root, [uid], opts.ctx || h?.ctx, {
      drawer: true,
      onUid: (liveUid) => {
        if (mySeq !== seq || !liveUid || liveUid === activeUid) return;
        activeUid = liveUid;
        drawerEl.dataset.uid = liveUid;
        if (h && currentPath() === h.path) {
          const target = hashWithParam(h.param, liveUid);
          if (target !== location.hash) history.replaceState(history.state, "", target);
        }
        drawHead();
      },
      onReload: (liveUid) => {
        if (mySeq !== seq) return;
        const keepTop = bodyEl.scrollTop;
        openDrawer(liveUid || activeUid, { push: false }).then(() => {
          if (bodyEl) bodyEl.scrollTop = keepTop;
        });
      },
      onOpenUid: (otherUid) => openDrawer(otherUid, { push: true }),
    });
    if (mySeq !== seq) {
      try { cleanup?.(); } catch { /* ignore */ }
      return;
    }
    personCleanup = cleanup || null;
    drawerEl.dataset.loaded = activeUid;
  } catch (err) {
    if (mySeq !== seq) return;
    mount(root, html`<div class="empty error-box">${icon("alert")}<p>${t("Algo falhou ao carregar o dossiê.")}</p><p class="muted">${err.message}</p></div>`);
  }
}

/** Re-render header counts/arrows after the underlying list changes (e.g. a row was removed). */
export function refreshDrawerNav() {
  if (activeUid) {
    drawHead();
    highlightRow(activeUid);
  }
}

/** The person of the link just clicked (inside `within`), when a plain click is to open the side
 *  panel; null for anything else, and with Ctrl, Shift... (a new tab, as the browser does). */
export function plainPersonLink(e, within = "") {
  const link = e.ctrlKey || e.metaKey || e.shiftKey || e.altKey ? null : e.target.closest(`${within} a[href^="#/p/"]`);
  return link?.getAttribute("href").match(/^#\/p\/([\w-]+)$/)?.[1] || null;
}

/** Currently open person uid in the drawer, or null. */
export function activeDrawerUid() {
  return activeUid;
}

function syncFromUrl() {
  if (closingBack) {
    closingBack = false;
    if (!activeUid) return;
  }
  if (!host) {
    if (activeUid) teardown();
    return;
  }
  if (currentPath() !== host.path) {
    if (activeUid) teardown();
    return;
  }
  const wanted = hashQuery().get(host.param) || "";
  if (wanted && wanted !== activeUid) {
    openDrawer(wanted, { push: false });
  } else if (!wanted && activeUid) {
    closeDrawer({ syncUrl: false });
  }
}

/** Register the current screen as a drawer host and open the drawer if its URL param is set.
 *  Returns a cleanup function to invoke when the view unmounts. */
export function bindDrawer(config) {
  ensureDom();
  const mine = { param: "p", ...config };
  host = mine;
  const wanted = currentPath() === mine.path ? (hashQuery().get(mine.param) || "") : "";
  if (wanted) openDrawer(wanted, { push: false });
  else if (activeUid) teardown();
  return () => {
    if (host === mine) {
      host = null;
      teardown();
    }
  };
}
