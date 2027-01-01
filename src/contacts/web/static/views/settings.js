// Preferences: compact, searchable, collapsible user rules (settings.py) with live apply.
import { $, $$, api, html, icon, mount, num, renderMsg, t, tn, toast, waitJob } from "../lib.js";
import { mountDemoCard } from "./demo_card.js";
import { mountOwnAddresses } from "./own_addresses.js";
import { mountOwnData } from "./own_data.js";
import { mountPhoneCard } from "./phone_card.js";

const YES_NO = (v) => (v ? t("ligado") : t("desligado"));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const plain = (s) => String(s || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

function shown(s, v) {
  if (s.kind === "bool") return YES_NO(v);
  if (s.kind === "multi" || s.kind === "order") {
    const label = Object.fromEntries(s.choices.map((c) => [c.value, c.label]));
    const sep = s.kind === "order" ? " → " : ", ";
    return v.length ? v.map((x) => label[x] || x).join(sep) : t("nenhum");
  }
  if (s.kind === "choice") return s.choices.find((c) => c.value === v)?.label || v;
  if (s.kind === "list") return v.length ? v.join(", ") : t("vazio");
  if (s.kind === "text" && !v) return t("vazio");
  return String(v);
}

function control(s, v) {
  const id = `set-${s.key.replace(/\W/g, "-")}`;
  switch (s.kind) {
    case "bool":
      return html`<label class="check set-switch"><input type="checkbox" id="${id}" data-key="${s.key}" ${v ? "checked" : ""}> <span>${s.label}</span></label>`;
    case "int":
      return html`<label class="field"><span class="set-label">${s.label}</span><input type="number" id="${id}" data-key="${s.key}" value="${v}"
        ${s.low != null ? html`min="${s.low}"` : ""} ${s.high != null ? html`max="${s.high}"` : ""} step="1" class="set-number"></label>`;
    case "choice":
      return html`<label class="field"><span class="set-label">${s.label}</span><select id="${id}" data-key="${s.key}">${s.choices.map((c) =>
        html`<option value="${c.value}" ${c.value === v ? "selected" : ""}>${c.label}</option>`)}</select></label>`;
    case "multi":
      return html`<fieldset class="set-multi" data-key="${s.key}"><legend>${s.label}</legend><div class="row">${s.choices.map((c) =>
        html`<label class="check"><input type="checkbox" value="${c.value}" ${v.includes(c.value) ? "checked" : ""}> ${c.label}</label>`)}</div></fieldset>`;
    case "order": {
      const byVal = Object.fromEntries(s.choices.map((c) => [c.value, c]));
      const ordered = [...v.filter((x) => byVal[x]).map((x) => byVal[x]), ...s.choices.filter((c) => !v.includes(c.value))];
      return html`<fieldset class="set-multi set-order" data-key="${s.key}"><legend>${s.label}</legend><div class="set-order-list">${ordered.map((c) =>
        html`<div class="set-order-row" data-order-val="${c.value}"><label class="check"><input type="checkbox" value="${c.value}" ${v.includes(c.value) ? "checked" : ""}> ${c.label}</label><span class="set-order-btns"><button type="button" class="btn ghost sm" data-move="-1" title="${t("Subir")}" aria-label="${t("Subir")}">↑</button><button type="button" class="btn ghost sm" data-move="1" title="${t("Descer")}" aria-label="${t("Descer")}">↓</button></span></div>`)}</div></fieldset>`;
    }
    case "list":
      return html`<label class="field"><span class="set-label">${s.label}</span><textarea id="${id}" data-key="${s.key}" rows="${Math.min(5, Math.max(2, v.length + 1))}"
        placeholder="${s.example ? t("uma por linha, ex.: {example}", { example: s.example }) : t("uma por linha")}">${v.join("\n")}</textarea></label>`;
    default:
      return html`<label class="field"><span class="set-label">${s.label}</span><input type="text" id="${id}" data-key="${s.key}" value="${v}" ${s.example ? html`placeholder="${s.example}"` : ""}></label>`;
  }
}

function readControl(s, root) {
  if (s.kind === "multi" || s.kind === "order") {
    return $$(`fieldset[data-key="${s.key}"] input:checked`, root).map((i) => i.value);
  }
  const el = $(`[data-key="${s.key}"]`, root);
  if (!el) return s.value;
  if (s.kind === "bool") return el.checked;
  if (s.kind === "int") return el.value === "" ? el.value : Number(el.value);
  if (s.kind === "list") return el.value.split("\n").map((x) => x.trim()).filter(Boolean);
  return el.value;
}

function statusMarkup(activeJob, applySteps, notice) {
  if (activeJob && activeJob.status === "running") {
    const frac = activeJob.total ? activeJob.done / activeJob.total : null;
    const text = renderMsg(activeJob.detail || activeJob.label);
    return html`<div class="jobbar" role="status">
      <span class="spin" aria-hidden="true"></span>
      <span class="jobbar-text">${text}${activeJob.total ? ` (${num(activeJob.done)}/${num(activeJob.total)})` : ""}</span>
      ${frac != null ? html`<span class="meter"><span style="width:${(100 * frac).toFixed(1)}%"></span></span>` : html`<span style="flex:1"></span>`}
      <span class="muted small">${t("um trabalho por vez · pode sair desta tela")}</span>
    </div>`;
  }
  if (applySteps && applySteps.length) {
    const nOnline = applySteps.filter((st) => st.online).length;
    const onlineNote = nOnline < applySteps.length
      ? t("Só as etapas marcadas saem desta máquina; as outras rodam só aqui.")
      : tn(nOnline,
        "Esta etapa sai desta máquina; cada pedido fica registrado.",
        "Estas etapas saem desta máquina; cada pedido fica registrado.");
    return html`<section class="card set-applied" role="status">
      <div class="card-head">
        <h2>${t("Preferências salvas")}</h2>
        <span class="hint">${tn(applySteps.length, "{n} etapa para atualizar", "{n} etapas para atualizar")}</span>
      </div>
      <p class="tag-note">${t("Para refletir nos dados já calculados:")}</p>
      <ul class="set-apply-list">${applySteps.map((st) => html`<li>
        <span>${renderMsg(st.label)}</span>${st.online ? html` <span class="flag warn" data-online-badge title="${t("Esta etapa faz pedidos à internet; cada saída fica registrada no banco")}">${t("consulta a internet")}</span>` : ""}
      </li>`)}</ul>
      ${nOnline ? html`<p class="tag-note set-online-note">${icon("alert")} ${onlineNote}</p>` : ""}
      <div class="row" style="margin-top:10px">
        <button class="btn primary" type="button" id="set-apply">${icon("refresh")}${t("Aplicar as mudanças")}</button>
        <button class="btn ghost sm" type="button" data-dismiss-apply>${t("Agora não")}</button>
      </div>
    </section>`;
  }
  if (applySteps && !applySteps.length) {
    return html`<div class="jobbar good" role="status">
      ${icon("check")}
      <span class="jobbar-text">${t("Preferências salvas — já estão valendo.")}</span>
      <button class="btn sm ghost" type="button" data-dismiss-apply aria-label="${t("Fechar")}">${icon("x")}</button>
    </div>`;
  }
  if (notice) {
    return html`<div class="jobbar ${notice.bad ? "bad" : "good"}" role="status">
      ${icon(notice.bad ? "alert" : "check")}
      <span class="jobbar-text">${notice.text}</span>
      <button class="btn sm ghost" type="button" data-dismiss-apply aria-label="${t("Fechar")}">${icon("x")}</button>
    </div>`;
  }
  return "";
}

export async function render(el) {
  const ac = new AbortController();
  let d = await api.get("/api/preferences");
  if (!el.isConnected) return () => ac.abort();
  let draft = new Map(d.settings.map((s) => [s.key, s.value]));
  let query = "";
  let changedOnly = false;
  let applySteps = null;
  let activeJob = d.running_job || null;
  let notice = null;
  let following = null;
  let openGroups = null;

  const byKey = () => Object.fromEntries(d.settings.map((s) => [s.key, s]));
  const currentVal = (s) => (draft.has(s.key) ? draft.get(s.key) : s.value);
  const isChanged = (s) => !same(currentVal(s), s.default);
  const isDirty = (s) => !same(currentVal(s), s.value);
  const subText = (n) => (n
    ? tn(n, "{n} mudada do padrão · em {file}, só nesta máquina", "{n} mudadas do padrão · em {file}, só nesta máquina", { file: d.file })
    : t("todas no padrão · em {file}, só nesta máquina", { file: d.file }));

  const defaultOpen = () => {
    const open = new Set();
    d.groups.forEach((g, idx) => {
      const items = d.settings.filter((s) => s.group === g.key);
      if (idx === 0 || items.some((s) => isChanged(s) || s.problem)) open.add(g.key);
    });
    return open;
  };
  openGroups = defaultOpen();

  function itemMarkup(s) {
    if (s.key === "me") {   // its own editor (own_addresses.js), drawn once and kept across redraws
      return html`<div class="set-item" data-item="${s.key}" data-group="${s.group}"><div id="set-own-addresses-slot"></div></div>`;
    }
    const v = currentVal(s);
    const changed = !same(v, s.default);
    const applyHint = s.apply_label ? t("aplica ao {action}", { action: renderMsg(s.apply_label) }) : t("vale na hora");
    return html`<div class="set-item ${s.problem ? "set-bad" : ""}" data-item="${s.key}" data-group="${s.group}">
      <div class="set-item-top">
        <div class="set-control">${control(s, v)}</div>
        <span class="pill set-changed-pill" data-changed-badge="${s.key}" ${changed ? "" : "hidden"}>${t("mudado")}</span>
      </div>
      <p class="tag-note">${s.help}</p>
      <p class="tag-note set-meta">
        <span data-default-wrap="${s.key}" ${changed ? "" : "hidden"}>${t("padrão: {value}", { value: shown(s, s.default) })} · <button class="btn ghost sm" type="button" data-default="${s.key}">${t("voltar ao padrão")}</button> · </span>
        <span>${applyHint}</span>
      </p>
      ${s.problem ? html`<p class="tag-note set-problem">${icon("alert")} ${t("No arquivo havia um valor inválido ({problem}); vale o padrão.", { problem: renderMsg(s.problem) })}</p>` : ""}
    </div>`;
  }

  function updateStatus() {
    const slot = $("#set-status", el);
    if (slot) mount(slot, statusMarkup(activeJob, applySteps, notice));
  }

  function syncCountsAndFilters() {
    const needle = plain(query.trim());
    const groupsBy = Object.fromEntries(d.groups.map((g) => [g.key, g]));
    let totalChanged = 0;
    let totalDirty = 0;
    let visibleGroups = 0;

    for (const g of d.groups) {
      const items = d.settings.filter((s) => s.group === g.key);
      let groupChanged = 0;
      let groupVisible = 0;
      const gPlain = plain(`${g.label} ${g.help}`);
      for (const s of items) {
        const ch = isChanged(s);
        if (ch) { totalChanged += 1; groupChanged += 1; }
        if (isDirty(s)) totalDirty += 1;

        const itemEl = $(`.set-item[data-item="${CSS.escape(s.key)}"]`, el);
        if (!itemEl) continue;
        const badge = $(`[data-changed-badge="${CSS.escape(s.key)}"]`, itemEl);
        const defWrap = $(`[data-default-wrap="${CSS.escape(s.key)}"]`, itemEl);
        if (badge) badge.hidden = !ch;
        if (defWrap) defWrap.hidden = !ch;

        const hay = plain(`${s.label} ${s.help} ${s.key}`) + " " + gPlain;
        const matches = (!needle || hay.includes(needle)) && (!changedOnly || ch);
        itemEl.hidden = !matches;
        if (matches) groupVisible += 1;
      }

      const groupEl = $(`#grupo-${CSS.escape(g.key)}`, el);
      if (groupEl) {
        groupEl.hidden = groupVisible === 0;
        if ((needle || changedOnly) && groupVisible > 0) groupEl.open = true;
        else if (!needle && !changedOnly) groupEl.open = openGroups.has(g.key);
        const gPill = $(`[data-group-changed="${CSS.escape(g.key)}"]`, groupEl);
        if (gPill) {
          gPill.hidden = groupChanged === 0;
          gPill.textContent = tn(groupChanged, "{n} mudada", "{n} mudadas");
        }
      }
      const tocBtn = $(`[data-jump="${CSS.escape(g.key)}"]`, el);
      if (tocBtn) {
        tocBtn.classList.toggle("dim", groupVisible === 0);
        const tPill = $(`[data-toc-changed="${CSS.escape(g.key)}"]`, tocBtn);
        if (tPill) {
          tPill.hidden = groupChanged === 0;
          tPill.textContent = String(groupChanged);
        }
      }
      if (groupVisible > 0) visibleGroups += 1;
    }

    const emptyBox = $("#set-empty", el);
    if (emptyBox) emptyBox.hidden = visibleGroups > 0;

    const changedBtn = $("#set-changed-only", el);
    if (changedBtn) {
      changedBtn.classList.toggle("on", changedOnly);
      changedBtn.setAttribute("aria-pressed", String(changedOnly));
      const countEl = $(".set-count", changedBtn);
      if (countEl) countEl.textContent = String(totalChanged);
    }

    const sub = $("#set-sub", el);
    if (sub) sub.textContent = subText(totalChanged);

    const saveBtn = $("#set-save", el);
    if (saveBtn) {
      mount(saveBtn, html`${icon("check")}${totalDirty ? t("Salvar ({n})", { n: num(totalDirty) }) : t("Salvar")}`);
    }

    const toggleAll = $("#set-toggle-all", el);
    if (toggleAll) {
      const visible = $$("details.set-group", el).filter((det) => !det.hidden);
      const allOpen = visible.length > 0 && visible.every((det) => det.open);
      toggleAll.textContent = t(allOpen ? "Recolher todas" : "Expandir todas");
    }
    void groupsBy;
  }

  // Demonstration mode (sample or disguised archive) and, inside the desktop app, where the data is kept.
  const demoCard = document.createElement("div");
  mountDemoCard(demoCard, ac.signal, { allowDisguised: true });
  const ownData = document.createElement("div");
  mountOwnData(ownData, ac.signal);
  const phoneCard = document.createElement("div");
  let phoneShown = false;
  mountPhoneCard(phoneCard, ac.signal).then((shown) => {
    phoneShown = shown;
    $("#set-toc-phone", el)?.toggleAttribute("hidden", !shown);
  });
  // The owner's own addresses: written at once, outside the "Salvar" of the other preferences.
  const ownAddresses = document.createElement("div");
  const meSetting = d.settings.find((s) => s.key === "me");
  const ownAddressesCtl = mountOwnAddresses(ownAddresses, ac.signal, {
    help: meSetting?.help || "",
    example: meSetting?.example || "",
    onSeeds: (seeds) => {
      const s = d.settings.find((x) => x.key === "me");
      if (!s) return;
      s.value = seeds;
      draft.set("me", seeds);
      syncCountsAndFilters();
    },
    onApply: applyOwnAddresses,
  });

  function draw() {
    const changedTotal = d.settings.filter(isChanged).length;
    mount(el, html`<div class="page">
      <div class="page-head">
        <div>
          <h1>${t("Preferências")}</h1>
          <p class="sub" id="set-sub">${subText(changedTotal)}</p>
        </div>
        <div class="actions">
          <button class="btn primary" type="button" id="set-save">${icon("check")}${t("Salvar")}</button>
        </div>
      </div>

      <div id="set-status">${statusMarkup(activeJob, applySteps, notice)}</div>

      ${d.problems.length ? html`<p class="tag-note set-problem">${icon("alert")} ${tn(d.problems.length, "{n} valor do arquivo foi ignorado; veja abaixo.", "{n} valores do arquivo foram ignorados; veja abaixo.")}</p>` : ""}

      <div class="set-toolbar">
        <label class="search set-search">${icon("search")}<input type="search" id="set-search" value="${query}" placeholder="${t("Buscar preferência…")}" autocomplete="off" aria-label="${t("Buscar preferência")}"></label>
        <button class="btn sm ${changedOnly ? "on" : ""}" type="button" id="set-changed-only" aria-pressed="${changedOnly}">
          ${t("Só o que eu mudei")} <span class="pill set-count num">${changedTotal}</span>
        </button>
        <button class="btn ghost sm" type="button" id="set-toggle-all">${t("Expandir todas")}</button>
      </div>

      <div class="set-layout">
        <nav class="set-toc" aria-label="${t("Seções das preferências")}">
          ${d.groups.map((g) => {
            const nCh = d.settings.filter((s) => s.group === g.key && isChanged(s)).length;
            return html`<button type="button" class="set-toc-item" data-jump="${g.key}">
              <span class="set-toc-label">${g.label}</span>
              <span class="pill set-changed-pill num" data-toc-changed="${g.key}" ${nCh ? "" : "hidden"}>${nCh}</span>
            </button>`;
          })}
          <button type="button" class="set-toc-item" id="set-toc-phone" data-jump-card="phone-card" ${phoneShown ? "" : "hidden"}>
            <span class="set-toc-label">iPhone</span>
          </button>
          <button type="button" class="set-toc-item" data-jump-card="demo-card">
            <span class="set-toc-label">${t("Demonstração")}</span>
          </button>
        </nav>

        <div class="stack set-groups">
          ${d.groups.map((g) => {
            const items = d.settings.filter((s) => s.group === g.key);
            const nCh = items.filter(isChanged).length;
            const isOpen = openGroups.has(g.key);
            return html`<details class="card set-group" id="grupo-${g.key}" data-group="${g.key}" ${isOpen ? "open" : ""}>
              <summary class="set-group-head">
                <span class="set-group-title">
                  <span class="set-caret" aria-hidden="true">▸</span>
                  <h2>${g.label}</h2>
                  <span class="tag-note num">${items.length}</span>
                </span>
                <span class="pill set-changed-pill num" data-group-changed="${g.key}" ${nCh ? "" : "hidden"}>${tn(nCh, "{n} mudada", "{n} mudadas")}</span>
              </summary>
              <p class="tag-note set-group-help">${g.help}</p>
              <div class="set-list">${items.map(itemMarkup)}</div>
            </details>`;
          })}
          <div class="card empty" id="set-empty" hidden>
            <p>${t("Nenhuma preferência encontrada com esse filtro.")}</p>
            <button class="btn sm" type="button" id="set-clear-filters">${t("Mostrar todas")}</button>
          </div>
          <div id="set-phone-slot"></div>
          <div id="set-demo-slot"></div>
          <div id="set-own-data-slot"></div>
        </div>
      </div>
    </div>`);
    $("#set-phone-slot", el).replaceWith(phoneCard);
    $("#set-demo-slot", el).replaceWith(demoCard);
    $("#set-own-data-slot", el).replaceWith(ownData);   // drawn once, kept across redraws
    $("#set-own-addresses-slot", el)?.replaceWith(ownAddresses);
    syncCountsAndFilters();
  }

  const isOwnJob = (j) => j?.meta?.kind === "settings" || j?.meta?.kind === "rebuild";

  async function follow(id) {
    if (following === id || ac.signal.aborted) return;
    following = id;
    try {
      const finished = await waitJob(id, (j) => {
        if (ac.signal.aborted) return;
        activeJob = j;
        updateStatus();
      }, { every: 600, signal: ac.signal });
      if (ac.signal.aborted || !finished) return;
      activeJob = null;
      if (isOwnJob(finished)) {
        if (finished.status === "done") {
          ownAddressesCtl.refresh({ applied: true });
          applySteps = null;
          notice = { bad: false, text: renderMsg(finished.result?.message) || t("Mudanças aplicadas.") };
          toast(t("Mudanças aplicadas."));
        } else {
          notice = { bad: true, text: t("Não concluiu: {error}", { error: finished.error || t("erro") }) };
          toast(notice.text, "bad");
        }
      }
      updateStatus();
    } catch (err) {
      if (ac.signal.aborted) return;
      activeJob = null;
      notice = { bad: true, text: err.message };
      updateStatus();
    } finally {
      following = null;
    }
  }

  async function save(only = null) {
    const values = {};
    for (const s of d.settings) {
      const v = s.key === only ? s.default : currentVal(s);
      if (!same(v, s.value)) values[s.key] = v;
    }
    if (!Object.keys(values).length) { toast(t("Nada mudou.")); return; }
    notice = null;
    try {
      const r = await api.post("/api/preferences", { values });
      d = r;
      draft = new Map(d.settings.map((s) => [s.key, s.value]));
      applySteps = r.apply_steps || [];
      if (r.running_job) activeJob = r.running_job;
      draw();
      window.scrollTo({ top: 0, behavior: "smooth" });
      toast(tn(r.changed.length, "Preferência salva.", "{n} preferências salvas."));
      const iface = d.settings.find((s) => s.key === "interface_language")?.value;
      if (r.changed.includes("interface_language") || (r.changed.includes("language") && iface === "auto")) {
        window.dispatchEvent(new CustomEvent("set-locale"));
      }
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  async function applyOwnAddresses() {
    notice = null;
    try {
      const { job } = await api.post("/api/people/rebuild", { identify: true });
      const applying = t("Aplicando mudanças…");
      activeJob = { id: job, label: applying, detail: applying, status: "running", done: 0, total: 0 };
      updateStatus();
      $("#set-status", el)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      follow(job);
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  async function applyChanges() {
    if (!applySteps || !applySteps.length) return;
    notice = null;
    try {
      const { job } = await api.post("/api/preferences/apply", { steps: applySteps.map((s) => s.step) });
      const applying = t("Aplicando mudanças…");
      activeJob = { id: job, label: applying, detail: applying, status: "running", done: 0, total: applySteps.length };
      updateStatus();
      follow(job);
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  draw();
  if (activeJob && activeJob.status === "running") {
    follow(activeJob.id);
  }

  const handleEdit = (e) => {
    const target = e.target;
    if (target.id === "set-search") {
      query = target.value;
      syncCountsAndFilters();
      return;
    }
    const holder = target.closest("[data-key]");
    if (!holder) return;
    const s = byKey()[holder.dataset.key];
    if (!s) return;
    draft.set(s.key, readControl(s, el));
    syncCountsAndFilters();
  };

  el.addEventListener("input", handleEdit);
  el.addEventListener("change", handleEdit);

  el.addEventListener("toggle", (e) => {
    const det = e.target;
    if (!det.matches || !det.matches("details.set-group")) return;
    if (!query.trim() && !changedOnly) {
      if (det.open) openGroups.add(det.dataset.group);
      else openGroups.delete(det.dataset.group);
    }
    const toggleAll = $("#set-toggle-all", el);
    if (toggleAll) {
      const visible = $$("details.set-group", el).filter((g) => !g.hidden);
      toggleAll.textContent = t(visible.length > 0 && visible.every((g) => g.open) ? "Recolher todas" : "Expandir todas");
    }
  }, true);

  el.addEventListener("click", (e) => {
    if (e.target.closest("#set-save")) { save(); return; }
    if (e.target.closest("#set-apply")) { applyChanges(); return; }
    if (e.target.closest("[data-dismiss-apply]")) { applySteps = null; notice = null; updateStatus(); return; }
    const move = e.target.closest("[data-move]");
    if (move) {
      const row = move.closest(".set-order-row");
      const holder = move.closest("[data-key]");
      if (row && holder) {
        const delta = Number(move.dataset.move);
        if (delta < 0 && row.previousElementSibling) row.parentNode.insertBefore(row, row.previousElementSibling);
        else if (delta > 0 && row.nextElementSibling) row.parentNode.insertBefore(row.nextElementSibling, row);
        const s = byKey()[holder.dataset.key];
        if (s) {
          draft.set(s.key, readControl(s, el));
          syncCountsAndFilters();
        }
      }
      return;
    }
    const back = e.target.closest("[data-default]");
    if (back) { save(back.dataset.default); return; }

    if (e.target.closest("#set-changed-only")) {
      changedOnly = !changedOnly;
      syncCountsAndFilters();
      return;
    }
    if (e.target.closest("#set-clear-filters")) {
      query = "";
      changedOnly = false;
      const input = $("#set-search", el);
      if (input) input.value = "";
      syncCountsAndFilters();
      return;
    }
    if (e.target.closest("#set-toggle-all")) {
      const visible = $$("details.set-group", el).filter((g) => !g.hidden);
      const shouldOpen = !visible.every((g) => g.open);
      for (const g of visible) {
        g.open = shouldOpen;
        if (shouldOpen) openGroups.add(g.dataset.group);
        else openGroups.delete(g.dataset.group);
      }
      syncCountsAndFilters();
      return;
    }
    const jumpCard = e.target.closest("[data-jump-card]");
    if (jumpCard) {
      const target = $(`#${CSS.escape(jumpCard.dataset.jumpCard)}`, el);
      if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    const jump = e.target.closest("[data-jump]");
    if (jump) {
      const key = jump.dataset.jump;
      if (query.trim() || changedOnly) {
        const groupEl = $(`#grupo-${CSS.escape(key)}`, el);
        if (groupEl && groupEl.hidden) {
          query = "";
          changedOnly = false;
          const input = $("#set-search", el);
          if (input) input.value = "";
        }
      }
      openGroups.add(key);
      syncCountsAndFilters();
      const target = $(`#grupo-${CSS.escape(key)}`, el);
      if (target) {
        target.open = true;
        target.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
  });

  return () => { ac.abort(); };
}
