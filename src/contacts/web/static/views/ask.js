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

function fmtBytes(bytes) {
  const b = Number(bytes) || 0;
  if (b >= 2 ** 30) return t("{n} GB", { n: num((b / 2 ** 30).toFixed(1)) });
  return t("{n} MB", { n: num(Math.max(1, Math.round(b / 2 ** 20))) });
}

function fmtEstimate(seconds) {
  if (!(seconds > 0)) return t("leva de minutos a horas, conforme o computador");
  if (seconds < 60) return tn(Math.max(1, Math.round(seconds)), "leva ~{n} segundo", "leva ~{n} segundos");
  if (seconds < 3600) return tn(Math.max(1, Math.round(seconds / 60)), "leva ~{n} minuto", "leva ~{n} minutos");
  const h = Math.floor(seconds / 3600);
  const m = Math.round((seconds % 3600) / 60);
  if (!m) return tn(h, "leva ~{n} hora", "leva ~{n} horas");
  return t("leva ~{h} h {m} min", { h: num(h), m: num(m) });
}

function fmtRemaining(seconds) {
  if (!(seconds > 0)) return t("leva de minutos a horas, conforme o computador");
  if (seconds < 60) return tn(Math.max(1, Math.round(seconds)), "falta ~{n} segundo", "faltam ~{n} segundos");
  if (seconds < 3600) return tn(Math.max(1, Math.round(seconds / 60)), "falta ~{n} minuto", "faltam ~{n} minutos");
  const h = Math.floor(seconds / 3600);
  const m = Math.round((seconds % 3600) / 60);
  if (!m) return tn(h, "falta ~{n} hora", "faltam ~{n} horas");
  return t("faltam ~{h} h {m} min", { h: num(h), m: num(m) });
}

function upgradeOfferBox(s, { confirmUpgrade = false } = {}) {
  const total = s?.passages || 0;
  const ready = s?.vectors_ready ?? 0;
  if (!(total > 0 && ready > 0 && s.default_vector_space && s.vector_space && s.vector_space !== s.default_vector_space)) {
    return "";
  }
  const currentModel = s.vector_model || "nomic-embed-text:latest";
  const defaultModel = s.default_vector_model || "embeddinggemma:300m";
  const defaultReady = s.default_vectors_ready || 0;
  const missingDefault = Boolean(s.ollama_running && s.default_vector_model_installed === false && !s.demo);
  if (defaultReady > 0 && defaultReady < total) {
    const eta = fmtRemaining(s.default_eta_seconds);
    return html`<div class="ask-meaning-offer">
      <span>${t("Troca para {model} incompleta: {done} de {total} trechos ({eta}). A busca continua usando {current} até o novo ficar pronto.", {
        model: defaultModel,
        done: num(defaultReady),
        total: num(total),
        eta,
        current: currentModel,
      })}</span>
      <div class="ask-meaning-actions">
        ${missingDefault
          ? html`<span class="tag-note">${t("O modelo {model} ainda não está no Ollama.", { model: defaultModel })}</span>
            <button class="btn sm" type="button" data-pull-vector-model="${defaultModel}">${icon("download")}${s.default_vector_model_size > 0
              ? t("Baixar {model} (~{size})", { model: defaultModel, size: fmtBytes(s.default_vector_model_size) })
              : t("Baixar {model}", { model: defaultModel })}</button>`
          : html`<button class="btn sm" type="button" data-upgrade-vectors-resume>${t("Continuar troca para {model}", { model: defaultModel })}</button>`}
      </div>
    </div>`;
  }
  const passagesLabel = tn(total, "{n} trecho", "{n} trechos");
  const estimate = fmtEstimate(s.default_eta_seconds);
  return html`<div class="ask-meaning-offer">
    <span>${t("A busca por significado usa o modelo {current}; o padrão atual é {model}.", {
      current: currentModel,
      model: defaultModel,
    })}</span>
    <span class="tag-note">${t("Trocar vai refazer todos os {passages} ({estimate}), e a busca continua usando {current} até o novo ficar pronto.", {
      passages: passagesLabel,
      estimate,
      current: currentModel,
    })}</span>
    <div class="ask-meaning-actions">
      ${missingDefault
        ? html`<span class="tag-note">${t("O modelo {model} ainda não está no Ollama.", { model: defaultModel })}</span>
          <button class="btn sm" type="button" data-pull-vector-model="${defaultModel}">${icon("download")}${s.default_vector_model_size > 0
            ? t("Baixar {model} (~{size})", { model: defaultModel, size: fmtBytes(s.default_vector_model_size) })
            : t("Baixar {model}", { model: defaultModel })}</button>`
        : confirmUpgrade
          ? html`<span class="tag-note">${t("Usa o modelo local ({model}) no Ollama deste computador.", { model: defaultModel })}</span>
            <button class="btn sm" type="button" data-upgrade-vectors-go>${t("Começar")}</button>
            <button class="btn sm ghost" type="button" data-upgrade-vectors-no>${t("Agora não")}</button>`
          : html`<button class="btn sm" type="button" data-upgrade-vectors>${t("Trocar para {model}", { model: defaultModel })}</button>`}
    </div>
  </div>`;
}

