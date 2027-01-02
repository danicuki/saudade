// Outreach: campaigns. The system suggests who should get something and drafts a personal
// note; the owner edits, opens it in their own mail or messenger, and marks it. Nothing is sent from here.
import {
  $, api, ApiError, CHANNEL_LABEL, copyText, debounce, empty, hashQuery, html, icon, latestOnly, mount, N_, num, NX_, renderMsg,
  saveFile, statusBadge, t, tHtml, timestamp, tn, toast, tx, unavailable, vocab, waitJob, webUrl,
} from "../lib.js";
import { avatar } from "./people.js";

const KIND_LABEL = vocab({
  artigo: N_("artigo"), video: N_("vídeo"), livro: N_("livro"), evento: N_("evento"),
  substack: N_("convite para o Substack"), reconectar: N_("reconectar"),
});
// Campaign bands, not the map's circles (a band is wider than any circle), so other words.
const TIER_HINT = vocab({
  proximos: N_("Contato frequente hoje, família ou quem você marcou como próximo: escreva você mesmo, como sempre escreve."),
  reconectar: N_("Já foram próximos e hoje estão longe (o círculo “passado” do mapa), e o tema é de vocês."),
  relevantes: N_("Laço fraco, mas o tema combina muito."),
});
const STATUS_LABEL = vocab({
  sugerido: N_("sugerido"), aprovado: N_("aprovado"), enviado: N_("enviado"),
  respondeu: N_("respondeu"), aceitou: N_("aceitou"), pulado: N_("pulado"),
});
const FILTER_LABEL = vocab({
  pendentes: NX_("filtro", "pendentes"), enviados: NX_("filtro", "enviados"),
  pulados: NX_("filtro", "pulados"), todos: NX_("filtro", "todos"),
});
const STATUS_TOAST = vocab({
  enviado: N_("Marcado como enviado"), pulado: N_("Pulado"), aceitou: N_("Marcado: quer receber a newsletter"),
});
const DONE = new Set(["enviado", "respondeu", "aceitou"]);
// A channel only campaigns use (the shared labels know the others).
const SEND_LABEL = { sms: "SMS/iMessage" };
const channelName = (ch) => CHANNEL_LABEL[ch] || SEND_LABEL[ch] || ch || "–";
const channelIcon = (ch) => (ch === "sms" ? "phone" : ch || "help");
// Links that open the message with the text already in it (sms:?body=, wa.me/?text=); the other
// apps cannot prefill, so their button copies the text first.
const PREFILLED = new Set(["sms", "whatsapp"]);

function progress(by) {
  const total = Object.values(by || {}).reduce((a, b) => a + b, 0) || 1;
  return html`<div class="progress" title="${t("enviados, aprovados, pulados")}">${["enviado", "respondeu", "aceitou", "aprovado", "pulado"].map((s) =>
    by?.[s] ? html`<span class="p-${s}" style="width:${((100 * by[s]) / total).toFixed(1)}%"></span>` : "")}</div>`;
}

/** E-mails marked as sent today against the daily goal (small batches, so it never looks
 *  like a mass mailing): a hint, never a block. */
function pace(p) {
  if (!p) return "";
  const [low, high] = p.goal;
  return html`<p class="tag-note">${icon("email")} ${tn(p.today,
    "hoje: {n} e-mail enviado (meta {low}-{high} por dia)",
    "hoje: {n} e-mails enviados (meta {low}-{high} por dia)",
    { low, high })}${p.today >= p.hint
    ? html` · <span class="muted">${t("muitos envios num dia podem parecer envio em massa; que tal continuar amanhã?")}</span>` : ""}</p>`;
}

/** Save the Substack file the local server built (consent only), and say who accepted but
 *  could not be exported, so the owner can ask them for an address. */
function exported(r, show) {
  if (r.n) {
    saveFile(r.filename || "substack.csv", r.csv);
    toast(tn(r.n, "{n} e-mail exportado: só de quem aceitou", "{n} e-mails exportados: só de quem aceitou"));
  }
  if (r.skipped?.length) {
    show(t("Aceitaram mas ficaram de fora: {list}. Peça o e-mail a cada um e anote em “e-mail da newsletter”.", {
      list: r.skipped.map((s) => `${s.name || t("(sem nome)")} (${renderMsg(s.reason)})`).join(", "),
    }));
  } else if (!r.n) {
    toast(t("Ninguém aceitou ainda"), "bad");
  }
}

async function list(el) {
  const data = await api.get("/api/campaigns");
  if (data.available === false) return mount(el, html`<div class="page"><h1>${t("Divulgar")}</h1>${unavailable(t("A divulgação"))}</div>`);
  mount(el, html`<div class="page">
    <div class="page-head"><div><h1>${t("Divulgar")}</h1>
      <p class="sub">${t("Leve o que você cria às pessoas certas, uma mensagem pessoal de cada vez. Nada é enviado sozinho.")}</p>${pace(data.pace)}</div>
      <div class="actions">${data.accepted ? html`<button class="btn" data-export-all title="${t("Um arquivo .csv só com os e-mails de quem aceitou, em qualquer campanha: nada mais sai daqui")}">${icon("email")}${t("Exportar todos que aceitaram ({n})", { n: num(data.accepted) })}</button>` : ""}
      <a class="btn" href="#/outreach/new?kind=reconnect">${icon("heart")}${t("Reconectar")}</a>
      <a class="btn primary" href="#/outreach/new">${icon("share")}${t("Nova campanha")}</a></div></div>
    <div id="export-note"></div>
    ${data.items.length ? html`<div class="camp-list">${data.items.map((c) => {
      const sent = (c.by_status.enviado || 0) + (c.by_status.respondeu || 0) + (c.by_status.aceitou || 0);
      return html`<a class="card camp" href="#/outreach/${c.id}">
        <span class="kind">${KIND_LABEL[c.kind] || c.kind} · ${timestamp(c.created_at)}</span>
        <h2>${c.title}</h2>
        ${progress(c.by_status)}
        <span class="counts"><span>${tHtml("<b>{n}</b> pessoas", { n: num(c.n) })}</span><span>${tHtml("<b>{n}</b> enviados", { n: num(sent) })}</span>
          <span>${tHtml("<b>{n}</b> rascunhos", { n: num(c.n_drafts) })}</span>${c.by_status.respondeu ? html`<span>${tHtml("<b>{n}</b> responderam", { n: num(c.by_status.respondeu) })}</span>` : ""}
          ${c.by_status.aceitou ? html`<span>${tHtml("<b>{n}</b> aceitaram a newsletter", { n: num(c.by_status.aceitou) })}</span>` : ""}</span>
      </a>`;
    })}</div>` : html`<div class="card">${empty(t("Nenhuma campanha ainda."), t("Crie uma para um texto, vídeo ou livro seu, ou para reconectar com quem esfriou."))}</div>`}
  </div>`);
  el.querySelector("[data-export-all]")?.addEventListener("click", async () => {
    try {
      exported(await api.get("/api/campaigns/substack"), (text) => mount($("#export-note", el),
        html`<div class="jobbar" style="background:var(--warn-bg);margin-bottom:12px">${icon("alert")}<span>${text}</span></div>`));
    } catch (err) { toast(err.message, "bad"); }
  });
}

