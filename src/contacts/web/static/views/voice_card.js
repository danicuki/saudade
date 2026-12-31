// Shared voice transcription card (Sources) and compact filter shortcut (Messages),
// plus explicit-consent anonymous Whisper model download dialog.
import {
  $, api, currentTag, html, icon, inDesktop, mount, num, t, tHtml, tn, toast,
} from "../lib.js";

function fmtApproxSize(bytes) {
  const b = Math.max(0, Number(bytes || 0));
  if (b >= 1_000_000_000) {
    const gb = new Intl.NumberFormat(currentTag(), {
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
    }).format(b / 1_000_000_000);
    return t("~{n} GB", { n: gb });
  }
  const mb = new Intl.NumberFormat(currentTag(), {
    maximumFractionDigits: 0,
  }).format(Math.max(1, Math.round(b / 1_000_000)));
  return t("~{n} MB", { n: mb });
}

function fmtBytesProgress(bytes) {
  const b = Math.max(0, Number(bytes || 0));
  if (b >= 1_000_000_000) {
    const gb = new Intl.NumberFormat(currentTag(), {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(b / 1_000_000_000);
    return t("{n} GB", { n: gb });
  }
  if (b >= 1_000_000) {
    const mb = new Intl.NumberFormat(currentTag(), {
      maximumFractionDigits: 1,
    }).format(b / 1_000_000);
    return t("{n} MB", { n: mb });
  }
  const kb = new Intl.NumberFormat(currentTag(), {
    maximumFractionDigits: 0,
  }).format(Math.max(1, Math.round(b / 1_000)));
  return t("{n} KB", { n: kb });
}

function fmtHours(hours) {
  const h = Math.max(0.1, Number(hours || 0));
  return new Intl.NumberFormat(currentTag(), {
    maximumFractionDigits: h >= 10 ? 0 : 1,
  }).format(h >= 10 ? Math.round(h) : Math.round(h * 10) / 10);
}

function countsHeadline(st) {
  if (st.transcribed === 1) {
    return tn(
      st.messages,
      "{n} mensagem de voz, 1 transcrita",
      "{n} mensagens de voz, 1 transcrita",
    );
  }
  return tn(
    st.messages,
    "{n} mensagem de voz, {done} transcritas",
    "{n} mensagens de voz, {done} transcritas",
    { done: num(st.transcribed) },
  );
}

function recommendationSentence(machine) {
  if (!machine) return "";
  const model = machine.recommended || "small";
  const cores = num(machine.cpu_cores || 2);
  const hasRam = machine.ram_gb != null;
  const ram = hasRam ? num(machine.ram_gb) : "";
  switch (machine.reason) {
    case "strong_machine":
      return t(
        "Recomendamos {model} para este computador ({ram} GB de memória e {cores} núcleos): entrega a melhor qualidade sem pesar na memória.",
        { model, ram, cores },
      );
    case "medium_machine":
      return t(
        "Recomendamos {model} para este computador ({ram} GB de memória e {cores} núcleos): equilibra boa qualidade em várias línguas e uso moderado de memória.",
        { model, ram, cores },
      );
    case "unknown_ram":
      return t(
        "Recomendamos {model} para este computador ({cores} núcleos): equilibra boa qualidade e tamanho moderado.",
        { model, cores },
      );
    case "low_memory":
      return t(
        "Recomendamos {model} para este computador ({ram} GB de memória e {cores} núcleos): o menor modelo, para caber com folga na memória disponível.",
        { model, ram, cores },
      );
    default:
      return hasRam
        ? t(
            "Recomendamos {model} para este computador ({ram} GB de memória e {cores} núcleos): modelo leve para não travar a máquina.",
            { model, ram, cores },
          )
        : t(
            "Recomendamos {model} para este computador ({cores} núcleos): modelo leve para poucos núcleos.",
            { model, cores },
          );
  }
}

function modelQualityHint(name) {
  switch (name) {
    case "tiny":
      return t("Mais rápido e bem leve; erra mais em áudios curtos ou com ruído.");
    case "base":
      return t("Leve e rápido para computadores modestos.");
    case "small":
      return t("Bom equilíbrio entre precisão e velocidade no processador.");
    case "large-v3-turbo":
      return t("Melhor precisão em várias línguas; exige mais memória e tempo.");
    default:
      return "";
  }
}

function transcribeErrorSentence(job, st) {
  const why = job?.why || "";
  if (why === "engine_failing") {
    return t(
      "O motor de transcrição parou de funcionar após falhas seguidas. Os áudios continuam na fila e nada foi marcado como perdido.",
    );
  }
  if (why === "model_load_failed") {
    const modelName = job?.model || st?.engine?.active_model || "";
    return modelName
      ? t(
          "Não foi possível carregar o modelo Whisper {model} neste computador. Experimente outro modelo ou baixe-o novamente.",
          { model: modelName },
        )
      : t("Não foi possível carregar o modelo Whisper neste computador. Experimente escolher ou baixar outro modelo.");
  }
  if (why === "db_locked") {
    return t(
      "A transcrição parou porque o banco de dados estava ocupado. O que já foi transcrito ficou salvo; tente continuar em instantes.",
    );
  }
  return t(
    "A transcrição parou por um erro inesperado. O que já foi transcrito ficou salvo; você pode tentar continuar.",
  );
}

function noSpaceSentence(modelName, missingBytes) {
  const missing = Math.max(0, Number(missingBytes || 0));
  if (missing > 0 && modelName) {
    return t(
      "Espaço livre insuficiente em disco para baixar o modelo {model}: faltam {missing}.",
      { model: modelName, missing: fmtBytesProgress(missing) },
    );
  }
  if (missing > 0) {
    return t(
      "Espaço livre insuficiente em disco para baixar o modelo: faltam {missing}.",
      { missing: fmtBytesProgress(missing) },
    );
  }
  return t("Espaço livre insuficiente em disco para baixar o modelo.");
}

export const VOICE_POLL_MS = 1500;

export function mountVoiceCard(
  container,
  signal,
  { mode = "card", onStart = null, onDone = null, pollMs = VOICE_POLL_MS } = {},
) {
  const basePollMs = Math.max(100, Number(pollMs) || VOICE_POLL_MS);
  let st = null;
  let loadErr = "";
  let pollTimer = null;
  let errStreak = 0;
  let dialogOpen = false;
  let selectedModel = "";
  let lastStartedJobId = "";
  let lastNotifiedJobId = "";
  let downloadErr = null;
  let rootEl = null;
  let bodyEl = null;
  let dialogEl = null;
  let lastDialogKey = "";

  function clearPoll() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function schedulePoll(delayMs) {
    clearPoll();
    if (signal?.aborted) return;
    pollTimer = setTimeout(() => {
      pollTimer = null;
      refresh({ quiet: true });
    }, delayMs);
  }

  function isJobActive(data) {
    const js = data?.job?.status;
    return js === "running" || js === "stopping";
  }

  function pickDefaultModel(data) {
    const models = data?.download?.models || [];
    if (selectedModel && models.some((m) => m.name === selectedModel)) {
      return selectedModel;
    }
    const partial = models.find((m) => !m.installed && m.partial_bytes > 0);
    if (partial) return partial.name;
    const rec = models.find((m) => m.recommended && !m.installed) || models.find((m) => m.recommended);
    if (rec) return rec.name;
    const firstMissing = models.find((m) => !m.installed);
    return (firstMissing || models[0])?.name || "small";
  }

  async function refresh({ quiet = false } = {}) {
    if (signal?.aborted) return;
    try {
      const prevActive = isJobActive(st);
      const prevJobId = st?.job?.id || "";
      const next = await api.get("/api/voice/status", null, { signal });
      if (signal?.aborted) return;
      st = next;
      loadErr = "";
      errStreak = 0;
      selectedModel = pickDefaultModel(st);
      draw();

      if (isJobActive(st)) {
        const curJob = st?.job;
        if (curJob && curJob.id && curJob.id !== lastStartedJobId) {
          lastStartedJobId = curJob.id;
          if (onStart) onStart(st);
        }
        schedulePoll(basePollMs);
      } else {
        clearPoll();
        const curJob = st?.job;
        const wasTracked = prevActive || Boolean(curJob?.id && curJob.id === lastStartedJobId);
        if (wasTracked && curJob && curJob.id && curJob.id !== lastNotifiedJobId) {
          lastNotifiedJobId = curJob.id;
          if (curJob.kind === "voice_download" && curJob.status === "done") {
            downloadErr = null;
            toast(t("Modelo Whisper {model} pronto neste computador.", { model: curJob.model || "" }));
          } else if (curJob.kind === "voice_download" && curJob.status === "error") {
            if (curJob.why === "no_space") {
              toast(noSpaceSentence(curJob.model || "", curJob.missing_bytes), "bad");
            } else {
              toast(
                t("Não foi possível concluir o download do modelo. Você pode tentar novamente e retomar de onde parou."),
                "bad",
              );
            }
          } else if (curJob.kind === "voice_transcribe" && (curJob.status === "done" || curJob.status === "stopped")) {
            if (curJob.status === "done") {
              toast(t("Transcrição de voz concluída."));
            }
          } else if (curJob.kind === "voice_transcribe" && curJob.status === "error") {
            toast(transcribeErrorSentence(curJob, st), "bad");
          }
          if (onDone) onDone(st);
        } else if (prevJobId && curJob && curJob.id === prevJobId && prevActive && onDone) {
          onDone(st);
        }
      }
    } catch (err) {
      if (signal?.aborted) return;
      errStreak += 1;
      loadErr = err.message || t("erro");
      if (!quiet) draw();
      if (isJobActive(st) || !st) {
        const backoffMs = Math.min(15_000, basePollMs * (2 ** Math.min(errStreak, 4)));
        schedulePoll(backoffMs);
      }
    }
  }

  function renderDialogContent() {
    if (!st?.download) return "";
    const models = st.download.models || [];
    const chosen = models.find((m) => m.name === selectedModel) || models[0];
    if (!chosen) return "";
    const recLine = recommendationSentence(st.download.machine);
    const sizeText = fmtApproxSize(chosen.approx_bytes);

    return html`<form method="dialog" class="comment-form voice-dl-form">
      <div class="card-head">
        <h2 id="voice-dl-title">${t("Baixar modelo Whisper de transcrição")}</h2>
      </div>

      <div class="voice-dl-disclosure">
        <p class="small">${tHtml(
          "O modelo escolhido será baixado do <b>Hugging Face</b> (repositório público <code>huggingface.co/{repo}</code>, {size}) para o cache padrão deste computador.",
          { repo: chosen.repo, size: sizeText },
        )}</p>
        <p class="small muted">${t(
          "Nada seu é enviado: pedido anônimo, sem conta nem token, registrado antes de sair. Depois do download, toda a transcrição roda offline neste computador.",
        )}</p>
      </div>

      ${recLine ? html`<p class="tag-note voice-dl-rec">${icon("sparkle")} ${recLine}</p>` : ""}

      <div class="voice-dl-options" role="radiogroup" aria-label="${t("Modelos Whisper disponíveis")}">
        ${models.map((m) => {
          const checked = m.name === chosen.name;
          return html`<label class="voice-dl-opt ${checked ? "is-picked" : ""}" data-voice-model-opt="${m.name}">
            <input type="radio" name="voice-whisper-model" value="${m.name}" ${checked ? "checked" : ""}>
            <span class="voice-dl-opt-body">
              <span class="voice-dl-opt-head">
                <code>${m.name}</code>
                <span class="num muted small">${fmtApproxSize(m.approx_bytes)}</span>
                ${m.recommended ? html`<span class="pill src-st st-ok">${t("Recomendado")}</span>` : ""}
                ${m.installed ? html`<span class="pill src-st st-muted">${t("Já no computador")}</span>` : ""}
                ${!m.installed && m.partial_bytes > 0
                  ? html`<span class="pill src-st st-warn">${t("Retoma de {done}", { done: fmtBytesProgress(m.partial_bytes) })}</span>`
                  : ""}
              </span>
              <span class="small muted">${modelQualityHint(m.name)}</span>
              <span class="tag-note"><code>huggingface.co/${m.repo}</code></span>
            </span>
          </label>`;
        })}
      </div>

      <div class="row" style="justify-content:flex-end;margin-top:8px;flex-wrap:wrap">
        ${downloadErr?.code === "no_space"
          ? html`<p class="tag-note voice-dl-error" data-voice-dl-error role="alert" style="width:100%;margin:0 0 4px">${
              noSpaceSentence(downloadErr.model, downloadErr.missingBytes)
            }</p>`
          : ""}
        <button class="btn" type="submit" value="cancel" data-voice-dl-cancel>${t("Cancelar")}</button>
        <button class="btn primary" type="submit" value="go" id="voice-dl-confirm" data-voice-dl-confirm
          ${chosen.installed ? "disabled" : ""}>
          ${icon("download")}${chosen.installed
            ? t("Já instalado ({model})", { model: chosen.name })
            : chosen.partial_bytes > 0
              ? t("Continuar download de {model} ({size})", { model: chosen.name, size: sizeText })
              : t("Baixar {model} ({size})", { model: chosen.name, size: sizeText })}
        </button>
      </div>
    </form>`;
  }

  function isCatalogModel(name) {
    return Boolean(name && (st?.download?.models || []).some((m) => m.name === name));
  }

  function dialogRenderKey() {
    return JSON.stringify([selectedModel, downloadErr, st?.download || null]);
  }

  function ensureShell() {
    if (rootEl && container.contains(rootEl)) return;
    if (mode === "strip") {
      mount(container, html`<div class="voice-strip" data-voice-card>
        <div data-voice-card-body style="display:contents"></div>
        <dialog class="modal-box voice-models-dialog" data-voice-models-dialog aria-labelledby="voice-dl-title"></dialog>
      </div>`);
    } else {
      mount(container, html`<section class="card voice-card" id="src-voice-card" data-voice-card>
        <div data-voice-card-body style="display:contents"></div>
        <dialog class="modal-box voice-models-dialog" data-voice-models-dialog aria-labelledby="voice-dl-title"></dialog>
      </section>`);
    }
    rootEl = $("[data-voice-card]", container);
    bodyEl = $("[data-voice-card-body]", container);
    dialogEl = $("[data-voice-models-dialog]", container);
    lastDialogKey = "";
  }

  function openModelsDialog(preferModel = "") {
    if (!st?.download?.available) return;
    if (preferModel && isCatalogModel(preferModel)) {
      selectedModel = preferModel;
    } else {
      selectedModel = pickDefaultModel(st);
    }
    ensureShell();
    if (!dialogEl) return;
    dialogOpen = true;
    mount(dialogEl, renderDialogContent());
    lastDialogKey = dialogRenderKey();
    dialogEl.returnValue = "";
    if (!dialogEl.open) {
      dialogEl.showModal();
    }
  }

  function stateView() {
    if (!st) {
      if (loadErr) {
        return { state: "error", headline: t("Mensagens de voz"), note: loadErr, actions: "", progress: "" };
      }
      return null;
    }

    const job = st.job;
    const dlRunning = job?.kind === "voice_download" && (job.status === "running" || job.status === "stopping");
    const trRunning = job?.kind === "voice_transcribe" && (job.status === "running" || job.status === "stopping");
    const noSpaceFromJob = job?.kind === "voice_download" && job?.status === "error" && job?.why === "no_space"
      ? { model: job.model || "", missingBytes: Number(job.missing_bytes || 0) }
      : null;
    const activeNoSpace = downloadErr?.code === "no_space" ? downloadErr : noSpaceFromJob;

    // 1. Model download in progress
    if (dlRunning) {
      const doneB = Math.max(0, Number(job.done || 0));
      const totB = job.total != null && job.total > 0 ? Math.max(doneB, Number(job.total)) : null;
      const pct = totB ? Math.min(100, (100 * doneB) / totB) : null;
      const note = job.status === "stopping"
        ? t("Cancelando download do modelo {model}…", { model: job.model || "" })
        : totB
          ? t("Baixando modelo {model}: {done} de {total}", {
              model: job.model || "",
              done: fmtBytesProgress(doneB),
              total: fmtBytesProgress(totB),
            })
          : t("Baixando modelo {model}…", { model: job.model || "" });
      const progress = html`<div class="voice-progress" role="status">
        <span class="spin" aria-hidden="true"></span>
        <span class="voice-progress-text num">${note}</span>
        ${pct != null ? html`<span class="meter"><span style="width:${pct.toFixed(1)}%"></span></span>` : ""}
      </div>`;
      const actions = html`<button class="btn sm" type="button" data-voice-cancel-dl ${job.status === "stopping" ? "disabled" : ""}>
        ${icon("x")}${t("Cancelar")}
      </button>`;
      return {
        state: "downloading",
        headline: st.messages > 0 ? countsHeadline(st) : t("Mensagens de voz"),
        meta: [],
        note: "",
        progress,
        actions,
      };
    }

    // 2. Transcription in progress (live done / left + Stop)
    if (trRunning) {
      const doneN = Math.max(0, Number(job.done || 0));
      const totN = job.total != null ? Math.max(doneN, Number(job.total)) : null;
      const leftN = totN != null ? Math.max(0, totN - doneN) : null;
      const pct = totN && totN > 0 ? Math.min(100, (100 * doneN) / totN) : null;
      const note = job.status === "stopping"
        ? t("Parando após o áudio atual ({done} feitas)…", { done: num(doneN) })
        : leftN != null
          ? t("Transcrevendo ({model}): {done} feitas · {left} faltam", {
              model: job.model || st.engine?.active_model || "",
              done: num(doneN),
              left: num(leftN),
            })
          : t("Transcrevendo mensagens de voz…");
      const progress = html`<div class="voice-progress" role="status">
        <span class="spin" aria-hidden="true"></span>
        <span class="voice-progress-text num">${note}</span>
        ${pct != null ? html`<span class="meter"><span style="width:${pct.toFixed(1)}%"></span></span>` : ""}
      </div>`;
      const actions = html`<button class="btn sm" type="button" data-voice-stop ${job.status === "stopping" ? "disabled" : ""}>
        ${icon("x")}${t("Parar")}
      </button>`;
      return {
        state: "running",
        headline: countsHeadline(st),
        meta: [],
        note: "",
        progress,
        actions,
      };
    }

    // 3. No audio files at all
    if (st.with_file === 0) {
      const note = st.messages === 0
        ? t("Nenhuma mensagem de voz importada ainda.")
        : tn(
            st.messages,
            "{n} mensagem de voz importada, sem arquivo de áudio para transcrever.",
            "{n} mensagens de voz importadas, nenhuma com arquivo de áudio para transcrever.",
          );
      const actions = mode === "card"
        ? html`<a class="btn sm ghost" href="#/sources/add">${icon("plus")}${t("Adicionar dados")}</a>`
        : "";
      return {
        state: "no_audio",
        headline: st.messages > 0 ? countsHeadline(st) : t("Mensagens de voz"),
        meta: [],
        note,
        progress: "",
        actions,
      };
    }

    // Build secondary metadata chips/fragments when audio files exist
    const meta = [];
    if (st.without_file > 0) {
      meta.push(t("{n} com áudio", { n: num(st.with_file) }));
    }
    if (st.pending > 0) {
      if (st.pending_hours != null && st.pending_hours > 0) {
        meta.push(
          tn(
            st.pending,
            "{n} pendente (~{hours} h)",
            "{n} pendentes (~{hours} h)",
            { hours: fmtHours(st.pending_hours) },
          ),
        );
      } else {
        meta.push(tn(st.pending, "{n} pendente", "{n} pendentes"));
      }
    }
    if (st.engine?.ok && st.engine.active_model) {
      meta.push(t("modelo {model}", { model: st.engine.active_model }));
    }

    // 4. Engine missing or broken on load (show `uv sync --extra voice` ONLY on source installs lacking the package!)
    if (st.engine?.why === "no_engine") {
      const brokenLoad = Boolean(st.engine?.reason);
      const note = inDesktop()
        ? t("O motor de transcrição não está disponível nesta cópia do aplicativo.")
        : brokenLoad
          ? t("O motor de transcrição está instalado, mas não pôde ser carregado neste computador.")
          : tHtml(
              "Esta instalação pelo código-fonte não inclui o motor de transcrição: instale com <code>uv sync --extra voice</code>.",
            );
      return {
        state: "no_engine",
        bad: brokenLoad,
        headline: countsHeadline(st),
        meta,
        note,
        progress: "",
        actions: "",
      };
    }

    // 5. No local Whisper model on disk -> leads to Item 3 download dialog (and never traps a stale preference)
    if (st.engine?.why === "no_model") {
      const cfg = st.engine?.configured_model;
      const hasMissingPref = Boolean(cfg && cfg !== "auto");
      const note = activeNoSpace
        ? noSpaceSentence(activeNoSpace.model, activeNoSpace.missingBytes)
        : hasMissingPref
          ? isCatalogModel(cfg)
            ? t("O modelo {model} escolhido nas Preferências não está neste computador.", { model: cfg })
            : t("O modelo {model} escolhido nas Preferências não está neste computador; escolha e baixe um dos modelos abaixo.", { model: cfg })
          : t("Escolha e baixe um modelo Whisper para transcrever os áudios neste computador.");
      const actions = html`<div class="row voice-actions-row">
        ${st.download?.available
          ? html`<button class="btn sm" type="button" data-voice-open-models="${hasMissingPref && isCatalogModel(cfg) ? cfg : ""}">
              ${icon("download")}${t("Escolher e baixar modelo…")}
            </button>`
          : html`<span class="muted small">${t("Download desligado na demonstração")}</span>`}
        ${hasMissingPref
          ? html`<button class="btn sm ghost" type="button" data-voice-use-auto>${t("Usar o melhor instalado")}</button>`
          : ""}
      </div>`;
      return {
        state: "no_model",
        bad: Boolean(activeNoSpace),
        headline: countsHeadline(st),
        meta,
        note,
        progress: "",
        actions,
      };
    }

    // 6. Transcription run ended in error (`engine_failing`, `model_load_failed`, `db_locked`, `job_failed`, etc.)
    if (job?.kind === "voice_transcribe" && (job?.status === "error" || job?.why === "engine_failing")) {
      const isEngineFailing = job.why === "engine_failing";
      const isModelLoad = job.why === "model_load_failed";
      const note = transcribeErrorSentence(job, st);
      const actions = html`<div class="row voice-actions-row">
        <button class="btn sm" type="button" data-voice-start>
          ${icon("refresh")}${t("Tentar de novo")}
        </button>
        ${st.download?.available && (mode === "card" || isModelLoad)
          ? html`<button class="btn sm ghost" type="button" data-voice-open-models>${
              isModelLoad ? t("Escolher outro modelo…") : t("Modelos…")
            }</button>`
          : ""}
        ${mode === "card" && st.transcribed > 0
          ? html`<a class="btn sm ghost" href="#/messages?voice=1">${t("Ler em Mensagens")}</a>`
          : ""}
        ${mode === "strip"
          ? html`<a class="btn sm ghost" href="#/sources">${t("Fontes")}</a>`
          : ""}
      </div>`;
      return {
        state: isEngineFailing ? "engine_failing" : "error",
        bad: true,
        headline: countsHeadline(st),
        meta,
        note,
        progress: "",
        actions,
      };
    }

    // 7. Ready / stopped / finished (including fallback notice when configured model is missing on disk)
    const fallbackActive = st.engine?.why === "fallback_model"
      && st.engine?.configured_model
      && st.engine?.configured_model !== "auto"
      && st.engine?.active_model;
    const missingCfg = fallbackActive ? st.engine.configured_model : "";

    let note = "";
    if (activeNoSpace) {
      note = noSpaceSentence(activeNoSpace.model, activeNoSpace.missingBytes);
    } else if (fallbackActive) {
      note = t(
        "O modelo {configured} escolhido nas Preferências não está mais neste computador; usando {active}.",
        { configured: missingCfg, active: st.engine.active_model },
      );
    } else if (job?.kind === "voice_download" && job.status === "stopped") {
      note = t("Download cancelado; você pode retomar de onde parou quando quiser.");
    } else if (job?.kind === "voice_download" && job.status === "error") {
      note = t("Não foi possível concluir o download do modelo. Você pode tentar novamente e retomar de onde parou.");
    } else if (job?.kind === "voice_transcribe" && job.status === "stopped") {
      note = t(
        "Transcrição interrompida: o que já foi transcrito ficou salvo ({done} com fala).",
        { done: num(job.result?.done || 0) },
      );
    } else if (job?.kind === "voice_transcribe" && job.why === "time_budget") {
      note = t(
        "A atualização automática transcreveu os áudios mais recentes ({done} com fala) dentro do limite de 10 minutos; o restante continua na fila.",
        { done: num(job.result?.done || 0) },
      );
    } else if (job?.kind === "voice_transcribe" && job.status === "done") {
      if (st.failed > 0) {
        note = tn(
          st.failed,
          "Transcrição concluída ({done} com fala; {n} áudio falhou).",
          "Transcrição concluída ({done} com fala; {n} áudios falharam).",
          { done: num(job.result?.done || 0) },
        );
      } else {
        note = t("Transcrição concluída ({done} com fala).", { done: num(job.result?.done || 0) });
      }
    } else if (st.pending === 0 && st.failed === 0) {
      note = t("Todas as mensagens de voz com áudio já estão transcritas.");
    } else if (st.failed > 0 && st.pending === 0) {
      note = tn(
        st.failed,
        "{n} áudio falhou na tentativa anterior.",
        "{n} áudios falharam na tentativa anterior.",
      );
    } else if (st.failed > 0) {
      note = tn(
        st.failed,
        "Roda no processador deste computador; {n} áudio falhou antes.",
        "Roda no processador deste computador; {n} áudios falharam antes.",
      );
    } else {
      note = t("Roda neste computador, sem enviar nenhum áudio.");
    }

    const actions = html`<div class="row voice-actions-row">
      ${st.pending > 0
        ? html`<button class="btn sm" type="button" data-voice-start>
            ${icon("mic")}${t("Transcrever")}
          </button>`
        : ""}
      ${st.failed > 0
        ? html`<button class="btn sm ghost" type="button" data-voice-retry>
            ${icon("refresh")}${t("Tentar de novo as que falharam")}
          </button>`
        : ""}
      ${fallbackActive
        ? html`<button class="btn sm ghost" type="button" data-voice-use-auto>
            ${t("Usar o melhor instalado")}
          </button>`
        : ""}
      ${fallbackActive && st.download?.available && isCatalogModel(missingCfg)
        ? html`<button class="btn sm ghost" type="button" data-voice-open-models="${missingCfg}">
            ${icon("download")}${t("Baixar {model} de novo…", { model: missingCfg })}
          </button>`
        : st.download?.available && mode === "card"
          ? html`<button class="btn sm ghost" type="button" data-voice-open-models>${t("Modelos…")}</button>`
          : ""}
      ${mode === "card" && st.transcribed > 0
        ? html`<a class="btn sm ghost" href="#/messages?voice=1">${t("Ler em Mensagens")}</a>`
        : ""}
      ${mode === "strip"
        ? html`<a class="btn sm ghost" href="#/sources">${t("Fontes")}</a>`
        : ""}
    </div>`;

    return {
      state: st.pending === 0 ? "done" : "ready",
      bad: Boolean(activeNoSpace || (job?.kind === "voice_download" && job.status === "error")),
      headline: countsHeadline(st),
      meta,
      note,
      progress: "",
      actions,
    };
  }

  function draw() {
    if (!container) return;
    const v = stateView();
    if (!v || (mode === "strip" && v.state === "no_audio" && (!st || st.messages === 0))) {
      if (dialogEl?.open) return;
      rootEl = null;
      bodyEl = null;
      dialogEl = null;
      lastDialogKey = "";
      mount(container, "");
      return;
    }

    ensureShell();
    rootEl.dataset.voiceState = v.state;
    rootEl.classList.toggle("is-bad", Boolean(v.bad));

    if (mode === "strip") {
      mount(bodyEl, html`<div class="voice-strip-main">
        <span class="voice-strip-title">${icon("mic")}<strong class="num">${v.headline}</strong></span>
        ${v.meta?.length ? html`<span class="muted small num">${v.meta.join(" · ")}</span>` : ""}
        ${v.note ? html`<span class="tag-note voice-note">${v.note}</span>` : ""}
      </div>
      ${v.progress}
      ${v.actions}`);
    } else {
      mount(bodyEl, html`<div class="voice-card-top">
        <div class="voice-card-info">
          <div class="voice-card-head">
            <h2>${icon("mic")}<span>${t("Transcrição de voz")}</span></h2>
            ${st && st.messages > 0 ? html`<span class="voice-headline num">${v.headline}</span>` : ""}
          </div>
          ${v.meta?.length ? html`<p class="small muted num voice-meta-line">${v.meta.join(" · ")}</p>` : ""}
          ${v.note ? html`<p class="tag-note voice-note">${v.note}</p>` : ""}
        </div>
        ${v.actions ? html`<div class="voice-card-actions">${v.actions}</div>` : ""}
      </div>
      ${v.progress}`);
    }

    if (dialogOpen && dialogEl?.open && st?.download?.available) {
      const nextKey = dialogRenderKey();
      if (nextKey !== lastDialogKey) {
        mount(dialogEl, renderDialogContent());
        lastDialogKey = nextKey;
      }
    }
  }

  async function startTranscribe(retryFailed = false) {
    downloadErr = null;
    try {
      const started = await api.post("/api/voice/transcribe", { retry_failed: retryFailed });
      if (started?.job && started.job !== lastStartedJobId) {
        lastStartedJobId = started.job;
        if (onStart) {
          onStart({
            ...(st || {}),
            job: { id: started.job, kind: "voice_transcribe", model: started.model || "", status: "running" },
          });
        }
      }
      await refresh({ quiet: true });
    } catch (err) {
      toast(err.message, "bad");
      await refresh({ quiet: true });
    }
  }

  async function stopTranscribe() {
    try {
      await api.post("/api/voice/stop", {});
      await refresh({ quiet: true });
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  async function startDownload(modelName) {
    try {
      const started = await api.post("/api/voice/models/download", { model: modelName, accept: true });
      downloadErr = null;
      dialogOpen = false;
      if (dialogEl?.open) dialogEl.close();
      if (started?.job && started.job !== lastStartedJobId) {
        lastStartedJobId = started.job;
        if (onStart) {
          onStart({
            ...(st || {}),
            job: { id: started.job, kind: "voice_download", model: modelName, status: "running" },
          });
        }
      }
      await refresh({ quiet: true });
    } catch (err) {
      if (err.code === "no_space") {
        downloadErr = {
          code: "no_space",
          model: modelName,
          missingBytes: Number(err.data?.missing_bytes || 0),
        };
        const msg = noSpaceSentence(modelName, downloadErr.missingBytes);
        toast(msg, "bad");
        draw();
        return;
      }
      dialogOpen = false;
      if (dialogEl?.open) dialogEl.close();
      toast(err.message, "bad");
      await refresh({ quiet: true });
    }
  }

  async function useBestInstalledModel() {
    try {
      await api.post("/api/preferences", { values: { voice_model: "auto" } });
      toast(t("Preferência atualizada para usar o melhor modelo instalado."));
      await refresh({ quiet: true });
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  async function cancelDownload() {
    try {
      await api.post("/api/voice/models/cancel", {});
      await refresh({ quiet: true });
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  container.addEventListener("change", (e) => {
    const radio = e.target;
    if (radio?.name === "voice-whisper-model") {
      selectedModel = radio.value;
      if (downloadErr && downloadErr.model !== selectedModel) {
        downloadErr = null;
      }
      if (dialogEl?.open) {
        mount(dialogEl, renderDialogContent());
        lastDialogKey = dialogRenderKey();
      }
    }
  });

  container.addEventListener("close", (e) => {
    if (e.target?.matches?.("[data-voice-models-dialog]")) {
      dialogOpen = false;
    }
  }, true);

  container.addEventListener("click", (e) => {
    if (e.target.closest("[data-voice-start]")) {
      startTranscribe(false);
      return;
    }
    if (e.target.closest("[data-voice-retry]")) {
      startTranscribe(true);
      return;
    }
    if (e.target.closest("[data-voice-stop]")) {
      stopTranscribe();
      return;
    }
    const openBtn = e.target.closest("[data-voice-open-models]");
    if (openBtn) {
      openModelsDialog(openBtn.dataset.voiceOpenModels || "");
      return;
    }
    if (e.target.closest("[data-voice-use-auto]")) {
      useBestInstalledModel();
      return;
    }
    if (e.target.closest("[data-voice-cancel-dl]")) {
      cancelDownload();
      return;
    }
    if (e.target.closest("[data-voice-dl-cancel]")) {
      e.preventDefault();
      dialogOpen = false;
      if (dialogEl?.open) dialogEl.close();
      return;
    }
    if (e.target.closest("[data-voice-dl-confirm]")) {
      e.preventDefault();
      if (selectedModel) startDownload(selectedModel);
    }
  });

  if (signal) {
    signal.addEventListener("abort", () => {
      clearPoll();
    }, { once: true });
  }

  refresh();

  return {
    refresh: () => refresh({ quiet: true }),
  };
}
