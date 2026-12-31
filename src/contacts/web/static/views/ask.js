// Ask (#/ask): a question to the owner's own archive. The answer cites the passages
// it rests on (date, channel, people, the text), or says it found nothing. Counts and dates come
// straight from the database; other questions are read by the local model. Nothing leaves the machine.
// A list of people comes as a table, with a button that copies the e-mails; "who is the most..."
// comes as the person, why, and the next few. What the local model read ("confira") and what no
// rule or filter could use ("Não usei") are said apart, under the answer, never left out.
// #/ask?uid=<uid> fixes the person; &q=<text>&go=1 asks at once (the dossier's box).
import {
  $, api, CHANNEL_LABEL, CIRCLE_LABEL, copyText, currentLang, date, empty, hashQuery, html, icon, mount, N_, num,
  renderMsg, saveFile, setHashQuery, statusBadge, t, tHtml, tn, toast, waitJob,
} from "../lib.js";

const EXAMPLES = [
  N_("Quem é a pessoa mais importante da minha vida hoje?"),
  N_("Os e-mails das 100 pessoas mais próximas que falam português"),
  N_("Com quem não falo há mais de 1 ano?"),
  N_("Quando troquei a primeira mensagem com …?"),
  N_("Com quem eu mais falei em 2012?"),
  N_("A quem estou devendo resposta há mais de 30 dias?"),
  N_("O que … me disse sobre …?"),
];
// The last question asked here and its job. A change of language draws the screen again
// (ctx.relocalize): the answer, or the wait for it, comes back instead of being lost.
let lastAsked = null;   // {uid, question, job, result}
const STEPS = [
  N_("lendo a pergunta…"),
  N_("buscando no arquivo…"),
  N_("o modelo está lendo os trechos…"),
  N_("o modelo está lendo os trechos…"),
  N_("conferindo as citações…"),
];

// The state of the search index, and the buttons that build it here: no terminal. `work` is the
// progress line of a build that is running; `confirmVectors` asks before the local model is used.
function statusNote(s, { work = null, confirmVectors = false } = {}) {
  if (!s) return "";
  if (work) return html`<p class="tag-note" role="status">${icon("refresh")} ${work}</p>`;
  if (!s.indexed) {
    return html`<p class="flag-note">${icon("alert")}<span>${t("O índice de busca ainda não foi montado: até lá, só as perguntas de contagem e datas funcionam.")}</span></p>
      <p style="margin-top:8px"><button class="btn sm" type="button" data-index>${icon("refresh")}${t("Montar o índice de busca")}</button></p>
      <p class="tag-note" style="margin-top:6px">${t("O índice é montado neste computador, lendo as suas mensagens, e pode levar alguns minutos num arquivo grande. Não usa o modelo local.")}</p>`;
  }
  const vectors = Object.values(s.vectors || {}).reduce((a, n) => a + n, 0);
  const indexed = s.indexed_at
    ? tn(s.passages, "{n} trecho indexado em {date}", "{n} trechos indexados em {date}", { date: date(s.indexed_at) })
    : tn(s.passages, "{n} trecho indexado", "{n} trechos indexados");
  const search = vectors
    ? tn(vectors, "busca por palavras e por significado ({n} vetor)", "busca por palavras e por significado ({n} vetores)")
    : t("busca por palavras");
  return html`<p class="tag-note">${t("{indexed} · {search}. Datas em UTC.", { indexed, search })}
      <button class="btn sm ghost" type="button" data-index>${t("Atualizar o índice")}</button>
      ${confirmVectors ? "" : html`<button class="btn sm ghost" type="button" data-index-vectors>${vectors ? t("Atualizar a busca por significado") : t("Acrescentar busca por significado")}</button>`}</p>
    ${confirmVectors ? html`<p class="tag-note" style="margin-top:6px">${t("A busca por significado pede ao modelo local (Ollama) um vetor para cada trecho: num arquivo grande leva bastante tempo, e o computador fica ocupado.")}
      <button class="btn sm" type="button" data-index-vectors-go>${t("Começar")}</button>
      <button class="btn sm ghost" type="button" data-index-vectors-no>${t("Agora não")}</button></p>` : ""}`;
}