const LANG_LABEL = vocab({
  pt: N_("português"), en: N_("inglês"), it: N_("italiano"), es: N_("espanhol"), fr: N_("francês"), de: N_("alemão"),
});

async function form(el) {
  const meta = await api.get("/api/campaigns");
  if (meta.available === false) return mount(el, html`<div class="page"><h1>${t("Nova campanha")}</h1>${unavailable(t("A divulgação"))}</div>`);
  const preset = hashQuery().get("kind") || "artigo";
  mount(el, html`<div class="page">
    <a class="back" href="#/outreach">${icon("arrowLeft")}${t("Divulgar")}</a>
    <div class="page-head"><div><h1>${t("Nova campanha")}</h1><p class="sub">${t("Diga o que é. O sistema escolhe quem deve receber, por quê e por qual canal; você revisa cada pessoa.")}</p></div></div>
    <form class="card" id="new" autocomplete="off">
      <div class="form-grid">
        <label class="field">${t("Título")}<input type="text" name="title" required placeholder="${t("Ex.: Por que voltei a escrever cartas")}"></label>
        <label class="field">${t("Tipo")}<select name="kind">${meta.kinds.map((k) => html`<option value="${k}" ${k === preset ? "selected" : ""}>${KIND_LABEL[k] || k}</option>`)}</select></label>
        <label class="field">${t("Link")}<span class="row" style="flex-wrap:nowrap;gap:6px"><input type="url" name="url" placeholder="https://…" style="flex:1">
          <button class="btn sm" type="button" data-read-link="url">${icon("link")}${t("Ler do link")}</button></span></label>
        <label class="field">${t("Idioma")}<select name="language"><option value="">${t("detectar")}</option><option value="pt">${t("português")}</option><option value="en">${t("inglês")}</option><option value="es">${t("espanhol")}</option><option value="it">${t("italiano")}</option></select></label>
        <fieldset class="field wide versions"><legend>${t("A mesma peça em outra língua (opcional): cada pessoa recebe o link na língua em que vocês conversam")}</legend>
          <div class="form-grid">
            <label class="field">${t("Língua")}<select name="other_language"><option value="">${t("escolha")}</option><option value="en">${t("inglês")}</option><option value="pt">${t("português")}</option><option value="it">${t("italiano")}</option><option value="es">${t("espanhol")}</option></select></label>
            <label class="field">${t("Título nessa língua")}<input type="text" name="other_title" placeholder="${t("Ex.: Why I went back to letters")}"></label>
            <label class="field wide">${t("Link nessa língua")}<span class="row" style="flex-wrap:nowrap;gap:6px"><input type="url" name="other_url" placeholder="https://…" style="flex:1">
              <button class="btn sm" type="button" data-read-link="other_url">${icon("link")}${t("Ler do link")}</button></span></label>
          </div>
        </fieldset>
        <label class="field wide">${t("Texto (é com ele que as pessoas são escolhidas: clique em “Ler do link” ou cole o artigo, a descrição do vídeo ou um resumo)")}
          <textarea name="body" rows="10" placeholder="${t("Clique em “Ler do link” acima, ou cole o texto aqui.")}"></textarea></label>
        <p class="tag-note wide" id="read-note" hidden></p>
      </div>
      <div class="row" style="justify-content:space-between;margin-top:14px">
        <span class="tag-note">${icon("lock")} ${t("O texto é lido só pelo modelo local, nesta máquina.")}</span>
        <button class="btn primary" type="submit">${t("Criar e escolher pessoas")}${icon("arrowRight")}</button>
      </div>
    </form>
  </div>`);
  // Read the piece from its link: the original fills title, text and language; the other
  // version fills its title (and its language, when the page says it). Empty fields only.
  const form = $("#new", el);
  async function readLink(name, quiet = false) {
    const url = form.elements[name].value.trim();
    if (!/^https?:\/\//.test(url)) return quiet ? null : toast(t("Ponha um link que comece com https://"), "bad");
    const note = $("#read-note", el);
    note.hidden = false;
    note.textContent = t("Lendo o link…");
    try {
      const r = await api.post("/api/campaigns/read-link", { url });
      if (name === "url") {
        if (!form.elements.title.value.trim()) form.elements.title.value = r.title || "";
        if (!form.elements.body.value.trim()) form.elements.body.value = r.text || "";
        if (!form.elements.language.value && r.language) { form.elements.language.value = r.language; form.elements.language.dispatchEvent(new Event("change")); }
      } else {
        if (!form.elements.other_title.value.trim()) form.elements.other_title.value = r.title || "";
        if (!form.elements.other_language.value && r.language) form.elements.other_language.value = r.language;
      }
      const n = (r.text || "").length;
      note.textContent = tn(n,
        "Lido de {site}: {n} caractere. Confira e ajuste se quiser.",
        "Lido de {site}: {n} caracteres. Confira e ajuste se quiser.",
        { site: r.site || t("o site") });
    } catch (err) {
      note.textContent = t("Não deu para ler o link: {error}.", { error: err.message });
    }
  }
  el.addEventListener("click", (e) => {
    const b = e.target.closest("[data-read-link]");
    if (b) readLink(b.dataset.readLink);
  });

  // The other version can never be in the original's language (it would be dropped and
  // everyone would get the original): that option is disabled, and the choice is explicit.
  const original = $("select[name=language]", el);
  const other = $("select[name=other_language]", el);
  original.addEventListener("change", () => {
    for (const option of other.options) option.disabled = Boolean(option.value) && option.value === original.value;
    if (other.selectedOptions[0]?.disabled) other.value = "";
  });
  $("#new", el).addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(e.target);
    const button = e.target.querySelector("button[type=submit]");
    if ((f.get("other_title") || "").trim() || (f.get("other_url") || "").trim()) {
      if (!f.get("other_language")) return toast(t("Escolha a língua da outra versão"), "bad");
      if (f.get("other_language") === f.get("language")) return toast(t("A outra versão precisa estar em outra língua"), "bad");
    }
    button.disabled = true;
    try {
      const r = await api.post("/api/campaigns", Object.fromEntries(f.entries()));
      location.hash = `#/outreach/${r.id}?job=${r.job}`;
    } catch (err) {
      toast(err.message, "bad");
      button.disabled = false;
    }
  });
}

const daysAgo = (ts) => Math.max(0, Math.floor((Date.now() / 1000 - ts) / 86400));
const ago = (ts) => {
  const days = daysAgo(ts);
  return days ? tn(days, "há {n} dia", "há {n} dias") : tx("dia", "hoje");
};

