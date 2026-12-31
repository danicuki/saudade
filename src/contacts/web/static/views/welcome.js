// First-run onboarding and add-data assistant (#/welcome and #/sources/add).
// Four numbered steps: 1. Welcome, 2. Your data, 3. Build, 4. Ready.
import {
  $, api, copyText, currentLang, currentTag, date, hashQuery, html, icon, mount, N_, num, renderMsg,
  setHashQuery, t, tHtml, tn, toast, waitJob,
} from "../lib.js";
import { langDecided } from "../i18n.js";
import { openSampleDemo } from "./demo_card.js";
import { jobMarkup } from "./sources.js";

const SOURCE_ICON = {
  gmail: "email",
  contacts: "people",
  linkedin: "linkedin",
  facebook: "facebook",
  instagram: "instagram",
  twitter: "twitter",
  telegram: "telegram",
  signal: "signal",
  whatsapp: "whatsapp",
  icq: "icq",
};

const REASON_HELP = {
  not_a_zip: N_("Este arquivo não é um .zip válido ou o download ainda não terminou. Confira se o download acabou e envie novamente."),
  no_mail_in_takeout: N_("Este arquivo é do Google Takeout, mas não traz os e-mails do Gmail. No Google Takeout, marque \"E-mail\" (\"Mail\") e peça uma nova exportação."),
  takeout_part: N_("Este arquivo é uma parte de um Google Takeout dividido e o arquivo .mbox não está nesta parte. Envie a parte que contém o .mbox (dica: escolha pacotes de 50 GB para vir num arquivo só)."),
  multiple_mboxes: N_("Este arquivo .zip contém mais de uma caixa de e-mail (.mbox). Envie um arquivo .zip por conta."),
  facebook_json: N_("Esta exportação do Facebook está em formato JSON. Peça novamente escolhendo o formato HTML, que é o formato lido pelo Saudade."),
  whatsapp_no_chat_text: N_("Este arquivo .zip do WhatsApp traz apenas arquivos de mídia e não contém o arquivo .txt da conversa. No WhatsApp, toque em \"Exportar conversa\" e escolha \"Sem mídia\"."),
  empty: N_("Este arquivo está vazio (0 bytes)."),
  unknown: N_("Não foi possível reconhecer de qual serviço é este arquivo. Abra o guia da fonte desejada para conferir qual arquivo baixar."),
};

// Why a file was not taken, as a whole sentence; some reasons carry numbers.
function refusalText(p) {
  if (p.reason === "instagram_media_only") {
    return tn(p.detail?.media_files || 0,
      "Este arquivo é do Instagram, mas só traz mídia ({n} foto, vídeo ou áudio): as conversas e as listas de seguidores não estão nele, e por isso ele não é usado. Elas vêm em outro arquivo .zip do mesmo download: envie esse. Se o download veio num arquivo só, peça de novo escolhendo \"Todas as informações disponíveis\", período \"Desde o início\" e formato \"JSON\".",
      "Este arquivo é do Instagram, mas só traz mídia ({n} fotos, vídeos e áudios): as conversas e as listas de seguidores não estão nele, e por isso ele não é usado. Elas vêm em outro arquivo .zip do mesmo download: envie esse. Se o download veio num arquivo só, peça de novo escolhendo \"Todas as informações disponíveis\", período \"Desde o início\" e formato \"JSON\".");
  }
  return t(REASON_HELP[p.reason] || REASON_HELP.unknown);
}

const WA_LOCAL_ERRORS = {
  whatsapp_no_permission: N_("O macOS não deixou o Saudade ler o WhatsApp deste Mac. Quando o macOS perguntar se o Saudade pode acessar dados de outros apps, clique em Permitir. Se você recusou, feche o Saudade, abra de novo e tente outra vez."),
  whatsapp_not_installed: N_("O WhatsApp para Mac não foi encontrado neste computador. Use o passo a passo acima para exportar as conversas pelo celular."),
};

const FOLDER_HELP = N_("Isto é uma pasta: o navegador descompactou o arquivo que você baixou. Arraste o arquivo .zip original (procure também no Lixo) ou compacte a pasta de novo. No caso do Gmail, abra a pasta e arraste o arquivo que termina em .mbox.");

const STEP_LABELS = [
  [1, N_("Boas-vindas")],
  [2, N_("Seus dados")],
  [3, N_("Montar")],
  [4, N_("Pronto")],
];

function fmtGb(bytes, digits = 2) {
  const gb = Math.max(0, Number(bytes || 0)) / (1024 ** 3);
  return new Intl.NumberFormat(currentTag(), {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(gb);
}

function fmtSize(bytes) {
  const b = Math.max(0, Number(bytes || 0));
  if (b >= 1024 ** 3) return t("{n} GB", { n: fmtGb(b, 2) });
  if (b >= 1024 ** 2) {
    const mb = new Intl.NumberFormat(currentTag(), { maximumFractionDigits: 1 }).format(b / (1024 ** 2));
    return t("{n} MB", { n: mb });
  }
  const kb = new Intl.NumberFormat(currentTag(), { maximumFractionDigits: 0 }).format(Math.max(1, Math.round(b / 1024)));
  return t("{n} KB", { n: kb });
}

function uploadViaXhr(file, hint, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const qs = new URLSearchParams({ name: file.name || "arquivo" });
    if (hint) qs.set("hint", hint);
    xhr.open("PUT", `/api/intake/upload?${qs.toString()}`);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    if (langDecided()) xhr.setRequestHeader("X-Contatos-Lang", currentLang());

    xhr.upload.addEventListener("progress", (ev) => {
      if (ev.lengthComputable && onProgress) onProgress(ev.loaded, ev.total);
    });
    xhr.addEventListener("load", () => {
      let payload = null;
      try { payload = JSON.parse(xhr.responseText || "{}"); } catch { payload = null; }
      if (xhr.status === 401) window.dispatchEvent(new Event("needkey"));
      if (xhr.status >= 200 && xhr.status < 300 && payload) {
        resolve({ okHttp: true, payload });
      } else {
        const msg = (payload && payload.error) || t("erro {status}", { status: xhr.status });
        resolve({ okHttp: false, error: msg, code: (payload && payload.code) || "" });
      }
    });
    xhr.addEventListener("error", () => reject(new Error(t("Falha de conexão durante o envio do arquivo."))));
    xhr.addEventListener("abort", () => resolve({ aborted: true }));
    if (onProgress) onProgress(0, file.size || 0, xhr);
    xhr.send(file);
  });
}