// The state of the search index, and the buttons that build it here: no terminal. `work` is the
// progress line of a words-only index build; `indexJob` is a running meaning-search vector build;
// `pullJob` is a running vector-model download via /api/intake/ai-pull.
function statusNote(s, { work = null, confirmVectors = false, confirmUpgrade = false, indexJob = null, pullJob = null, stopping = false } = {}) {
  if (!s) return "";
  if (pullJob && pullJob.status === "running") {
    const modelName = pullJob.meta?.model || s.vector_model || "";
    const pct = pullJob.total > 0 ? Math.min(100, Math.round((100 * (pullJob.done || 0)) / pullJob.total)) : 0;
    return html`<div class="ask-vector-box" role="status">
      <div class="ask-vector-head">
        <span>${icon("refresh")} ${pullJob.detail || t("Baixando {model}…", { model: modelName })}</span>
      </div>
      ${pullJob.total > 0 ? html`<div class="meter"><span style="width:${pct}%"></span></div>` : ""}
    </div>`;
  }
  if (indexJob && indexJob.status === "running" && indexJob.meta?.vectors) {
    const meta = indexJob.meta || {};
    if (meta.phase === "index") {
      return html`<p class="tag-note" role="status">${icon("refresh")} ${indexJob.detail || t("Montando o índice de busca…")}</p>`;
    }
    const total = meta.passages_total ?? s.passages ?? 0;
    const ready = meta.vectors_ready ?? 0;
    const pct = total > 0 ? Math.min(100, Math.round((100 * ready) / total)) : 0;
    const eta = fmtRemaining(meta.eta_seconds);
    const isStopping = stopping || Boolean(meta.stopping);
    return html`<div class="ask-vector-box" role="status">
      <div class="ask-vector-head">
        <span>${icon("refresh")} ${t("{done} de {total} trechos · {eta}", { done: num(ready), total: num(total), eta })}</span>
        <button class="btn sm" type="button" data-stop-vectors ${isStopping ? "disabled" : ""}>${isStopping ? t("Parando…") : t("Parar")}</button>
      </div>
      <div class="meter"><span style="width:${pct}%"></span></div>
      <span class="tag-note">${t("Roda neste computador. Durante a construção, a busca por palavras continua funcionando.")}</span>
    </div>`;
  }
  if (work) return html`<p class="tag-note" role="status">${icon("refresh")} ${work}</p>`;
  if (!s.indexed) {
    return html`<p class="flag-note">${icon("alert")}<span>${t("O índice de busca ainda não foi montado: até lá, só as perguntas de contagem e datas funcionam.")}</span></p>
      <p style="margin-top:8px"><button class="btn sm" type="button" data-index>${icon("refresh")}${t("Montar o índice de busca")}</button></p>
      <p class="tag-note" style="margin-top:6px">${t("O índice é montado neste computador, lendo as suas mensagens, e pode levar alguns minutos num arquivo grande. Não usa o modelo local.")}</p>`;
  }

  const total = s.passages || 0;
  const ready = s.vectors_ready != null
    ? s.vectors_ready
    : Object.values(s.vectors || {}).reduce((a, n) => a + n, 0);
  const modelName = s.vector_model || "nomic-embed-text:latest";
  const missingModel = Boolean(s.ollama_running && s.vector_model_installed === false && !s.demo);

  const indexed = s.indexed_at
    ? tn(total, "{n} trecho indexado em {date}", "{n} trechos indexados em {date}", { date: date(s.indexed_at) })
    : tn(total, "{n} trecho indexado", "{n} trechos indexados");

  if (total > 0 && ready >= total) {
    const search = tn(ready, "busca por palavras e por significado ({n} vetor)", "busca por palavras e por significado ({n} vetores)");
    return html`<p class="tag-note">${t("{indexed} · {search}. Datas em UTC.", { indexed, search })}
      <button class="btn sm ghost" type="button" data-index>${t("Atualizar o índice")}</button>
      <button class="btn sm ghost" type="button" data-index-vectors-resume>${t("Atualizar a busca por significado")}</button></p>
      ${upgradeOfferBox(s, { confirmUpgrade })}`;
  }

  if (ready > 0 && ready < total) {
    const search = t("busca por palavras e por significado ({done} de {total} trechos)", { done: num(ready), total: num(total) });
    const eta = fmtRemaining(s.eta_seconds);
    return html`<p class="tag-note">${t("{indexed} · {search}. Datas em UTC.", { indexed, search })}
        <button class="btn sm ghost" type="button" data-index>${t("Atualizar o índice")}</button></p>
      <div class="ask-meaning-offer">
        <span>${t("Busca por significado incompleta: {done} de {total} trechos ({eta}). Roda neste computador e continua de onde parou.", {
          done: num(ready),
          total: num(total),
          eta,
        })}</span>
        <div class="ask-meaning-actions">
          ${missingModel
            ? html`<span class="tag-note">${t("O modelo {model} ainda não está no Ollama.", { model: modelName })}</span>
              <button class="btn sm" type="button" data-pull-vector-model="${modelName}">${icon("download")}${s.vector_model_size > 0
                ? t("Baixar {model} (~{size})", { model: modelName, size: fmtBytes(s.vector_model_size) })
                : t("Baixar {model}", { model: modelName })}</button>`
            : html`<button class="btn sm" type="button" data-index-vectors-resume>${t("Continuar")}</button>`}
        </div>
      </div>
      ${upgradeOfferBox(s, { confirmUpgrade })}`;
  }

  const passagesLabel = tn(total, "{n} trecho", "{n} trechos");
  const estimate = fmtEstimate(s.eta_seconds);
  return html`<p class="tag-note">${t("{indexed} · {search}. Datas em UTC.", { indexed, search: t("busca por palavras") })}
      <button class="btn sm ghost" type="button" data-index>${t("Atualizar o índice")}</button></p>
    ${total > 0 ? html`<div class="ask-meaning-offer">
      <span>${t("Hoje a busca só acha as palavras da pergunta; ligar a busca por significado acha também o que foi dito com outras palavras.")}</span>
      <span class="tag-note">${t("Roda neste computador ({passages}; {estimate}) e você pode parar e continuar quando quiser.", {
        passages: passagesLabel,
        estimate,
      })}</span>
      <div class="ask-meaning-actions">
        ${missingModel
          ? html`<span class="tag-note">${t("O modelo {model} ainda não está no Ollama.", { model: modelName })}</span>
            <button class="btn sm" type="button" data-pull-vector-model="${modelName}">${icon("download")}${s.vector_model_size > 0
              ? t("Baixar {model} (~{size})", { model: modelName, size: fmtBytes(s.vector_model_size) })
              : t("Baixar {model}", { model: modelName })}</button>`
          : confirmVectors
            ? html`<span class="tag-note">${t("Usa o modelo local ({model}) no Ollama deste computador.", { model: modelName })}</span>
              <button class="btn sm" type="button" data-index-vectors-go>${t("Começar")}</button>
              <button class="btn sm ghost" type="button" data-index-vectors-no>${t("Agora não")}</button>`
            : html`<button class="btn sm" type="button" data-index-vectors>${t("Ligar a busca por significado")}</button>`}
      </div>
    </div>` : ""}`;
}