/** Asked before writing again to someone who got another campaign's message this month. */
const restQuestion = (e) => t("{name} recebeu «{campaign}» {when}. Outra mensagem tão cedo pode cansar. Enviar mesmo assim?", {
  name: e.name || t("Esta pessoa"),
  campaign: e.recent.campaign || t("outra campanha"),
  when: ago(e.recent.ts),
});

function entry(e, open, kind, asked) {
  const isMail = e.channel === "email";
  const app = channelName(e.channel);
  const done = DONE.has(e.status);
  // Someone who may no longer be contacted ("não contatar", a block, a past romance, a company):
  // nothing to send from here. Skipping, the consent and the dossier remain.
  const shut = Boolean(e.excluded);
  // Consent to the newsletter follows a personal message only (sent or answered), and can be withdrawn.
  const canConsent = !shut && kind !== "reconectar" && !e.accepted && (e.status === "enviado" || e.status === "respondeu");
  return html`<article class="card entry st-${e.status} ${open ? "" : "collapsed"}" data-uid="${e.uid}">
    <div class="who">${avatar(e.name, null, "", e)}<div style="min-width:0">
      <div class="row"><a class="name" href="#/p/${e.uid}">${e.name || t("(sem nome)")}</a><span class="pill ${e.status}">${STATUS_LABEL[e.status] || e.status}</span>
        ${shut ? html`<span class="flag bad">${icon("ban")}${e.excluded_code === "dnc" ? t("não contatar") : t("não contatar: {reason}", { reason: renderMsg(e.excluded) })}</span>` : ""}
        ${e.accepted && e.status !== "aceitou" ? html`<span class="pill aceitou">${t("quer a newsletter")}</span>` : ""}
        ${e.edited ? html`<span class="pill">${t("editado por você")}</span>` : ""}
        ${e.weak_join ? html`<span class="flag warn" title="${t("Esta pessoa junta fichas que se ligaram só porque o nome bate (ou pelo juízo do modelo), sem um e-mail, telefone ou ficha em comum. Se for mesmo uma pessoa só, confirme; se não, abra o dossiê e separe. Até lá, o rascunho pode misturar conversas de outra pessoa.")}">${t("juntada só pelo nome")}
          <button class="btn sm ghost" data-confirm-join>${tx("ação", "é a mesma pessoa")}</button> <a href="#/p/${e.uid}">${t("conferir")}</a></span>` : ""}
        ${e.recent && !done ? html`<span class="flag ${e.exempt ? "" : "warn"}" title="${t(e.exempt ? "Família ou muito presente: pode receber de novo" : "Outra mensagem tão cedo pode cansar")}">${t("recebeu «{campaign}» {when}", { campaign: e.recent.campaign || t("outra campanha"), when: ago(e.recent.ts) })}</span>` : ""}</div>
      <p class="reasons">${(e.reasons || []).map(renderMsg).join(" · ")}</p>
      <p class="via">${icon(channelIcon(e.channel))}${app}${e.address ? html` · <span>${e.address}</span>` : html` · <span>${t("sem endereço: abra o app e cole")}</span>`}
        ${isMail && e.email_status ? statusBadge(e.email_status, renderMsg(e.email_reason)) : ""}</p>
      ${e.version ? html`<p class="via">${t("versão: {lang}", { lang: LANG_LABEL[e.version] || e.version })}${e.version_url ? html` · <button class="btn sm ghost" data-copy-link>${t("copiar link")}</button>` : ""}</p>` : ""}
      ${e.status === "pulado" && e.note ? html`<p class="via">${t("motivo: {note}", { note: renderMsg(e.note) })}</p>` : ""}
      ${e.groups?.length && e.status !== "pulado" ? html`<p class="via">${icon("group")}${t("também no grupo {groups}", {
        groups: e.groups.map((g) => (g.status === "enviado"
          ? t("«{title}» ({app}, já enviado)", { title: g.title || t("sem nome"), app: g.app })
          : t("«{title}» ({app})", { title: g.title || t("sem nome"), app: g.app }))).join(", "),
      })}</p>` : ""}
      ${e.accepted ? html`<p class="via">${t("newsletter: {email}", { email: e.subscribe_email || t("sem e-mail confirmado") })} <button class="btn sm ghost" data-subscribe>${t("e-mail da newsletter")}</button></p>` : ""}
    </div></div>
    <div class="open-col">${open ? "" : html`${done || shut || e.status === "pulado" ? "" : html`<button class="btn sm" data-status="enviado"
        title="${t("Você já mandou (por aqui ou por fora): conta como enviado")}">${icon("check")}${t("Já mandei")}</button>`}
      <button class="btn sm ghost" data-open>${done || e.status === "pulado" ? tx("cartão", "ver") : tx("cartão", "abrir")}</button>`}</div>
    <div class="draft-area">
      ${isMail ? html`<input type="text" class="subject" value="${e.subject || ""}" placeholder="${e.subject_fallback || t("Assunto")}" aria-label="${t("Assunto")}">` : ""}
      <textarea class="draft" rows="5" placeholder="${t("Sem rascunho ainda. Escreva o seu ou gere um com o modelo local.")}">${e.draft || ""}</textarea>
    </div>
    <div class="entry-actions">
      ${shut ? html`<span class="muted small">${t("Não pode mais ser contatada: nada a enviar daqui.")}</span>` : html`
        ${isMail && e.link ? html`<a class="btn sm primary" href="${e.link}" data-send="link">${icon("email")}${t("Abrir no e-mail")}</a>` : ""}
        ${isMail && e.gmail ? html`<a class="btn sm" href="${e.gmail}" target="_blank" rel="noreferrer noopener" data-send="gmail">${icon("external")}Gmail</a>` : ""}
        ${!isMail && e.link ? html`<a class="btn sm primary" href="${e.link}" target="_blank" rel="noreferrer noopener" data-send="link" ${PREFILLED.has(e.channel) ? "" : "data-copy-first"}>${icon(channelIcon(e.channel))}${t("Abrir no {app}", { app })}</a>` : ""}
        <button class="btn sm" data-copy>${icon("copy")}${t("Copiar")}</button>
        ${e.draft ? "" : html`<button class="btn sm" data-draft>${icon("sparkle")}${t("Gerar rascunho")}</button>`}`}
      ${asked && !done && !shut ? html`<span class="row" style="gap:6px">${t("Enviou?")} <button class="btn sm" data-sent-yes>${icon("check")}${t("Marcar enviado")}</button>
        <button class="btn sm ghost" data-sent-no>${t("Ainda não")}</button></span>` : ""}
      <span style="flex:1"></span>
      ${e.status === "enviado" ? html`<button class="btn sm" data-status="respondeu">${icon("check")}${t("Respondeu")}</button>` : ""}
      ${canConsent ? html`<button class="btn sm" data-status="aceitou" title="${t("A pessoa disse que quer receber a newsletter: só quem aceitou vai para o Substack")}">${icon("heart")}${t("Aceitou a newsletter")}</button>` : ""}
      ${e.accepted ? html`<button class="btn sm ghost" data-consent-off title="${t("Tira a pessoa da exportação para o Substack, em todas as campanhas")}">${t("Retirar consentimento")}</button>` : ""}
      ${done || shut ? "" : html`<button class="btn sm" data-status="enviado">${icon("check")}${t("Já mandei")}</button>`}
      ${e.status === "pulado" ? (shut ? "" : html`<button class="btn sm ghost" data-status="sugerido">${t("Desfazer")}</button>`)
        : done ? "" : html`<button class="btn sm ghost" data-status="pulado">${t("Pular")}</button>`}
      <button class="btn sm ghost danger" data-dnc>${icon("ban")}${t("Não contatar")}</button>
    </div>
  </article>`;
}

