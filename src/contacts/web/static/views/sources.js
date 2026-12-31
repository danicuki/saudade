// Sources: import ages, freshness of every derived step, and one-click local updates (one job at a time).
import {
  $, api, CHANNEL_LABEL, currentTag, date, html, icon, mount, N_, num, renderMsg, t, tHtml, tn, toast, vocab, waitJob,
} from "../lib.js";
import { mountVoiceCard } from "./voice_card.js";

const sourceName = (key) => (key === "agenda" ? t("Agenda") : CHANNEL_LABEL[key] || key);
const KIND_LABEL = vocab({
  email: N_("e-mails"), phone: N_("telefones"), whatsapp: "WhatsApp", signal: "Signal", telegram: "Telegram",
  linkedin: "LinkedIn", facebook: "Facebook", twitter: "Twitter/X", instagram: "Instagram", icq: "ICQ",
});
const ICON = { gmail: "email", agenda: "people" };
const MSG_SOURCE = {
  gmail: "email", email: "email", whatsapp: "whatsapp", signal: "signal", telegram: "telegram",
  facebook: "facebook", instagram: "instagram", linkedin: "linkedin", twitter: "twitter", icq: "icq",
};
const msgFilter = (s) => ((s.kind === "email" || s.kind === "chat" || s.messages > 0) ? MSG_SOURCE[s.key] || "" : "");
const VOICE_MISSING_HINT = vocab({
  whatsapp: N_("Para trazer os áudios que faltam, exporte a conversa com mídia no WhatsApp; no aplicativo para Mac, escolha trazer com os áudios ao trazer do WhatsApp deste Mac."),
  telegram: N_("Para trazer os áudios que faltam, marque mensagens de voz ao exportar no Telegram Desktop."),
  facebook: N_("Para trazer os áudios que faltam, inclua arquivos de mídia ao pedir o download dos dados e envie todas as partes do zip."),
  instagram: N_("Para trazer os áudios que faltam, inclua arquivos de mídia ao pedir o download dos dados e envie todas as partes do zip."),
  signal: N_("O áudio das mensagens de voz do Signal ainda não é trazido: ficam a mensagem e a duração."),
});

function formatVoiceHours(seconds) {
  if (!seconds || seconds <= 0) return "";
  const rawHours = seconds / 3600;
  const rounded = rawHours >= 10 ? Math.round(rawHours) : Math.max(0.1, Math.round(rawHours * 10) / 10);
  const formatted = new Intl.NumberFormat(currentTag(), {
    maximumFractionDigits: rounded >= 10 ? 0 : 1,
  }).format(rounded);
  return rounded === 1 ? t("1 hora") : t("{hours} horas", { hours: formatted });
}

function voiceSummaryLine(v) {
  const parts = [
    tn(v.messages, "{n} mensagem de voz", "{n} mensagens de voz"),
    t("{m} com o áudio", { m: num(v.with_file) }),
  ];
  const hrs = formatVoiceHours(v.seconds);
  if (hrs) parts.push(hrs);
  return parts.join(" · ");
}

function statusPill(s) {
  const cls = s.status === "ok" ? "st-ok" : s.status === "desatualizado" ? "st-warn" : "st-muted";
  return html`<span class="pill src-st ${cls}">${renderMsg(s.status_label)}</span>`;
}

// Marks a step that, with the current preferences, makes requests outside this machine.
const onlineFlag = () => html`<span class="flag warn" data-online-badge title="${t("Esta etapa faz pedidos à internet; cada saída fica registrada no banco")}">${t("consulta a internet")}</span>`;

function stepRow(s, busy) {
  const gpu = s.requires_confirm;
  const disabled = busy || !s.available;
  return html`<li class="src-step" data-step="${s.key}">
    <div class="src-step-info">
      <div class="src-step-head">
        <strong>${renderMsg(s.label)}</strong>
        ${statusPill(s)}
        ${s.online ? onlineFlag() : ""}
        ${gpu && s.estimate_label ? html`<span class="src-est num" title="${t("tempo estimado")}">${s.estimate_label}</span>` : ""}
      </div>
      <span class="tag-note">${renderMsg(s.detail)}</span>
    </div>
    <button class="btn sm" type="button" ${gpu ? html`data-gpu="${s.key}"` : html`data-run="${s.key}"`} ${disabled ? "disabled" : ""}>
      ${t(gpu ? "Rodar…" : "Atualizar")}
    </button>
  </li>`;
}