function personChip(person) {
  if (!person) return "";
  return html`<span class="chip" id="ask-person">${icon("people")}${tHtml("sobre {person}", {
    person: html`<a href="#/p/${person.uid}">${person.name || person.uid}</a>`,
  })}
    <button type="button" class="btn ghost sm" id="ask-person-clear" title="${t("perguntar sobre todos")}" aria-label="${t("tirar a pessoa")}">${icon("x")}</button></span>`;
}

export function passage(c) {
  const where = c.kind === "group"
    ? html` · ${t("grupo “{title}”", { title: c.title || t("sem nome") })}`
    : c.title ? html` · ${c.title}` : "";
  return html`<article class="cite" id="cite-${c.n}" tabindex="-1">
    <div class="cite-head"><span class="cite-num">[${c.n}]</span><span>${date(c.date)}${c.end && c.end !== c.date ? ` – ${date(c.end)}` : ""}</span>
      <span class="src">${CHANNEL_LABEL[c.channel] || c.channel}</span><span class="muted">${where}</span>
      ${(c.people || []).slice(0, 6).map((p) => html`<a href="#/p/${p.uid}">${p.name || p.uid}</a>`)}</div>
    <pre class="cite-text">${c.text}</pre>
    <span class="muted small" title="${t("chave estável deste trecho")}">${c.key}</span>
  </article>`;
}