const GROUP_STATUS = vocab({ sugerido: N_("sugerido"), enviado: N_("enviado"), pulado: N_("pulado") });

/** A group chat where the piece can go once, instead of to each member: suggested only where
 *  you write often, the group is alive and small, the piece fits, and nobody in it is someone you
 *  do not contact. No app opens a group from a link: copy the text, open the group and paste. */
function groupCard(g, open, asked) {
  const shut = Boolean(g.excluded);
  const pending = g.status === "sugerido";
  return html`<article class="card entry st-${g.status === "enviado" ? "enviado" : g.status} ${open ? "" : "collapsed"}" data-group="${g.key}">
    <div class="who"><span class="avatar" aria-hidden="true">${icon("group")}</span><div style="min-width:0">
      <div class="row"><span class="name">${g.title || t("(grupo sem nome)")}</span><span class="pill ${g.status}">${GROUP_STATUS[g.status] || g.status}</span>
        ${g.edited ? html`<span class="pill">${t("editado por você")}</span>` : ""}
        ${shut ? html`<span class="flag bad">${icon("ban")}${renderMsg(g.excluded)}</span>` : ""}</div>
      <p class="reasons">${(g.reasons || []).map(renderMsg).join(" · ")}</p>
      <p class="via">${icon(g.source)}${tn(g.n_members, "{app} · {n} membro · combina com {relevant}", "{app} · {n} membros · combina com {relevant}", { app: g.app, relevant: num(g.n_relevant) })}</p>
      ${g.status === "pulado" && g.note ? html`<p class="via">${t("motivo: {note}", { note: renderMsg(g.note) })}</p>` : ""}
      ${g.status === "enviado" ? html`<p class="via">${icon("check")}${t("contou como contato com cada membro; os cartões individuais deles que esperavam foram pulados")}</p>` : ""}
    </div></div>
    <div class="open-col">${open ? "" : html`<button class="btn sm ghost" data-group-open>${tx("cartão", "ver")}</button>`}</div>
    <div class="draft-area">
      <textarea class="draft" rows="4" placeholder="${t("Sem rascunho ainda. Escreva o seu ou gere um com o modelo local: curto, sem nome de ninguém.")}">${g.draft || ""}</textarea>
    </div>
    <div class="entry-actions">
      ${shut ? html`<span class="muted small">${t("Alguém do grupo não pode ser contatado: nada a mandar daqui.")}</span>` : html`
        ${g.link ? html`<a class="btn sm primary" href="${g.link}" target="_blank" rel="noreferrer noopener" data-group-send>${icon(g.source)}${t("Abrir no {app}", { app: g.app })}</a>` : ""}
        <button class="btn sm ${g.link ? "" : "primary"}" data-group-copy>${icon("copy")}${t("Copiar")}</button>
        ${g.link ? "" : html`<span class="muted small">${t("abra o grupo no {app} e cole", { app: g.app })}</span>`}
        ${g.draft || !pending ? "" : html`<button class="btn sm" data-group-draft>${icon("sparkle")}${t("Gerar rascunho")}</button>`}`}
      ${asked && pending && !shut ? html`<span class="row" style="gap:6px">${t("Mandou no grupo?")} <button class="btn sm" data-group-status="enviado">${icon("check")}${t("Marcar enviado")}</button>
        <button class="btn sm ghost" data-group-asked-no>${t("Ainda não")}</button></span>` : ""}
      <span style="flex:1"></span>
      ${pending && !shut ? html`<button class="btn sm" data-group-status="enviado" title="${t("Você já mandou no grupo: conta como contato com cada membro")}">${icon("check")}${t("Já mandei")}</button>` : ""}
      ${pending ? html`<button class="btn sm ghost" data-group-status="pulado">${t("Pular")}</button>`
        : html`<button class="btn sm ghost" data-group-status="sugerido">${icon("undo")}${t("Desfazer")}</button>`}
    </div>
  </article>`;
}