export function jobMarkup(job, notice) {
  if (job && job.status === "running") {
    const kind = job.meta?.kind || "";
    if (kind === "voice_transcribe" || kind === "voice_download") return "";
    const frac = job.total ? job.done / job.total : null;
    const text = renderMsg(job.detail || job.label);
    return html`<div class="jobbar" role="status">
      <span class="spin" aria-hidden="true"></span>
      <span class="jobbar-text">${text}${job.total ? ` (${num(job.done)}/${num(job.total)})` : ""}</span>
      ${frac != null ? html`<span class="meter"><span style="width:${(100 * frac).toFixed(1)}%"></span></span>` : html`<span style="flex:1"></span>`}
      <span class="muted small">${t("um trabalho por vez · pode sair desta tela")}</span>
    </div>`;
  }
  if (notice) {
    return html`<div class="jobbar ${notice.bad ? "bad" : "good"}" role="status">
      ${icon(notice.bad ? "alert" : "check")}
      <span class="jobbar-text">${notice.text}</span>
      <button class="btn sm ghost" type="button" data-notice-off aria-label="${t("Fechar")}">${icon("x")}</button>
    </div>`;
  }
  return "";
}

export async function render(el) {
  const ac = new AbortController();
  let d = await api.get("/api/sources");
  if (!el.isConnected) return () => ac.abort();
  let activeJob = d.running_job || null;
  let voiceJob = null;
  let notice = null;
  let following = null;

  // Persistent page shell: `voiceCard` (`#src-voice-host`) and `#src-gpu-dialog` stay permanently
  // attached so redrawing Sources never detaches an open modal `<dialog>` or resets voice card state.
  mount(el, html`<div class="page" id="src-page">
    <div id="src-main-slot" style="display:contents"></div>
    <div id="src-voice-host" style="display:contents"></div>
    <div id="src-tail-slot" style="display:contents"></div>
    <dialog id="src-gpu-dialog" class="modal-box" aria-labelledby="src-gpu-title"></dialog>
  </div>`);
  const pageEl = $("#src-page", el);
  const mainSlot = $("#src-main-slot", el);
  const voiceCard = $("#src-voice-host", el);
  const tailSlot = $("#src-tail-slot", el);
  let voiceCtl = null;

  const draw = () => {
    const busy = Boolean(activeJob && activeJob.status === "running");
    const voiceActive = Boolean(voiceJob && (voiceJob.status === "running" || voiceJob.status === "stopping"));
    if (pageEl) {
      if (voiceActive) pageEl.dataset.voiceJob = voiceJob.kind || "voice_transcribe";
      else delete pageEl.dataset.voiceJob;
    }
    const steps = d.steps || [];
    const fast = steps.filter((s) => s.group === "rapido");
    const gpu = steps.filter((s) => s.group === "gpu");
    const staleCount = steps.filter((s) => s.status !== "ok").length;
    const dated = d.sources.filter((s) => s.first && s.last);
    const lo = dated.length ? Math.min(...dated.map((s) => Number(s.first.slice(0, 4)))) : 2000;
    const hi = dated.length ? Math.max(...dated.map((s) => Number(s.last.slice(0, 4)))) + 1 : 2001;
    const pos = (iso) => (100 * (Number(iso.slice(0, 4)) + (Number(iso.slice(5, 7)) - 1) / 12 - lo)) / Math.max(1, hi - lo);
    const span = (s) => (s.first && s.last
      ? html`<div class="track"><span class="span" style="left:${pos(s.first).toFixed(2)}%;width:${Math.max(1, pos(s.last) - pos(s.first)).toFixed(2)}%"></span></div>
             <div class="dates"><span>${date(s.first)}</span><span>${date(s.last)}</span></div>`
      : html`<span class="muted small">${t("sem datas")}</span>`);

    const subParts = [
      d.sources.length ? tn(d.sources.length, "{n} fonte importada", "{n} fontes importadas") : t("nenhuma fonte importada"),
      staleCount ? tn(staleCount, "{n} etapa desatualizada", "{n} etapas desatualizadas") : t("etapas em dia"),
    ];
    if (voiceActive) {
      subParts.push(
        voiceJob.kind === "voice_download"
          ? t("baixando modelo de voz")
          : t("transcrição de voz em andamento"),
      );
    }
    const sub = subParts.join(" · ");

    mount(mainSlot, html`<div class="page-head">
        <div>
          <h1>${t("Fontes")}</h1>
          <p class="sub">${sub}</p>
        </div>
        <div class="actions">
          <a class="btn" id="src-add-data" href="#/sources/add">${icon("plus")}${t("Adicionar dados")}</a>
          <button class="btn primary" type="button" id="src-run-all" ${busy ? "disabled" : ""}>${icon("refresh")}${t("Atualizar tudo")}</button>
        </div>
      </div>

      <div id="src-job">${jobMarkup(activeJob, notice)}</div>

      <section class="card src-update">
        <div class="card-head">
          <h2>${t("Atualizar")}</h2>
          <span class="hint">${staleCount ? html`<span class="pill src-st st-warn">${tn(staleCount, "{n} pendente", "{n} pendentes")}</span>` : html`<span class="pill src-st st-ok">${t("tudo em dia")}</span>`}</span>
        </div>
        <div class="grid cols-2 src-steps-grid">
          <div class="src-step-col">
            <p class="section-title">${t("Passos rápidos")}</p>
            <ul class="src-steps">${fast.map((s) => stepRow(s, busy))}</ul>
          </div>
          <div class="src-step-col">
            <p class="section-title">${t("Modelo local · pede confirmação")}</p>
            <ul class="src-steps">${gpu.map((s) => stepRow(s, busy))}</ul>
          </div>
        </div>
        <details class="src-how">
          <summary>${t("Onde colocar novos arquivos exportados")}</summary>
          <p class="tag-note">${tHtml("Coloque novas exportações da agenda, WhatsApp, Signal, Telegram, LinkedIn, Facebook, Instagram ou Twitter/X na pasta <code>sources/</code> e clique em <b>Atualizar tudo</b>. Para um novo arquivo do Gmail (Google Takeout), salve o zip em <code>data/takeout/</code>. Suas decisões e marcações sempre são preservadas.")}</p>
        </details>
      </section>

      ${d.sources.length ? (() => {
        const voiceSources = d.sources.filter((s) => s.voice && s.voice.messages > 0);
        return html`<section class="card flush">
        <div class="table-wrap"><table class="data src-table">
          <thead><tr><th>${t("Fonte")}</th><th>${t("Importado")}</th><th class="n">${t("Mensagens")}</th><th class="n">${t("Conversas")}</th><th class="n">${t("Grupos")}</th>
            <th class="n">${t("Pessoas")}</th><th class="n">${t("Fichas")}</th><th>${t("Período")}</th></tr></thead>
          <tbody>${d.sources.map((s) => {
            const code = msgFilter(s);
            return html`<tr>
            <td>${code
              ? html`<a class="src-name src-link" href="#/messages?source=${code}"><span class="ch ch-${s.key}">${icon(ICON[s.key] || s.key)}</span>${sourceName(s.key)}</a>`
              : html`<span class="src-name"><span class="ch ch-${s.key}">${icon(ICON[s.key] || s.key)}</span>${sourceName(s.key)}</span>`}</td>
            <td class="src-age" title="${s.imported_at ? date(s.imported_at) : ""}">
              <span class="num">${renderMsg(s.age_label) || "–"}</span>
              ${s.imported_at ? html`<span class="muted small src-date">${date(s.imported_at)}</span>` : ""}
            </td>
            <td class="n">${s.messages
              ? (code ? html`<a class="src-num-link" href="#/messages?source=${code}">${num(s.messages)}</a>` : num(s.messages))
              : s.social_events ? html`<span title="${t("sinais: curtidas, comentários, amizades")}">${tn(s.social_events, "{n} sinal", "{n} sinais")}</span>` : "–"}</td>
            <td class="n">${s.threads ? num(s.threads) : "–"}</td>
            <td class="n">${s.groups ? num(s.groups) : "–"}</td>
            <td class="n">${s.people ? num(s.people) : "–"}</td>
            <td class="n">${s.cards ? num(s.cards) : "–"}</td>
            <td class="span-cell">${span(s)}</td>
          </tr>`;
          })}</tbody>
        </table></div>
        ${voiceSources.length ? html`<div class="src-voice-list">
          ${voiceSources.map((s) => {
            const hint = s.voice.without_file > 0
              ? (VOICE_MISSING_HINT[s.key] || t("Algumas mensagens de voz vieram sem o arquivo de áudio nesta exportação."))
              : "";
            return html`<div class="src-voice-item" data-voice-source="${s.key}">
              <div class="src-voice-line">
                <span class="src-name"><span class="ch ch-${s.key}">${icon(ICON[s.key] || s.key)}</span>${sourceName(s.key)}</span>
                <span class="src-voice-stats num">${voiceSummaryLine(s.voice)}</span>
                <a class="src-voice-open small" href="#/messages?source=${encodeURIComponent(s.key)}&voice=${s.voice.with_file > 0 ? "audio" : "1"}">${
                  s.voice.with_file > 0 ? t("Ouvir em Mensagens") : t("Ver em Mensagens")}</a>
              </div>
              ${hint ? html`<p class="src-voice-hint tag-note">${hint}</p>` : ""}
            </div>`;
          })}
        </div>` : ""}
      </section>`;
      })() : ""}`);

    mount(tailSlot, d.identities.length ? html`<section class="card">
        <div class="card-head"><h2>${t("Formas de contato")}</h2><span class="hint">${t("identidades distintas, por tipo")}</span></div>
        <div class="src-idents">${d.identities.map((i) => html`<span class="src-ident">
          <b class="num">${num(i.n)}</b><span>${KIND_LABEL[i.kind] || i.kind}</span>
        </span>`)}</div>
      </section>` : "");
  };

  voiceCtl = mountVoiceCard(voiceCard, ac.signal, {
    mode: "card",
    onStart: (vst) => {
      if (ac.signal.aborted) return;
      voiceJob = vst?.job || { kind: "voice_transcribe", status: "running" };
      draw();
    },
    onDone: async () => {
      voiceJob = null;
      try {
        d = await api.get("/api/sources", null, { signal: ac.signal });
        if (ac.signal.aborted) return;
        activeJob = d.running_job || null;
        draw();
      } catch { /* ignore on abort */ }
    },
  });

  async function follow(id) {
    if (following === id || ac.signal.aborted) return;
    following = id;
    let sawAutoVoice = false;
    try {
      const finished = await waitJob(id, (j) => {
        if (ac.signal.aborted) return;
        activeJob = j;
        const bar = $("#src-job", el);
        if (bar) mount(bar, jobMarkup(activeJob, notice));
        if (!sawAutoVoice && j.total != null && Number(j.done || 0) >= Number(j.total)) {
          sawAutoVoice = true;
          voiceCtl?.refresh();
        }
      }, { every: 600, signal: ac.signal });
      if (ac.signal.aborted || !finished) return;
      const isSourcesJob = finished.meta?.kind === "sources" || finished.meta?.kind === "update";
      activeJob = null;
      if (isSourcesJob) {
        if (finished.status === "done") {
          notice = { bad: false, text: renderMsg(finished.result?.message) || t("Atualização concluída.") };
          toast(t("Atualização concluída."));
        } else {
          notice = { bad: true, text: t("Não concluiu: {error}", { error: finished.error || t("erro") }) };
          toast(notice.text, "bad");
        }
      }
      d = await api.get("/api/sources");
      if (ac.signal.aborted) return;
      if (d.running_job) activeJob = d.running_job;
      draw();
      voiceCtl?.refresh();
    } catch (err) {
      if (ac.signal.aborted) return;
      activeJob = null;
      notice = { bad: true, text: err.message };
      draw();
    } finally {
      following = null;
    }
  }

  async function startRun(payload) {
    notice = null;
    try {
      const { job } = await api.post("/api/sources/run", payload);
      const starting = t("Iniciando…");
      activeJob = { id: job, label: starting, detail: starting, status: "running", done: 0, total: null };
      draw();
      follow(job);
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  function confirmGpu(key) {
    const step = (d.steps || []).find((s) => s.key === key);
    if (!step) return;
    const dialog = $("#src-gpu-dialog", el);
    if (!dialog) return;
    mount(dialog, html`<form method="dialog" class="comment-form">
      <div class="card-head"><h2 id="src-gpu-title">${t("Rodar {label} no modelo local?", { label: renderMsg(step.label) })}</h2></div>
      <div class="src-confirm-meta">
        ${step.estimate_label ? html`<span>${tHtml("Tempo estimado: {time}", { time: html`<b class="num">${step.estimate_label}</b>` })}</span>` : ""}
        ${step.detail ? html`<span>${tHtml("Situação: <b>{detail}</b>", { detail: renderMsg(step.detail) })}</span>` : ""}
        ${step.model ? html`<span>${tHtml("Modelo local: <code>{model}</code>", { model: step.model })}</span>` : ""}
      </div>
      <p class="tag-note">${t("Faz cópia de segurança antes. Roda só nesta máquina (Ollama local). Apenas um trabalho roda por vez; você pode mudar de tela enquanto termina.")}</p>
      <div class="row" style="justify-content:flex-end">
        <button class="btn" type="submit" value="cancel">${t("Cancelar")}</button>
        <button class="btn primary" type="submit" id="src-gpu-go" value="go">${icon("sparkle")}${t("Confirmar e rodar")}</button>
      </div>
    </form>`);
    dialog.onclose = null;
    $("form", dialog).addEventListener("submit", (e) => {
      if (e.submitter?.value === "go") startRun({ step: key, confirm: true });
    }, { once: true });
    dialog.returnValue = "";
    dialog.showModal();
  }

  function confirmAll() {
    const dialog = $("#src-gpu-dialog", el);
    if (!dialog) return;
    const chain = (d.fast_chain && d.fast_chain.length)
      ? d.fast_chain
      : (d.steps || []).filter((s) => s.group === "rapido");
    mount(dialog, html`<form method="dialog" class="comment-form">
      <div class="card-head"><h2 id="src-gpu-title">${t("Atualizar tudo agora?")}</h2></div>
      <div class="src-confirm-meta">
        <span>${t("Etapas rápidas que vão rodar em ordem:")}</span>
        <ol class="src-confirm-list">${chain.map((s) => html`<li>${renderMsg(s.label)}${s.online ? html` ${onlineFlag()}` : ""}</li>`)}</ol>
      </div>
      <p class="tag-note">${t("Antes de mudar qualquer dado, o sistema faz uma cópia de segurança das suas decisões e, na primeira atualização do dia, do banco inteiro. Nenhuma etapa com modelo local (GPU) roda aqui.")}</p>
      ${chain.some((s) => s.online) ? html`<p class="tag-note set-online-note">${icon("alert")} ${t("Só as etapas marcadas saem desta máquina, como você ligou em Preferências; as outras rodam só aqui.")}</p>` : ""}
      <div class="row" style="justify-content:flex-end">
        <button class="btn" type="submit" value="cancel">${t("Cancelar")}</button>
        <button class="btn primary" type="submit" id="src-all-go" value="go">${icon("refresh")}${t("Confirmar e atualizar")}</button>
      </div>
    </form>`);
    dialog.onclose = null;
    $("form", dialog).addEventListener("submit", (e) => {
      if (e.submitter?.value === "go") startRun({ step: "tudo_rapido", confirm: true });
    }, { once: true });
    dialog.returnValue = "";
    dialog.showModal();
  }

  draw();
  if (activeJob && activeJob.status === "running") {
    follow(activeJob.id);
  }

  el.addEventListener("click", (e) => {
    if (e.target.closest("#src-run-all")) {
      confirmAll();
      return;
    }
    const fastBtn = e.target.closest("[data-run]");
    if (fastBtn) {
      startRun({ step: fastBtn.dataset.run });
      return;
    }
    const gpuBtn = e.target.closest("[data-gpu]");
    if (gpuBtn) {
      confirmGpu(gpuBtn.dataset.gpu);
      return;
    }
    if (e.target.closest("[data-notice-off]")) {
      notice = null;
      draw();
    }
  });

  return () => { ac.abort(); };
}