export async function render(el, _params, ctx) {
  const ac = new AbortController();
  const basePath = (location.hash.slice(1) || "/welcome").split("?")[0] === "/sources/add" ? "/sources/add" : "/welcome";
  let d = await api.get("/api/intake", null, { signal: ac.signal });
  if (!el.isConnected || ac.signal.aborted) return () => ac.abort();

  let aiInfo = null;
  let aiLoading = false;
  let typedAiHost = "";
  let aiHostError = "";
  let aiHostSaving = false;
  let aiHostBoxOpen = false;
  let aiTerminalOpen = false;
  let aiPullNotice = null;
  let activeJob = d.running_job || null;
  let buildNotice = null;
  let waLocalNotice = null;
  let waVoiceAsk = null; // { voice_files, voice_bytes } once counted, while the person chooses
  let waLocalProbing = false;
  let followingId = null;

  const qStep = Number(hashQuery().get("step") || 0);
  let step = [1, 2, 3, 4].includes(qStep) ? qStep : (
    activeJob && activeJob.status === "running" && activeJob.meta?.kind === "ai_pull" ? 4
      : (activeJob && activeJob.status === "running" && activeJob.meta?.kind === "intake_build") || d.ingest_interrupted ? 3
        : basePath === "/sources/add" ? 2
          : d.first_run ? 1 : 2
  );

  const openCards = new Set();
  for (const s of d.sources || []) {
    if (s.status === "problem") openCards.add(s.key);
  }
  if (activeJob?.meta?.kind === "whatsapp_local") openCards.add("whatsapp");

  const uploadQueue = [];
  let activeUpload = null; // { name, loaded, total, xhr, queued }
  let recognizedItems = []; // [{ id, name, size, kind, detail, mismatchFrom, accountChoice, signalKey }]
  let uploadAlerts = []; // [{ name, text }]
  let typedOwnerEmail = "";
  let ownerEmailInvalid = [];
  let showMoreOwnerEmails = false;
  let typedExtraMeEmail = "";
  let extraMeInvalid = [];
  let dragDepth = 0;

  function splitOwnerEmails(raw) {
    return String(raw || "").split(/[\s,;]+/).map((x) => x.trim()).filter(Boolean);
  }

  const sourceByKey = (key) => (d.sources || []).find((s) => s.key === key);
  const sourceTitle = (key) => sourceByKey(key)?.name || key;

  async function startWaLocal(includeVoice) {
    waVoiceAsk = null;
    waLocalNotice = null;
    try {
      const started = await api.post("/api/intake/whatsapp-local", { include_voice: includeVoice });
      const labelText = t("Copiando conversas do WhatsApp deste Mac…");
      activeJob = { id: started.job, label: labelText, detail: labelText, status: "running", done: 0, total: includeVoice ? 3 : 2, meta: { kind: "whatsapp_local", include_voice: includeVoice } };
      draw();
      followJob(started.job, false);
    } catch (err) {
      waLocalNotice = { bad: true, text: err.message };
      draw();
    }
  }

  function ensureAiLoaded(force = false) {
    if ((!force && aiInfo) || aiLoading || ac.signal.aborted) return;
    aiLoading = true;
    if (force && el.isConnected && step === 4) draw();
    api.get("/api/intake/ai", null, { signal: ac.signal }).then((info) => {
      aiInfo = info;
      aiLoading = false;
      if (el.isConnected && !ac.signal.aborted && step === 4) draw();
    }).catch(() => {
      aiLoading = false;
      if (el.isConnected && !ac.signal.aborted && step === 4) draw();
    });
  }

  function goToStep(nextStep, replace = false) {
    step = nextStep;
    setHashQuery(basePath, { step: nextStep }, replace);
    if (step === 4) ensureAiLoaded();
    draw();
    window.scrollTo(0, 0);
  }

  function renderUploadBox() {
    const slot = $("#intake-upload-slot", el);
    if (!slot) return;
    if (!activeUpload && !recognizedItems.length && !uploadAlerts.length) {
      mount(slot, "");
      return;
    }
    const progFrac = activeUpload && activeUpload.total > 0
      ? Math.max(0, Math.min(1, activeUpload.loaded / activeUpload.total))
      : 0;
    const gmailEntry = sourceByKey("gmail");
    const gmailAccounts = gmailEntry?.accounts || [];

    mount(slot, html`<div class="intake-live-stack" role="status" aria-live="polite">
      ${activeUpload ? html`<div class="card intake-upload-bar">
        <div class="spread">
          <strong>${t("Enviando {name}…", { name: activeUpload.name })}</strong>
          <button class="btn sm" type="button" id="intake-upload-cancel">${icon("x")}${t("Cancelar")}</button>
        </div>
        <div class="intake-progress-track">
          <span id="intake-upload-fill" style="width:${(100 * progFrac).toFixed(1)}%"></span>
        </div>
        <div class="spread small muted">
          <span id="intake-upload-bytes" class="num">${t("{sent} GB de {total} GB ({size})", {
            sent: fmtGb(activeUpload.loaded, 2),
            total: fmtGb(activeUpload.total, 2),
            size: fmtSize(activeUpload.total),
          })}</span>
          ${uploadQueue.length ? html`<span>${tn(uploadQueue.length, "+ {n} arquivo aguardando na fila", "+ {n} arquivos aguardando na fila")}</span>` : ""}
        </div>
      </div>` : ""}

      ${uploadAlerts.map((al, idx) => html`<div class="jobbar bad intake-alert-row">
        ${icon("alert")}
        <div class="jobbar-text">
          <strong>${al.name}:</strong> ${al.text}
        </div>
        <button class="btn sm ghost" type="button" data-dismiss-alert="${idx}" aria-label="${t("Fechar")}">${icon("x")}</button>
      </div>`)}

      ${recognizedItems.map((item) => html`<div class="card intake-recognized" data-recognized-id="${item.id}">
        <div class="card-head">
          <div class="row">
            <span class="ch ch-${item.kind}">${icon(SOURCE_ICON[item.kind] || "check")}</span>
            <strong>${t("Reconhecido: exportação de {source}", { source: sourceTitle(item.kind) })}</strong>
          </div>
          <span class="muted small num">${item.name} · ${fmtSize(item.size)}</span>
        </div>
        ${item.mismatchFrom ? html`<p class="intake-mismatch">${t("Este arquivo não é de {opened}: é uma exportação de {detected}. Deseja guardá-lo em {detected}?", {
          opened: sourceTitle(item.mismatchFrom),
          detected: sourceTitle(item.kind),
        })}</p>` : ""}
        ${item.kind === "gmail" && gmailAccounts.length > 0 ? html`<fieldset class="intake-choice">
          <legend>${t("Já existe uma conta do Gmail aqui. É uma versão nova desta conta ou outra conta?")}</legend>
          ${gmailAccounts.map((acc) => html`<label class="intake-radio">
            <input type="radio" name="gmail-acct-${item.id}" value="${acc.id}" data-gmail-acct="${item.id}" ${item.accountChoice === acc.id ? "checked" : ""}>
            <span>${acc.id === "primary"
              ? t("É uma versão mais nova da conta principal")
              : t("É uma versão mais nova de {account}", { account: acc.id })}</span>
          </label>`)}
          <label class="intake-radio">
            <input type="radio" name="gmail-acct-${item.id}" value="new" data-gmail-acct="${item.id}" ${item.accountChoice === "new" ? "checked" : ""}>
            <span>${t("É outra conta do Gmail")}</span>
          </label>
        </fieldset>` : ""}
        ${item.kind === "signal" ? html`<div class="intake-key-inline">
          <label class="field">${t("Chave de recuperação do backup do Signal")}
            <input type="password" autocomplete="off" data-rec-signal-key="${item.id}" value="${item.signalKey || ""}"
              placeholder="${t("Digite a chave do backup (fica só neste computador)")}">
          </label>
        </div>` : ""}
        <div class="row intake-rec-actions">
          <button class="btn primary sm" type="button" data-accept-upload="${item.id}">${icon("check")}${t("Guardar em {source}", { source: sourceTitle(item.kind) })}</button>
          <button class="btn sm ghost" type="button" data-discard-upload="${item.id}">${t("Descartar")}</button>
        </div>
      </div>`)}
    </div>`);
  }

  function updateLiveUploadNumbers() {
    if (!activeUpload) return;
    const fill = $("#intake-upload-fill", el);
    const labelEl = $("#intake-upload-bytes", el);
    if (!fill || !labelEl) {
      renderUploadBox();
      return;
    }
    const frac = activeUpload.total > 0 ? Math.max(0, Math.min(1, activeUpload.loaded / activeUpload.total)) : 0;
    fill.style.width = `${(100 * frac).toFixed(1)}%`;
    labelEl.textContent = t("{sent} GB de {total} GB ({size})", {
      sent: fmtGb(activeUpload.loaded, 2),
      total: fmtGb(activeUpload.total, 2),
      size: fmtSize(activeUpload.total),
    });
  }

  async function processQueue() {
    if (activeUpload || !uploadQueue.length || ac.signal.aborted) return;
    const next = uploadQueue.shift();
    activeUpload = { name: next.file.name || "arquivo", loaded: 0, total: next.file.size || 0, xhr: null };
    renderUploadBox();

    let res;
    try {
      res = await uploadViaXhr(next.file, next.hint, (loaded, total, xhr) => {
        if (!activeUpload) return;
        if (xhr) activeUpload.xhr = xhr;
        activeUpload.loaded = loaded;
        activeUpload.total = total || next.file.size || 0;
        updateLiveUploadNumbers();
      });
    } catch (err) {
      activeUpload = null;
      uploadAlerts.push({ name: next.file.name || "arquivo", text: err.message });
      renderUploadBox();
      processQueue();
      return;
    }

    activeUpload = null;
    if (ac.signal.aborted) return;
    if (res.aborted) {
      renderUploadBox();
      processQueue();
      return;
    }
    if (!res.okHttp) {
      uploadAlerts.push({ name: next.file.name || "arquivo", text: res.error });
      renderUploadBox();
      processQueue();
      return;
    }

    const p = res.payload;
    if (!p.ok || !p.kind) {
      uploadAlerts.push({ name: p.name || next.file.name || "arquivo", text: refusalText(p) });
    } else {
      const onlyOpen = openCards.size === 1 ? [...openCards][0] : "";
      const expected = next.hint || onlyOpen;
      const mismatchFrom = expected && expected !== p.kind ? expected : null;
      const gmailAccounts = sourceByKey("gmail")?.accounts || [];
      recognizedItems.push({
        id: p.id,
        name: p.name,
        size: p.size,
        kind: p.kind,
        detail: p.detail || {},
        mismatchFrom,
        accountChoice: gmailAccounts.length ? gmailAccounts[0].id : "primary",
        signalKey: "",
      });
    }
    renderUploadBox();
    processQueue();
  }

  function enqueueFiles(fileList, hint = "") {
    const files = [...(fileList || [])].filter(Boolean);
    if (!files.length) return;
    if (!d.main_base) {
      if (ctx?.meta?.demo) {
        const msg = ctx.meta.demo.kind === "disguised"
          ? t("Estes são seus dados disfarçados: a importação de arquivos fica desligada na demonstração. Volte aos seus dados para trazer arquivos.")
          : t("Isto são dados de exemplo: a importação de arquivos fica desligada na demonstração. Volte aos seus dados para trazer arquivos.");
        toast(msg, "bad");
      } else {
        toast(t("Esta é a base de demonstração: para trazer seus arquivos, abra o Saudade na sua base principal."), "bad");
      }
      return;
    }
    for (const file of files) uploadQueue.push({ file, hint });
    if (step !== 2) goToStep(2);
    processQueue();
  }

  function sourceStatusPill(s) {
    if (s.status === "imported") {
      return html`<span class="pill src-st st-ok">${s.has_new_files ? t("Importado · novo arquivo pronto") : t("Importado")}</span>`;
    }
    if (s.status === "received") {
      return html`<span class="pill intake-pill-ready">${t("Arquivo recebido")}</span>`;
    }
    if (s.status === "problem") {
      return html`<span class="pill src-st st-warn">${t("Precisa de atenção")}</span>`;
    }
    if (s.waiting_since) {
      return html`<span class="pill src-st st-muted">${t("Esperando arquivo")}</span>`;
    }
    if (s.coming_soon) {
      return html`<span class="pill src-st st-muted">${t("Em breve, de um jeito mais simples")}</span>`;
    }
    return html`<span class="pill src-st st-muted">${t("Não adicionado")}</span>`;
  }

  function sourceImportedLine(s) {
    const imp = s.imported;
    if (!imp) return "";
    const parts = [];
    if (imp.messages) parts.push(tn(imp.messages, "{n} mensagem", "{n} mensagens"));
    else if (imp.social_events) parts.push(tn(imp.social_events, "{n} sinal", "{n} sinais"));
    if (imp.people) parts.push(tn(imp.people, "{n} pessoa", "{n} pessoas"));
    else if (imp.cards) parts.push(tn(imp.cards, "{n} contato", "{n} contatos"));
    if (imp.imported_at) parts.push(t("importado em {day}", { day: date(imp.imported_at) }));
    return parts.length ? html`<p class="small muted intake-imp-summary">${parts.join(" · ")}</p>` : "";
  }

  function renderSourceCard(s) {
    const isOpen = openCards.has(s.key);
    const wa = s.whatsapp_files;
    const busy = Boolean(activeJob && activeJob.status === "running");
    const waParts = [];
    if (wa?.exports > 0) waParts.push(tn(wa.exports, "{n} conversa exportada recebida", "{n} conversas exportadas recebidas"));
    if (wa && (wa.chats || wa.contacts)) {
      waParts.push(`${wa.chats ? "✓ ChatStorage.sqlite" : "○ ChatStorage.sqlite"} · ${wa.contacts ? "✓ ContactsV2.sqlite" : "○ ContactsV2.sqlite"}`);
    }
    return html`<article class="card intake-card ${isOpen ? "is-open" : ""} st-${s.status}" data-source-card="${s.key}">
      <button class="intake-card-head" type="button" data-toggle-card="${s.key}" aria-expanded="${isOpen ? "true" : "false"}">
        <span class="ch ch-${s.key}">${icon(SOURCE_ICON[s.key] || "sources")}</span>
        <span class="intake-card-title">
          <span class="intake-card-top">
            <strong>${s.name}</strong>
            ${sourceStatusPill(s)}
          </span>
          <span class="intake-card-brings">${s.brings}</span>
          <span class="intake-card-wait muted small">${s.coming_soon ? s.wait : t("Pedido de exportação: {wait}", { wait: s.wait })}</span>
        </span>
        <span class="intake-caret" aria-hidden="true">${isOpen ? "▾" : "▸"}</span>
      </button>

      ${s.problem_text ? html`<p class="intake-problem" role="status">${icon("alert")}<span>${s.problem_text}</span></p>` : ""}
      ${s.key === "whatsapp" && s.problem === "whatsapp_who_is_me" ? html`<div class="intake-wa-who-box">
        <strong>${t("Qual destes nomes é você?")}</strong>
        ${(s.whatsapp_candidates || []).length ? html`<div class="row intake-wa-candidates">
          ${(s.whatsapp_candidates || []).map((cand) => html`<button class="btn sm" type="button" data-wa-me-pick="${cand}">${cand}</button>`)}
        </div>` : ""}
        <div class="row intake-wa-custom-row">
          <input type="text" id="intake-wa-me-custom" autocomplete="name" placeholder="${t("Ou digite seu nome no WhatsApp")}">
          <button class="btn sm ghost" type="button" id="intake-wa-me-save">${t("Confirmar")}</button>
        </div>
      </div>` : ""}
      ${sourceImportedLine(s)}
      ${waParts.length ? html`<p class="small muted intake-wa-files">${waParts.join(" · ")}</p>` : ""}
      ${s.waiting_since && !isOpen ? html`<p class="small muted intake-wait-note">${t("Pedido marcado em {day}.", { day: date(s.waiting_since) })}</p>` : ""}

      ${isOpen ? html`<div class="intake-card-body">
        ${s.key === "whatsapp" ? html`<span class="section-title">${t("Do celular (iPhone e Android)")}</span>` : ""}
        <ol class="intake-steps">
          ${(s.steps || []).map((line) => html`<li>${line}</li>`)}
        </ol>

        ${s.url || (s.extra_urls && s.extra_urls.length) ? html`<div class="row intake-ext-links">
          ${s.url ? html`<a class="btn sm" href="${s.url}" target="_blank" rel="noopener noreferrer">${icon("external")}${t("Abrir a página de exportação")}</a>` : ""}
          ${(s.extra_urls || []).map((u) => html`<a class="btn sm ghost" href="${u.url}" target="_blank" rel="noopener noreferrer">${icon("external")}${t("Abrir {service}", { service: u.label })}</a>`)}
        </div>` : ""}

        <p class="intake-expected">${tHtml("<b>O que você vai receber:</b> {file}", { file: s.expected_file })}</p>
        ${s.note ? html`<p class="tag-note">${s.note}</p>` : ""}
        ${s.extra_note ? html`<p class="tag-note">${s.extra_note}</p>` : ""}

        <label class="intake-drop" data-drop-zone="${s.key}">
          <input type="file" multiple data-intake-input="${s.key}" aria-label="${t("Escolher arquivo de {source}", { source: s.name })}">
          ${icon("upload")}
          <span><strong>${t("Arraste o arquivo para cá ou escolha no computador")}</strong></span>
        </label>

        ${s.key === "whatsapp" && d.whatsapp_local?.available ? html`<div class="intake-wa-mac-box">
          <span class="section-title">${t("Deste Mac")}</span>
          <p class="small">${t("O macOS vai perguntar se o Saudade pode acessar dados de outros apps: clique em Permitir.")}</p>
          <p class="tag-note">${t("Vem o que o WhatsApp deste Mac guarda: as conversas desde que ele foi instalado e parte do histórico anterior. Para conversas antigas importantes, exporte-as também do celular; mensagens repetidas contam uma vez só.")}</p>
          ${waVoiceAsk ? html`<div class="intake-wa-voice-ask" id="intake-wa-voice-ask">
            <p class="small"><strong>${tn(
              waVoiceAsk.voice_files,
              "Este Mac guarda {n} mensagem de voz ({size}). Trazer o áudio também?",
              "Este Mac guarda {n} mensagens de voz ({size}). Trazer os áudios também?",
              { size: fmtSize(waVoiceAsk.voice_bytes || 0) },
            )}</strong></p>
            <p class="small muted">${t("Só os áudios das conversas são copiados; fotos e vídeos ficam de fora.")}</p>
            <div class="row">
              <button class="btn sm" type="button" data-wa-local-start="voice" ${busy ? "disabled" : ""}>${icon("mic")}${t("Trazer com os áudios")}</button>
              <button class="btn sm ghost" type="button" data-wa-local-start="chats" ${busy ? "disabled" : ""}>${t("Só as conversas")}</button>
            </div>
          </div>` : html`<div class="row">
            <button class="btn sm" type="button" id="intake-wa-local-btn" ${busy || waLocalProbing ? "disabled" : ""}>
              ${icon("whatsapp")}${t("Trazer do WhatsApp deste Mac")}
            </button>
            ${waLocalProbing ? html`<span class="small muted" id="intake-wa-local-probing">${t("Conferindo o que o WhatsApp deste Mac guarda…")}</span>` : ""}
          </div>`}
          <div id="intake-wa-local-job">${jobMarkup(activeJob?.meta?.kind === "whatsapp_local" ? activeJob : null, waLocalNotice)}</div>
        </div>` : ""}

        ${s.key === "whatsapp" ? html`<details class="how-it-works intake-wa-advanced">
          <summary>${t("Outro jeito (avançado)")}</summary>
          <div class="how-body">
            <ol class="intake-steps">
              <li>${t("Hoje a leitura direta usa os bancos ChatStorage.sqlite e ContactsV2.sqlite extraídos de um backup local do iPhone sem criptografia (feito pelo Finder no Mac ou pelo Dispositivos Apple no Windows).")}</li>
              <li>${t("Se você já tem esses dois arquivos, arraste ChatStorage.sqlite e ContactsV2.sqlite para cá.")}</li>
            </ol>
          </div>
        </details>` : ""}

        ${s.key === "signal" && (s.files_count > 0 || s.problem === "missing_signal_key") ? html`<div class="intake-signal-box">
          <label class="field" for="intake-signal-saved-key">${s.has_key
            ? t("Atualizar a chave de recuperação do Signal (uma chave já está salva localmente)")
            : t("Digite a chave de recuperação do backup do Signal")}
            <div class="row">
              <input type="password" id="intake-signal-saved-key" autocomplete="off" placeholder="${t("Chave do backup do Signal")}">
              <button class="btn sm" type="button" id="intake-save-signal-key">${t("Salvar chave")}</button>
            </div>
          </label>
        </div>` : ""}

        ${s.can_wait && s.status === "none" ? html`<div class="row intake-wait-row">
          ${s.waiting_since
            ? html`<span class="small muted">${t("Marcado como pedido em {day}. Você pode continuar com o que já tem e voltar quando o arquivo chegar.", { day: date(s.waiting_since) })}</span>
                <button class="btn sm ghost" type="button" data-unwait="${s.key}">${t("Desmarcar")}</button>`
            : html`<button class="btn sm ghost" type="button" data-wait="${s.key}">${t("Já pedi, estou esperando")}</button>`}
        </div>` : ""}
      </div>` : ""}
    </article>`;
  }

  function renderStep1() {
    const langs = ctx.meta?.langs?.length ? ctx.meta.langs : [{ code: "pt", name: "Português" }, { code: "en", name: "English" }];
    const nowLang = currentLang();
    return html`<section class="card welcome-hero">
      <h1>${t("Bem-vindo ao Saudade")}</h1>
      <p class="welcome-lead">${t("O Saudade reúne anos de e-mails, agendas, mensageiros e redes sociais em um mapa das pessoas da sua vida: quem está perto hoje, de quem você se afastou com o tempo e como reencontrar cada pessoa.")}</p>
      <p class="welcome-lead">${t("Empresas, serviços e listas automáticas ficam separados das pessoas reais, para você enxergar suas relações e conversas em um só lugar.")}</p>

      <div class="welcome-privacy">
        ${icon("lock")}
        <div>
          <strong>${t("Tudo fica neste computador; nada é enviado a lugar nenhum.")}</strong>
          <p class="muted small">${t("Seus arquivos exportados, o banco de dados e até a inteligência artificial opcional rodam somente nesta máquina, sem nuvem e sem cadastro.")}</p>
        </div>
      </div>

      <div class="welcome-lang-row">
        <span class="small muted">${t("Língua da interface")}</span>
        <div class="lang-switch" role="group" aria-label="${t("Língua da interface")}">
          ${langs.map((l) => html`<button type="button" class="${l.code === nowLang ? "on" : ""}" data-lang="${l.code}" lang="${l.code}"
            aria-pressed="${l.code === nowLang ? "true" : "false"}">${l.name}</button>`)}
        </div>
      </div>

      <div class="row welcome-actions" style="flex-wrap:wrap;gap:8px">
        <button class="btn primary" type="button" id="welcome-start">${t("Escolher meus dados")}${icon("arrowRight")}</button>
        <button class="btn ghost" type="button" id="welcome-later">${t("Agora não")}</button>
        ${d.first_run && !ctx?.meta?.demo ? html`<button class="btn ghost" type="button" id="welcome-try-demo">${icon("sparkle")}${t("Ver primeiro com dados de exemplo")}</button>` : ""}
      </div>
      <div id="welcome-demo-slot"></div>
      <p class="tag-note">${t("Se preferir conhecer as telas antes, clique em \"Agora não\". Você pode abrir este assistente quando quiser pelo Início ou pelo botão \"Adicionar dados\" na tela Fontes.")}</p>
    </section>`;
  }

  function renderStep2() {
    const mainSources = (d.sources || []).filter((s) => s.group !== "other");
    const otherSources = (d.sources || []).filter((s) => s.group === "other");
    const readyCount = (d.sources || []).filter((s) => s.status === "received" || s.status === "imported").length;
    return html`<div class="stack intake-step2">
      <section class="card intake-intro-card">
        <div class="spread">
          <div>
            <h1>${t("Seus dados")}</h1>
            <p class="sub">${t("Abra cada serviço que você usa para ver onde pedir o arquivo. Você pode começar agora com o que já tem no computador e acrescentar o resto depois.")}</p>
          </div>
          <span class="pill src-st st-muted num">${t("{gb} GB livres em disco", { gb: fmtGb(d.disk?.free_bytes || 0, 1) })}</span>
        </div>

        ${!d.main_base ? html`<div class="jobbar bad" role="status" style="margin-top:12px">
          ${icon("alert")}
          <span class="jobbar-text">${ctx?.meta?.demo
            ? (ctx.meta.demo.kind === "disguised"
              ? t("Estes são seus dados disfarçados: a importação de arquivos fica desligada na demonstração. Volte aos seus dados para trazer arquivos.")
              : t("Isto são dados de exemplo: a importação de arquivos fica desligada na demonstração. Volte aos seus dados para trazer arquivos."))
            : t("Você está na base de demonstração. Para trazer seus próprios arquivos, inicie o Saudade na sua base principal.")}</span>
        </div>` : html`<label class="intake-drop intake-drop-any" for="intake-global-input" style="margin-top:12px">
          <input type="file" id="intake-global-input" multiple data-intake-input="" aria-label="${t("Escolher arquivos exportados no computador")}">
          ${icon("upload")}
          <span><strong>${t("Arraste qualquer arquivo para cá ou escolha no computador")}</strong>
            <small class="muted">${t("O Saudade olha dentro do arquivo sem extrair tudo e reconhece a fonte automaticamente.")}</small></span>
        </label>`}
      </section>

      <div id="intake-upload-slot"></div>

      <div class="stack intake-cards-list">
        ${mainSources.map(renderSourceCard)}
      </div>

      ${otherSources.length ? html`<details class="card how-it-works intake-other-group" ${otherSources.some((s) => openCards.has(s.key) || s.status !== "none") ? "open" : ""}>
        <summary>${t("Outras fontes")}</summary>
        <div class="how-body stack" style="margin-top:10px">
          ${otherSources.map(renderSourceCard)}
        </div>
      </details>` : ""}

      <div class="spread welcome-foot-bar">
        <button class="btn" type="button" data-go-step="1">${icon("arrowLeft")}${t("Voltar")}</button>
        <div class="row">
          ${readyCount ? html`<span class="small muted">${tn(readyCount, "{n} fonte pronta", "{n} fontes prontas")}</span>` : ""}
          <button class="btn primary" type="button" id="welcome-go-build" data-go-step="3">${t("Continuar para montar")}${icon("arrowRight")}</button>
        </div>
      </div>
    </div>`;
  }

  function renderStep3() {
    const busy = Boolean(activeJob && activeJob.status === "running");
    const received = (d.sources || []).filter((s) => s.status === "received");
    const imported = (d.sources || []).filter((s) => s.status === "imported");
    const problems = (d.sources || []).filter((s) => s.status === "problem");
    const waiting = (d.sources || []).filter((s) => s.waiting_since && s.status === "none");
    const canBuild = d.main_base && !busy && (received.length > 0 || imported.length > 0 || d.ingest_interrupted);

    return html`<div class="stack intake-step3">
      ${d.ingest_interrupted && !busy ? html`<section class="card intake-interrupted" role="status">
        <div class="row">
          ${icon("alert")}
          <strong>${t("A leitura do e-mail parou no meio.")}</strong>
        </div>
        <p class="muted">${t("Se você já tinha mensagens importadas antes, elas continuam intactas. Clique no botão abaixo para retomar a leitura e terminar de montar o mapa.")}</p>
      </section>` : ""}

      <section class="card">
        <h1>${t("Montar meu mapa")}</h1>
        <p class="sub" style="margin-top:4px">${t("O Saudade vai fazer uma cópia de segurança, ler os arquivos recebidos e juntar os contatos de cada canal nas mesmas pessoas.")}</p>

        <div id="intake-build-job" style="margin-top:14px">${jobMarkup(activeJob, buildNotice)}</div>

        ${received.length || imported.length || problems.length ? html`<div class="intake-summary-lists" style="margin-top:14px">
          ${received.length ? html`<div class="intake-sum-group">
            <span class="section-title">${t("Pronto para entrar agora")}</span>
            <div class="chips">${received.map((s) => html`<span class="chip">${icon(SOURCE_ICON[s.key] || "check")}${s.name}</span>`)}</div>
          </div>` : ""}
          ${imported.length ? html`<div class="intake-sum-group">
            <span class="section-title">${t("Já importado na base")}</span>
            <div class="chips">${imported.map((s) => html`<span class="chip">${icon("check")}${s.name}</span>`)}</div>
          </div>` : ""}
          ${problems.length ? html`<div class="intake-sum-group">
            <span class="section-title">${t("Com pendência")}</span>
            <div class="stack" style="gap:6px">${problems.map((s) => html`<p class="small intake-problem-inline">${icon("alert")}<b>${s.name}:</b> ${s.problem_text || ""}</p>`)}</div>
          </div>` : ""}
          ${waiting.length ? html`<div class="intake-sum-group">
            <span class="section-title">${t("Aguardando arquivo para depois")}</span>
            <div class="chips">${waiting.map((s) => html`<span class="chip">${s.name}</span>`)}</div>
          </div>` : ""}
        </div>` : html`<div class="empty" style="padding:20px 10px">
          <p>${t("Nenhum arquivo foi recebido ainda.")}</p>
          <p class="muted">${t("Volte ao passo anterior para escolher e arrastar pelo menos uma exportação.")}</p>
        </div>`}

        ${d.needs_owner_email ? html`<div class="intake-owner-box" style="margin-top:16px">
          <label class="field" for="intake-owner-email">${t("Quais são os seus endereços de e-mail?")}
            <textarea id="intake-owner-email" rows="3" placeholder="${t("voce@exemplo.com\nantigo@outro-dominio.com")}">${typedOwnerEmail}</textarea>
          </label>
          ${ownerEmailInvalid.length ? html`<p class="intake-email-err" role="alert">${icon("alert")}<span>${tn(
            ownerEmailInvalid.length,
            "Endereço inválido: {emails}",
            "Endereços inválidos: {emails}",
            { emails: ownerEmailInvalid.join(", ") },
          )}</span></p>` : ""}
          <p class="tag-note">${t("Escreva um por linha, começando pelo principal. Inclua endereços antigos e os de outros domínios que caem na mesma caixa. Depois de montar, o Saudade ainda sugere outros que encontrar, para você confirmar.")}</p>
        </div>` : (d.owner_emails || []).length ? html`<div class="intake-owner-box" style="margin-top:16px">
          <div class="spread intake-owner-existing">
            <span class="small">${t("Seus endereços: {emails}", { emails: (d.owner_emails || []).join(", ") })}</span>
            ${!showMoreOwnerEmails && d.main_base ? html`<button class="btn sm ghost" type="button" id="intake-toggle-more-emails" ${busy ? "disabled" : ""}>${icon("plus")}${t("Acrescentar mais")}</button>` : ""}
          </div>
          ${showMoreOwnerEmails ? html`<label class="field" for="intake-owner-email">${t("Quais são os seus outros endereços de e-mail?")}
            <textarea id="intake-owner-email" rows="2" placeholder="${t("antigo@outro-dominio.com")}">${typedOwnerEmail}</textarea>
          </label>
          ${ownerEmailInvalid.length ? html`<p class="intake-email-err" role="alert">${icon("alert")}<span>${tn(
            ownerEmailInvalid.length,
            "Endereço inválido: {emails}",
            "Endereços inválidos: {emails}",
            { emails: ownerEmailInvalid.join(", ") },
          )}</span></p>` : ""}` : ""}
        </div>` : ""}

        <div class="intake-honest-notes" style="margin-top:16px">
          <p class="tag-note">${t("Quanto tempo leva: agenda e mensageiros costumam terminar em menos de um minuto; um arquivo grande de e-mail leva de 20 minutos a mais de uma hora.")}</p>
          <p class="tag-note">${t("Depois de extrair o e-mail, a cópia interna do arquivo .zip é apagada para economizar espaço em disco (o original continua onde você baixou).")}</p>
          <p class="tag-note"><strong>${t("Mantenha esta janela aberta enquanto o mapa estiver sendo montado.")}</strong></p>
        </div>

        <div class="spread welcome-foot-bar" style="margin-top:18px">
          <button class="btn" type="button" data-go-step="2" ${busy ? "disabled" : ""}>${icon("arrowLeft")}${t("Voltar aos dados")}</button>
          <div class="row">
            ${d.summary?.people > 0 && !busy ? html`<button class="btn ghost" type="button" data-go-step="4">${t("Ver resumo")}</button>` : ""}
            <button class="btn primary" type="button" id="intake-build-btn" ${canBuild ? "" : "disabled"}>
              ${icon("refresh")}${d.ingest_interrupted ? t("Continuar leitura e montar meu mapa") : t("Montar meu mapa")}
            </button>
          </div>
        </div>
      </section>
    </div>`;
  }

  function renderAiPullJob(job, notice) {
    if (job && job.status === "running" && job.meta?.kind === "ai_pull") {
      const frac = job.total > 0 ? Math.max(0, Math.min(1, job.done / job.total)) : null;
      const text = renderMsg(job.detail || job.label);
      return html`<div class="jobbar" role="status">
        <span class="spin" aria-hidden="true"></span>
        <span class="jobbar-text">${text}</span>
        ${frac != null ? html`<span class="meter"><span style="width:${(100 * frac).toFixed(1)}%"></span></span>` : html`<span style="flex:1"></span>`}
        <span class="muted small">${t("um trabalho por vez · pode sair desta tela")}</span>
      </div>`;
    }
    if (notice) {
      return html`<div class="jobbar ${notice.bad ? "bad" : "good"}" role="status">
        ${icon(notice.bad ? "alert" : "check")}
        <span class="jobbar-text">${notice.text}</span>
        <button class="btn sm ghost" type="button" data-ai-pull-notice-off aria-label="${t("Fechar")}">${icon("x")}</button>
      </div>`;
    }
    return "";
  }

  function renderAiCard() {
    if (!aiInfo) {
      return html`<section class="card" id="intake-ai-card">
        <div class="card-head"><h2>${t("Inteligência local (opcional)")}</h2></div>
        <p class="muted small">${t("Verificando memória e modelos locais neste computador…")}</p>
      </section>`;
    }
    const busy = Boolean(activeJob && activeJob.status === "running");
    const hostInfo = aiInfo.host || { base: "http://127.0.0.1:11434", address: "127.0.0.1:11434", remote: false };
    const isRemote = Boolean(hostInfo.remote);
    const hostBase = hostInfo.base || "http://127.0.0.1:11434";
    const hostAddr = hostInfo.address || "127.0.0.1:11434";

    const pill = isRemote
      ? aiInfo.ready
        ? html`<span class="pill src-st st-ok intake-ai-pill">${t("Pronta · no Ollama de {host}", { host: hostBase })}</span>`
        : aiInfo.ollama_running
          ? html`<span class="pill src-st st-warn intake-ai-pill">${t("Faltam modelos em {host}", { host: hostBase })}</span>`
          : html`<span class="pill src-st st-muted intake-ai-pill">${t("{host} não respondeu ({error})", { host: hostBase, error: aiInfo.error || "Error" })}</span>`
      : aiInfo.ready
        ? html`<span class="pill src-st st-ok intake-ai-pill">${t("Pronta neste computador")}</span>`
        : aiInfo.ollama_running
          ? html`<span class="pill src-st st-warn intake-ai-pill">${t("Ollama ligado · faltam modelos")}</span>`
          : html`<span class="pill src-st st-muted intake-ai-pill">${t("Ollama não respondeu")}</span>`;

    const installed = aiInfo.installed || [];
    const required = aiInfo.models || [];
    const anyMissing = required.some((m) => !m.installed);
    const anyUsedInstalled = required.some((m) => m.installed) || installed.some((m) => m.used);
    const plat = aiInfo.platform || "linux";
    const osGuide = plat === "darwin"
      ? t("Baixe o Ollama para Mac, arraste para Aplicativos e abra; o ícone fica na barra de menus.")
      : plat === "win32"
        ? t("Baixe e instale o Ollama para Windows; o ícone fica ao lado do relógio.")
        : t("Instale o Ollama para Linux pela página oficial e deixe o serviço em execução.");

    const memParts = [];
    if (!isRemote) {
      if (aiInfo.apple_silicon && aiInfo.ram_gb != null) {
        memParts.push(t("Neste Mac os modelos usam a memória do próprio computador ({gb} GB).", { gb: num(aiInfo.ram_gb) }));
      } else {
        if (plat === "win32" || plat === "linux") {
          memParts.push(t("Sem placa de vídeo dedicada os modelos rodam bem devagar."));
        }
        if (aiInfo.ram_gb != null) {
          memParts.push(t("Memória detectada neste computador: {gb} GB.", { gb: num(aiInfo.ram_gb) }));
        }
      }
    }

    const pullRunning = Boolean(activeJob && activeJob.status === "running" && activeJob.meta?.kind === "ai_pull");
    const pullingModel = pullRunning ? (activeJob.meta?.model || "") : "";

    return html`<section class="card" id="intake-ai-card">
      <div class="card-head">
        <h2>${t("Inteligência local (opcional)")}</h2>
        <div class="row">
          ${pill}
          ${aiInfo.ollama_running ? html`<button class="btn sm ghost" type="button" id="intake-ai-recheck" ${aiLoading || busy ? "disabled" : ""}>
            ${icon("refresh")}${t("Verificar de novo")}
          </button>` : ""}
        </div>
      </div>

      ${aiInfo.env_host ? html`<div class="intake-ai-env-alert" id="intake-ai-env-alert" role="region" aria-label="${t("Configuração OLLAMA_HOST detectada")}">
        <p class="small">${t("O Ollama deste computador está configurado (OLLAMA_HOST) para outra máquina: {host}. Se você aceitar, o Saudade usa o Ollama de lá: o conteúdo das suas mensagens passa pela rede até essa máquina. Aceite só se a máquina é sua.", {
          host: aiInfo.env_host,
        })}</p>
        <div class="row" style="margin-top:8px">
          <button class="btn sm" type="button" id="intake-ai-accept-env" data-accept-ai-host="${aiInfo.env_host}" ${aiHostSaving || busy ? "disabled" : ""}>
            ${icon("check")}${t("Usar o Ollama de {host}", { host: aiInfo.env_host })}
          </button>
          <button class="btn sm ghost" type="button" id="intake-ai-reject-env" ${aiHostSaving || busy ? "disabled" : ""}>
            ${t("Usar só o deste computador")}
          </button>
        </div>
        ${aiHostError && !aiHostBoxOpen ? html`<p class="intake-email-err" id="intake-ai-env-err" role="alert" style="margin-top:8px">${icon("alert")}<span>${aiHostError}</span></p>` : ""}
      </div>` : ""}

      ${isRemote ? html`<div class="intake-ai-remote-active" id="intake-ai-remote-active" role="status">
        <p class="small">${t("Usando o Ollama de {host} (rede privada). O conteúdo das mensagens lidas pelas etapas da IA passa pela rede até essa máquina.", {
          host: hostBase,
        })}</p>
        <button class="btn sm" type="button" id="intake-ai-use-local" ${aiHostSaving || busy ? "disabled" : ""}>
          ${t("Voltar a usar só este computador")}
        </button>
      </div>` : ""}

      ${!aiInfo.ollama_running ? html`<div class="intake-ai-offline" role="status">
        <p class="small">${isRemote
          ? t("O Saudade procurou o Ollama em {host} e ele não respondeu ({error}).", {
              host: hostBase,
              error: aiInfo.error || "Error",
            })
          : t("O Saudade procurou o Ollama neste computador (127.0.0.1:11434) e ele não respondeu ({error}).", {
              error: aiInfo.error || "Error",
            })}</p>
        <button class="btn sm" type="button" id="intake-ai-recheck" ${aiLoading || busy ? "disabled" : ""}>
          ${icon("refresh")}${t("Verificar de novo")}
        </button>
      </div>` : ""}

      <p>${t("Todo o resto do Saudade já funciona sem ela: lista de pessoas, proximidade e temperatura, mapa, conversas, retrospectiva, círculos, laços, empresas, listas e revisão de duplicatas.")}</p>
      <p class="muted" style="margin-top:6px">${t("Com modelos locais no seu computador, você ganha histórias escritas de cada relação, classificação mais fina de papéis e empresas, agrupamento por temas, rascunhos pessoais e respostas abertas em Perguntar — tudo sem enviar nada para fora.")}</p>
      <p class="tag-note" style="margin-top:8px">${t("Por padrão o Saudade só usa o Ollama deste computador.")}</p>
      ${memParts.length ? html`<p class="tag-note" style="margin-top:4px">${memParts.join(" ")}</p>` : ""}

      ${aiInfo.ollama_running ? html`<div class="intake-ai-section" style="margin-top:12px">
        <span class="section-title">${isRemote ? t("Modelos que {host} já tem", { host: hostBase }) : t("Modelos que este computador já tem")}</span>
        ${installed.length ? html`<ul class="intake-model-list">
          ${installed.map((im) => html`<li class="intake-model-row">
            <code>${im.name}</code>
            ${im.size > 0 ? html`<span class="small muted num">${t("{n} GB", { n: fmtGb(im.size, 1) })}</span>` : ""}
            ${im.used ? html`<span class="pill src-st st-ok">${t("usado pelo Saudade")}</span>` : ""}
          </li>`)}
        </ul>` : html`<p class="small muted" style="margin-top:4px">${t("Nenhum modelo instalado ainda neste Ollama.")}</p>`}
        ${installed.length > 0 && !anyUsedInstalled ? html`<p class="tag-note" style="margin-top:6px">${t("Os modelos que você já tem ainda não podem ser escolhidos pela tela; o Saudade usa os da lista abaixo, que foram os testados.")}</p>` : ""}
      </div>` : ""}

      <details class="how-it-works" style="margin-top:12px" ${aiInfo.ollama_running || pullRunning || aiPullNotice ? "open" : ""}>
        <summary>${isRemote ? t("Modelos e ativação em {host}", { host: hostBase }) : t("Como ativar neste computador")}</summary>
        <div class="how-body">
          <ol class="intake-steps">
            <li>
              <span>${aiInfo.ollama_running
                ? t("O Ollama já está respondendo em {address}.", { address: hostAddr })
                : isRemote
                  ? t("Inicie o Ollama em {host} e confira se ele aceita conexões da sua rede privada.", { host: hostBase })
                  : osGuide}</span>
              ${!aiInfo.ollama_running && !isRemote && aiInfo.ollama_url ? html` <a class="btn sm" href="${aiInfo.ollama_url}" target="_blank" rel="noopener noreferrer">${icon("external")}${t("Baixar o Ollama")}</a>` : ""}
            </li>
            <li>
              <span><strong>${t("Modelos que o Saudade usa hoje")}</strong></span>
              <ul class="intake-model-list">
                ${required.map((m) => html`<li class="intake-model-row" data-ai-model="${m.name}">
                  <code>${m.name}</code>
                  ${m.installed
                    ? html`<span class="pill src-st st-ok">${t("instalado")}</span>`
                    : html`<button class="btn sm intake-pull-btn" type="button" data-pull-model="${m.name}" ${busy || !aiInfo.ollama_running ? "disabled" : ""}>
                        ${icon("download")}${m.size > 0
                          ? t("Baixar este modelo (~{size})", { size: fmtSize(m.size) })
                          : t("Baixar este modelo")}
                      </button>`}
                </li>`)}
              </ul>
              ${anyMissing ? html`<p class="tag-note" style="margin-top:6px">${isRemote
                ? t("O Ollama baixa o modelo do site dele (ollama.com) em {host}. Nada seu é enviado.", { host: hostBase })
                : t("O Ollama baixa o modelo do site dele (ollama.com). Nada seu é enviado.")}</p>` : ""}
              <div id="intake-ai-pull-job" style="margin-top:${pullingModel || aiPullNotice ? "8px" : "0"}">${renderAiPullJob(activeJob, aiPullNotice)}</div>
            </li>
            <li>${t("Depois, abra a tela Fontes e rode as etapas do modelo local (Temas, Papéis, Empresas e Histórias) quando quiser.")}</li>
          </ol>
        </div>
      </details>

      <details class="how-it-works" id="intake-ai-remote-details" style="margin-top:10px" ${aiHostBoxOpen ? "open" : ""}>
        <summary>${t("Usar o Ollama de outra máquina minha")}</summary>
        <div class="how-body">
          <p class="small">${t("Se você aceitar, o Saudade usa o Ollama dessa máquina numa rede privada (como a sua rede local ou Tailscale): o conteúdo das suas mensagens passa pela rede até ela. Aceite só se a máquina é sua.")}</p>
          <div class="row intake-ai-host-row" style="margin-top:8px">
            <input type="text" id="intake-ai-host-input" value="${typedAiHost}" placeholder="${t("http://meu-servidor:11434")}" aria-label="${t("Endereço do Ollama")}" autocomplete="off" ${aiHostSaving || busy ? "disabled" : ""}>
            <button class="btn sm" type="button" id="intake-ai-host-save" ${aiHostSaving || busy ? "disabled" : ""}>${t("Usar")}</button>
          </div>
          ${aiHostError ? html`<p class="intake-email-err" id="intake-ai-host-err" role="alert" style="margin-top:8px">${icon("alert")}<span>${aiHostError}</span></p>` : ""}
        </div>
      </details>

      <details class="how-it-works" id="intake-ai-terminal-details" style="margin-top:10px" ${aiTerminalOpen ? "open" : ""}>
        <summary>${t("Prefere o terminal?")}</summary>
        <div class="how-body">
          <ul class="intake-model-list">
            ${required.map((m) => html`<li class="intake-model-row">
              <code class="intake-pull-cmd">ollama pull ${m.name}</code>
              <button class="btn sm ghost" type="button" data-copy-cmd="ollama pull ${m.name}">${icon("copy")}${t("Copiar")}</button>
            </li>`)}
          </ul>
        </div>
      </details>
    </section>`;
  }

  function renderStep4() {
    const sum = d.summary || { people: 0, ranked: 0, orgs: 0, lists: 0, sources_imported: 0 };
    const pending = d.pending_me || [];
    const busy = Boolean(activeJob && activeJob.status === "running");

    return html`<div class="stack intake-step4">
      <section class="card intake-done-hero">
        <h1>${tn(sum.people, "{n} pessoa encontrada", "{n} pessoas encontradas")}</h1>
        <p class="sub" style="margin-top:4px">${t("{sources} · {ranked} · {orgs} e {lists} separadas.", {
          sources: tn(sum.sources_imported, "{n} fonte importada", "{n} fontes importadas"),
          ranked: tn(sum.ranked, "{n} pessoa com proximidade", "{n} pessoas com proximidade"),
          orgs: tn(sum.orgs, "{n} empresa", "{n} empresas"),
          lists: tn(sum.lists, "{n} lista de e-mail", "{n} listas de e-mail"),
        })}</p>
      </section>

      <section class="card" id="intake-pending-me">
        <div class="card-head">
          <h2>${t("Estes endereços também são seus?")}</h2>
          ${pending.length ? html`<span class="hint">${t("só contam como seus depois que você confirmar")}</span>` : ""}
        </div>
        ${!pending.length && (d.owner_emails || []).length ? html`<p class="small muted">${t("Seus endereços: {emails}", { emails: d.owner_emails.join(", ") })}</p>` : ""}
        ${pending.length ? html`<ul class="intake-me-list">
          ${pending.map((row) => html`<li class="intake-me-row" data-me-row="${row.email}">
            <div class="intake-me-info">
              <code>${row.email}</code>
              <span class="small muted">${row.source === "sent" ? t("achado em Enviados") : t("aparece com o seu nome")} · ${tn(row.n_sent, "{n} mensagem enviada", "{n} mensagens enviadas")}</span>
            </div>
            <div class="row">
              <button class="btn sm" type="button" data-me-confirm="${row.email}">${icon("check")}${t("Sim, é meu")}</button>
              <button class="btn sm ghost" type="button" data-me-reject="${row.email}">${t("Não é meu")}</button>
            </div>
          </li>`)}
        </ul>` : ""}
        <div class="intake-me-add-box" style="margin-top:${pending.length ? "12px" : "8px"}">
          <label class="field" for="intake-me-add-input">${t("Outro endereço seu que não apareceu")}
            <div class="row intake-me-add-row">
              <input type="email" id="intake-me-add-input" value="${typedExtraMeEmail}" placeholder="${t("voce@outro-dominio.com")}" autocomplete="email" ${!d.main_base || busy ? "disabled" : ""}>
              <button class="btn sm" type="button" id="intake-me-add-btn" ${!d.main_base || busy ? "disabled" : ""}>${icon("plus")}${t("Acrescentar")}</button>
            </div>
          </label>
          ${extraMeInvalid.length ? html`<p class="intake-email-err" role="alert">${icon("alert")}<span>${tn(
            extraMeInvalid.length,
            "Endereço inválido: {emails}",
            "Endereços inválidos: {emails}",
            { emails: extraMeInvalid.join(", ") },
          )}</span></p>` : ""}
        </div>
        ${d.me_needs_identify ? html`<div class="row" style="margin-top:10px">
          <button class="btn sm" type="button" id="intake-reidentify" ${busy ? "disabled" : ""}>${icon("refresh")}${t("Recalcular pessoas com os endereços confirmados")}</button>
        </div>` : ""}
        <div id="intake-me-job" style="margin-top:8px">${busy && activeJob?.meta?.kind !== "ai_pull" && activeJob?.meta?.kind !== "whatsapp_local" ? jobMarkup(activeJob, null) : ""}</div>
      </section>

      ${renderAiCard()}

      <div class="spread welcome-foot-bar">
        <button class="btn" type="button" data-go-step="2">${icon("plus")}${t("Adicionar mais dados")}</button>
        <button class="btn primary" type="button" id="welcome-open-app">${t("Abrir o Saudade")}${icon("arrowRight")}</button>
      </div>
    </div>`;
  }

  function draw() {
    mount(el, html`<div class="page welcome-page ${dragDepth > 0 && step === 2 ? "is-dragging" : ""}" data-welcome-step="${step}">
      <nav class="welcome-steps" aria-label="${t("Passos da configuração inicial")}">
        <ol>
          ${STEP_LABELS.map(([numStep, lbl]) => {
            const active = numStep === step;
            const done = numStep < step;
            return html`<li>
              <button type="button" class="welcome-step-btn ${active ? "active" : ""} ${done ? "done" : ""}"
                data-go-step="${numStep}" ${active ? html`aria-current="step"` : ""}>
                <span class="step-num num">${done ? "✓" : numStep}</span>
                <span class="step-label">${t(lbl)}</span>
              </button>
            </li>`;
          })}
        </ol>
      </nav>

      ${step === 1 ? renderStep1() : step === 2 ? renderStep2() : step === 3 ? renderStep3() : renderStep4()}
    </div>`);
    if (step === 2) renderUploadBox();
  }

  async function followJob(jobId, advanceOnDone = false) {
    if (followingId === jobId || ac.signal.aborted) return;
    followingId = jobId;
    try {
      const finished = await waitJob(jobId, (j) => {
        if (ac.signal.aborted) return;
        activeJob = j;
        if (j.meta?.kind === "whatsapp_local") {
          const waBar = $("#intake-wa-local-job", el);
          if (waBar) mount(waBar, jobMarkup(activeJob, waLocalNotice));
        } else if (j.meta?.kind === "ai_pull") {
          const aiBar = $("#intake-ai-pull-job", el);
          if (aiBar) mount(aiBar, renderAiPullJob(activeJob, aiPullNotice));
        } else {
          const bar = $("#intake-build-job", el) || $("#intake-me-job", el);
          if (bar) mount(bar, jobMarkup(activeJob, buildNotice));
        }
      }, { every: 500, signal: ac.signal });
      if (ac.signal.aborted || !finished) return;
      const wasWaLocal = finished.meta?.kind === "whatsapp_local";
      const wasAiPull = finished.meta?.kind === "ai_pull";
      activeJob = null;
      if (wasAiPull) {
        if (finished.status === "done") {
          const modelName = finished.meta?.model || finished.result?.model || "";
          const msg = t("Modelo {model} baixado.", { model: modelName });
          aiPullNotice = { bad: false, text: msg };
          toast(msg);
        } else {
          const msg = finished.error || t("Falha ao baixar o modelo.");
          aiPullNotice = { bad: true, text: msg };
          toast(msg, "bad");
        }
        ensureAiLoaded(true);
        draw();
        return;
      }
      d = await api.get("/api/intake", null, { signal: ac.signal });
      if (ac.signal.aborted) return;
      if (ctx.meta?.setup) ctx.meta.setup.first_run = d.first_run;
      if (wasWaLocal) {
        if (finished.status === "done") {
          const r = finished.result || {};
          const msg = r.voice > 0
            ? t("Conversas copiadas do WhatsApp deste Mac: {threads}, {messages} e {voice}.", {
                threads: tn(r.threads || 0, "{n} conversa", "{n} conversas"),
                messages: tn(r.messages || 0, "{n} mensagem", "{n} mensagens"),
                voice: tn(r.voice || 0, "{n} áudio de voz", "{n} áudios de voz"),
              })
            : t("Conversas copiadas do WhatsApp deste Mac: {threads} e {messages}.", {
                threads: tn(r.threads || 0, "{n} conversa", "{n} conversas"),
                messages: tn(r.messages || 0, "{n} mensagem", "{n} mensagens"),
              });
          waLocalNotice = { bad: false, text: msg };
          toast(msg);
        } else {
          const code = finished.meta?.error_code || finished.error || "";
          const msg = WA_LOCAL_ERRORS[code]
            ? t(WA_LOCAL_ERRORS[code])
            : t("Não concluiu: {error}", { error: code || t("erro") });
          waLocalNotice = { bad: true, text: msg };
          toast(msg, "bad");
        }
        draw();
        return;
      }
      const wasIntakeBuild = finished.meta?.kind === "intake_build";
      const wasRebuild = finished.meta?.kind === "rebuild";
      if (wasIntakeBuild || wasRebuild) {
        if (finished.status === "done") {
          const fallbackMsg = wasIntakeBuild ? t("Mapa montado com sucesso.") : t("Pronto.");
          buildNotice = { bad: false, text: renderMsg(finished.result?.message) || fallbackMsg };
          toast(wasIntakeBuild ? t("Mapa montado com sucesso.") : buildNotice.text);
          if (wasIntakeBuild && advanceOnDone) {
            goToStep(4, true);
            return;
          }
        } else {
          buildNotice = { bad: true, text: t("Não concluiu: {error}", { error: finished.error || t("erro") }) };
          toast(buildNotice.text, "bad");
        }
      }
      draw();
    } catch (err) {
      if (ac.signal.aborted) return;
      activeJob = null;
      buildNotice = { bad: true, text: err.message };
      draw();
    } finally {
      followingId = null;
    }
  }

  if (step === 4) ensureAiLoaded();
  draw();
  if (activeJob && activeJob.status === "running") {
    followJob(activeJob.id, activeJob.meta?.kind === "intake_build");
  }

  // Event delegation
  el.addEventListener("input", (e) => {
    if (e.target.id === "intake-owner-email") {
      typedOwnerEmail = e.target.value;
      if (ownerEmailInvalid.length) ownerEmailInvalid = [];
    }
    if (e.target.id === "intake-me-add-input") {
      typedExtraMeEmail = e.target.value;
      if (extraMeInvalid.length) extraMeInvalid = [];
    }
    if (e.target.id === "intake-ai-host-input") {
      typedAiHost = e.target.value;
      if (aiHostError) aiHostError = "";
    }
    const sigKeyInput = e.target.closest("[data-rec-signal-key]");
    if (sigKeyInput) {
      const item = recognizedItems.find((r) => r.id === sigKeyInput.dataset.recSignalKey);
      if (item) item.signalKey = sigKeyInput.value;
    }
  });

  el.addEventListener("keydown", (e) => {
    if (e.target.id === "intake-me-add-input" && e.key === "Enter") {
      e.preventDefault();
      $("#intake-me-add-btn", el)?.click();
    }
    if (e.target.id === "intake-ai-host-input" && e.key === "Enter") {
      e.preventDefault();
      $("#intake-ai-host-save", el)?.click();
    }
  });

  el.addEventListener("toggle", (e) => {
    if (e.target.id === "intake-ai-remote-details") {
      aiHostBoxOpen = e.target.open;
    } else if (e.target.id === "intake-ai-terminal-details") {
      aiTerminalOpen = e.target.open;
    }
  }, true);

  el.addEventListener("change", (e) => {
    const fileInput = e.target.closest("input[type=file][data-intake-input]");
    if (fileInput && fileInput.files?.length) {
      const chosen = [...fileInput.files];
      const hint = fileInput.dataset.intakeInput || "";
      fileInput.value = "";
      enqueueFiles(chosen, hint);
      return;
    }
    const radio = e.target.closest("input[data-gmail-acct]");
    if (radio) {
      const item = recognizedItems.find((r) => r.id === radio.dataset.gmailAcct);
      if (item) item.accountChoice = radio.value;
    }
  });

  el.addEventListener("dragenter", (e) => {
    if (!e.dataTransfer?.types?.includes?.("Files")) return;
    e.preventDefault();
    dragDepth += 1;
    el.querySelector(".welcome-page")?.classList.add("is-dragging");
  });

  el.addEventListener("dragover", (e) => {
    if (!e.dataTransfer?.types?.includes?.("Files")) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });

  el.addEventListener("dragleave", (e) => {
    if (!e.dataTransfer?.types?.includes?.("Files")) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) el.querySelector(".welcome-page")?.classList.remove("is-dragging");
  });

  el.addEventListener("drop", (e) => {
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    dragDepth = 0;
    el.querySelector(".welcome-page")?.classList.remove("is-dragging");
    const zone = e.target.closest("[data-drop-zone], [data-source-card]");
    const hint = zone?.dataset?.dropZone || zone?.dataset?.sourceCard || "";
    // A folder cannot be sent (a browser that unzips downloads leaves one): say what to drag.
    const items = [...(e.dataTransfer.items || [])];
    const files = [...e.dataTransfer.files].filter((file, i) => {
      const entry = items[i]?.webkitGetAsEntry?.();
      if (!entry?.isDirectory) return true;
      uploadAlerts.push({ name: file.name || "", text: t(FOLDER_HELP) });
      return false;
    });
    if (files.length) enqueueFiles(files, hint);
    else if (step === 2) renderUploadBox(); else goToStep(2);
  });

  el.addEventListener("click", async (e) => {
    const stepBtn = e.target.closest("[data-go-step]");
    if (stepBtn && !stepBtn.disabled) {
      goToStep(Number(stepBtn.dataset.goStep));
      return;
    }

    if (e.target.closest("#welcome-start")) {
      goToStep(2);
      return;
    }

    const tryDemoBtn = e.target.closest("#welcome-try-demo");
    if (tryDemoBtn && !tryDemoBtn.disabled) {
      tryDemoBtn.disabled = true;
      await openSampleDemo({ slot: $("#welcome-demo-slot", el), signal: ac.signal });
      if (!ac.signal.aborted && el.isConnected) tryDemoBtn.disabled = false;
      return;
    }

    if (e.target.closest("#welcome-later")) {
      try {
        await api.post("/api/intake/dismiss", { dismissed: true });
        if (ctx.meta?.setup) ctx.meta.setup.first_run = false;
      } catch { /* ignore */ }
      toast(t("Você pode voltar quando quiser pelo Início ou pelo botão Adicionar dados em Fontes."));
      location.hash = "#/";
      return;
    }

    if (e.target.closest("#welcome-open-app")) {
      try {
        await api.post("/api/intake/dismiss", { dismissed: true });
        if (ctx.meta?.setup) ctx.meta.setup.first_run = false;
      } catch { /* ignore */ }
      location.hash = "#/";
      return;
    }

    const cardToggle = e.target.closest("[data-toggle-card]");
    if (cardToggle) {
      const key = cardToggle.dataset.toggleCard;
      if (openCards.has(key)) openCards.delete(key);
      else openCards.add(key);
      draw();
      return;
    }

    if (e.target.closest("#intake-upload-cancel")) {
      if (activeUpload?.xhr) activeUpload.xhr.abort();
      return;
    }

    const alertClose = e.target.closest("[data-dismiss-alert]");
    if (alertClose) {
      uploadAlerts.splice(Number(alertClose.dataset.dismissAlert), 1);
      renderUploadBox();
      return;
    }

    const acceptBtn = e.target.closest("[data-accept-upload]");
    if (acceptBtn) {
      const id = acceptBtn.dataset.acceptUpload;
      const item = recognizedItems.find((r) => r.id === id);
      if (!item) return;
      acceptBtn.disabled = true;
      try {
        const body = { id: item.id, kind: item.kind };
        if (item.kind === "gmail") body.account = item.accountChoice || "primary";
        if (item.kind === "signal" && item.signalKey?.trim()) body.key = item.signalKey.trim();
        const resp = await api.post("/api/intake/accept", body);
        d = resp.state;
        if (ctx.meta?.setup) ctx.meta.setup.first_run = d.first_run;
        for (const s of d.sources || []) {
          if (s.status === "problem") openCards.add(s.key);
        }
        recognizedItems = recognizedItems.filter((r) => r.id !== id);
        toast(t("Arquivo guardado em {source}.", { source: sourceTitle(item.kind) }));
        draw();
      } catch (err) {
        acceptBtn.disabled = false;
        toast(err.message, "bad");
      }
      return;
    }

    const discardBtn = e.target.closest("[data-discard-upload]");
    if (discardBtn) {
      const id = discardBtn.dataset.discardUpload;
      recognizedItems = recognizedItems.filter((r) => r.id !== id);
      renderUploadBox();
      api.post("/api/intake/discard", { id }).catch(() => {});
      return;
    }

    const waitBtn = e.target.closest("[data-wait]");
    if (waitBtn) {
      try {
        const resp = await api.post("/api/intake/waiting", { kind: waitBtn.dataset.wait, waiting: true });
        d = resp.state;
        draw();
      } catch (err) {
        toast(err.message, "bad");
      }
      return;
    }

    const unwaitBtn = e.target.closest("[data-unwait]");
    if (unwaitBtn) {
      try {
        const resp = await api.post("/api/intake/waiting", { kind: unwaitBtn.dataset.unwait, waiting: false });
        d = resp.state;
        draw();
      } catch (err) {
        toast(err.message, "bad");
      }
      return;
    }

    const waMePick = e.target.closest("[data-wa-me-pick]");
    if (waMePick) {
      const chosen = waMePick.dataset.waMePick;
      waMePick.disabled = true;
      try {
        const resp = await api.post("/api/intake/whatsapp-me", { name: chosen });
        d = resp.state;
        toast(t("Nome registrado nas preferências do WhatsApp."));
        draw();
      } catch (err) {
        waMePick.disabled = false;
        toast(err.message, "bad");
      }
      return;
    }

    if (e.target.closest("#intake-wa-me-save")) {
      const input = $("#intake-wa-me-custom", el);
      const val = input?.value?.trim() || "";
      if (!val) {
        toast(t("Digite ou escolha qual nome é o seu."), "bad");
        input?.focus();
        return;
      }
      try {
        const resp = await api.post("/api/intake/whatsapp-me", { name: val });
        d = resp.state;
        toast(t("Nome registrado nas preferências do WhatsApp."));
        draw();
      } catch (err) {
        toast(err.message, "bad");
      }
      return;
    }

    if (e.target.closest("#intake-wa-local-btn")) {
      // The first look at the WhatsApp folder happens here, after the click: macOS asks for its
      // permission now, never when the card merely opens.
      waLocalProbing = true;
      waLocalNotice = null;
      draw();
      let info = null;
      try {
        info = await api.get("/api/intake/whatsapp-local", null, { signal: ac.signal });
      } catch (err) {
        info = null;
      }
      waLocalProbing = false;
      if (ac.signal.aborted) return;
      if (info && typeof info.voice_files === "number" && info.voice_files > 0) {
        waVoiceAsk = info; // say how many and how big, and let the person choose
        draw();
        return;
      }
      // No voice message kept here, or the folder could not be read (the copy says why): audio is
      // only ever copied after its count and size were shown.
      await startWaLocal(false);
      return;
    }

    const waStart = e.target.closest("[data-wa-local-start]");
    if (waStart) {
      await startWaLocal(waStart.dataset.waLocalStart === "voice");
      return;
    }

    if (e.target.closest("#intake-save-signal-key")) {
      const input = $("#intake-signal-saved-key", el);
      const val = input?.value?.trim() || "";
      if (!val) {
        toast(t("Digite a chave de recuperação do backup do Signal."), "bad");
        return;
      }
      try {
        const resp = await api.post("/api/intake/signal-key", { key: val });
        d = resp.state;
        if (input) input.value = "";
        toast(t("Chave do Signal salva localmente."));
        draw();
      } catch (err) {
        toast(err.message, "bad");
      }
      return;
    }

    if (e.target.closest("#intake-toggle-more-emails")) {
      showMoreOwnerEmails = true;
      draw();
      $("#intake-owner-email", el)?.focus();
      return;
    }

    if (e.target.closest("#intake-build-btn")) {
      const btn = e.target.closest("#intake-build-btn");
      const rawEmails = $("#intake-owner-email", el)?.value ?? typedOwnerEmail ?? "";
      const parsedEmails = splitOwnerEmails(rawEmails);
      if (d.needs_owner_email && !parsedEmails.length) {
        toast(t("Informe o seu endereço de e-mail principal antes de montar o mapa."), "bad");
        $("#intake-owner-email", el)?.focus();
        return;
      }
      btn.disabled = true;
      buildNotice = null;
      ownerEmailInvalid = [];
      try {
        const payload = parsedEmails.length ? { emails: parsedEmails } : {};
        const started = await api.post("/api/intake/build", payload);
        typedOwnerEmail = "";
        showMoreOwnerEmails = false;
        const labelText = t("Iniciando montagem…");
        activeJob = { id: started.job, label: labelText, detail: labelText, status: "running", done: 0, total: started.steps?.length || null, meta: { kind: "intake_build" } };
        draw();
        followJob(started.job, true);
      } catch (err) {
        btn.disabled = false;
        if (err.code === "invalid_email" && Array.isArray(err.data?.invalid) && err.data.invalid.length) {
          ownerEmailInvalid = err.data.invalid;
          draw();
          $("#intake-owner-email", el)?.focus();
        }
        toast(err.message, "bad");
      }
      return;
    }

    if (e.target.closest("#intake-me-add-btn")) {
      const btn = e.target.closest("#intake-me-add-btn");
      const rawVal = ($("#intake-me-add-input", el)?.value ?? typedExtraMeEmail ?? "").trim();
      if (!rawVal) {
        toast(t("Informe um endereço de e-mail válido."), "bad");
        $("#intake-me-add-input", el)?.focus();
        return;
      }
      btn.disabled = true;
      extraMeInvalid = [];
      try {
        const resp = await api.post("/api/intake/me", { email: rawVal, action: "add" });
        d = resp.state;
        typedExtraMeEmail = "";
        toast(t("Endereço acrescentado como seu."));
        draw();
      } catch (err) {
        btn.disabled = false;
        if (err.code === "invalid_email" && Array.isArray(err.data?.invalid) && err.data.invalid.length) {
          extraMeInvalid = err.data.invalid;
          draw();
          $("#intake-me-add-input", el)?.focus();
        }
        toast(err.message, "bad");
      }
      return;
    }

    const meConfirm = e.target.closest("[data-me-confirm]");
    if (meConfirm) {
      const email = meConfirm.dataset.meConfirm;
      meConfirm.disabled = true;
      try {
        const resp = await api.post("/api/intake/me", { email, action: "confirm" });
        d = resp.state;
        toast(t("Endereço confirmado como seu."));
        draw();
      } catch (err) {
        meConfirm.disabled = false;
        toast(err.message, "bad");
      }
      return;
    }

    const meReject = e.target.closest("[data-me-reject]");
    if (meReject) {
      const email = meReject.dataset.meReject;
      meReject.disabled = true;
      try {
        const resp = await api.post("/api/intake/me", { email, action: "reject" });
        d = resp.state;
        toast(t("Marcado como não sendo seu."));
        draw();
      } catch (err) {
        meReject.disabled = false;
        toast(err.message, "bad");
      }
      return;
    }

    if (e.target.closest("#intake-reidentify")) {
      const btn = e.target.closest("#intake-reidentify");
      btn.disabled = true;
      try {
        const started = await api.post("/api/people/rebuild", { identify: true });
        activeJob = { id: started.job, label: t("Recalculando…"), detail: t("Recalculando…"), status: "running", done: 0, total: 4 };
        draw();
        followJob(started.job, false);
      } catch (err) {
        btn.disabled = false;
        toast(err.message, "bad");
      }
      return;
    }

    if (e.target.closest("#intake-ai-recheck")) {
      ensureAiLoaded(true);
      return;
    }

    if (e.target.closest("[data-ai-pull-notice-off]")) {
      aiPullNotice = null;
      draw();
      return;
    }

    const acceptEnvBtn = e.target.closest("[data-accept-ai-host]");
    if (acceptEnvBtn) {
      const targetHost = acceptEnvBtn.dataset.acceptAiHost || "";
      aiHostSaving = true;
      aiHostError = "";
      draw();
      try {
        const resp = await api.post("/api/intake/ai-host", { host: targetHost });
        aiInfo = resp.ai;
        aiHostSaving = false;
        toast(t("Agora o Saudade usa o Ollama de {host}.", { host: aiInfo.host?.base || targetHost }));
        draw();
      } catch (err) {
        aiHostSaving = false;
        aiHostError = err.message;
        toast(err.message, "bad");
        draw();
      }
      return;
    }

    if (e.target.closest("#intake-ai-reject-env") || e.target.closest("#intake-ai-use-local")) {
      aiHostSaving = true;
      aiHostError = "";
      draw();
      try {
        const resp = await api.post("/api/intake/ai-host", { host: "" });
        aiInfo = resp.ai;
        aiHostSaving = false;
        toast(t("Agora o Saudade usa só o Ollama deste computador."));
        draw();
      } catch (err) {
        aiHostSaving = false;
        aiHostError = err.message;
        toast(err.message, "bad");
        draw();
      }
      return;
    }

    if (e.target.closest("#intake-ai-host-save")) {
      const rawVal = ($("#intake-ai-host-input", el)?.value ?? typedAiHost ?? "").trim();
      if (!rawVal) {
        aiHostError = t("Informe o endereço do Ollama.");
        aiHostBoxOpen = true;
        draw();
        $("#intake-ai-host-input", el)?.focus();
        return;
      }
      aiHostSaving = true;
      aiHostError = "";
      aiHostBoxOpen = true;
      draw();
      try {
        const resp = await api.post("/api/intake/ai-host", { host: rawVal });
        aiInfo = resp.ai;
        aiHostSaving = false;
        typedAiHost = "";
        aiHostBoxOpen = false;
        toast(aiInfo.host?.remote
          ? t("Agora o Saudade usa o Ollama de {host}.", { host: aiInfo.host.base })
          : t("Agora o Saudade usa só o Ollama deste computador."));
        draw();
      } catch (err) {
        aiHostSaving = false;
        aiHostError = err.message;
        aiHostBoxOpen = true;
        toast(err.message, "bad");
        draw();
        $("#intake-ai-host-input", el)?.focus();
      }
      return;
    }

    const pullBtn = e.target.closest("[data-pull-model]");
    if (pullBtn) {
      const modelName = pullBtn.dataset.pullModel;
      if (!modelName) return;
      pullBtn.disabled = true;
      aiPullNotice = null;
      try {
        const started = await api.post("/api/intake/ai-pull", { model: modelName });
        const prepText = t("Preparando o download de {model}…", { model: modelName });
        activeJob = {
          id: started.job,
          label: prepText,
          detail: prepText,
          status: "running",
          done: 0,
          total: null,
          meta: { kind: "ai_pull", model: modelName },
        };
        draw();
        followJob(started.job, false);
      } catch (err) {
        pullBtn.disabled = false;
        aiPullNotice = { bad: true, text: err.message };
        toast(err.message, "bad");
        draw();
      }
      return;
    }

    const copyBtn = e.target.closest("[data-copy-cmd]");
    if (copyBtn) {
      copyText(copyBtn.dataset.copyCmd);
    }
  });

  window.addEventListener("hashchange", () => {
    const curPath = (location.hash.slice(1) || "").split("?")[0];
    if (curPath !== basePath) return;
    const nextStep = Number(hashQuery().get("step") || 0);
    if ([1, 2, 3, 4].includes(nextStep) && nextStep !== step) {
      step = nextStep;
      if (step === 4) ensureAiLoaded();
      draw();
      window.scrollTo(0, 0);
    }
  }, { signal: ac.signal });

  return () => ac.abort();
}