// People found by a subject ("who knows about wine"): each with the words that show it and the
// number of the passage below; whoever only wrote about the subject is named apart, closed.
function bySubject(r) {
  const proved = r.people || [];
  const others = r.mentioned || [];
  return html`${proved.length ? html`<ul class="list-plain" id="ask-proved" style="margin-top:8px">${proved.map((p) => html`<li class="ask-proved">
      <a href="#/p/${p.uid}"><strong>${p.name || p.uid}</strong></a>
      <span class="meta"><button type="button" class="cite-num ask-to-cite" data-cite="${p.cite}" title="${t("ver a mensagem inteira")}">[${p.cite}]</button> ${p.detail || ""}</span>
      <q>${p.quote || ""}</q></li>`)}</ul>` : ""}
    ${others.length ? html`<details class="how-it-works ask-mentioned" id="ask-mentioned" ${proved.length ? "" : "open"}>
      <summary>${tn(r.data?.mentioned || others.length, "{n} pessoa só escreveu sobre o assunto", "{n} pessoas só escreveram sobre o assunto")}</summary>
      <p class="small">${others.map((p, i) => html`${i ? ", " : ""}<a href="#/p/${p.uid}">${p.name || p.uid}</a>`)}${(r.data?.mentioned || 0) > others.length ? "…" : ""}</p></details>` : ""}`;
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

function verdictBar(r, jobId) {
  if (r.needs_index || (!jobId && !r.verdict?.id)) return "";
  const cur = r.verdict?.verdict || null;
  const expected = r.verdict?.expected || "";
  const okOn = cur === "ok";
  const badOn = cur === "errado";
  return html`<div class="ask-verdict" data-job="${jobId || ""}" data-vid="${r.verdict_id || r.verdict?.id || ""}">
    <div class="ask-verdict-row">
      <span class="muted small">${t("Esta resposta está:")}</span>
      <button type="button" class="ask-verdict-btn ${okOn ? "on" : ""}" data-ask-verdict="ok" aria-pressed="${String(okOn)}">${icon("check")}${t("Certa")}</button>
      <button type="button" class="ask-verdict-btn ${badOn ? "on" : ""}" data-ask-verdict="errado" aria-pressed="${String(badOn)}">${icon("x")}${t("Errada")}</button>
    </div>
    ${badOn ? html`<form class="ask-expected-form">
      <input type="text" class="ask-expected-input" maxlength="500" value="${expected}"
        placeholder="${t("O que seria o certo? (opcional)")}" aria-label="${t("O que seria o certo?")}">
      <button type="submit" class="btn sm">${t("Guardar")}</button>
    </form>` : ""}
  </div>`;
}

function markedSection(items, counts, isOpen = false) {
  if (!items?.length) return "";
  const summaryCounts = t("{ok} · {wrong}", {
    ok: tn(counts?.ok || 0, "{n} certa", "{n} certas"),
    wrong: tn(counts?.errado || 0, "{n} errada", "{n} erradas"),
  });
  return html`<details class="card how-it-works ask-marked" id="ask-marked" ${isOpen ? "open" : ""}>
    <summary><span>${t("Perguntas marcadas")}</span>
      <span class="muted small num" style="margin-left:auto">${summaryCounts}</span></summary>
    <div class="how-body">
      <ul class="list-plain ask-marked-list">
        ${items.map((v) => html`<li class="ask-marked-row" data-marked-id="${v.id}">
          <div class="ask-marked-main">
            <span class="ask-verdict-pill ${v.verdict === "ok" ? "is-ok" : "is-bad"}">${v.verdict === "ok" ? t("Certa") : t("Errada")}</span>
            <span class="ask-marked-q">${v.question}</span>
            ${v.person_name || v.uid ? html`<span class="chip">${v.person_name || v.uid}</span>` : ""}
            ${v.expected ? html`<span class="muted small ask-marked-exp">${t("Certo: {text}", { text: v.expected })}</span>` : ""}
          </div>
          <div class="ask-marked-actions">
            <button type="button" class="btn sm ghost" data-reask="${v.id}">${icon("refresh")}${t("Perguntar de novo")}</button>
            <button type="button" class="btn sm ghost" data-unmark="${v.id}">${icon("x")}${t("Tirar")}</button>
          </div>
        </li>`)}
      </ul>
    </div>
  </details>`;
}

// Under an answer that one search gave: the same question, with many searches.
function deepOffer(r) {
  if (r.route !== "busca" || r.needs_index || r.data?.intent === "subject_people" || (r.steps || []).includes("model_failed")) return "";
  return html`<p class="ask-deep"><button class="btn sm" type="button" data-deep>${icon("search")}${t("Pesquisar a fundo")}</button>
    <span class="muted small">${t("Faz várias buscas, com outras palavras, e junta o que achar. Leva alguns minutos.")}</span></p>`;
}

// What a research searched for, in order, and what each search gave.
function searchPath(r) {
  const path = r.data?.path || [];
  if (!path.length) return "";
  return html`<details class="card consulted" id="ask-path"><summary>${tn(path.length, "Caminho da pesquisa: {n} busca, {read} trechos lidos", "Caminho da pesquisa: {n} buscas, {read} trechos lidos", { read: num(r.data.read || 0) })}</summary>
    <ol class="ask-path">${path.map((s) => html`<li><span>${s.asked ? t("a pergunta como foi feita") : html`“${s.text}”`}${s.years ? html` <span class="muted">${s.years}</span>` : ""}</span>
      <span class="meta">${s.found ? tn(s.found, "{n} achado", "{n} achados") : t("nada novo")}</span></li>`)}</ol></details>`;
}

function answer(r, jobId = "") {
  let how = r.route === "estrutural"
    ? t("contagem exata no banco")
    : r.route === "pesquisa" ? t("pesquisa a fundo + {model}", { model: r.model || t("modelo local") })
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
      ${r.data?.intent === "subject_people" ? bySubject(r) : people.length ? html`<ul class="list-plain" id="ask-list" style="margin-top:8px">${people.map((p) => html`<li>
        <a href="#/p/${p.uid}">${p.lead ? html`<strong>${p.name || p.uid}</strong>` : p.name || p.uid}</a>
        <span class="meta" style="white-space:normal;text-align:right">${p.detail || ""}</span></li>`)}</ul>` : ""}
      ${r.person?.note ? html`<p class="tag-note" style="margin-top:8px">${r.person.note}
        <a href="#/p/${r.person.uid}">${t("abrir o dossiê")}</a></p>` : ""}
      ${r.period?.label ? html`<p class="tag-note">${t("Período lido da pergunta: {period}.", { period: r.period.label })}</p>` : ""}
      <div id="ask-verdict-slot">${verdictBar(r, jobId)}</div>
      ${deepOffer(r)}
    </section>
    ${searchPath(r)}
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
  const viewAc = new AbortController();
  const { signal } = viewAc;
  const stopView = () => viewAc.abort();
  const again = Boolean(ctx?.relocalize);
  const query = hashQuery();
  let uid = query.get("uid") || "";
  const [initialStatus, initialVerdicts] = await Promise.all([
    api.get("/api/memory/status", { ...(uid ? { uid } : {}), ollama: "0" }, { signal }).catch(() => null),
    api.get("/api/memory/verdicts", null, { signal }).catch(() => ({ verdicts: [], counts: { total: 0, ok: 0, errado: 0 } })),
  ]);
  if (signal.aborted) return stopView;
  let status = initialStatus;
  let marked = initialVerdicts?.verdicts || [];
  let markedCounts = initialVerdicts?.counts || { total: 0, ok: 0, errado: 0 };
  if (status && status.available === false) {
    mount(el, empty(t("Perguntar ainda não está disponível nesta base.")));
    return stopView;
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
    <div id="ask-marked-wrap">${markedSection(marked, markedCounts, false)}</div>
  </div>`);
  const box = $("#ask-q", el);
  box.value = query.get("q") || "";

  let running = false;
  let last = null;
  let lastJobId = "";

  async function refreshMarked() {
    if (signal.aborted) return;
    const wasOpen = Boolean($("#ask-marked", el)?.open);
    const data = await api.get("/api/memory/verdicts", null, { signal }).catch(() => null);
    if (!data || signal.aborted) return;
    marked = data.verdicts || [];
    markedCounts = data.counts || { total: 0, ok: 0, errado: 0 };
    const wrap = $("#ask-marked-wrap", el);
    if (wrap) mount(wrap, markedSection(marked, markedCounts, wasOpen));
  }

  // Waits for the job of a question and shows its answer (asked now, or before a change of language).
  async function follow(id, out) {
    const job = await waitJob(id, (j) => {
      if (signal.aborted) return;
      const p = $("#ask-progress", el);
      if (p && j.status === "running") p.textContent = j.detail || t(STEPS[Math.min(j.done || 0, STEPS.length - 1)]);
    }, { every: 500, signal });
    if (!job || signal.aborted) return;
    if (job.status !== "done" || !job.result) {
      const errMsg = job.error
        ? t("Não deu para responder agora ({error}). Se o modelo local estiver ocupado, tente de novo em alguns minutos.", { error: job.error })
        : t("Não deu para responder agora. Se o modelo local estiver ocupado, tente de novo em alguns minutos.");
      mount(out, html`<section class="card"><p class="flag-note">${icon("alert")}<span>${errMsg}</span></p></section>`);
    } else {
      last = job.result;
      lastJobId = id;
      if (lastAsked?.job === id) lastAsked.result = job.result;
      mount(out, answer(job.result, id));
    }
  }

  async function wait(start, { canStop = false } = {}) {
    if (running) return;
    running = true;
    const go = $("#ask-go", el);
    go.disabled = true;
    const out = $("#ask-out", el);
    mount(out, html`<section class="card"><p class="muted" id="ask-progress" role="status">${t("Perguntando…")}</p>
      ${canStop ? html`<p style="margin-top:8px"><button class="btn sm" type="button" data-stop-deep>${t("Parar e responder com o que já achou")}</button></p>` : ""}</section>`);
    try {
      await follow(await start(), out);
    } catch (err) {
      mount(out, html`<section class="card"><p class="flag-note">${icon("alert")}<span>${err.message}</span></p></section>`);
    } finally {
      running = false;
      go.disabled = false;
    }
  }

  // The form as it was when the last question was asked: its words, its person, its groups.
  function asBefore() {
    box.value = lastAsked.question;
    $("#ask-groups", el).checked = lastAsked.groups !== false;
    uid = lastAsked.uid;
    person = lastAsked.person;
    mount($("#ask-person-wrap", el), personChip(person));
  }

  async function ask(deep = false) {
    const question = box.value.trim();
    if (question.length < 3) return toast(t("Escreva a pergunta"), "bad");
    if (running) return;
    const groups = $("#ask-groups", el).checked;
    setHashQuery("/ask", { uid, q: question });
    await wait(async () => {
      const { job: id } = await api.post("/api/memory/ask", { question, uid: uid || null, groups, ...(deep ? { deep } : {}) });
      lastAsked = { uid, person, question, groups, deep, job: id, result: null };
      return id;
    }, { canStop: deep });
  }

  // Index / vector construction and missing-model download. Word queries remain available while vectors build!
  let indexing = false;
  let activeIndexJobId = null;
  let stoppingVectors = false;
  let uiConfirm = { confirmVectors: false, confirmUpgrade: false };
  const drawStatus = (opts = {}) => {
    if (signal.aborted) return;
    uiConfirm = { confirmVectors: Boolean(opts.confirmVectors), confirmUpgrade: Boolean(opts.confirmUpgrade) };
    const sBox = $("#ask-status", el);
    if (sBox) mount(sBox, statusNote(status, opts));
  };

  async function followIndexJob(id, vectors) {
    indexing = true;
    activeIndexJobId = id;
    stoppingVectors = false;
    try {
      const job = await waitJob(id, (j) => {
        if (signal.aborted || j.status !== "running") return;
        if (vectors || j.meta?.vectors) {
          drawStatus({ indexJob: j, stopping: stoppingVectors });
        } else if (j.detail) {
          drawStatus({ work: j.detail });
        }
      }, { every: 400, signal });
      if (!job || signal.aborted) return;
      status = await api.get("/api/memory/status", uid ? { uid } : undefined, { signal }).catch(() => status);
      if (signal.aborted) return;
      if (job.status !== "done") {
        toast(job.error ? t("O índice não ficou pronto: {error}", { error: job.error }) : t("O índice não ficou pronto."), "bad");
      } else if (!job.result?.passages) {
        toast(t("Ainda não há mensagens para indexar. Traga os seus dados primeiro."), "bad");
      } else if (job.result?.stopped) {
        toast(t("Busca por significado pausada: {done} de {total} trechos prontos.", {
          done: num(job.result.vectors_ready ?? status?.vectors_ready ?? 0),
          total: num(job.result.passages ?? status?.passages ?? 0),
        }));
      } else {
        toast(tn(job.result.passages, "Índice de busca pronto: {n} trecho.", "Índice de busca pronto: {n} trechos."));
      }
    } catch (err) {
      if (!signal.aborted) toast(err.message, "bad");
    } finally {
      indexing = false;
      activeIndexJobId = null;
      stoppingVectors = false;
      if (!signal.aborted) drawStatus();
    }
  }

  async function buildIndex(vectors, upgrade = false) {
    if (indexing) return;
    if (!vectors && running) return;
    indexing = true;
    drawStatus(vectors ? { indexJob: { status: "running", meta: { vectors: true, upgrade, phase: "index" } } } : { work: t("Montando o índice de busca…") });
    try {
      const payload = upgrade ? { vectors: true, upgrade: true } : { vectors };
      const { job: id } = await api.post("/api/memory/index", payload);
      await followIndexJob(id, vectors);
    } catch (err) {
      indexing = false;
      drawStatus();
      toast(err.message, "bad");
    }
  }

  async function followPullJob(id, modelName) {
    indexing = true;
    try {
      const job = await waitJob(id, (j) => {
        if (!signal.aborted && j.status === "running") drawStatus({ pullJob: j });
      }, { every: 400, signal });
      if (!job || signal.aborted) return;
      status = await api.get("/api/memory/status", uid ? { uid } : undefined, { signal }).catch(() => status);
      if (signal.aborted) return;
      if (job.status === "done") {
        toast(t("Modelo {model} baixado.", { model: modelName }));
      } else {
        toast(job.error || t("Não deu para baixar o modelo."), "bad");
      }
    } catch (err) {
      if (!signal.aborted) toast(err.message, "bad");
    } finally {
      indexing = false;
      if (!signal.aborted) drawStatus();
    }
  }

  async function pullVectorModel(modelName) {
    if (indexing || !modelName) return;
    indexing = true;
    drawStatus({ pullJob: { status: "running", meta: { model: modelName }, detail: t("Baixando {model}…", { model: modelName }) } });
    try {
      const { job: id } = await api.post("/api/intake/ai-pull", { model: modelName });
      await followPullJob(id, modelName);
    } catch (err) {
      indexing = false;
      drawStatus();
      toast(err.message, "bad");
    }
  }

  async function stopVectors() {
    if (!activeIndexJobId || stoppingVectors) return;
    stoppingVectors = true;
    const stopBtn = $("[data-stop-vectors]", el);
    if (stopBtn) {
      stopBtn.disabled = true;
      stopBtn.textContent = t("Parando…");
    }
    try {
      await api.post("/api/jobs/stop", { job: activeIndexJobId });
    } catch (err) {
      stoppingVectors = false;
      toast(err.message, "bad");
    }
  }

  async function sendVerdict(verdictCode, expectedText = undefined) {
    if (!last) return;
    const payload = { verdict: verdictCode };
    if (lastJobId) payload.job = lastJobId;
    else if (last.verdict_id || last.verdict?.id) payload.id = last.verdict_id || last.verdict.id;
    if (expectedText !== undefined) payload.expected = expectedText;
    const res = await api.post("/api/memory/verdict", payload);
    if (res.status === "removed") {
      last.verdict = null;
      toast(t("Marca retirada"));
    } else {
      last.verdict = { id: res.id, verdict: res.verdict, expected: res.expected || "" };
      last.verdict_id = res.id;
      if (expectedText !== undefined) toast(t("Correção guardada"));
      else toast(res.verdict === "ok" ? t("Marcada como certa") : t("Marcada como errada"));
    }
    if (lastAsked?.result === last) lastAsked.result = last;
    const slot = $("#ask-verdict-slot", el);
    if (slot) mount(slot, verdictBar(last, lastJobId));
    const expInput = $(".ask-expected-input", el);
    if (expInput) expInput.value = last.verdict?.expected || "";
    if (res.verdict === "errado" && expectedText === undefined) {
      expInput?.focus();
    }
    await refreshMarked();
  }

  async function unmarkVerdict(id) {
    if (!id) return;
    const item = marked.find((m) => m.id === id) || null;
    await api.post("/api/memory/verdict", { id, verdict: null });
    if (last && (
      last.verdict?.id === id
      || last.verdict_id === id
      || (item && lastAsked && lastAsked.question.trim() === item.question
          && (lastAsked.uid || "") === (item.uid || "")
          && Boolean(lastAsked.groups) === Boolean(item.groups))
    )) {
      last.verdict = null;
      if (lastAsked?.result === last) lastAsked.result = last;
      const slot = $("#ask-verdict-slot", el);
      if (slot) mount(slot, verdictBar(last, lastJobId));
    }
    toast(t("Marca retirada"));
    await refreshMarked();
  }

  el.addEventListener("submit", (e) => {
    if (e.target.closest(".ask-expected-form")) {
      e.preventDefault();
      const input = $(".ask-expected-input", e.target);
      sendVerdict("errado", input ? input.value : "").catch((err) => toast(err.message, "bad"));
      return;
    }
    if (e.target.id === "ask-form") {
      e.preventDefault();
      ask();
    }
  });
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
    if (e.target.closest("[data-index-vectors-go]")) return void buildIndex(true, false);
    if (e.target.closest("[data-index-vectors-resume]")) return void buildIndex(true, false);
    if (e.target.closest("[data-upgrade-vectors]")) return void drawStatus({ confirmUpgrade: true });
    if (e.target.closest("[data-upgrade-vectors-no]")) return void drawStatus();
    if (e.target.closest("[data-upgrade-vectors-go]")) return void buildIndex(true, true);
    if (e.target.closest("[data-upgrade-vectors-resume]")) return void buildIndex(true, true);
    if (e.target.closest("[data-stop-vectors]")) return void stopVectors();
    const pullBtn = e.target.closest("[data-pull-vector-model]");
    if (pullBtn) return void pullVectorModel(pullBtn.dataset.pullVectorModel);

    const vBtn = e.target.closest("[data-ask-verdict]");
    if (vBtn && last) {
      const targetCode = vBtn.dataset.askVerdict;
      const nextCode = last.verdict?.verdict === targetCode ? null : targetCode;
      sendVerdict(nextCode).catch((err) => toast(err.message, "bad"));
      return;
    }
    const unmarkBtn = e.target.closest("[data-unmark]");
    if (unmarkBtn) {
      unmarkVerdict(unmarkBtn.dataset.unmark).catch((err) => toast(err.message, "bad"));
      return;
    }
    const reaskBtn = e.target.closest("[data-reask]");
    if (reaskBtn) {
      const item = marked.find((m) => m.id === reaskBtn.dataset.reask);
      if (item && !running) {
        box.value = item.question;
        const groupsCheck = $("#ask-groups", el);
        if (groupsCheck) groupsCheck.checked = Boolean(item.groups);
        uid = item.uid || "";
        person = uid ? { uid, name: item.person_name || uid } : null;
        mount($("#ask-person-wrap", el), personChip(person));
        ask(item.route === "pesquisa");
      }
      return;
    }
    if (e.target.closest("[data-deep]")) {
      if (lastAsked) asBefore();            // the question of this answer, whatever is on the form now
      ask(true);
      return;
    }
    const stopDeep = e.target.closest("[data-stop-deep]");
    if (stopDeep && lastAsked?.job) {
      stopDeep.disabled = true;
      stopDeep.textContent = t("Parando…");
      api.post("/api/jobs/stop", { job: lastAsked.job }).catch((err) => toast(err.message, "bad"));
      return;
    }
    const toCite = e.target.closest("[data-cite]");
    if (toCite) {
      const cite = $(`#cite-${toCite.dataset.cite}`, el);
      cite?.scrollIntoView({ block: "center" });
      cite?.focus({ preventScroll: true });   // Tab goes on from the message
      return;
    }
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

  // Re-attach to an already-running index or model-download job if the user navigated back to #/ask;
  // otherwise check Ollama asynchronously so the page is already drawn before Ollama responds.
  if (status?.job && status.job.status === "running") {
    if (status.job.meta?.kind === "ai_pull") {
      followPullJob(status.job.id, status.job.meta?.model || status.vector_model || "");
    } else if (status.job.meta?.kind === "memoria_index") {
      followIndexJob(status.job.id, Boolean(status.job.meta?.vectors));
    }
  } else if (status?.indexed && !status.demo) {
    api.get("/api/memory/status", uid ? { uid } : undefined, { signal }).then((full) => {
      if (signal.aborted || !full || indexing) return;
      status = full;
      if (full.job && full.job.status === "running") {
        if (full.job.meta?.kind === "ai_pull") {
          followPullJob(full.job.id, full.job.meta?.model || full.vector_model || "");
        } else if (full.job.meta?.kind === "memoria_index") {
          followIndexJob(full.job.id, Boolean(full.job.meta?.vectors));
        }
      } else {
        drawStatus(uiConfirm);
      }
    }).catch(() => {});
  }

  // A research goes on while other pages are open: coming back to Ask finds it again.
  const typed = box.value.trim();
  if (lastAsked?.deep && !lastAsked.result && (!typed || typed === lastAsked.question) && (!uid || uid === lastAsked.uid)) {
    asBefore();
    setHashQuery("/ask", { uid, q: lastAsked.question });
    wait(async () => lastAsked.job, { canStop: true });
    return stopView;
  }
  const kept = again && lastAsked?.uid === uid && lastAsked.question === box.value.trim() ? lastAsked : null;
  if (kept?.result) {
    last = kept.result;
    lastJobId = kept.job;
    mount($("#ask-out", el), answer(kept.result, kept.job));
  } else if (kept) {
    wait(async () => kept.job, { canStop: kept.deep });
  } else if (query.get("go") === "1" && box.value.trim()) ask();
  else box.focus();
  return stopView;
}
