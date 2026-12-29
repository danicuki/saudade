// Demonstration mode card (Preferences), shared switch helper, and progress bar.
import { $, api, html, icon, mount, num, renderMsg, t, toast, waitJob } from "../lib.js";

export function demoMarkText(demo) {
  if (!demo) return "";
  if (demo.kind === "disguised") return t("seus dados disfarçados · nomes e textos inventados");
  return t("dados de exemplo");
}

export function demoScaledText(demo) {
  const sc = demo?.scaled;
  if (!sc) return "";
  const [origP, keptP] = sc.people || [0, 0];
  const [origM, keptM] = sc.messages || [0, 0];
  return t("volumes reduzidos para a demonstração: {kept_people} de {orig_people} pessoas, {kept_msgs} de {orig_msgs} mensagens", {
    kept_people: num(keptP),
    orig_people: num(origP),
    kept_msgs: num(keptM),
    orig_msgs: num(origM),
  });
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

/** Ask the server/app to restart into `target` ('demo' | 'real') and reload once it answers. */
export async function switchBase(target, { onStatus } = {}) {
  const res = await api.post("/api/demo/switch", { target });
  if (res?.already) {
    location.hash = "#/";
    location.reload();
    return;
  }
  const msg = target === "demo"
    ? t("Abrindo o modo demonstração…")
    : t("Voltando aos seus dados…");
  if (onStatus) onStatus(msg);
  else toast(msg);

  // Give the old server ~300 ms to shut down, then poll `/api/meta` until the new base answers.
  await sleep(320);
  const wantDemo = target === "demo";
  const deadline = Date.now() + 25000;
  while (Date.now() < deadline) {
    try {
      const r = await fetch("/api/meta", { cache: "no-store", headers: { Accept: "application/json" } });
      if (r.status === 401 && !wantDemo) {
        location.href = "/";
        return;
      }
      if (r.ok) {
        const meta = await r.json();
        if (Boolean(meta?.demo) === wantDemo) {
          location.href = "/#/";
          location.reload();
          return;
        }
      }
    } catch {
      // Server is mid-restart; retry shortly.
    }
    await sleep(300);
  }
  location.href = "/#/";
  location.reload();
}

function jobBarMarkup(job) {
  if (!job || job.status !== "running") return "";
  const frac = job.total ? Math.max(0, Math.min(1, job.done / job.total)) : null;
  const text = renderMsg(job.detail || job.label);
  return html`<div class="jobbar" role="status">
    <span class="spin" aria-hidden="true"></span>
    <span class="jobbar-text">${text}${job.total ? ` (${num(job.done)}/${num(job.total)})` : ""}</span>
    ${frac != null ? html`<span class="meter"><span style="width:${(100 * frac).toFixed(1)}%"></span></span>` : html`<span style="flex:1"></span>`}
  </div>`;
}

/** Build sample data if needed (showing progress into `slot`), then switch into demo mode. */
export async function openSampleDemo({ slot = null, signal = null, forceBuild = false } = {}) {
  let info = null;
  try {
    info = await api.get("/api/demo", null, { signal });
  } catch (err) {
    toast(err.message, "bad");
    return;
  }
  if (signal?.aborted) return;

  const needBuild = forceBuild || info?.built?.kind !== "sample";
  if (needBuild) {
    let started;
    try {
      started = await api.post("/api/demo/build", { kind: "sample" }, { signal });
    } catch (err) {
      toast(err.message, "bad");
      return;
    }
    const initLabel = t("Montando dados de exemplo…");
    if (slot) mount(slot, jobBarMarkup({ status: "running", label: initLabel, detail: initLabel, done: 0, total: 6 }));
    const finished = await waitJob(started.job, (j) => {
      if (!signal?.aborted && slot) mount(slot, jobBarMarkup(j));
    }, { every: 400, signal });
    if (signal?.aborted || !finished) return;
    if (finished.status !== "done") {
      if (slot) mount(slot, "");
      toast(t("Não concluiu: {error}", { error: finished.error || t("erro") }), "bad");
      return;
    }
  }

  try {
    await switchBase("demo", {
      onStatus: (text) => {
        if (slot) {
          mount(slot, html`<div class="jobbar good" role="status"><span class="spin" aria-hidden="true"></span><span class="jobbar-text">${text}</span></div>`);
        } else {
          toast(text);
        }
      },
    });
  } catch (err) {
    if (slot) mount(slot, "");
    toast(err.message, "bad");
  }
}

/** Mount the Demonstration card on Preferences (`#/preferences`). */
export async function mountDemoCard(host, signal, { allowDisguised = true } = {}) {
  if (!host) return;
  let info;
  try {
    info = await api.get("/api/demo", null, { signal });
  } catch {
    return;
  }
  if (signal?.aborted) return;

  let activeJob = (info.running_job && info.running_job.meta?.kind === "demo_build") ? info.running_job : null;
  let statusText = "";
  let errorText = "";
  let busy = false;

  function draw() {
    if (statusText) {
      mount(host, html`<section class="card demo-card" id="demo-card" role="status">
        <div class="card-head"><h2>${t("Demonstração")}</h2></div>
        <div class="jobbar good"><span class="spin" aria-hidden="true"></span><span class="jobbar-text">${statusText}</span></div>
      </section>`);
      return;
    }

    if (info.active) {
      const isDisguised = info.kind === "disguised";
      mount(host, html`<section class="card demo-card" id="demo-card">
        <div class="card-head">
          <h2>${t("Demonstração")}</h2>
          <span class="pill warn">${isDisguised ? t("seus dados disfarçados") : t("dados de exemplo")}</span>
        </div>
        <p>${isDisguised
          ? t("Você está vendo os seus dados disfarçados: o mesmo formato numérico da sua base, com todos os nomes, endereços e textos trocados por inventados.")
          : t("Você está vendo os dados de exemplo: pessoas, mensagens e histórias inventadas, sem ler nem alterar nada seu.")}</p>
        ${info.built?.scaled ? html`<p class="tag-note" style="margin-top:6px">${demoScaledText(info.built)}</p>` : ""}
        <div class="row" style="margin-top:12px;gap:10px;flex-wrap:wrap">
          <button class="btn primary" type="button" data-demo-card-return ${busy ? "disabled" : ""}>${t("Voltar aos meus dados")}</button>
          ${isDisguised && info.has_shape ? html`<button class="btn sm ghost" type="button" data-demo-reveal-shape>${icon("external")}${t("Ver o que foi lido dos meus dados")}</button>` : ""}
        </div>
      </section>`);
      return;
    }

    const builtKind = info.built?.kind || null;
    const running = Boolean(activeJob && activeJob.status === "running");

    mount(host, html`<section class="card demo-card" id="demo-card">
      <div class="card-head">
        <h2>${t("Demonstração")}</h2>
        ${builtKind ? html`<span class="hint">${builtKind === "disguised"
          ? t("montada: meus dados disfarçados")
          : t("montada: dados de exemplo")}</span>` : ""}
      </div>

      <div class="demo-option">
        <p>${t("Dados de exemplo: pessoas, mensagens e histórias inventadas, para conhecer ou apresentar o Saudade sem mostrar nada seu.")}</p>
        <div class="row" style="margin-top:10px;gap:8px;flex-wrap:wrap">
          <button class="btn sm" type="button" id="demo-open-sample" data-demo-sample="open" ${running || busy ? "disabled" : ""}>
            ${icon("sparkle")}${t("Abrir com dados de exemplo")}
          </button>
          ${builtKind === "sample" ? html`<button class="btn sm ghost" type="button" data-demo-sample="rebuild" ${running || busy ? "disabled" : ""}>
            ${icon("refresh")}${t("Montar de novo")}
          </button>` : ""}
        </div>
      </div>

      ${allowDisguised && info.has_real_data ? html`<div class="demo-option demo-option-sep" id="demo-disguised-option">
        <p>${t("Meus dados disfarçados: o mesmo formato dos seus dados (quantas pessoas, quanto contato por ano, os círculos), com todos os nomes, endereços e textos trocados por inventados.")}</p>
        <p class="tag-note" style="margin-top:6px">${t("Quem assistir vê quantas pessoas existem, em que anos houve mais contato, que papéis e que círculos existem; só não vê quem é quem nem o que foi dito.")}</p>
        ${builtKind === "disguised" && info.built?.scaled ? html`<p class="tag-note" style="margin-top:6px">${demoScaledText(info.built)}</p>` : ""}
        <div class="row" style="margin-top:10px;gap:8px;flex-wrap:wrap">
          ${builtKind === "disguised" ? html`
            <button class="btn sm" type="button" id="demo-open-disguised" data-demo-disguised="open" ${running || busy ? "disabled" : ""}>
              ${icon("sparkle")}${t("Abrir")}
            </button>
            <button class="btn sm ghost" type="button" data-demo-disguised="rebuild" ${running || busy ? "disabled" : ""}>
              ${icon("refresh")}${t("Montar de novo")}
            </button>
          ` : html`
            <button class="btn sm" type="button" id="demo-build-disguised" data-demo-disguised="build" ${running || busy ? "disabled" : ""}>
              ${icon("sparkle")}${t("Montar e abrir")}
            </button>
          `}
          ${info.has_shape ? html`<button class="btn sm ghost" type="button" data-demo-reveal-shape>${icon("external")}${t("Ver o que foi lido dos meus dados")}</button>` : ""}
        </div>
      </div>` : ""}

      <div id="demo-card-job" style="margin-top:${running || errorText ? "12px" : "0"}">${running
        ? jobBarMarkup(activeJob)
        : (errorText ? html`<div class="jobbar bad" role="alert">${icon("alert")}<span class="jobbar-text">${errorText}</span></div>` : "")}</div>
    </section>`);
  }

  async function runBuildAndSwitch(kind) {
    busy = true;
    errorText = "";
    draw();
    try {
      const started = await api.post("/api/demo/build", { kind }, { signal });
      const label = kind === "disguised" ? t("Montando dados disfarçados…") : t("Montando dados de exemplo…");
      activeJob = { id: started.job, status: "running", label, detail: label, done: 0, total: kind === "disguised" ? 8 : 6 };
      draw();
      const finished = await waitJob(started.job, (j) => {
        if (signal?.aborted) return;
        activeJob = j;
        const slot = $("#demo-card-job", host);
        if (slot) {
          slot.style.marginTop = "12px";
          mount(slot, jobBarMarkup(activeJob));
        }
      }, { every: 400, signal });
      if (signal?.aborted || !finished) return;
      activeJob = null;
      if (finished.status !== "done") {
        busy = false;
        errorText = t("Não concluiu: {error}", { error: finished.error || t("erro") });
        draw();
        toast(errorText, "bad");
        return;
      }
      info = await api.get("/api/demo", null, { signal });
      await switchBase("demo", { onStatus: (msg) => { statusText = msg; draw(); } });
    } catch (err) {
      activeJob = null;
      statusText = "";
      busy = false;
      errorText = err.message;
      draw();
      toast(err.message, "bad");
    }
  }

  host.addEventListener("click", async (e) => {
    if (e.target.closest("[data-demo-card-return]")) {
      busy = true;
      draw();
      try {
        await switchBase("real", { onStatus: (msg) => { statusText = msg; draw(); } });
      } catch (err) {
        statusText = "";
        busy = false;
        draw();
        toast(err.message, "bad");
      }
      return;
    }
    if (e.target.closest("[data-demo-reveal-shape]")) {
      try {
        const res = await api.post("/api/demo/reveal-shape", {});
        if (!res.opened && res.file) {
          toast(t("Arquivo do formato salvo em {file}", { file: res.file }));
        }
      } catch (err) {
        toast(err.message, "bad");
      }
      return;
    }
    const sampleBtn = e.target.closest("[data-demo-sample]");
    if (sampleBtn) {
      const action = sampleBtn.dataset.demoSample;
      if (action === "open" && info.built?.kind === "sample") {
        busy = true;
        draw();
        try {
          await switchBase("demo", { onStatus: (msg) => { statusText = msg; draw(); } });
        } catch (err) {
          statusText = "";
          busy = false;
          draw();
          toast(err.message, "bad");
        }
      } else {
        await runBuildAndSwitch("sample");
      }
      return;
    }
    const disgBtn = e.target.closest("[data-demo-disguised]");
    if (disgBtn) {
      const action = disgBtn.dataset.demoDisguised;
      if (action === "open" && info.built?.kind === "disguised") {
        busy = true;
        draw();
        try {
          await switchBase("demo", { onStatus: (msg) => { statusText = msg; draw(); } });
        } catch (err) {
          statusText = "";
          busy = false;
          draw();
          toast(err.message, "bad");
        }
      } else {
        await runBuildAndSwitch("disguised");
      }
    }
  }, { signal });

  draw();
  if (activeJob && activeJob.status === "running") {
    waitJob(activeJob.id, (j) => {
      if (signal?.aborted) return;
      activeJob = j;
      draw();
    }, { every: 500, signal }).then(async (done) => {
      if (signal?.aborted || !done) return;
      activeJob = null;
      info = await api.get("/api/demo", null, { signal }).catch(() => info);
      draw();
    }).catch(() => {});
  }
}