function personChip(person) {
  if (!person) return "";
  return html`<span class="chip" id="ask-person">${icon("people")}${tHtml("sobre {person}", {
    person: html`<a href="#/p/${person.uid}">${person.name || person.uid}</a>`,
  })}
    <button type="button" class="btn ghost sm" id="ask-person-clear" title="${t("perguntar sobre todos")}" aria-label="${t("tirar a pessoa")}">${icon("x")}</button></span>`;
}

function passage(c) {
  const where = c.kind === "group"
    ? html` · ${t("grupo “{title}”", { title: c.title || t("sem nome") })}`
    : c.title ? html` · ${c.title}` : "";
  return html`<article class="cite">
    <div class="cite-head"><span class="cite-num">[${c.n}]</span><span>${date(c.date)}${c.end && c.end !== c.date ? ` – ${date(c.end)}` : ""}</span>
      <span class="src">${CHANNEL_LABEL[c.channel] || c.channel}</span><span class="muted">${where}</span>
      ${(c.people || []).slice(0, 6).map((p) => html`<a href="#/p/${p.uid}">${p.name || p.uid}</a>`)}</div>
    <pre class="cite-text">${c.text}</pre>
    <span class="muted small" title="${t("chave estável deste trecho")}">${c.key}</span>
  </article>`;
}