async function detail(el, cid) {
  let data;
  try {
    data = await api.get(`/api/campaigns/${cid}`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return mount(el, empty(t("Campanha não encontrada.")));
    throw err;
  }
  if (!el.isConnected) return;   // left meanwhile
  if (data.available === false) return mount(el, html`<div class="page"><h1>${t("Divulgar")}</h1>${unavailable(t("A divulgação"))}</div>`);
  const state = {
    filter: "pendentes", opened: new Set(), asked: new Set(), job: hashQuery().get("job") || data.job, notice: null,
    includeQ: "", found: null, leftOpen: new Set(), groupsOpened: new Set(),
  };
  let alive = true;
  // Drafts being saved. A redraw before they are back would rebuild the fields from the
  // old text, and a send would then store that old text as the owner's: wait for them.
  const saving = new Set();
  const settle = () => Promise.allSettled([...saving]);

  const counts = () => {
    const by = {};
    for (const e of data.people) by[e.status] = (by[e.status] || 0) + 1;
    return by;
  };
  const shown = (e) => state.filter === "todos" || (state.filter === "pendentes" ? ["sugerido", "aprovado"].includes(e.status)
    : state.filter === "enviados" ? DONE.has(e.status) : e.status === "pulado");

  const foundList = () => {
    if (state.found === null) return "";
    if (!state.found.length) return html`<p class="muted small" style="margin-top:6px">${t("Ninguém encontrado.")}</p>`;
    return html`${state.found.map((p) => html`<div class="row" style="justify-content:space-between;margin-top:6px">
      <a href="#/p/${p.uid}">${p.name || t("(sem nome)")}</a>
      ${data.people.some((x) => x.uid === p.uid) ? html`<span class="muted small">${t("já está na campanha")}</span>`
        : html`<button class="btn sm" data-include="${p.uid}">${icon("check")}${t("Incluir")}</button>`}</div>`)}`;
  };

  /** Who the choice left out, by reason, each name a link to the dossier (closed by default). */
  function leftOut(groups) {
    if (!groups?.length) return "";
    const total = groups.reduce((a, g) => a + g.people.length, 0);
    const open = (key) => (state.leftOpen.has(key) ? "open" : "");
    return html`<section class="card"><details data-left="*" ${open("*")}><summary>${tHtml("<b>De fora</b>: {people}, por motivo", {
      people: tn(total, "{n} pessoa que a escolha deixou de fora", "{n} pessoas que a escolha deixou de fora"),
    })}</summary>
      ${groups.map((g) => html`<details data-left="${g.reason}" ${open(g.reason)} style="margin-top:8px"><summary>${renderMsg(g.reason)} <span class="muted">${num(g.people.length)}</span></summary>
        <p class="small" style="margin-top:4px">${g.people.map((p, i) => html`${i ? " · " : ""}<a href="#/p/${p.uid}">${p.name || t("(sem nome)")}</a>`)}</p></details>`)}
    </details></section>`;
  }

  /** Groups at the top, only when some group is suggested (or was sent or skipped); the groups
   *  you write in that were left out, and why, folded under them. */
  function groupsSection() {
    const groups = data.groups || [];
    const left = data.groups_left_out || [];
    if (!groups.length) return "";
    const open = (key) => (state.leftOpen.has(key) ? "open" : "");
    return html`<section class="tier">
      <div class="tier-head"><div><h2>${t("Grupos")} <span class="muted">${num(groups.length)}</span></h2>
        <p>${t("Grupos em que você escreve sempre, ativos e pequenos, onde a peça combina com quem está lá e ninguém é alguém que você não contata. Uma mensagem leve no grupo, sem nome de ninguém; quem recebe por ele não precisa de outra.")}</p></div></div>
      ${groups.map((g) => groupCard(g, state.groupsOpened.has(g.key) || g.status === "sugerido", state.asked.has(`g:${g.key}`)))}
      ${left.length ? html`<details data-left="grupos" ${open("grupos")} class="small" style="margin-top:6px"><summary>${tn(left.length, "{n} outro grupo em que você escreve ficou de fora", "{n} outros grupos em que você escreve ficaram de fora")}</summary>
        <p style="margin-top:4px">${left.map((g, i) => html`${i ? " · " : ""}${t("«{title}» ({app}): {reason}", { title: g.title || t("sem nome"), app: g.app, reason: renderMsg(g.reason) })}`)}</p></details>` : ""}
    </section>`;
  }

  function draw() {
    const c = data.campaign;
    const by = counts();
    const consented = data.people.filter((e) => e.accepted).length;
    const tiers = data.tiers.filter((tier) => data.people.some((e) => e.tier === tier));
    const notice = state.notice;
    const mainUrl = webUrl(c.url);
    mount(el, html`<div class="page">
      <a class="back" href="#/outreach">${icon("arrowLeft")}${t("Divulgar")}</a>
      <div class="page-head"><div>
        <span class="section-title">${t("{kind} · criada em {date}", { kind: KIND_LABEL[c.kind] || c.kind, date: timestamp(c.created_at) })}</span>
        <h1>${c.title}</h1>
        ${mainUrl ? html`<p class="sub"><a href="${mainUrl.href}" target="_blank" rel="noreferrer noopener">${c.url}</a></p>` : ""}
        ${Object.keys(c.versions || {}).length > 1 ? html`<p class="sub">${t("Versões:")} ${Object.entries(c.versions).map(([lang, v]) => {
          const vUrl = webUrl(v.url);
          return html`<span class="chip">${LANG_LABEL[lang] || lang}${vUrl ? html` · <a href="${vUrl.href}" target="_blank" rel="noreferrer noopener">${t("link")}</a>` : ""}</span> `;
        })}</p>` : ""}
        ${pace(data.pace)}</div>
        <div class="actions">${consented ? html`<button class="btn" data-export title="${t("Um arquivo .csv só com os e-mails de quem aceitou: nada mais sai daqui")}">${icon("email")}${t("Exportar para o Substack ({n})", { n: num(consented) })}</button>` : ""}
          <button class="btn" data-suggest>${icon("refresh")}${t("Escolher pessoas de novo")}</button>
          <button class="btn primary" data-draft-all>${icon("sparkle")}${t("Gerar rascunhos")}</button></div></div>
      <div id="job">${notice ? html`<div class="jobbar" style="${notice.bad ? "background:var(--warn-bg)" : ""}">${icon(notice.bad ? "alert" : "check")}
        <span style="flex:1">${notice.text}</span><button class="btn sm ghost" data-notice-off aria-label="${t("Fechar")}">${icon("x")}</button></div>` : ""}</div>
      ${groupsSection()}
      <section class="card"><div class="spread"><span class="counts">
        <span>${tHtml("<b>{n}</b> pessoas", { n: num(data.people.length) })}</span><span>${tHtml("<b>{n}</b> a decidir", { n: num((by.sugerido || 0) + (by.aprovado || 0)) })}</span>
        <span>${tHtml("<b>{n}</b> enviados", { n: num((by.enviado || 0) + (by.respondeu || 0) + (by.aceitou || 0)) })}</span>
        <span>${tHtml("<b>{n}</b> responderam", { n: num(by.respondeu || 0) })}</span>${consented ? html`<span>${consented === 1 ? tHtml("<b>{n}</b> aceitou a newsletter", { n: num(consented) }) : tHtml("<b>{n}</b> aceitaram a newsletter", { n: num(consented) })}</span>` : ""}
        <span>${tHtml("<b>{n}</b> pulados", { n: num(by.pulado || 0) })}</span>
        <span>${tHtml("<b>{n}</b> rascunhos", { n: num(data.people.filter((e) => e.draft).length) })}</span></span>
        <span class="seg" id="filter">${["pendentes", "enviados", "pulados", "todos"].map((f) => html`<button data-filter="${f}" class="${state.filter === f ? "on" : ""}">${FILTER_LABEL[f]}</button>`)}</span></div>
        <div style="margin-top:10px">${progress(by)}</div></section>
      <section class="card"><div class="row" style="gap:8px">${icon("search")}
        <input type="search" id="include-q" value="${state.includeQ}" placeholder="${t("Incluir pessoa: busque por nome, e-mail ou telefone")}" aria-label="${t("Incluir pessoa")}" autocomplete="off" style="flex:1"></div>
        <div id="include-found">${foundList()}</div></section>
      ${leftOut(data.left_out)}
      ${data.people.length ? tiers.map((tier) => {
        const people = data.people.filter((e) => e.tier === tier && shown(e));
        const all = data.people.filter((e) => e.tier === tier);
        const capped = data.over_cap?.[tier] || 0;
        return html`<section class="tier">
          <div class="tier-head"><div><h2>${data.tier_labels[tier] || tier} <span class="muted">${num(all.length)}</span></h2><p>${TIER_HINT[tier] || ""}${capped
            ? html` <span class="muted">${tn(capped, "{n} outra ficou de fora pelo limite desta faixa.", "{n} outras ficaram de fora pelo limite desta faixa.")}</span>` : ""}</p></div>
            <button class="btn sm" data-draft-tier="${tier}">${icon("sparkle")}${t("Gerar rascunhos desta faixa")}</button></div>
          ${people.length ? people.map((e) => entry(e, state.opened.has(e.uid) || (!DONE.has(e.status) && e.status !== "pulado"), c.kind, state.asked.has(e.uid)))
            : html`<p class="muted small">${t("Ninguém nesta faixa com este filtro.")}</p>`}
        </section>`;
      }) : html`<div class="card">${empty(t("Ainda ninguém sugerido."), state.job ? t("Escolhendo pessoas…") : t("Clique em “Escolher pessoas de novo”."))}</div>`}
    </div>`);
    if (state.job) follow(state.job);
  }

  /** Redraw with fresh data, keeping the field the owner is typing in (focus and caret). */
  async function reload() {
    await settle();
    const active = document.activeElement;
    const holder = active && el.contains(active) && active.matches(".draft, .subject") ? active.closest("[data-uid], [data-group]") : null;
    const typing = holder
      ? { card: holder.dataset.uid ? `[data-uid="${CSS.escape(holder.dataset.uid)}"]` : `[data-group="${CSS.escape(holder.dataset.group)}"]`,
          field: active.classList.contains("draft") ? ".draft" : ".subject", start: active.selectionStart, end: active.selectionEnd } : null;
    data = await api.get(`/api/campaigns/${cid}`);
    draw();
    const field = typing && $(`${typing.card} ${typing.field}`, el);
    if (field) {
      field.focus();
      try { field.setSelectionRange(typing.start, typing.end); } catch { /* not a text field */ }
    }
  }

  /** What a finished job did, in words: drafts written, failed (is the local model running?),
   *  people chosen and why others were left out, or themes unavailable or incomplete. */
  function noticeFor(job) {
    const r = job?.status === "done" ? job.result : null;
    if (!r) return null;
    const langName = (code) => LANG_LABEL[code] || code;
    if ("draft" in r && r.language_fallback) {
      return {
        bad: false,
        text: t("Rascunho escrito em {used}: {requested} ainda não tem filtros de segurança para rascunhos.", {
          used: langName(r.language_fallback.used),
          requested: langName(r.language_fallback.requested),
        }),
      };
    }
    if ("failed" in r) {
      const parts = [tn(r.done || 0, "{n} rascunho escrito", "{n} rascunhos escritos")];
      if (r.skipped) parts.push(t("{n} já em dia, decididos por você ou que não podem mais ser contatados", { n: num(r.skipped) }));
      if (r.failed) parts.push(tn(r.failed, "{n} falhou: o modelo local está rodando?", "{n} falharam: o modelo local está rodando?"));
      if (r.language_fallbacks?.length) {
        parts.push(r.language_fallbacks.map((fb) => tn(fb.n,
          "{n} escrito em {used} ({requested} ainda não tem filtros de segurança)",
          "{n} escritos em {used} ({requested} ainda não tem filtros de segurança)",
          { used: langName(fb.used), requested: langName(fb.requested) })).join("; "));
      }
      return { text: parts.join(" · "), bad: r.failed > 0 };
    }
    if ("method" in r) {
      const picked = Object.values(r.tiers || {}).reduce((a, b) => a + b, 0);
      const out = Object.entries(r.left_out || {}).sort((a, b) => b[1] - a[1]).map(([why, n]) => `${num(n)} ${renderMsg(why)}`).join(", ");
      const capped = Object.values(r.over_cap || {}).reduce((a, b) => a + b, 0);
      const extra = [];
      if (out) extra.push(t("De fora: {list}.", { list: out }));
      if (capped) extra.push(tn(capped, "{n} ficou de fora pelo limite das faixas.", "{n} ficaram de fora pelo limite das faixas."));
      if (r.skipped_now) extra.push(tn(r.skipped_now,
        "{n} pessoa que você já tinha decidido foi pulada: não podem mais ser contatadas.",
        "{n} pessoas que você já tinha decidido foram puladas: não podem mais ser contatadas."));
      const more = extra.length ? ` ${extra.join(" ")}` : "";
      if (r.method_code === "none") {
        return {
          bad: true,
          text: tn(picked,
            "Temas indisponíveis (nem o módulo de temas nem os vetores das mensagens): só a faixa “{tier}” pôde ser escolhida, {n} pessoa.{more}",
            "Temas indisponíveis (nem o módulo de temas nem os vetores das mensagens): só a faixa “{tier}” pôde ser escolhida, {n} pessoas.{more}",
            { tier: data.tier_labels.proximos || "proximos", more }),
        };
      }
      const head = r.method_code === "na"
        ? tn(picked, "{n} pessoa escolhida.", "{n} pessoas escolhidas.")
        : tn(picked, "{n} pessoa escolhida (temas por {method}).", "{n} pessoas escolhidas (temas por {method}).", { method: renderMsg(r.method) });
      // During a change of the embedding model the theme match runs on part of the messages.
      const partial = r.topics_stale || (r.coverage != null && r.coverage < 0.98);
      const tail = [];
      if (r.groups?.picked) tail.push(tn(r.groups.picked, "{n} grupo sugerido, no alto da página.", "{n} grupos sugeridos, no alto da página."));
      if (extra.length) tail.push(...extra);
      if (partial) tail.push(t("Os temas ainda estão sendo atualizados: a lista pode estar incompleta; escolha de novo depois que a etapa Temas da tela Fontes terminar."));
      return { bad: partial, text: [head, ...tail].join(" ") };
    }
    return null;
  }

  /** Store every draft on screen that differs from the saved one (a field still being typed
   *  in has not fired "change"): a redraw after a job must not throw the owner's text away. */
  async function saveAll() {
    for (const card of el.querySelectorAll("[data-group]")) {
      const g = (data.groups || []).find((x) => x.key === card.dataset.group);
      if (g) try { await saveGroup(card, g, true); } catch (err) { toast(err.message, "bad"); }
    }
    for (const card of el.querySelectorAll("[data-uid]")) {
      const e = data.people.find((x) => x.uid === card.dataset.uid);
      if (!e || !card.querySelector(".draft")) continue;
      try { await save(card, e, true); } catch (err) { toast(err.message, "bad"); }
    }
  }

  let following = null;
  async function follow(id) {
    if (following === id) return;
    following = id;
    const bar = () => $("#job", el);
    const job = await waitJob(id, (j) => {
      if (!alive) return false;   // the job goes on, but nobody is looking: stop asking about it
      if (!bar()) return;
      const frac = j.total ? j.done / j.total : null;
      mount(bar(), html`<div class="jobbar">${j.status === "running" ? html`<span class="spin"></span>` : icon("check")}
        <span>${j.total ? t("{label} · {done} de {total}", { label: renderMsg(j.label), done: num(j.done), total: num(j.total) }) : renderMsg(j.label)}</span>
        ${frac != null ? html`<span class="meter"><span style="width:${(100 * frac).toFixed(1)}%"></span></span>` : html`<span style="flex:1"></span>`}
        <span class="muted small">${t("pode sair desta tela: o trabalho continua")}</span></div>`);
    }).catch(() => null);
    following = null;
    state.job = null;
    if (!alive) return;
    if (job?.status === "error") toast(t("O trabalho falhou ({error})", { error: job.error }), "bad");
    state.notice = noticeFor(job);
    history.replaceState(null, "", `#/outreach/${cid}`);
    await saveAll();
    await reload().catch((err) => toast(err.message, "bad"));
  }

  async function startJob(body, url = `/api/campaigns/${cid}/drafts`) {
    try {
      const r = await api.post(url, body);
      if (r.available === false) return toast(t("Ainda não disponível"), "bad");
      state.job = r.job;
      state.notice = null;
      follow(r.job);
    } catch (err) { toast(err.message, "bad"); }
  }

  /** The Substack file, built by the local server from consent only, saved by the browser. */
  async function exportSubstack() {
    exported(await api.get(`/api/campaigns/${cid}/substack`), (text) => {
      state.notice = { bad: true, text };
      draw();
    });
  }

  async function update(uid, body) {
    const r = await api.post(`/api/campaigns/${cid}/people/${uid}`, body);
    const i = data.people.findIndex((e) => e.uid === uid);
    data.people[i] = { ...data.people[i], ...r };
    return data.people[i];
  }

  const newestFound = latestOnly(el);
  const search = debounce(async () => {
    const q = state.includeQ.trim();
    try {
      const got = await newestFound(q.length < 2 ? {} : api.get("/api/people", { q, size: 8 }));
      if (!got) return;
      state.found = q.length < 2 ? null : got.rows || [];
    } catch (err) { state.found = null; toast(err.message, "bad"); }
    const box = $("#include-found", el);
    if (box) mount(box, foundList());
  }, 300);
  el.addEventListener("input", (ev) => {
    if (ev.target.id !== "include-q") return;
    state.includeQ = ev.target.value;
    search();
  });
  // "toggle" does not bubble: listen while it goes down, to keep the open lists open across redraws.
  el.addEventListener("toggle", (ev) => {
    const key = ev.target.dataset?.left;
    if (key) ev.target.open ? state.leftOpen.add(key) : state.leftOpen.delete(key);
  }, true);

  el.addEventListener("click", async (ev) => {
    const card = ev.target.closest("[data-uid]");
    const uid = card?.dataset.uid;
    let e = uid && data.people.find((x) => x.uid === uid);
    const f = ev.target.closest("[data-filter]");
    try {
      const groupCardEl = ev.target.closest("[data-group]");
      if (groupCardEl) return await groupClick(ev, groupCardEl);
      if (f) { await settle(); state.filter = f.dataset.filter; return draw(); }
      if (ev.target.closest("[data-notice-off]")) { await settle(); state.notice = null; return draw(); }
      if (ev.target.closest("[data-export]")) return await exportSubstack();
      const include = ev.target.closest("[data-include]");
      if (include) {
        await settle();
        await api.post(`/api/campaigns/${cid}/people`, { uid: include.dataset.include });
        state.found = null;
        state.includeQ = "";
        search();   // what was still being looked for is no longer wanted
        toast(t("Incluída por você: já aprovada, a escolha automática não a tira"));
        return await reload();
      }
      if (ev.target.closest("[data-suggest]")) {
        await settle();
        const drafts = data.people.filter((x) => x.draft && x.status === "sugerido" && !x.edited).length;
        if (drafts && !confirm(tn(drafts,
          "Há {n} rascunho do modelo esperando decisão. Quem continuar na lista fica com o seu; o de quem sair, ou mudar de faixa ou de canal, é descartado. Escolher de novo?",
          "Há {n} rascunhos do modelo esperando decisão. Quem continuar na lista fica com o seu; o de quem sair, ou mudar de faixa ou de canal, é descartado. Escolher de novo?"))) return;
        return startJob({}, `/api/campaigns/${cid}/suggest`);
      }
      if (ev.target.closest("[data-draft-all]")) { await settle(); return startJob({}); }
      const tier = ev.target.closest("[data-draft-tier]");
      if (tier) { await settle(); return startJob({ tier: tier.dataset.draftTier }); }
      if (!e) return;
      if (ev.target.closest("[data-open]")) { await settle(); state.opened.add(uid); return draw(); }
      if (ev.target.closest("[data-copy-link]")) return copyText(e.version_url);
      if (ev.target.closest("[data-copy]")) {
        await settle();
        return copyText(card.querySelector(".draft").value);
      }
      if (ev.target.closest("[data-draft]")) { await settle(); return startJob({ uid }); }
      const send = ev.target.closest("[data-send]");
      if (send) {
        ev.preventDefault();
        if (demoState) {
          toast(demoState.kind === "disguised"
            ? t("Estes são seus dados disfarçados: o envio de mensagens e a exportação de campanhas ficam desligados na demonstração.")
            : t("Isto são dados de exemplo: o envio de mensagens e a exportação de campanhas ficam desligados na demonstração."), "bad");
          return;
        }
        // Save an edit still in the field first, so the link carries the text on screen.
        await settle();
        e = data.people.find((x) => x.uid === uid);
        if (e.recent && !e.exempt && !DONE.has(e.status) && !confirm(restQuestion(e))) return;
        const fresh = await save(card, e);
        const url = fresh[send.dataset.send];
        if (send.hasAttribute("data-copy-first")) copyText(card.querySelector(".draft").value);  // apps cannot prefill
        if (!url) return;
        if (url.startsWith("mailto:") || url.startsWith("sms:")) location.href = url;
        else window.open(url, "_blank", "noopener,noreferrer");
        if (!DONE.has(fresh.status)) {   // opening the link records nothing: ask
          state.asked.add(uid);
          draw();
        }
        return;
      }
      if (ev.target.closest("[data-confirm-join]")) {
        try {
          const r = await api.post(`/api/person/${uid}/confirm-joins`, {});
          toast(renderMsg(r.message) || t("Confirmado"));
          e.weak_join = false;
          return draw();
        } catch (err) { return toast(err.message, "bad"); }
      }
      if (ev.target.closest("[data-sent-no]")) { await settle(); state.asked.delete(uid); return draw(); }
      const yes = ev.target.closest("[data-sent-yes]");
      const st = ev.target.closest("[data-status]");
      if (st || yes) {
        const status = yes ? "enviado" : st.dataset.status;
        await settle();
        e = data.people.find((x) => x.uid === uid);
        if (status === "enviado" && !yes && e.recent && !e.exempt && !confirm(restQuestion(e))) return;
        const body = { status };
        if (status === "pulado") {
          const why = prompt(t("Por que pular {name}? Opcional: {reasons}, ou escreva o seu motivo.", {
            name: e.name || t("esta pessoa"),
            reasons: (data.skip_reasons || []).join(", "),
          }), "");
          if (why === null) return;
          if (why.trim()) body.note = why.trim().slice(0, 300);
        }
        if (status === "aceitou") {
          const given = prompt(t("O e-mail que a pessoa quer usar na newsletter (confirme, corrija, ou deixe vazio se ela não disse):"),
            e.subscribe_hint || "");
          if (given === null) return;
          body.subscribe_email = given.trim();
        }
        await update(uid, body);
        state.asked.delete(uid);
        toast(STATUS_TOAST[status] || t("Atualizado"));
        return draw();
      }
      if (ev.target.closest("[data-subscribe]")) {
        await settle();
        const given = prompt(t("O e-mail que a pessoa deu para a newsletter (vazio: nenhum):"), e.subscribe_email || e.subscribe_hint || "");
        if (given === null) return;
        await update(uid, { subscribe_email: given.trim() });
        toast(t("E-mail da newsletter salvo"));
        return draw();
      }
      if (ev.target.closest("[data-consent-off]")) {
        await settle();
        await update(uid, { consent: false });
        toast(t("Consentimento retirado em todas as campanhas: fora da exportação"));
        return draw();
      }
      if (ev.target.closest("[data-dnc]")) {
        if (!confirm(t("Nunca mais sugerir {name}?", { name: e.name || t("esta pessoa") }))) return;
        await settle();
        await api.post(`/api/person/${uid}/dnc`, { value: true });
        toast(t("Não será mais sugerida"));
        return await reload();
      }
    } catch (err) { toast(err.message, "bad"); }
  });
  /** A group's draft on screen, stored if it differs from the saved one; returns the fresh group. */
  async function saveGroup(card, g, quiet = false) {
    const draft = card.querySelector(".draft").value;
    if (draft === (g.draft || "")) return g;
    const pending = api.post(`/api/campaigns/${cid}/groups`, { key: g.key, draft });
    saving.add(pending);
    let fresh;
    try { fresh = await pending; } finally { saving.delete(pending); }
    const i = data.groups.findIndex((x) => x.key === g.key);
    data.groups[i] = fresh;
    if (!quiet) toast(t("Rascunho salvo"));
    return fresh;
  }

  /** Clicks on a group card: open, copy (then ask whether it went), draft, sent, skip, undo. */
  async function groupClick(ev, card) {
    const key = card.dataset.group;
    const g = (data.groups || []).find((x) => x.key === key);
    if (!g) return;
    if (ev.target.closest("[data-group-open]")) { await settle(); state.groupsOpened.add(key); return draw(); }
    if (ev.target.closest("[data-group-asked-no]")) { await settle(); state.asked.delete(`g:${key}`); return draw(); }
    if (ev.target.closest("[data-group-draft]")) { await settle(); return startJob({ group: key }); }
    if (ev.target.closest("[data-group-copy], [data-group-send]")) {
      const send = ev.target.closest("[data-group-send]");
      if (send) {
        ev.preventDefault();
        if (demoState) {
          toast(demoState.kind === "disguised"
            ? t("Estes são seus dados disfarçados: o envio de mensagens e a exportação de campanhas ficam desligados na demonstração.")
            : t("Isto são dados de exemplo: o envio de mensagens e a exportação de campanhas ficam desligados na demonstração."), "bad");
          return;
        }
      }
      await settle();
      await saveGroup(card, g, true);
      await copyText(card.querySelector(".draft").value);
      if (send) window.open(send.href, "_blank", "noopener,noreferrer");
      if (g.status === "sugerido") { state.asked.add(`g:${key}`); draw(); }
      return;
    }
    const st = ev.target.closest("[data-group-status]");
    if (!st) return;
    const status = st.dataset.groupStatus;
    const body = { key, status };
    if (status === "pulado") {
      const why = prompt(t("Por que pular o grupo «{title}»? Opcional.", { title: g.title || t("sem nome") }), "");
      if (why === null) return;
      if (why.trim()) body.note = why.trim().slice(0, 300);
    }
    await settle();
    await saveGroup(card, g, true);
    const r = await api.post(`/api/campaigns/${cid}/groups`, body);
    state.asked.delete(`g:${key}`);
    toast(status === "enviado"
      ? (r.covered
        ? tn(r.covered, "Marcado como enviado no grupo: {n} cartão individual pulado", "Marcado como enviado no grupo: {n} cartões individuais pulados")
        : t("Marcado como enviado no grupo"))
      : status === "pulado" ? t("Grupo pulado")
      : (r.restored
        ? tn(r.restored, "Desfeito: {n} cartão individual voltou", "Desfeito: {n} cartões individuais voltaram")
        : t("Desfeito")));
    return reload();   // the members' own cards changed too
  }

  /** Store the draft on screen if it differs from the saved one; returns the (fresh) entry. */
  async function save(card, e, quiet = false) {
    const draft = card.querySelector(".draft").value;
    const subject = card.querySelector(".subject")?.value ?? null;
    if (draft === (e.draft || "") && (subject === null || subject === (e.subject || ""))) return e;
    const pending = update(e.uid, { draft, subject });
    saving.add(pending);
    let fresh;
    try { fresh = await pending; } finally { saving.delete(pending); }
    for (const a of card.querySelectorAll("[data-send]")) if (fresh[a.dataset.send]) a.href = fresh[a.dataset.send];
    if (!quiet) toast(t("Rascunho salvo"));
    return fresh;
  }
  // The owner's edits are saved when they leave the field (and then never redrafted by the model).
  el.addEventListener("change", async (ev) => {
    const group = ev.target.matches(".draft") && ev.target.closest("[data-group]");
    if (group) {
      try { await saveGroup(group, data.groups.find((x) => x.key === group.dataset.group)); } catch (err) { toast(err.message, "bad"); }
      return;
    }
    const card = ev.target.closest("[data-uid]");
    if (!card || !ev.target.matches(".draft, .subject")) return;
    try {
      await save(card, data.people.find((x) => x.uid === card.dataset.uid));
    } catch (err) { toast(err.message, "bad"); }
  });
  draw();
  return () => { alive = false; };
}

let demoState = null;

export async function render(el, [id], ctx) {
  demoState = ctx?.meta?.demo || null;
  if (id === "new") return form(el);
  if (id) return detail(el, Number(id));
  return list(el);
}