// The CSV of a list (name, e-mail): the same people the copy takes, with an e-mail and not flagged.
// A BOM so spreadsheets read the accents; a cell that starts like a formula gets a quote first.
export function peopleCsv(rows) {
  const cell = (v) => {
    let s = String(v ?? "");
    if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`;
    return /[",\n\r;]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = rows.filter((p) => p.email && !p.dnc).map((p) => `${cell(p.name || "")},${cell(p.email)}`);
  return "﻿" + [t("nome,email"), ...lines].join("\r\n") + "\r\n";
}

export function copyEmails(rows, mode = "lines") {
  const emails = rows.filter((p) => p.email && !p.dnc).map((p) => p.email);
  if (emails.length) copyText(emails.join(mode === "comma" ? ", " : "\n"));
}

export function downloadCsv(rows, filename) {
  saveFile(filename || t("perguntar-{date}.csv", { date: new Date().toISOString().slice(0, 10) }), peopleCsv(rows));
}

// A list of people (people_query): who, the e-mail to write to, the counts, the last contact.
// Whoever must not be contacted stays in the table, flagged, and out of the copied e-mails and the CSV.
function peopleTable(table, question = "") {
  // "um por linha", "one per line": the plain list comes open, ready to read or select.
  const lines = /\b(um|uma) (e-?mail |endere[cç]o )?por linha\b|\bone (?:e-?mail |address )?per line\b/i.test(question);
  if (!table || !table.rows?.length) return "";
  const copyable = table.rows.filter((p) => p.email && !p.dnc).length;
  const kept = table.rows.filter((p) => p.email && p.dnc).length;
  const emailCount = tn(copyable, "{n} e-mail", "{n} e-mails");
  const keptNote = kept
    ? tn(kept,
      "{n} de quem não deve ser contatado fica fora da cópia e do CSV",
      "{n} de quem não deve ser contatado ficam fora da cópia e do CSV")
    : "";
  return html`<section class="card flush" id="ask-people">
    <div class="card-head" style="padding:12px 16px 0"><h2>${t("Pessoas")}</h2>
      <span class="hint">${t("{shown} de {total} · só nesta máquina", { shown: num(table.shown), total: num(table.total) })}</span></div>
    <div class="row" style="padding:0 16px 10px;gap:8px;flex-wrap:wrap">
      <button type="button" class="btn sm" data-copy="lines" ${copyable ? "" : "disabled"}>${icon("copy")}${t("copiar e-mails (um por linha)")}</button>
      <button type="button" class="btn sm" data-copy="comma" ${copyable ? "" : "disabled"}>${icon("copy")}${t("copiar separados por vírgula")}</button>
      <button type="button" class="btn sm" data-csv ${copyable ? "" : "disabled"} title="${t("Um arquivo .csv com nome e e-mail de cada pessoa da lista, salvo nesta máquina")}">${icon("download")}${t("baixar CSV")}</button>
      <span class="muted small">${keptNote ? `${emailCount} · ${keptNote}` : emailCount}</span>
    </div>
    ${copyable ? html`<details class="ask-emails" style="padding:0 16px 10px" ${lines ? "open" : ""}>
      <summary>${t("E-mails, um por linha ({n})", { n: num(copyable) })}</summary>
      <pre class="cite-text">${table.rows.filter((p) => p.email && !p.dnc).map((p) => p.email).join("\n")}</pre></details>` : ""}
    <div class="table-wrap"><table class="data">
      <thead><tr><th>${t("Nome")}</th><th>${t("E-mail")}</th><th>${table.filters?.calls ? t("Ligações feitas") : t("Enviadas")}</th><th>${table.filters?.calls ? t("Ligações recebidas") : t("Recebidas")}</th><th>${table.filters?.calls ? t("Última ligação") : t("Último contato")}</th></tr></thead>
      <tbody>${table.rows.map((p) => html`<tr>
        <td><a href="#/p/${p.uid}">${p.name || p.uid}</a>${p.circle ? html` <span class="muted small">${CIRCLE_LABEL[p.circle] || ""}</span>` : ""}
          ${p.dnc ? html` <span class="flag bad" title="${t("não contatar: fica fora da cópia")}">${icon("ban")}${renderMsg(p.dnc_msg || p.dnc)}</span>` : ""}</td>
        <td>${p.email ? html`<span>${p.email}</span> ${statusBadge(p.email_status)}` : html`<span class="muted">—</span>`}</td>
        <td>${num(p.sent)}</td><td>${num(p.received)}</td><td>${p.last ? date(p.last) : "–"}</td></tr>`)}</tbody>
    </table></div></section>`;
}

// The notes are in the answer's text too (for the terminal); on the page they stand apart.
function mainText(r) {
  return (r.notes || []).reduce((text, n) => text.replace(n.text, ""), r.answer || "").replace(/[ \t]{2,}/g, " ").trim();
}

function notes(r) {
  if (!(r.notes || []).length) return "";
  return html`<div class="ask-notes" style="display:grid;gap:6px;margin-top:8px">${r.notes.map((n) => n.kind === "model" || n.kind === "likely"
    ? html`<p class="tag-note" data-note="${n.kind}">${icon("help")} ${n.text}</p>`
    : html`<p class="flag-note" data-note="${n.kind}">${icon("alert")}<span>${n.text}</span></p>`)}</div>`;
}

function answer(r) {
  let how = r.route === "estrutural"
    ? t("contagem exata no banco")
    : t("busca + {model}", { model: r.model || t("modelo local") });
  if (r.planned_by) how = t("pergunta lida pelo modelo local · {how}", { how });
  const sec = currentLang() === "en" ? String(r.seconds ?? 0) : String(r.seconds ?? 0).replace(".", ",");
  const people = r.people || [];
  return html`<section class="card">
      <div class="card-head"><h2>${t("Resposta")}</h2><span class="hint">${t("{how} · {sec} s", { how, sec })}</span></div>
      ${r.found || r.needs_index ? "" : html`<p class="tag-note">${icon("help")} ${t("Não encontrado não é erro: o arquivo pode não ter isso, ou a pergunta pode ser dita de outro jeito.")}</p>`}
      <p class="answer">${mainText(r)}</p>
      ${r.needs_index ? html`<p style="margin-top:8px"><button class="btn sm" type="button" data-index>${icon("refresh")}${t("Montar o índice de busca")}</button></p>` : ""}
      ${notes(r)}
      ${people.length ? html`<ul class="list-plain" id="ask-list" style="margin-top:8px">${people.map((p) => html`<li>
        <a href="#/p/${p.uid}">${p.lead ? html`<strong>${p.name || p.uid}</strong>` : p.name || p.uid}</a>
        <span class="meta" style="white-space:normal;text-align:right">${p.detail || ""}</span></li>`)}</ul>` : ""}
      ${r.person?.note ? html`<p class="tag-note" style="margin-top:8px">${r.person.note}
        <a href="#/p/${r.person.uid}">${t("abrir o dossiê")}</a></p>` : ""}
      ${r.period?.label ? html`<p class="tag-note">${t("Período lido da pergunta: {period}.", { period: r.period.label })}</p>` : ""}
    </section>
    ${peopleTable(r.table, r.question || "")}
    ${(r.citations || []).length ? html`<section class="card">
      <div class="card-head"><h2>${t("Trechos citados")}</h2><span class="hint">${t("{n} · só nesta máquina", { n: num(r.citations.length) })}</span></div>
      ${r.citations.map(passage)}</section>` : ""}
    ${(r.consulted || []).length > (r.citations || []).length ? html`<details class="card consulted"><summary>${t("Trechos que o modelo leu ({n})", { n: num(r.consulted.length) })}</summary>
      <ul class="list-plain">${r.consulted.map((c) => html`<li><span>${date(c.date)} <span class="src">${CHANNEL_LABEL[c.channel] || c.channel}</span>
        ${c.kind === "group" ? html`<span class="muted">${t("grupo “{title}”", { title: c.title || "" })}</span>` : c.title ? html`<span class="muted">${c.title}</span>` : ""}</span>
        <span class="meta">${c.key}</span></li>`)}</ul></details>` : ""}`;
}

export async function render(el, _args, ctx) {
  const again = Boolean(ctx?.relocalize);
  const query = hashQuery();
  let uid = query.get("uid") || "";
  let status = await api.get("/api/memory/status", uid ? { uid } : undefined).catch(() => null);
  if (status && status.available === false) {
    mount(el, empty(t("Perguntar ainda não está disponível nesta base.")));
    return;
  }
  let person = status?.person || null;
  if (uid && !person) uid = "";
  mount(el, html`<div class="page">
    <div class="page-head"><div><h1>${t("Perguntar")}</h1>
      <p class="sub">${t("Pergunte ao seu passado. A resposta cita as mensagens em que se apoia, ou diz que não encontrou. Tudo roda nesta máquina.")}</p></div></div>
    <section class="card">
      <form id="ask-form">
        <label class="field">${t("Sua pergunta")}
          <textarea id="ask-q" rows="3" maxlength="20000" placeholder="${t("Ex.: O que a Ana me disse sobre o retiro de meditação?")}"></textarea></label>
        <div class="row" style="margin-top:10px;justify-content:space-between">
          <span class="row"><span id="ask-person-wrap">${personChip(person)}</span>
            <label class="check"><input type="checkbox" id="ask-groups" checked> ${t("incluir grupos")}</label></span>
          <button class="btn primary" id="ask-go" type="submit">${icon("search")}${t("Perguntar")}</button>
        </div>
      </form>
      <p class="tag-note" style="margin-top:10px">${t("Exemplos:")} ${EXAMPLES.map((ex, i) => {
        const text = t(ex);
        return html`${i ? " · " : ""}<a href="#" data-example="${text}">${text}</a>`;
      })}</p>
      <div id="ask-status" style="margin-top:10px">${statusNote(status)}</div>
    </section>
    <div id="ask-out" class="stack"></div>
  </div>`);
  const box = $("#ask-q", el);
  box.value = query.get("q") || "";

  let running = false;
  let last = null;
  // Waits for the job of a question and shows its answer (asked now, or before a change of language).
  async function follow(id, out) {
    const job = await waitJob(id, (j) => {
      const p = $("#ask-progress", el);
      if (p && j.status === "running") p.textContent = t(STEPS[Math.min(j.done || 0, STEPS.length - 1)]);
    }, 1000);
    if (job.status !== "done" || !job.result) {
      const errMsg = job.error
        ? t("Não deu para responder agora ({error}). Se o modelo local estiver ocupado, tente de novo em alguns minutos.", { error: job.error })
        : t("Não deu para responder agora. Se o modelo local estiver ocupado, tente de novo em alguns minutos.");
      mount(out, html`<section class="card"><p class="flag-note">${icon("alert")}<span>${errMsg}</span></p></section>`);
    } else {
      last = job.result;
      if (lastAsked?.job === id) lastAsked.result = job.result;
      mount(out, answer(job.result));
    }
  }
  async function wait(start) {
    if (running) return;
    running = true;
    const go = $("#ask-go", el);
    go.disabled = true;
    const out = $("#ask-out", el);
    mount(out, html`<section class="card"><p class="muted" id="ask-progress">${t("Perguntando…")}</p></section>`);
    try {
      await follow(await start(), out);
    } catch (err) {
      mount(out, html`<section class="card"><p class="flag-note">${icon("alert")}<span>${err.message}</span></p></section>`);
    } finally {
      running = false;
      go.disabled = false;
    }
  }
  async function ask() {
    const question = box.value.trim();
    if (question.length < 3) return toast(t("Escreva a pergunta"), "bad");
    if (running) return;
    setHashQuery("/ask", { uid, q: question });
    await wait(async () => {
      const { job: id } = await api.post("/api/memory/ask", { question, uid: uid || null, groups: $("#ask-groups", el).checked });
      lastAsked = { uid, question, job: id, result: null };
      return id;
    });
  }

  // The search index, built or refreshed from here. One job at a time: not while a question waits.
  let indexing = false;
  const drawStatus = (opts) => { const box = $("#ask-status", el); if (box) mount(box, statusNote(status, opts)); };
  async function buildIndex(vectors) {
    if (indexing || running) return;
    indexing = true;
    drawStatus({ work: t("Montando o índice de busca…") });
    try {
      const { job: id } = await api.post("/api/memory/index", { vectors });
      const job = await waitJob(id, (j) => {
        if (j.status === "running" && j.detail) drawStatus({ work: j.detail });
      }, 1000);
      status = await api.get("/api/memory/status", uid ? { uid } : undefined).catch(() => status);
      if (job.status !== "done") {
        toast(job.error ? t("O índice não ficou pronto: {error}", { error: job.error }) : t("O índice não ficou pronto."), "bad");
      } else if (!job.result?.passages) {
        toast(t("Ainda não há mensagens para indexar. Traga os seus dados primeiro."), "bad");
      } else {
        toast(tn(job.result.passages, "Índice de busca pronto: {n} trecho.", "Índice de busca pronto: {n} trechos."));
      }
    } catch (err) {
      toast(err.message, "bad");
    } finally {
      indexing = false;
      drawStatus();
    }
  }

  el.addEventListener("submit", (e) => { e.preventDefault(); ask(); });
  el.addEventListener("keydown", (e) => {
    if (e.target === box && e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); ask(); }
  });
  el.addEventListener("click", (e) => {
    const example = e.target.closest("[data-example]");
    if (example) {
      e.preventDefault();
      box.value = example.dataset.example;
      const at = box.value.indexOf("…");
      box.focus();
      if (at >= 0) box.setSelectionRange(at, at + 1);
      return;
    }
    if (e.target.closest("[data-index]")) return void buildIndex(false);
    if (e.target.closest("[data-index-vectors]")) return void drawStatus({ confirmVectors: true });
    if (e.target.closest("[data-index-vectors-no]")) return void drawStatus();
    if (e.target.closest("[data-index-vectors-go]")) return void buildIndex(true);
    const copy = e.target.closest("[data-copy]");
    if (copy && last?.table) {
      copyEmails(last.table.rows, copy.dataset.copy);
      return;
    }
    if (e.target.closest("[data-csv]") && last?.table) {
      downloadCsv(last.table.rows);
      return;
    }
    if (e.target.closest("#ask-person-clear")) {
      uid = "";
      person = null;
      mount($("#ask-person-wrap", el), "");
      setHashQuery("/ask", { q: box.value.trim() });
    }
  });
  const kept = again && lastAsked?.uid === uid && lastAsked.question === box.value.trim() ? lastAsked : null;
  if (kept?.result) {
    last = kept.result;
    mount($("#ask-out", el), answer(kept.result));
  } else if (kept) {
    wait(async () => kept.job);
  } else if (query.get("go") === "1" && box.value.trim()) ask();
  else box.focus();
}
