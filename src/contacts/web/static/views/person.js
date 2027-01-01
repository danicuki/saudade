// Profile (#/p/<uid> or side-panel drawer): who the person is, what the relationship is,
// how to reach them, recent conversations, and what the owner says about them (which always wins).
import { attachYearsTooltip, yearsChart } from "../charts.js";
import { dossierRecentCard, personAvatar, profileLinks, workLines } from "../context.js";
import {
  $, ago, api, ApiError, bar, BRAND, CHANNEL_LABEL, copyText, date, debounce, empty, FIELD_LABEL, html,
  icon, join, languageName, link, mount, N_, num, pageTitle, pct, renderMsg, ROLE_LABEL, ROLES, roleChip, roleKey, runLangRewrite, score, SOURCE_LABEL,
  statusBadge, t, tempChip, tHtml, tn, toast, tx, vocab, waitJob, webUrl,
} from "../lib.js";
import { bindLife } from "./lifefacts.js";
import { avatar } from "./people.js";

const WEAK = ["name", "approx", "calib", "judge"];  // merges the owner may want to undo
// What the owner typed and did not save yet, per person: {note, roles}. A save of something
// else re-renders the page, and this keeps his words across it. In memory only.
const unsaved = new Map();
const pending = (uid) => unsaved.get(uid) || unsaved.set(uid, {}).get(uid);
const forget = (uid, key) => {
  const p = unsaved.get(uid);
  if (!p) return;
  delete p[key];
  if (!Object.keys(p).length) unsaved.delete(uid);
};
const SOCIAL_KIND = vocab({
  friend: N_("amizade"), follow: N_("você segue"), follower: N_("segue você"), close_friend: N_("amigos próximos"),
  follow_request: N_("pedidos para seguir"), unfollow: N_("deixou de seguir"), restrict: N_("perfis restritos"),
  unfriend: N_("desfez amizade"), friend_request: N_("pedidos de amizade"), friend_rejected: N_("pedidos recusados"),
  like: N_("curtidas"), comment: N_("comentários"), mention: N_("menções"), reply: N_("respostas"), retweet: N_("retweets"),
  tag: N_("marcações em fotos"), event: N_("eventos"), poke: N_("cutucadas"), endorsement: N_("recomendações"),
  block: N_("você bloqueou"), mute: N_("você silenciou"), not_registered: N_("saiu do Signal"),
});
// What a story may claim only with proof in the data (dossier.story's `unsupported`).
const CLAIM = vocab({ familia: N_("parentesco"), romance: N_("relacionamento amoroso"), socio: N_("sociedade") });

/** "não contatar", and why when it comes from the owner's rule (he blocked or muted them on an app). */
const outOfContact = (d) => (d.web.shut
  ? t("não contatar · {reason}", { reason: renderMsg(d.web.shut_reason) })
  : d.web.dnc ? t("não contatar") : "");

/** The last year a fact's `when` names ("2015–2019" -> 2019). */
const lastYear = (when) => {
  const years = String(when || "").match(/(?:19|20)\d{2}/g);
  return years ? Number(years.at(-1)) : null;
};

/** What they do: title and organisation read from one source (the first organisation, which the
 * dossier puts current first, else the first title), with "até YYYY" when that is over three years old. */
function job(facts) {
  const base = facts.find((f) => f.field === "org") || facts.find((f) => f.field === "title");
  if (!base) return "";
  const pick = (field) => (base.field === field ? base : facts.find((f) => f.field === field && f.source === base.source));
  const text = [pick("title")?.value, pick("org")?.value].filter(Boolean).join(" · ");
  const last = lastYear(base.when);
  return last && last < new Date().getFullYear() - 3 ? t("{text} (até {year})", { text, year: last }) : text;
}

/** The owner's "certo"/"errado" on one item (a fact, a topic, the story). A second click on the
 * same answer takes it back. Kept by a hash of the item, never its value (feedback.py). */
function verdict(area, ref, current) {
  if (!ref) return "";
  return html`<span class="fb" data-area="${area}" data-ref="${ref}">
    <button type="button" data-verdict="ok" class="${current === "ok" ? "on" : ""}" aria-pressed="${current === "ok"}" title="${t("certo")}">${icon("check")}</button>
    <button type="button" data-verdict="errado" class="${current === "errado" ? "on" : ""}" aria-pressed="${current === "errado"}" title="${t("errado")}">${icon("x")}</button></span>`;
}

/** The name of a person or a company on its page, with the pencil that turns it into a form
 *  (`edit`: {value, error, saving}) and, when the owner named it, the way back to the original. */
export function nameHead(name, info, edit) {
  const origName = info?.name_auto ?? "";
  return html`${edit
    ? html`<form class="name-edit-form" id="name-edit-form" novalidate>
        <div class="name-edit-row">
          <input type="text" id="name-edit-input" name="name" maxlength="200" autocomplete="off"
            placeholder="${origName || t("Nome")}"
            aria-label="${t("Nome")}"
            value="${edit.value ?? ""}" ${edit.saving ? "disabled" : ""}>
          <button type="submit" class="btn primary sm" id="name-edit-save" ${edit.saving ? "disabled" : ""}>${t("Salvar")}</button>
          <button type="button" class="btn ghost sm" id="name-edit-cancel" ${edit.saving ? "disabled" : ""}>${t("Cancelar")}</button>
        </div>
        ${edit.error ? html`<div class="place-edit-error" role="alert">${icon("alert")}<span>${edit.error}</span></div>` : ""}
      </form>`
    : html`<div class="person-title-row">
        <h1>${name || t("(sem nome)")}</h1>
        <button type="button" class="btn ghost sm name-edit-btn" id="name-edit-open"
          title="${t("renomear")}" aria-label="${t("Renomear")}">${icon("edit")}</button>
      </div>`}
    ${info?.owner_said ? html`<p class="owner-name-note small muted" data-owner-name-note>
      <span>${t("Nome dado por você · original: {name}", { name: origName || t("(sem nome)") })}</span>
      <button type="button" class="rel-opt rel-quiet" id="name-reset-orig">${t("voltar ao original")}</button>
    </p>` : ""}`;
}

function header(d, isDrawer = false, genderOpen = false, placeEdit = null, nameEdit = null) {
  const facts = d.facts || [];
  const first = (field) => facts.find((f) => f.field === field)?.value;
  const c = d.closeness;
  const circle = d.web.circle;
  const what = job(facts);
  const pctx = d.web.context || {};
  const wLines = workLines(pctx, { maxWork: 3, maxDomains: 2 });
  const profLinks = profileLinks(pctx, { max: 6 });
  const pInfo = d.web.place || null;
  // With a place of its own the person's place has its line below (headSaid); a place only a
  // fact tells (an organisation's, for one) stays here.
  const placeHeadHtml = !pInfo && first("location") ? html`<span>${first("location")}</span>` : "";
  const whatItems = [
    !wLines.length && what ? html`<span>${what}</span>` : "",
    placeHeadHtml,
    first("language") ? html`<span class="muted">${t("fala {lang}", { lang: languageName(first("language")) })}</span>` : "",
  ].filter(Boolean);
  const kind = d.kind || d.web.kind || "pessoa";
  const isOrg = Boolean(d.is_org || kind !== "pessoa");
  const flags = [
    outOfContact(d) ? html`<span class="flag bad">${icon("ban")}${outOfContact(d)}</span>` : "",
    kind === "outro" ? html`<span class="flag warn">${icon("bot")}${t("não é pessoa")}</span>` : "",
    kind === "organizacao" ? html`<span class="flag">${icon("building")}${t("empresa")}</span>` : "",
    isOrg ? html`<button class="btn sm" id="mark-is-person" type="button" title="${t("esta ficha é de uma pessoa, não de uma empresa")}">${icon("people")}${t("É uma pessoa")}</button>` : "",
  ];
  const main = d.roles?.[0]?.tag;
  const back = isDrawer ? null : backTo();
  return html`<section class="card" id="person-head-card">
    ${isDrawer ? "" : html`<a class="back" href="${back.hash}">${icon("arrowLeft")}${back.label}</a>`}
    <div class="dossier-head" ${isDrawer ? "" : html`style="margin-top:10px"`}>
      ${personAvatar({ ...pctx, uid: d.uid, has_photo: d.has_photo ?? d.web?.has_photo, circle, today: c?.today, peak: c?.peak }, d.name, main, isDrawer ? "lg" : "xl")}
      <div class="who">
        ${nameHead(d.name, d.web.name, nameEdit)}
        ${d.aliases?.length ? html`<p class="aliases">${t("também: {aliases}", { aliases: d.aliases.join(" · ") })}</p>` : ""}
        ${wLines.length ? html`<div class="ctx-work-block">${wLines}</div>` : ""}
        ${whatItems.length ? html`<p class="what">${whatItems}</p>` : ""}
        <div id="head-said">${headSaid(d, genderOpen, placeEdit)}</div>
        ${profLinks}
        <div class="chips">
          ${circle ? tempChip(circle) : ""}
          ${(d.roles || []).map((r) => roleChip(r))}
          ${relationChips(d)}
          ${flags}
        </div>
        ${(d.web.circles || []).length ? html`<div class="chips circle-chips"><span class="k">${t("Círculos")}</span>${d.web.circles.slice(0, 6).map((c) => html`<a
          class="chip circle-chip ${c.core ? "" : "weak"}" href="#/circles/${c.key}" title="${c.core
            ? tn(c.size, "convive mais neste círculo · {n} pessoa", "convive mais neste círculo · {n} pessoas")
            : tn(c.size, "está num grupo deste círculo · {n} pessoa", "está num grupo deste círculo · {n} pessoas")}">${icon("circles")}${c.name || t("círculo sem nome")}</a>`)}</div>` : ""}
        ${d.uid && !d.is_me && talked(d) ? html`<p class="person-msgs"><a class="btn sm" href="#/messages?person=${encodeURIComponent(d.uid)}">${icon("messages")}${t("Ver mensagens")}</a></p>` : ""}
        ${d.uid ? html`<p class="ties-link"><a href="#/ties?p=${d.uid}">${icon("ties")}${t("ver laços")}</a> <span class="muted small">${t("com quem esta pessoa aparece junto no seu arquivo")}</span></p>` : ""}
      </div>
      <div class="figures">
        <span class="k" title="${t("conversa dos dois lados vale inteiro; dia sem resposta vale menos; mensagem longa não vale mais que uma média")}">${t("hoje")}</span><span class="k" title="${t("os 2 anos de conversa mais presente, com a mesma regra de resposta e limite por mensagem")}">${t("auge")}</span><span class="k">${t("desde")}</span><span class="k">${t("último contato")}</span>
        <span class="v">${c ? score(c.today) : "–"}</span>
        <span class="v">${c ? score(c.peak) : "–"} ${c?.peak_from ? html`<small>${c.peak_from.slice(0, 4)}–${(c.peak_to || "").slice(0, 4)}</small>` : ""}</span>
        <span class="v">${c?.first_day ? c.first_day.slice(0, 4) : "–"}</span>
        <span class="v" title="${date(c?.last_day)}">${c?.last_day ? html`<small>${ago(c.last_day)}</small>` : "–"}</span>
      </div>
    </div>
  </section>`;
}

function storyParagraphs(raw) {
  const paras = String(raw || "").split(/\n\s*\n+/).map((p) => p.trim()).filter(Boolean);
  if (paras.length <= 1) return html`<p class="story">${paras[0] || ""}</p>`;
  return html`<div class="story">${paras.map((p, i) => html`${i ? "\n\n" : ""}<p>${p}</p>`)}</div>`;
}

function story(d, demo = false) {
  const s = d.story;
  const kind = d.kind || d.web.kind || "pessoa";
  const isOrg = Boolean(d.is_org || kind !== "pessoa");
  if (!s?.text) {
    if (d.is_me || isOrg) return "";
    return html`<section class="card story-empty" id="story-card">
      <div class="card-head card-head-split">
        <div class="card-head-title">
          <h2>${t("Nossa história")}</h2>
          <span class="hint">${t("Ainda sem resumo escrito pelo modelo local a partir das conversas.")}</span>
        </div>
        <span class="row card-head-actions"><button type="button" class="btn sm" id="write-story">${icon("sparkle")}${t("Escrever história")}</button></span>
      </div>
      <div id="story-status"></div>
    </section>`;
  }
  // A claim of kinship, romance or partnership the check found no proof of: never shown as fact.
  const claims = (s.unsupported || []).map((c) => CLAIM[c] || c);
  const lowNote = s.low_support
    ? html`<p class="flag-note" data-low-support>${icon("alert")}<span>${t("revisar: mais de um terço das frases foi retirado por falta de apoio nos dados.")}</span></p>`
    : "";
  const body = storyParagraphs(s.text);
  const text = claims.length
    ? html`<p class="flag-note">${icon("alert")}<span>${t("revisar: esta história afirma {claims} sem prova nos dados; não tome como fato.", { claims: join(claims) })}</span></p>
        <details class="story-held"><summary>${t("ver o texto mesmo assim")}</summary>${body}</details>`
    : html`${lowNote}${body}`;
  return html`<section class="card" id="story-card">
    <div class="card-head"><h2>${t("Nossa história")}</h2><span class="row">${demo ? html`<span class="hint">${t("texto de exemplo, inventado")}</span>`
      : s.model ? html`<span class="hint">${t("escrita por {model}", { model: s.model })}</span>` : ""}
      ${verdict("story", s.ref, s.verdict)}</span></div>
    ${s.other_language ? html`<div class="lang-rewrite-bar" data-lang-rewrite="story">
      <span class="flag warn">${icon("alert")}${renderMsg(s.notice) || t("Em outra língua")}</span>
      <button type="button" class="btn sm" id="rewrite-story">${icon("refresh")}${t("Reescrever")}</button>
    </div>
    <div id="story-status"></div>` : ""}
    ${text}${s.updated ? html`<p class="story-meta">${t("atualizada em {date}", { date: date(s.updated) })}</p>` : ""}
  </section>`;
}

function formatDuration(sec) {
  if (sec == null || !Number.isFinite(sec)) return null;
  if (sec < 60) return "< 1 min";
  if (sec < 3600) return t("{n} min", { n: num(Math.round(sec / 60)) });
  if (sec < 86400) {
    const h = sec / 3600;
    const val = h < 10 && Math.abs(h - Math.round(h)) >= 0.25 ? score(h) : num(Math.round(h));
    return t("{n} h", { n: val });
  }
  const d = sec / 86400;
  const val = d < 3 && Math.abs(d - Math.round(d)) >= 0.25 ? score(d) : num(Math.round(d));
  return t("{n} d", { n: val });
}

function rhythmStrip(d) {
  const init = d.rhythm?.initiations;
  const rt = d.rhythm?.reply_time;
  const hasInit = Boolean(init && init.total > 0);
  const hasReply = Boolean(rt && (rt.me_sec != null || rt.them_sec != null));
  if (!hasInit && !hasReply) return "";
  const pctMe = hasInit ? Math.round((init.pct_me ?? 0) * 100) : 0;
  const pctThem = hasInit ? 100 - pctMe : 0;
  const meReply = hasReply ? formatDuration(rt.me_sec) : null;
  const themReply = hasReply ? formatDuration(rt.them_sec) : null;
  const initYears = init?.window_years || 2;
  // The period of the reply figure: the last 2 years, or the years of the replies it came from.
  const replyWhen = !hasReply ? "" : rt.window_years ? tn(rt.window_years, "{n} ano", "{n} anos")
    : rt.from_year && rt.to_year ? (rt.from_year === rt.to_year ? `${rt.from_year}` : `${rt.from_year}–${rt.to_year}`) : "";
  const replyParts = [
    meReply ? html`<span>${t("Você")} <b>${meReply}</b></span>` : "",
    themReply ? html`<span>${tx("ritmo", "Pessoa")} <b>${themReply}</b></span>` : "",
  ].filter(Boolean);
  return html`<div class="rhythm-strip">
    ${hasInit ? html`<div class="rhythm-item" data-rhythm="initiations" title="${tn(initYears, "Conversas iniciadas no último {n} ano (primeiro e-mail do assunto ou após 6 h sem contato no canal)", "Conversas iniciadas nos últimos {n} anos (primeiro e-mail do assunto ou após 6 h sem contato no canal)")}">
      <span class="rhythm-k">${tn(initYears, "Quem puxa conversa ({n} ano)", "Quem puxa conversa ({n} anos)")}</span>
      <span class="rhythm-bar" aria-hidden="true">${pctMe ? html`<span class="rhythm-me" style="width:${pctMe}%"></span>` : ""}${pctThem ? html`<span class="rhythm-them" style="width:${pctThem}%"></span>` : ""}</span>
      <span class="rhythm-v num">${tHtml("Você <b>{me}</b> · Pessoa <b>{them}</b>", { me: `${pctMe}%`, them: `${pctThem}%` })} <span class="muted">(${tn(init.total, "{n} conversa", "{n} conversas")})</span></span>
    </div>` : ""}
    ${hasReply ? html`<div class="rhythm-item" data-rhythm="reply" title="${rt.window_years
      ? t("Mediana do tempo até a resposta no mesmo canal (até 7 dias)")
      : t("Mediana do tempo até a resposta no mesmo canal (até 7 dias); poucas respostas nos últimos 2 anos, por isso vale o período todo")}">
      <span class="rhythm-k">${replyWhen ? t("Tempo típico de resposta ({when})", { when: replyWhen }) : t("Tempo típico de resposta")}</span>
      <span class="rhythm-v num">${replyParts.map((part, idx) => html`${idx ? html` <span class="muted">·</span> ` : ""}${part}`)}</span>
    </div>` : ""}
  </div>`;
}

/** Points of the closeness line above the "auge" figure: the two count differently (the line
 *  all the contact up to each year, the auge only the best two years), and the card says so. */
const CURVE_OVER_PEAK = 2;

function timeline(d, chart) {
  if (!chart) return "";
  const total = (d.timeline || []).reduce((s, row) => s + Object.entries(row).reduce((a, [k, v]) => (k === "year" || k === "words" ? a : a + v), 0), 0);
  const curveMax = Math.max(-1, ...(d.rhythm?.curve || []).map((p) => p.score ?? -1));
  const peak = d.closeness?.peak;
  const overPeak = peak != null && curveMax > peak + CURVE_OVER_PEAK;
  return html`<section class="card">
    <div class="card-head"><h2>${t("Ao longo dos anos")}</h2><span class="hint">${tn(total, "{n} mensagem ou ligação", "{n} mensagens e ligações")}${d.closeness?.days ? ` · ${tn(d.closeness.days, "{n} dia de contato", "{n} dias de contato")}` : ""}</span></div>
    <div class="chart-wrap" id="years">${chart.svg}</div>${chart.legend}
    ${overPeak ? html`<p class="curve-note" id="curve-note">${t("A linha soma todo o contato até cada ano; o auge conta só os 2 anos com mais contato.")}</p>` : ""}
    ${rhythmStrip(d)}
  </section>`;
}

/** Can the owner split this person: more than one identity, and the module that does it is there. */
const canSplit = (d) => Boolean(d.web.can_split) && (d.identities || []).length > 1;

/** Decisions on this person's identities saved but not applied yet (they apply at the next rebuild). */
function pendingNote(d) {
  const joins = d.web.pending_join || [];
  const joinLinks = html`${joins.map((j, n) => html`${n ? ", " : ""}<a href="#/p/${j.uid}">${j.name || t("(sem nome)")}</a>`)}`;
  return html`${d.web.pending_apart ? html`<p class="tag-note pending">${icon("refresh")}<span>${t("Separação pendente: vale ao aplicar as decisões (ou na próxima atualização).")}</span></p>` : ""}
    ${joins.length ? html`<p class="tag-note pending">${icon("merge")}<span>${tHtml("Junção pendente com {people}: vale ao aplicar as decisões (ou na próxima atualização).", { people: joinLinks })}</span></p>` : ""}
    ${d.web.pending_apart || joins.length ? html`<p class="row"><button class="btn sm primary" id="apply-now">${icon("refresh")}${t("Aplicar agora")}</button>
      <span class="muted small">${t("reconstrói as pessoas com as suas decisões (cerca de 1 minuto)")}</span></p>` : ""}`;
}

/** After a join or split: 8 seconds with "Desfazer" on screen, then apply. Undoing in time
 *  cancels the rebuild, so the decision and the people never disagree. */
async function applyAfterUndo(r, uids, extra = {}, onDone = null) {
  let undone = false;
  toast(t("{message} Aplicando em 8 segundos…", { message: renderMsg(r.message) || t("Gravado") }), "", r.undo?.length
    ? { label: t("Desfazer"), run: async () => { undone = true; await undo(r.undo, onDone); } } : null);
  await new Promise((ok) => setTimeout(ok, 8000));
  if (undone) return onDone ? onDone() : window.dispatchEvent(new Event("reroute"));
  return applyNow(uids, extra, onDone);
}

/** Apply the owner's identity decisions at once: rebuild people (timeline, closeness) and the
 *  ties between them, then redo the story and roles of these people (none: only the rebuild)
 *  with the local model, and reopen the merged person, or redraw the screen. */
export async function applyNow(uids = [], extra = {}, onDone = null) {
  let r;
  try {
    r = await api.post("/api/people/rebuild", { uids, ...extra });
  } catch (err) {
    toast(err.message, "bad");
    return onDone ? onDone() : window.dispatchEvent(new Event("reroute"));
  }
  const steps = [
    N_("Aplicando: reconstruindo as pessoas…"),
    N_("Aplicando: refazendo os laços entre as pessoas…"),
    N_("Aplicando: refazendo os papéis…"),
    N_("Aplicando: reescrevendo a história…"),
    N_("Aplicando: pronto…"),
  ];
  let shown = -1;
  const job = await waitJob(r.job, (j) => {
    const at = Math.min(j.done || 0, steps.length - 1);
    if (at !== shown && j.status === "running") { shown = at; toast(t(steps[at])); }
  }).catch(() => null);
  if (!job || job.status !== "done") {
    toast(job?.error
      ? t("Não deu para aplicar agora ({error}); vale na próxima atualização", { error: job.error })
      : t("Não deu para aplicar agora; vale na próxima atualização"), "bad");
  } else {
    toast(renderMsg(job.result?.message) || t("Pronto"));
  }
  const live = job?.result?.uids?.[0];
  if (onDone) return onDone(live);
  if (live && !location.hash.endsWith(`/p/${live}`)) location.hash = `#/p/${live}`;
  else window.dispatchEvent(new Event("reroute"));
}

/** Internal account numbers (Telegram, Twitter) and WhatsApp's hidden ids say nothing to the
 *  owner: say what they are, keep the number for copying. */
export function shownValue(i) {
  const v = i.value || "";
  if (i.kind === "signal" && !v.startsWith("+")) return t("conta no Signal (número escondido: procure pelo nome no app)");
  if (i.kind === "telegram" && /^\d+$/.test(v)) return t("conta no Telegram (pelo telefone)");
  if (i.kind === "twitter" && /^\d+$/.test(v)) return i.handle ? `@${i.handle}` : t("conta no Twitter/X");
  if (i.kind === "instagram") return v.startsWith("name:") ? v.slice(5) : `@${v.replace(/^@/, "")}`;
  if (i.kind === "whatsapp" && v.startsWith("lid:")) return t("conta no WhatsApp (pelo telefone)");
  return v;
}

/** The list the owner came from (its filters, order and page), else the plain people list. */
function backTo() {
  try {
    const back = JSON.parse(sessionStorage.getItem("voltar") || "null");
    if (back?.hash?.startsWith("#/")) return { hash: back.hash, label: back.label ? t(back.label) : t("Voltar") };
  } catch { /* fall through */ }
  return { hash: "#/people", label: t("Pessoas") };
}

/** Where an identity leads: the mail, the phone, the app or the profile. WhatsApp and Signal
 *  accounts are the phone number; Facebook names and hidden ids open a search. */
export function identLink(i, all) {
  const digits = (v) => (v || "").replace(/\D/g, "");
  // A messenger account is a phone number, but which one: only a number that came from that
  // same app is sure (a contact can hide theirs on Signal and use another on WhatsApp).
  const phoneOf = (app) => (all || []).find((x) => x.kind === "phone" && (x.sources || []).includes(app))?.value;
  const phone = (all || []).find((x) => x.kind === "phone")?.value;
  const v = (i.value || "").trim();
  switch (i.kind) {
    case "email": return `mailto:${v}`;
    case "phone": return `tel:+${digits(v)}`;
    case "whatsapp": return v.startsWith("lid:") ? (phoneOf("whatsapp") ? `https://wa.me/${digits(phoneOf("whatsapp"))}` : null) : `https://wa.me/${digits(v)}`;
    case "signal": return v.startsWith("+") ? `https://signal.me/#p/+${digits(v)}` : (phoneOf("signal") ? `https://signal.me/#p/+${digits(phoneOf("signal"))}` : null);
    // The export keeps Telegram's internal account number, which opens nothing reliably:
    // the phone does, as in "Como chegar"; a @username, when that is what we have, too.
    case "telegram": return /^\d+$/.test(v) ? (phoneOf("telegram") ? `https://t.me/+${digits(phoneOf("telegram"))}` : null)
      : (/^\+?\d[\d ]+$/.test(v) ? `https://t.me/+${digits(v)}` : `https://t.me/${v.replace(/^@/, "")}`);
    case "linkedin": { let slug = v; try { slug = decodeURIComponent(v); } catch { /* keep as stored */ }
      return `https://www.linkedin.com/in/${encodeURIComponent(slug)}`; }
    case "twitter": return /^\d+$/.test(v) ? `https://x.com/i/user/${v}` : `https://x.com/${v.replace(/^@/, "")}`;
    case "facebook": return /^\d+$/.test(v) ? `https://www.facebook.com/profile.php?id=${v}` : null;
    case "instagram": {
      const h = v.replace(/^@/, "");
      return !v.startsWith("name:") && /^[A-Za-z0-9._]{1,30}$/.test(h) ? `https://www.instagram.com/${h}/` : null;
    }
    default: return null;
  }
}

function joinPanel() {
  return html`<div class="join-panel">
    <p class="tag-note">${t("Busque a outra ficha desta mesma pessoa (pelo apelido, nome, e-mail ou telefone). As duas viram uma só: vale ao aplicar as decisões (ou na próxima atualização).")}</p>
    <label class="search">${icon("search")}<input type="search" id="join-q" placeholder="${t("Nome, e-mail ou telefone")}" autocomplete="off"
      aria-label="${t("Buscar a outra ficha desta pessoa")}"></label>
    <div id="join-results"></div>
    <div class="row split-bar"><button class="btn sm" id="join-cancel">${t("Cancelar")}</button></div>
  </div>`;
}

function joinResults(rows, self) {
  const others = rows.filter((r) => r.uid !== self);
  if (!others.length) return html`<p class="muted small">${t("Ninguém com essa busca.")}</p>`;
  return html`<ul class="list-plain">${others.map((r) => html`<li class="join-row">
    <span class="person-cell">${avatar(r.name || r.hint, r.main_role, "", r)}<span><a class="name" href="#/p/${r.uid}" target="_blank" rel="noopener" title="${t("abrir o dossiê em outra aba")}">${r.name || html`<span class="muted">${t("(sem nome)")}</span>`}</a>
      ${r.hint ? html`<span class="hint"> ${r.hint}</span>` : ""}<span class="muted small"> · ${t("hoje {score}", { score: score(r.today) })}</span></span></span>
    <button class="btn sm" data-join="${r.uid}">${icon("merge")}${t("Juntar")}</button>
    ${r.mini ? joinDetails(r.mini) : ""}</li>`)}</ul>`;
}

/** What tells this person apart: where they came from, how to reach them, when you talked. */
function joinDetails(m) {
  const cards = m.cards || [];
  const work = [...new Set(cards.map((c) => [c.title, c.org].filter(Boolean).join(" · ")).filter(Boolean))];
  const cities = [...new Set(cards.map((c) => c.city).filter(Boolean))];
  return html`<div class="join-details">
    <div class="line muted small">${m.first ? `${m.first.slice(0, 4)}–${(m.last || "").slice(0, 4)}` : t("sem conversa registrada")}${m.n_mail ? ` · ${tn(m.n_mail, "{n} e-mail", "{n} e-mails")}` : ""}${m.n_chat ? ` · ${tn(m.n_chat, "{n} mensagem", "{n} mensagens")}` : ""}${m.n_groups ? ` · ${tn(m.n_groups, "{n} grupo", "{n} grupos")}` : ""}</div>
    ${work.length ? html`<div class="line small">${work.slice(0, 2).join("; ")}</div>` : ""}
    ${cities.length ? html`<div class="line small muted">${cities.slice(0, 2).join("; ")}</div>` : ""}
    <div class="line small">${(m.identities || []).map((i) => {
      const link = identLink(i, m.identities);
      const chip = html`<span class="ch ch-${i.kind}" title="${CHANNEL_LABEL[i.kind] || i.kind}">${icon(i.kind)}</span>${shownValue(i)}`;
      return link ? html`<a class="ident-chip" href="${link}" target="_blank" rel="noreferrer noopener" title="${t("abrir")}">${chip}</a>`
        : html`<span class="ident-chip">${chip}</span>`;
    })}</div>
    ${cards.length ? html`<div class="line small muted">${t("fichas: {cards}", { cards: cards.map((c) => `${SOURCE_LABEL[c.origin] || c.origin}${c.name ? ` (“${c.name}”)` : ""}`).join(", ") })}</div>` : ""}
    ${m.n_mail || m.n_chat ? html`<div class="line small"><button class="btn ghost sm" type="button" data-preview="${m.uid}">${icon("comment")}${t("ver as últimas mensagens")}</button></div>
      <div class="preview" id="preview-${m.uid}" hidden></div>` : ""}
  </div>`;
}

/** The latest messages with a person (GET /api/person/<uid>/preview), short, newest first:
 * the join search and the review of pairs show them the same way. */
export function messagesPreview(r, max = 8, clip = 240) {
  const items = (r.items || []).slice(0, max);
  return items.length ? html`<ul class="msgs">${items.map((x) => html`<li class="${x.from_me ? "mine" : ""}">
      <span class="muted small">${x.day} · ${CHANNEL_LABEL[x.channel] || x.channel} · ${x.from_me ? t("você") : t("a pessoa")}</span>
      <span>${x.text.length > clip ? `${x.text.slice(0, clip - 1)}…` : x.text}</span></li>`)}</ul>
    <p class="muted small">${r.first
      ? tn(r.total, "{n} trecho de conversa, desde {year}; só nesta máquina.", "{n} trechos de conversa, desde {year}; só nesta máquina.", { year: r.first.slice(0, 4) })
      : tn(r.total, "{n} trecho de conversa; só nesta máquina.", "{n} trechos de conversa; só nesta máquina.")}</p>`
    : html`<p class="muted small">${t("Nenhuma mensagem com texto.")}</p>`;
}

function addEmailPanel(state) {
  const err = state.error;
  const other = err?.other;
  return html`<form class="add-email-panel" id="add-email-form" novalidate>
    <div class="add-email-row">
      <input type="email" id="add-email-input" name="email" placeholder="${t("nome@exemplo.com")}"
        autocomplete="off" inputmode="email" aria-label="${t("Novo endereço de e-mail")}"
        value="${state.value || ""}" ${state.saving ? "disabled" : ""}>
      <span class="add-email-btns">
        <button class="btn primary sm" type="submit" id="add-email-save" ${state.saving ? "disabled" : ""}>${t("Salvar")}</button>
        <button class="btn sm" type="button" id="add-email-cancel" ${state.saving ? "disabled" : ""}>${t("Cancelar")}</button>
      </span>
    </div>
    ${err ? html`<div class="add-email-error" role="alert">
      <span class="add-email-error-msg">${icon("alert")}<span>${err.message}</span></span>
      ${other?.uid ? html`<span class="add-email-error-actions">
        <a class="btn sm" href="#/p/${other.uid}">${t("Abrir")}</a>
        <button class="btn sm" type="button" data-join="${other.uid}">${icon("merge")}${t("Juntar")}</button>
      </span>` : ""}
    </div>` : ""}
  </form>`;
}

function identities(d, picking = null, joining = false, addingEmail = null) {
  const list = d.identities || [];
  const hasPending = Boolean(d.web.pending_apart || (d.web.pending_join || []).length);
  if (!list.length && !joining && !addingEmail && !hasPending) return "";
  const showAddEmail = !d.is_me && list.length > 0 && !picking && !joining && !addingEmail;
  const showJoin = !d.is_me && !picking && !joining && !addingEmail;
  const showSplit = canSplit(d) && !picking && !joining && !addingEmail;
  const actions = showAddEmail || showJoin || showSplit ? html`<span class="row card-head-actions">${showAddEmail
    ? html`<button class="btn ghost sm" type="button" id="add-email-open" title="${t("associar um e-mail a esta pessoa")}">${icon("plus")}${t("Adicionar e-mail")}</button>` : ""}${showJoin
    ? html`<button class="btn ghost sm" id="join-open" title="${t("esta pessoa aparece também em outra ficha?")}">${icon("merge")}${t("Juntar com…")}</button>
      <button class="btn ghost sm" id="this-is-me" title="${t("estes e-mails, telefones e contas são seus")}">${icon("people")}${t("Isto sou eu")}</button>` : ""}${showSplit
    ? html`<button class="btn ghost sm" id="split-open" title="${t("alguma destas não é desta pessoa?")}">${icon("x")}${t("Separar")}</button>` : ""}</span>` : "";
  const head = html`<div class="card-head card-head-split"><div class="card-head-title"><h2>${t("Identidades")}</h2>
    <span class="hint">${tn(list.length, "{n} forma de chegar ou de ser reconhecido", "{n} formas de chegar ou de ser reconhecido")}</span></div>${actions}</div>`;
  const pickNote = picking ? html`<p class="tag-note split-note">${tHtml("Marque as identidades que <b>não</b> são desta pessoa. A separação fica gravada por identidade e vale ao aplicar as decisões (ou na próxima atualização); depois disso vale em toda reconstrução.")}</p>` : "";
  const pickBar = picking ? html`<div class="row split-bar">
      <button class="btn sm" id="split-cancel">${t("Cancelar")}</button>
      <button class="btn primary sm" id="split-go" ${picking.size && picking.size < list.length ? "" : "disabled"}>${picking.size
        ? tn(picking.size, "Separar {n} identidade", "Separar {n} identidades") : t("Separar as marcadas")}</button></div>` : "";
  const key = (i) => `${i.kind}\u0000${i.value}`;
  return html`<section class="card">
    ${head}${pendingNote(d)}${pickNote}${joining ? joinPanel() : ""}${addingEmail ? addEmailPanel(addingEmail) : ""}
    ${list.length ? list.map((i) => {
      const reason = renderMsg(i.status_reason);
      const byOwner = Boolean(i.status_by_owner);
      const addedByOwner = Boolean(i.added_by_owner);
      const showReason = reason && i.kind === "email" && !(addedByOwner && reason === t("adicionado por você"));
      return html`<div class="ident ${picking?.has(key(i)) ? "picked" : ""}">
      ${picking ? html`<input type="checkbox" class="pick" data-kind="${i.kind}" data-value="${i.value}" ${picking.has(key(i)) ? "checked" : ""}
          aria-label="${t("não é desta pessoa: {value}", { value: i.value })}">`
        : html`<span class="ch ch-${i.kind}" title="${CHANNEL_LABEL[i.kind] || i.kind}">${icon(i.kind)}</span>`}
      ${identLink(i, list) && !picking ? html`<a class="value" href="${identLink(i, list)}" target="_blank" rel="noreferrer noopener"
          title="${t("abrir")}">${shownValue(i)}</a>` : html`<span class="value">${shownValue(i)}</span>`}
      <span class="ident-actions">${i.kind === "email" && i.status ? statusBadge(i.status, reason) : ""}
        ${i.kind === "email" && !picking ? (byOwner
          ? html`<button class="btn ghost sm" data-email-verdict="" data-email="${i.value}" title="${reason}">${t("desfazer")}</button>`
          : html`<button class="btn ghost sm" data-email-verdict="ok" data-email="${i.value}" title="${t("é o e-mail desta pessoa e funciona")}">${icon("check")}${t("confirmar")}</button>
             <button class="btn ghost sm" data-email-verdict="morto" data-email="${i.value}" title="${t("não funciona mais")}">${t("não funciona")}</button>`) : ""}
        ${i.kind === "email" && !picking && addedByOwner
          ? html`<button class="btn ghost sm" type="button" data-remove-email="${i.value}" title="${t("remover este e-mail que você adicionou")}">${icon("x")}${t("remover")}</button>` : ""}</span>
      <button class="btn ghost sm ident-copy" data-copy="${i.value}" title="${t("copiar")}">${icon("copy")}</button>
      <span class="meta">${addedByOwner ? html`<span class="src owner">${t("adicionado por você")}</span> ` : ""}${(i.sources || []).map((s) => html`<span class="src">${SOURCE_LABEL[s] || s}</span> `)}
        ${i.first ? ` ${i.first.slice(0, 4)}–${(i.last || "").slice(0, 4)}` : ""}
        ${i.n_in || i.n_out ? ` · ${t("{inCount} deles, {outCount} seus", { inCount: num(i.n_in), outCount: num(i.n_out) })}` : ""}
        ${showReason ? ` · ${reason}` : ""}</span>
    </div>`;
    }) : html`<p class="muted">${t("Nenhuma.")}</p>`}
    ${pickBar}
  </section>`;
}

function groupsAndMutual(d, close) {
  const groups = d.groups || [];
  const mutual = d.mutual || [];
  if (!groups.length && !mutual.length) return "";
  const gCard = groups.length ? html`<section class="card">
    <div class="card-head"><h2>${t("Grupos em comum")}</h2><span class="hint">${num(groups.length)}</span></div>
    <ul class="list-plain">${groups.slice(0, 12).map((g) => html`<li>
      <span>${g.title || html`<span class="muted">${t("(sem título)")}</span>`} <span class="src">${CHANNEL_LABEL[g.source] || g.source}</span></span>
      <span class="meta">${tn(g.n_members, "{n} pessoa", "{n} pessoas")}${g.last ? ` · ${g.last.slice(0, 4)}` : ""}</span></li>`)}</ul>
  </section>` : "";
  const mCard = mutual.length ? html`<section class="card">
    <div class="card-head card-head-split"><div class="card-head-title"><h2>${t("Pessoas em comum")}</h2><span class="hint">${t("nos mesmos grupos pequenos e e-mails")}</span></div>
      ${d.web.relations?.available ? html`<span class="row card-head-actions"><button type="button" class="btn ghost sm" id="deduce" title="${t("tenta marcar os parentescos que decorrem dos que você já marcou")}">${icon("sparkle")}${t("Deduzir parentescos")}</button></span>` : ""}</div>
    <ul class="list-plain">${mutual.slice(0, 12).map((m) => mutualRow(m, close, d.web.relations))}</ul>
  </section>` : "";
  if (gCard && mCard) return html`<div class="grid cols-2">${gCard}${mCard}</div>`;
  return html`${gCard}${mCard}`;
}

// How a person in common relates to this one (relations.py): the inferred relation ("provável
// cônjuge", "talvez família (que parentesco?)") and one-click chips: the likeliest relations for the
// pair, and "mais…" for every kind. A click saves; clicking the chosen chip again takes it back.
const REL_CLASS = { dono: "owner", "provável": "sure", talvez: "maybe" };
const REL_BAND = vocab({ "provável": N_("provável"), talvez: N_("talvez"), "dúvida": N_("em dúvida") });
const DEFAULT_SUGGEST = [
  { relation: "amigos", label: N_("amigos") },
  { relation: "colega", label: N_("colega") },
  { relation: "conjuge", label: N_("cônjuge") },
];

function relChip(r) {
  if (!r || r.band === "dono") return "";   // his own word shows as the chosen chip
  const reason = renderMsg(r.reason) || "";
  const why = r.source === "modelo"
    ? t("{p} · {reason} (modelo local)", { p: pct(r.p), reason })
    : r.source === "dedução"
      ? t("{p} · {reason} (dedução)", { p: pct(r.p), reason })
      : `${pct(r.p)} · ${reason}`;
  return html`<span class="rel-chip ${REL_CLASS[r.band] || ""}" title="${why}">${REL_BAND[r.band] || r.band} ${r.label}</span>`;
}

/** The chips of one pair. `key` names the pair for the click handler; the owner's word is "on".
 *  Shared with Review > Relations. */
export function relPicker(rel, groups, key, open = false, { quiet = false } = {}) {
  const mine = rel?.band === "dono" ? rel.relation : null;
  const shown = rel?.suggest?.length
    ? [...rel.suggest]
    : DEFAULT_SUGGEST.map((c) => ({ ...c, label: t(c.label) }));
  if (mine && !shown.some((c) => c.relation === mine)) shown.unshift({ relation: mine, label: rel.label });
  const chip = (c) => html`<button type="button" class="rel-opt ${c.relation === mine ? "on" : ""}" data-pick="${c.relation}"
    data-key="${key}" aria-pressed="${c.relation === mine}" title="${c.relation === mine
      ? t("sua resposta: clique para desfazer")
      : c.hint ? t("{hint} · clique para marcar", { hint: renderMsg(c.hint) }) : t("clique para marcar")}">${c.relation === mine ? icon("check") : ""}${c.label}</button>`;
  const inline = quiet ? shown.filter((c) => c.relation === mine) : shown;
  const closedLabel = quiet ? (mine ? t("trocar…") : t("relação…")) : t("mais…");
  const openLabel = t("menos");
  return html`<span class="rel-picker${quiet ? " rel-picker-quiet" : ""}" data-key="${key}">${inline.map(chip)}<button type="button"
      class="rel-opt more${quiet ? " rel-quiet" : ""}" data-more="${key}" data-open-label="${openLabel}" data-closed-label="${closedLabel}"
      aria-expanded="${open}">${open ? openLabel : closedLabel}</button>
    <span class="rel-palette" ${open ? "" : "hidden"}>${(groups || []).map((g) => html`<span class="rel-group">${g.group
      ? html`<span class="k">${g.group}</span>` : ""}${(g.items || []).map(chip)}</span>`)}</span></span>`;
}

/** A click inside a picker: {key, relation (null takes the word back), previous, button}, or
 *  {toggled} when "mais…" opened or closed the palette; null when the click was elsewhere. */
export function relPickerClick(e, current) {
  if (!e.target.closest(".rel-picker")) return null;
  const more = e.target.closest("[data-more]");
  if (more) {
    const picker = more.parentElement;
    const palette = picker.querySelector(".rel-palette");
    const open = palette.hidden;
    if (open) {
      picker.closest(".list-plain")?.querySelectorAll(".rel-picker-quiet .rel-palette:not([hidden])").forEach((other) => {
        if (other === palette) return;
        other.hidden = true;
        const btn = other.parentElement.querySelector("[data-more]");
        if (btn) {
          btn.textContent = btn.dataset.closedLabel || t("mais…");
          btn.setAttribute("aria-expanded", "false");
        }
      });
    }
    palette.hidden = !open;
    more.textContent = open ? (more.dataset.openLabel || t("menos")) : (more.dataset.closedLabel || t("mais…"));
    more.setAttribute("aria-expanded", String(open));
    return { toggled: true };
  }
  const pick = e.target.closest("[data-pick]");
  if (!pick) return null;
  const mine = current(pick.dataset.key);
  return { key: pick.dataset.key, relation: pick.dataset.pick === mine ? null : pick.dataset.pick, previous: mine, button: pick };
}

function mutualRow(m, close, rels) {
  const on = rels?.available;
  return html`<li class="${on ? "mutual" : ""}" data-mutual="${m.uid}">
    <span class="who"><a href="#/p/${m.uid}">${m.name || t("(sem nome)")}</a>${m.today != null && m.today >= close ? html` <span class="flag temp-chip temp-proximos">${t("próximo hoje")}</span>` : ""}
      ${on ? relChip(m.relation) : ""}${on && m.relation?.conflict ? html`<span class="rel-conflict" title="${t("as duas fichas desta pessoa foram juntadas; vale a mais recente")}">${renderMsg(m.relation.conflict)}</span>` : ""}</span>
    <span class="meta">${t("{n} em comum", { n: num(m.n_shared) })}</span>
    ${on ? relPicker(m.relation, rels.choices, m.uid, false, { quiet: true }) : ""}</li>`;
}

/** Under the name: how this person relates to others, by the owner's word or likely ("cônjuge de …"). */
function relationChips(d) {
  return (d.web.relations?.of || []).slice(0, 4).map((r) => html`<a class="chip rel-chip ${REL_CLASS[r.band] || ""}" href="#/p/${r.uid}"
    title="${r.band === "dono" ? t("você disse") : `${pct(r.p)} · ${renderMsg(r.reason) || ""}`}">${r.band === "dono" ? icon("check") : ""}${r.band === "dono" ? "" : `${REL_BAND[r.band] || r.band} `}${r.phrase} ${r.name || t("(sem nome)")}</a>`);
}

const MERGE_HOW = vocab({
  card: N_("uma ficha de agenda ou rede as agrupou"),
  written: N_("a pessoa escreveu o próprio contato"),
  name: N_("mesmo nome completo"),
  approx: N_("nome parecido, telefone de um lado e e-mail do outro"),
  calib: N_("calibração nas suas decisões"),
  judge: N_("o modelo local comparou os dois"),
  owner: N_("você confirmou"),
  signature: N_("telefone escrito na assinatura dos e-mails"),
});

function socialAndMerge(d) {
  const social = d.social || [];
  const m = d.merge || {};
  const sCard = social.length ? html`<section class="card">
      <div class="card-head"><h2>${t("Sinais nas redes")}</h2><span class="hint">${t("curtidas, comentários, menções")}</span></div>
      <ul class="list-plain">${social.slice(0, 10).map((s) => html`<li>
        <span>${SOCIAL_KIND[s.kind] || s.kind} <span class="src">${CHANNEL_LABEL[s.source] || s.source}</span></span>
        <span class="meta">${num(s.n)}${s.first ? ` · ${t("desde {year}", { year: s.first.slice(0, 4) })}` : ""}</span></li>`)}</ul>
    </section>` : "";
  // One identity and no join to explain: the Identidades card already says it all.
  const countText = tn(m.n_identities || 0, "{n} identidade", "{n} identidades");
  const assembled = m.evidence
    ? tHtml("{count}, juntadas porque <strong>{how}</strong>.", { count: countText, how: MERGE_HOW[m.evidence] || m.evidence })
    : `${countText}.`;
  const confirmBtn = html`<button class="btn ghost sm" data-confirm-joins>${icon("check")}${t("está certo, é uma pessoa só")}</button>`;
  const splitBtn = html`<button class="btn ghost sm" data-split-open>${icon("x")}${t("separe")}</button>`;
  const mCard = (m.n_identities || 0) > 1 ? html`<section class="card">
    <div class="card-head"><h2>${t("Como esta pessoa foi montada")}</h2></div>
    <p>${assembled}</p>
    ${WEAK.includes(m.evidence) ? html`<p class="tag-note" style="margin-top:6px">${t("Junção por evidência fraca (só o nome, ou o juízo do modelo).")}
      ${confirmBtn} ${canSplit(d)
      ? tHtml("Se alguma identidade não for desta pessoa, {split} em Identidades.", { split: splitBtn })
      : t("Separar pela interface ainda não está disponível nesta base.")}</p>` : ""}
  </section>` : "";
  if (sCard && mCard) return html`<div class="grid cols-2">${sCard}${mCard}</div>`;
  return html`${sCard}${mCard}`;
}

/** "Pergunte sobre esta pessoa": opens Ask with this person fixed and asks at once. */
function askBox() {
  return html`<section class="card"><div class="card-head"><h2>${t("Pergunte sobre esta pessoa")}</h2><span class="hint">${t("no seu arquivo")}</span></div>
    <form id="ask-person-form" class="row" style="flex-wrap:nowrap"><input type="text" id="ask-person-q" maxlength="500" style="flex:1;min-width:0"
      placeholder="${t("Ex.: o que conversamos sobre a viagem?")}" aria-label="${t("Pergunta sobre esta pessoa")}">
      <button class="btn sm" type="submit">${icon("search")}${t("Perguntar")}</button></form></section>`;
}

function reach(d) {
  const list = (d.reach || []).filter((r) => r.link);
  if (!list.length && !d.web.shut && !d.web.dnc) return "";
  const hasPending = Boolean(d.web.pending_apart || (d.web.pending_join || []).length);
  const blocked = Boolean(outOfContact(d));
  return html`<section class="card" id="reach-card">
    <div class="card-head"><h2>${t("Como chegar")}</h2>${blocked ? html`<span class="flag bad">${icon("ban")}${outOfContact(d)}</span>` : ""}</div>
    ${list.length ? html`<div class="reach">${list.slice(0, 8).map((r, idx) => html`<div class="row" style="flex-wrap:nowrap">
      <a class="btn${idx === 0 && !blocked && !hasPending ? " primary" : ""}" style="flex:1;min-width:0" href="${r.link}" target="_blank" rel="noreferrer noopener" title="${renderMsg(r.why) || ""}">
        ${icon(r.channel)}<span class="what"><span>${CHANNEL_LABEL[r.channel] || r.channel}</span><small>${r.value}</small></span></a>
      <button class="btn ghost sm" data-copy="${r.value}" title="${t("copiar")}">${icon("copy")}</button></div>`)}</div>
      ${list[0]?.why ? html`<p class="tag-note" style="margin-top:8px">${t("Melhor canal: {why}", { why: renderMsg(list[0].why) })}</p>` : ""}`
      : html`<p class="muted">${d.web.shut ? t("Nenhum: {reason}, e você não quer contato.", { reason: renderMsg(d.web.shut_reason) }) : t("Nenhum canal que funcione.")}</p>`}
  </section>`;
}

/** The owner named this person's roles (or said "none of these"): then only his word counts. */
const named = (d) => {
  const s = d.web.owner_said;
  return Boolean(s && (Object.keys(s.roles || {}).length || s.none));
};
const sorted = (o) => JSON.stringify(Object.fromEntries(Object.entries(o).sort()));
/** The roles the editor starts from: the owner's word; or, when he said nothing, the model's
 * guesses (the roles every screen shows now), so one click on Save confirms them. */
function startingRoles(d) {
  if (named(d)) return Object.fromEntries(Object.entries(d.web.owner_said.roles || {}).filter(([r]) => ROLES.includes(r)));
  return Object.fromEntries((d.roles || []).filter((r) => r.source === "model" && ROLES.includes(r.tag))
    .map((r) => [r.tag, r.when === "passado" ? "passado" : "atual"]));
}
/** Anything to save: a change to the owner's word, or any first word (confirming the model's
 * guess, naming roles, or "none of these" for someone neither he nor the model placed). */
function canSave(d, draft) {
  if (named(d)) return sorted(draft) !== sorted(startingRoles(d));
  return true;
}

const ROLE_SIGNAL_MIN = 0.05;

/** The owner's own lists (#/lists), each a chip to put this person in or take them out at
 *  once, and a new list made here with them already in it. */
function listsCard(d, adding = false) {
  if (d.is_me) return "";
  const lists = d.web.lists || [];
  return html`<section class="card lists-card">
    <div class="card-head"><h2>${t("Suas listas")}</h2><a class="hint" href="#/lists">${t("ver todas")}</a></div>
    <div class="chips">${lists.map((l) => html`<button type="button" class="filter-chip ${l.member ? "on" : ""}" data-list-toggle="${l.id}"
        aria-pressed="${l.member ? "true" : "false"}" title="${l.member ? t("Tirar desta lista") : t("Pôr nesta lista")}">${l.member ? icon("check") : ""}${l.name}</button>`)}
      ${adding ? "" : html`<button type="button" class="filter-chip" id="list-new-open">${icon("plus")}${t("Nova lista")}</button>`}</div>
    ${adding ? html`<form id="list-new-form" class="row list-new"><input type="text" name="name" maxlength="60" required autocomplete="off"
        placeholder="${t("Ex.: Fizeram Vipassana")}" aria-label="${t("Nome da nova lista")}">
      <button class="btn sm primary" type="submit">${t("Criar e pôr")}</button>
      <button class="btn sm" type="button" id="list-new-cancel">${t("Cancelar")}</button></form>` : ""}
  </section>`;
}

function saidCard(d, draft, extraRoles = new Set(), pickerOpen = false) {
  const model = new Map((d.web.model || []).map((m) => [roleKey(m.tag), m]));
  const effective = new Map((d.roles || []).map((r) => [roleKey(r.tag), r]));
  const savedRoles = d.web.owner_said?.roles || {};
  const hasSignal = (role) => (model.get(role)?.p ?? 0) > ROLE_SIGNAL_MIN
    || effective.has(role)
    || Object.prototype.hasOwnProperty.call(savedRoles, role)
    || Object.prototype.hasOwnProperty.call(draft, role)
    || extraRoles.has(role);
  const shown = ROLES.filter(hasSignal);
  const rest = ROLES.filter((role) => !hasSignal(role));
  const rows = shown.map((role) => {
    const m = model.get(role);
    const eff = effective.get(role);
    const mine = draft[role] || "";
    const signal = m
      ? html`${bar(m.p, 1, m.p >= 0.5 ? "" : "muted")}${pct(m.p)}`
      : eff && eff.source !== "owner" && eff.source !== "model"
        ? (eff.p != null ? html`${bar(eff.p, 1, "muted")}${pct(eff.p)}` : html`<span class="muted">${t("regra")}</span>`)
        : html`<span class="muted">–</span>`;
    const signalTitle = !m && eff?.reason ? renderMsg(eff.reason) : "";
    return html`<span class="role"><i class="dot r-${role}"></i>${ROLE_LABEL[role]}</span>
      <span class="model"${signalTitle ? html` title="${signalTitle}"` : ""}>${signal}</span>
      <span class="seg" data-role="${role}">
        <button type="button" data-v="" class="${mine === "" ? "on" : ""}" title="${t("não")}">${t("não")}</button>
        <button type="button" data-v="atual" class="${mine === "atual" ? "on" : ""}">${tx("quando", "hoje")}</button>
        <button type="button" data-v="passado" class="${mine === "passado" ? "on" : ""}">${t("antes")}</button>
      </span>`;
  });
  const said = d.web.owner_said;
  const guessed = !named(d) && Object.keys(startingRoles(d)).length > 0;
  const note = named(d)
    ? (said.none && !Object.keys(said.roles || {}).length ? t("Você disse: nenhum destes papéis. Os palpites do modelo não valem.")
      : t("Valem só os papéis que você marcou; os palpites do modelo não valem."))
    : guessed ? t("Pré-marcado com o palpite do modelo. Salve para confirmar; o que ficar em “não” deixa de valer.")
      : shown.length ? t("Você ainda não disse nada sobre esta pessoa.")
        : t("Nenhum papel com sinal ainda. Escolha em “Outro papel…” para marcar.");
  const otherPicker = rest.length ? html`<div class="role-add">
      <button type="button" class="btn ghost sm role-add-toggle" id="other-role-toggle" aria-expanded="${pickerOpen}">${pickerOpen ? t("Fechar outros papéis") : t("Outro papel…")}</button>
      <div class="role-add-palette" id="other-role-palette" ${pickerOpen ? "" : "hidden"}>${rest.map((role) => html`<button type="button" class="role-add-opt" data-add-role="${role}"><i class="dot r-${role}"></i>${ROLE_LABEL[role]}</button>`)}</div>
    </div>` : "";
  return html`<section class="card" id="said">
    <div class="card-head"><h2>${t("Quem é para você")}</h2><span class="hint">${t("você manda")}</span></div>
    ${shown.length ? html`<div class="said"><span class="h">${t("papel")}</span><span class="h">${t("modelo")}</span><span class="h">${named(d) ? t("você disse") : t("para salvar")}</span>${rows}</div>` : ""}
    ${otherPicker}
    <p class="tag-note" style="margin-top:10px">${note}</p>
    ${kinBlock(d, draft)}
    <div class="row" style="margin-top:8px;justify-content:space-between">
      ${named(d) ? html`<button class="btn ghost sm" id="reset-roles" title="${t("apaga o que você disse sobre os papéis")}">${t("voltar ao palpite do modelo")}</button>` : html`<span></span>`}
      <button class="btn ${!shown.length ? "ghost" : sorted(draft) !== sorted(startingRoles(d)) ? "primary" : ""} sm" id="save-roles" ${canSave(d, draft) ? "" : "disabled"}>${!Object.keys(draft).length
        ? (shown.length ? t("Salvar: nenhum destes") : t("Salvar: nenhum papel"))
        : guessed && sorted(draft) === sorted(startingRoles(d)) ? t("Confirmar papéis") : t("Salvar papéis")}</button>
    </div>
    <label class="field" style="margin-top:14px">${t("Nota sua (só aparece para você)")}
      <textarea id="note" rows="3" placeholder="${t("Ex.: padrinho do meu casamento; mora em Lisboa desde 2019.")}">${said?.note || ""}</textarea></label>
    <div class="row" style="margin-top:6px;justify-content:flex-end"><button class="btn sm" id="save-note">${t("Salvar nota")}</button></div>
  </section>`;
}

/** His own kinship to this person, one click: shown when `familia` or `romance` is on, or he
 *  already said one. Saved at once (with the roles that follow: `familia` or `romance`). */
function kinBlock(d, draft) {
  const kin = d.web.relations?.kin;
  if (!kin || !(draft.familia || draft.romance || kin.band === "dono")) return "";
  const kinBand = REL_BAND[kin.band] || kin.band;
  const by = kin.band && kin.band !== "dono"
    ? html` <span class="muted small" title="${renderMsg(kin.reason) || ""}">· ${kin.source === "dedução"
      ? t("{band} {label} (dedução)", { band: kinBand, label: kin.label })
      : `${kinBand} ${kin.label}`}</span>`
    : "";
  const deduceBtn = !(d.mutual || []).length && d.web.relations?.available && kin.band === "dono"
    ? html`<div class="row" style="margin-top:4px"><button type="button" class="btn ghost sm" id="deduce" title="${t("tenta marcar os parentescos que decorrem dos que você já marcou")}">${icon("sparkle")}${t("Deduzir parentescos")}</button></div>`
    : "";
  return html`<div class="kin-block"><span class="k">${t("Parentesco com você")}${by}</span>
    ${relPicker(kin, d.web.relations.kin_choices, `eu:${d.uid}`)}${deduceBtn}</div>`;
}

const KIND_CHOICES = [["pessoa", N_("Pessoa"), "people"], ["organizacao", N_("Empresa"), "building"], ["outro", N_("Outro"), "bot"]];
const GENDER_WORD = vocab({ f: N_("mulher"), m: N_("homem") });

function actionsCard(d) {
  // Blocked or muted on an app: "do not contact" by the owner's rule, lifted only by a newer export.
  const rule = d.web.shut ? html`<small>${t("Pela sua regra: {reason}. Só deixa de valer se um arquivo novo do app vier sem o bloqueio.", { reason: renderMsg(d.web.shut_reason) })}</small>` : "";
  return html`<section class="card owner-actions">
    <div class="toggle"><p>${t("Não contatar")}${rule || html`<small>${t("Nunca sugerir em campanhas.")}</small>`}</p>
      ${d.web.shut && !d.web.dnc ? html`<span class="flag bad">${icon("ban")}${renderMsg(d.web.shut_reason)}</span>`
        : html`<button class="btn sm ${d.web.dnc ? "on" : ""}" id="dnc">${icon("ban")}${d.web.dnc ? t("Marcado") : t("Marcar")}</button>`}</div>
    <div class="toggle"><p>${t("O que é")}<small>${t('Empresa e "outro" (robô, agente de IA, serviço automático) saem das pessoas e das contagens.')}</small></p>
      <span class="chips">${KIND_CHOICES.map(([k, label, ic]) => html`<button class="btn sm ${(d.kind || d.web.kind || "pessoa") === k ? "on" : ""}" data-kind="${k}" type="button">${icon(ic)}${t(label)}</button>`)}</span></div>
  </section>`;
}

/** A fact's value; one read from a web page (an online lookup, a site in a signature) links to it,
 * with the site's host next to a page title. */
function factValue(f) {
  if (f.field === "birthday") return date(f.value);
  if (f.field === "language") return languageName(f.value);
  const link = webUrl(f.url) || (f.field === "website" ? webUrl(f.value) : null);
  if (!link) return f.value;
  const host = link.hostname.replace(/^www\./, "");
  return html`<a href="${link.href}" target="_blank" rel="noopener noreferrer">${f.value}</a>${
    !String(f.value).includes(host) ? html` <span class="muted small">${host}</span>` : ""}`;
}

function factRow(f) {
  return html`<dt>${FIELD_LABEL[f.field] || f.field}</dt>
    <dd><span>${factValue(f)}</span>
      <span class="src ${f.source === "owner" ? "owner" : f.source === "model" ? "model" : ""}" title="${t("confiança {pct}", { pct: pct(f.confidence) })}">${SOURCE_LABEL[f.source] || f.source}</span>
      ${f.when ? html`<span class="muted small">${f.when}</span>` : ""}
      ${f.source !== "owner" ? verdict("fact", f.ref, f.verdict) : ""}</dd>`;
}

/** The owner's choices for a person's gender: woman, man, clear, back to the automatic answer. */
function genderOptions(g) {
  const canClear = Boolean(g.gender || g.owner_said);
  const clearVal = g.has_auto ? "none" : "";
  return html`<button type="button" class="rel-opt ${g.owner_said === "f" ? "on" : ""}" data-set-gender="f" aria-pressed="${g.owner_said === "f"}">${g.owner_said === "f" ? icon("check") : ""}${t("Mulher")}</button>
    <button type="button" class="rel-opt ${g.owner_said === "m" ? "on" : ""}" data-set-gender="m" aria-pressed="${g.owner_said === "m"}">${g.owner_said === "m" ? icon("check") : ""}${t("Homem")}</button>
    ${canClear ? html`<button type="button" class="rel-opt ${g.owner_said === "none" ? "on" : ""}" data-set-gender="${clearVal}" aria-pressed="${g.owner_said === "none"}">${g.owner_said === "none" ? icon("check") : ""}${t("Limpar")}</button>` : ""}
    ${g.owner_said && g.has_auto ? html`<button type="button" class="rel-opt rel-quiet" data-set-gender="" title="${t("voltar à estimativa automática")}">${t("automático")}</button>` : ""}`;
}

/** The form where the owner types where a person lives. One at a time on the page (its ids). */
function placeEditForm(p, edit) {
  const canClear = Boolean(p.country || (p.owner_said && p.owner_said.mode !== "none") || (!p.owner_said && p.has_auto));
  return html`<form class="place-edit-form" id="place-edit-form" novalidate>
    <div class="place-edit-row">
      <input type="text" id="place-edit-input" maxlength="120" autocomplete="off"
        placeholder="${t("Cidade e país (ex.: Lisboa, Portugal)")}"
        aria-label="${t("Cidade ou país")}"
        value="${edit.value ?? ""}" ${edit.saving ? "disabled" : ""}>
      <button type="submit" class="btn primary sm" id="place-edit-save" ${edit.saving ? "disabled" : ""}>${t("Salvar")}</button>
      ${canClear ? html`<button type="button" class="btn sm" data-place-clear ${edit.saving ? "disabled" : ""}>${t("Não sei / apagar")}</button>` : ""}
      ${p.owner_said && p.has_auto ? html`<button type="button" class="btn ghost sm" data-place-auto title="${t("voltar à estimativa automática")}" ${edit.saving ? "disabled" : ""}>${t("automático")}</button>` : ""}
    </div>
    ${edit.suggestions?.length ? html`<div class="place-suggestions">${edit.suggestions.map((s) => html`<button type="button" class="rel-opt" data-place-pick="${s.label}">${s.label}</button>`)}</div>` : ""}
    ${edit.error ? html`<div class="place-edit-error" role="alert">${icon("alert")}<span>${edit.error}</span></div>` : ""}
  </form>`;
}

/** Where the person lives and their gender, at the top of the profile: what the archive says,
 *  and one visible button each for the owner's own word (the same editors as in Facts).
 *  `genderOpen` and `placeEdit.at` say which of the two places holds the open editor. */
function headSaid(d, genderOpen = false, placeEdit = null) {
  const p = d.web.place || null;
  const g = d.web.gender || null;
  if (!p && !g) return "";
  const placeOpen = placeEdit?.at === "head";
  const gOpen = genderOpen === "head";
  const word = g?.gender ? (GENDER_WORD[g.gender] || g.gender) : null;
  const filterUrl = p?.country
    ? link("/people", p.city ? { country: p.country, city: p.city } : { country: p.country })
    : "";
  return html`<div class="head-said">
    ${p ? html`<span class="head-said-item" data-head-said="place">
      ${icon("places")}
      ${p.label
        ? html`<a class="place-val-link head-place" href="${filterUrl}" title="${t("Ver pessoas neste lugar")}">${p.sure ? t("mora em {place}", { place: p.label }) : t("provável: {place}", { place: p.label })}</a>`
        : html`<span class="muted">${p.two_country_phones ? t("números de dois países") : t("lugar não informado")}</span>`}
      ${p.source === "owner" && p.label ? html`<span class="src owner">${SOURCE_LABEL.owner || "owner"}</span>` : ""}
      <button type="button" class="rel-opt head-said-btn" data-place-toggle="head" aria-expanded="${placeOpen}">${
        placeOpen ? t("cancelar") : html`${icon("edit")}${p.label ? t("corrigir") : t("informar")}`}</button>
    </span>` : ""}
    ${g ? html`<span class="head-said-item" data-head-said="gender">
      ${icon("people")}
      ${word ? html`<span>${word}</span>` : html`<span class="muted">${t("gênero não informado")}</span>`}
      ${g.gender && g.sure === false ? html`<span class="muted small">${t("provável")}</span>` : ""}
      ${g.source === "owner" && g.gender ? html`<span class="src owner">${SOURCE_LABEL.owner || "owner"}</span>` : ""}
      <button type="button" class="rel-opt head-said-btn" data-gender-toggle="head" aria-expanded="${gOpen}">${
        gOpen ? t("cancelar") : html`${icon("edit")}${g.gender ? t("corrigir") : t("informar")}`}</button>
    </span>` : ""}
  </div>
  ${placeOpen ? placeEditForm(p, placeEdit) : ""}
  ${gOpen ? html`<div class="head-said-options gender-edit" role="group" aria-label="${FIELD_LABEL.gender}">${genderOptions(g)}</div>` : ""}`;
}

function genderFactRows(g, open = false) {
  if (!g) return "";
  const word = g.gender ? (GENDER_WORD[g.gender] || g.gender) : null;
  const toggleLabel = open ? t("fechar") : (g.gender ? t("corrigir…") : t("definir…"));
  return html`<dt>${FIELD_LABEL.gender}</dt>
    <dd class="fact-gender">${word ? html`<span>${word}</span>` : html`<span class="muted">${t("não identificado")}</span>`}
      ${g.gender && g.sure === false ? html`<span class="muted small">${t("provável")}</span>` : ""}
      ${g.source ? html`<span class="src ${g.source === "owner" ? "owner" : ""}"${g.confidence != null && g.source !== "owner" ? html` title="${t("confiança {pct}", { pct: pct(g.confidence) })}"` : ""}>${SOURCE_LABEL[g.source] || g.source}</span>` : ""}
      <span class="gender-edit">
        ${open ? genderOptions(g) : ""}
        <button type="button" class="rel-opt rel-quiet" data-gender-toggle="facts" aria-expanded="${open}">${toggleLabel}</button>
      </span></dd>`;
}

function placeFactRows(p, edit = null) {
  if (!p) return "";
  const open = Boolean(edit);
  const toggleLabel = open ? t("fechar") : (p.country ? t("corrigir…") : t("definir…"));
  const filterUrl = p.country
    ? link("/people", p.city ? { country: p.country, city: p.city } : { country: p.country })
    : "";
  const evs = p.evidences || [];
  const showEvs = evs.length > 1 || p.two_country_phones || (p.owner_said && evs.length > 0);
  return html`<dt>${FIELD_LABEL.location}</dt>
    <dd class="fact-place">
      <div class="place-main-line">
        ${p.label
          ? html`<a class="place-val-link" href="${filterUrl}" title="${t("Ver pessoas neste lugar")}">${p.sure ? t("mora em {place}", { place: p.label }) : t("provável: {place}", { place: p.label })}</a>`
          : p.two_country_phones
            ? html`<span class="muted">${t("números de dois países — nenhum vence sozinho")}</span>`
            : html`<span class="muted">${t("Sem lugar conhecido")}</span>`}
        ${p.source ? html`<span class="src ${p.source === "owner" ? "owner" : ""}"${p.confidence != null && p.source !== "owner" ? html` title="${t("confiança {pct}", { pct: pct(p.confidence) })}"` : ""}>${SOURCE_LABEL[p.source] || p.source}</span>` : ""}
        <button type="button" class="rel-opt rel-quiet" data-place-toggle="facts" aria-expanded="${open}">${toggleLabel}</button>
      </div>
      ${showEvs ? html`<div class="place-evidences muted small">${t("evidências:")} ${evs.map((ev, idx) => html`${idx ? " · " : ""}<span class="place-ev"><span class="src">${SOURCE_LABEL[ev.source] || ev.source}</span> ${ev.label}${ev.when ? ` (${ev.when.slice(0, 4)})` : ""}</span>`)}</div>` : ""}
      ${open ? placeEditForm(p, edit) : ""}
    </dd>`;
}

function topicsAndFacts(d, genderOpen = false, placeEdit = null) {
  const topics = d.topics || [];
  const pInfo = d.web.place || null;
  const facts = (d.facts || []).filter((f) => (f.field !== "bio" || f.source !== "owner") && f.field !== "gender" && (!pInfo || f.field !== "location"));
  const wrong = d.web.wrong_facts || [];
  const gInfo = d.web.gender || null;
  const otherTopics = Number(d.web.topics_other_language || 0);
  const tCard = topics.length ? html`<section class="card" id="person-topics-card">
    <div class="card-head"><h2>${t("Temas")}</h2><span class="hint">${t("do que vocês falam")}</span></div>
    ${otherTopics > 0 ? html`<div class="lang-rewrite-bar" data-lang-rewrite="topics">
      <span class="flag warn">${icon("alert")}${tn(otherTopics, "{n} tema em outra língua", "{n} temas em outra língua")}</span>
      <button type="button" class="btn sm" id="rewrite-person-topics">${icon("refresh")}${t("Reescrever")}</button>
    </div>
    <div class="lang-rewrite-status" id="person-topics-status"></div>` : ""}
    <div class="topics">${topics.map((topic) => html`<span class="topic ${topic.verdict === "errado" ? "wrong" : ""}">${topic.label}<span class="share">${pct(topic.share)}</span>${verdict("topic", topic.ref, topic.verdict)}</span>`)}</div>
  </section>` : "";
  const fCard = facts.length || wrong.length || gInfo || pInfo ? html`<section class="card" id="person-facts-card">
    <div class="card-head"><h2>${t("Fatos")}</h2><span class="hint">${facts.length ? tHtml("cada um com a origem · {ok} certo {wrong} errado", { ok: icon("check"), wrong: icon("x") }) : t("cada um com a origem")}</span></div>
    ${facts.length || gInfo || pInfo ? html`<dl class="facts">${placeFactRows(pInfo, placeEdit?.at === "facts" ? placeEdit : null)}${facts.map(factRow)}${genderFactRows(gInfo, genderOpen === "facts")}</dl>` : ""}
    ${wrong.length ? html`<details class="wrong-facts"><summary>${tn(wrong.length, "{n} fato que você marcou como errado não aparece", "{n} fatos que você marcou como errados não aparecem")}</summary>
      <ul class="list-plain">${wrong.map((f) => html`<li><span>${FIELD_LABEL[f.field] || f.field}: ${f.value} <span class="src">${SOURCE_LABEL[f.source] || f.source}</span></span>
        <button class="btn ghost sm" data-unwrong="${f.ref}">${t("não está errado")}</button></li>`)}</ul></details>` : ""}
  </section>` : "";
  if (tCard && fCard) return html`<div class="grid cols-2">${tCard}${fCard}</div>`;
  return html`${tCard}${fCard}`;
}

/** Take back identity decisions just saved (split, join): their pairs get their earlier word back. */
async function undo(pairs, onDone = null) {
  try {
    await api.post("/api/review/undo", { pairs });
    toast(t("Desfeito"));
    if (onDone) onDone();
    else window.dispatchEvent(new Event("reroute"));
  } catch (err) {
    toast(err.message, "bad");
  }
}

/** Whether there is any message with this person to read (calls alone are not). */
function talked(d) {
  return (d.timeline || []).some((row) => Object.entries(row).some(([k, v]) => !["year", "words", "calls"].includes(k) && v > 0));
}

export async function render(el, [routeUid], ctx, opts = {}) {
  const isDrawer = Boolean(opts.drawer);
  let d;
  try {
    d = await api.get(`/api/person/${routeUid}`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      mount(el, empty(t("Pessoa não encontrada."), t("Ela pode ter sido juntada a outra numa reconstrução.")));
      return;
    }
    throw err;
  }
  if (!el.isConnected) return;   // left meanwhile: address and title belong to the next screen
  if (d.available === false) {
    mount(el, empty(t("Dossiê ainda não disponível.")));
    return;
  }
  // An old link (a uid a merge absorbed) opened the person it became: the address follows,
  // and every save goes to the live uid.
  const uid = d.uid || routeUid;
  if (isDrawer) {
    opts.onUid?.(uid);
  } else {
    if (uid !== routeUid) {
      history.replaceState(null, "", `#/p/${uid}`);
      window.dispatchEvent(new Event("rehash"));
    }
    document.title = pageTitle(d.name || t("Pessoa"));
  }
  // Unsaved roles and note survive a re-render (another save, a toggle) until saved.
  let draft = { ...(unsaved.get(uid)?.roles || startingRoles(d)) };
  const extraRoles = new Set();  // roles added via "Outro papel…" stay visible while editing
  let pickerOpen = false;
  let genderOpen = false;  // where the gender choices are open: false, "head" or "facts"
  let placeEdit = null;  // inline place editor state: {at: "head" | "facts", value, suggestions, error, saving}
  let nameEdit = null;  // inline name editor state: {value, error, saving}
  let picking = null;  // the identities marked to split off, while choosing them
  let joining = false;  // looking for the other entry of this same person
  let addingEmail = null;  // inline form state: {value, error, saving}
  const close = ctx?.meta?.circles?.close ?? 20;
  let alive = true;

  const reloadSelf = (liveUid = null) => {
    if (opts.onReload) return opts.onReload(liveUid || uid);
    if (liveUid && !location.hash.endsWith(`/p/${liveUid}`)) location.hash = `#/p/${liveUid}`;
    else window.dispatchEvent(new Event("reroute"));
  };
  const notifyChange = (change) => {
    window.dispatchEvent(new CustomEvent("person-changed", { detail: { uid, ...change } }));
  };

  const chart = yearsChart(d.timeline, {
    peakFrom: d.closeness?.peak_from,
    peakTo: d.closeness?.peak_to,
    curve: d.rhythm?.curve,
  });

  const reachCard = reach(d);
  const askCard = d.is_me ? "" : askBox();
  mount(el, html`<div class="page${isDrawer ? " drawer-page" : ""}">
    ${header(d, isDrawer, genderOpen, placeEdit, nameEdit)}
    ${d.web.partial ? html`<p class="tag-note">${t("Dossiê básico: o módulo do dossiê completo não está disponível agora.")}</p>` : ""}
    <div class="person-reach-grid">
      ${reachCard}
      <div class="stack reach-conv"><div id="recent-wrap"></div>${askCard}</div>
    </div>
    ${story(d, Boolean(ctx?.meta?.demo))}
    ${timeline(d, chart)}
    ${d.web.life ? html`<div id="life-wrap"></div>` : ""}
    <div id="facts-wrap">${topicsAndFacts(d, genderOpen, placeEdit)}</div>
    <div class="person-who-grid">
      <div id="said-wrap">${saidCard(d, draft, extraRoles, pickerOpen)}</div>
      ${actionsCard(d)}
    </div>
    <div id="ident-wrap">${identities(d)}</div>
    <div id="lists-wrap">${listsCard(d)}</div>
    ${groupsAndMutual(d, close)}
    ${socialAndMerge(d)}
  </div>`);
  if (d.web.life) bindLife($("#life-wrap", el), uid, d.web.life);
  const typed = unsaved.get(uid)?.note;
  const noteEl = $("#note", el);
  if (typed !== undefined && noteEl) noteEl.value = typed;

  const cleanups = [];
  const yearsEl = $("#years", el);
  if (chart && yearsEl) cleanups.push(attachYearsTooltip(yearsEl, chart.rows));

  // Load recent conversations across channels (subjects + openings + "abrir no Gmail") quietly.
  api.get(`/api/person/${uid}/preview`, { n: 10 }).then((r) => {
    if (!alive || !el.isConnected) return;
    const wrap = $("#recent-wrap", el);
    const hasAny = Boolean(r?.items?.length || r?.n_groups || d.groups?.length);
    const more = !d.is_me && hasAny
      ? html`<a class="hint msg-all-link" href="#/messages?person=${encodeURIComponent(uid)}">${t("Ver todas as mensagens")}</a>`
      : "";
    if (wrap) mount(wrap, dossierRecentCard(r, { more }));
  }).catch(() => {});

  const refreshSaid = () => {
    const note = $("#note", el)?.value ?? "";  // the card is redrawn: keep what the owner is typing
    mount($("#said-wrap", el), saidCard(d, draft, extraRoles, pickerOpen));
    const nextNote = $("#note", el);
    if (nextNote) nextNote.value = note;
  };
  const refreshIdentities = () => mount($("#ident-wrap", el), identities(d, picking, joining, addingEmail));
  const refreshHeader = () => {
    const oldHead = $("#person-head-card", el);
    if (!oldHead) return;
    const tmp = document.createElement("div");
    mount(tmp, header(d, isDrawer, genderOpen, placeEdit, nameEdit));
    if (tmp.firstElementChild) oldHead.replaceWith(tmp.firstElementChild);
  };
  // Place and gender show (and are corrected) in two places: the top of the profile and Facts.
  const refreshFacts = () => {
    const box = $("#facts-wrap", el);
    if (box) mount(box, topicsAndFacts(d, genderOpen, placeEdit));
    const top = $("#head-said", el);
    if (top) mount(top, headSaid(d, genderOpen, placeEdit));
  };
  const saveName = async (value, undoing = false) => {
    if (nameEdit) {
      nameEdit = { ...nameEdit, saving: true, error: null };
      refreshHeader();
    }
    try {
      const r = await api.post(`/api/person/${uid}/name`, { name: value });
      d.name = r.name || "";
      if (Array.isArray(r.aliases)) d.aliases = r.aliases;
      d.web.name = {
        name: r.name || "",
        name_auto: r.name_auto ?? "",
        source: r.source || null,
        owner_said: r.owner_said ?? null,
      };
      const prevGender = d.web.gender?.gender ?? null;
      if (r.gender !== undefined) d.web.gender = r.gender;
      nameEdit = null;
      if (!isDrawer) document.title = pageTitle(d.name || t("Pessoa"));
      refreshHeader();
      if ((d.web.gender?.gender ?? null) !== prevGender) refreshFacts();
      notifyChange({
        name: d.name,
        ...((d.web.gender?.gender ?? null) !== prevGender ? { gender: d.web.gender?.gender ?? null } : {}),
      });
      if (undoing) {
        toast(t("Desfeito"));
        return;
      }
      const msg = r.owner_said ? t("Nome salvo") : t("Voltou ao nome original");
      toast(msg, "", {
        label: t("Desfazer"),
        run: () => saveName(r.previous ?? null, true).catch((err) => toast(err.message, "bad")),
      });
    } catch (err) {
      if (nameEdit) {
        nameEdit = { ...nameEdit, saving: false, error: err.message };
        refreshHeader();
        $("#name-edit-input", el)?.focus();
      } else {
        toast(err.message, "bad");
      }
    }
  };
  const savePlace = async (payload, toastText, undoing = false) => {
    if (placeEdit) {
      placeEdit = { ...placeEdit, saving: true, error: null };
      refreshFacts();
    }
    try {
      const r = await api.post(`/api/person/${uid}/place`, payload);
      d.web.place = r.place;
      placeEdit = null;
      refreshHeader();
      refreshFacts();
      notifyChange({ place: r.place?.country || null });
      if (undoing) {
        toast(t("Desfeito"));
        return;
      }
      const msg = toastText
        || (r.place?.label ? t("Lugar salvo: {place}", { place: r.place.label }) : t("Lugar apagado"));
      toast(msg, "", {
        label: t("Desfazer"),
        run: () => savePlace({ restore: r.previous ?? null }, "", true).catch((err) => toast(err.message, "bad")),
      });
    } catch (err) {
      if (placeEdit) {
        placeEdit = { ...placeEdit, saving: false, error: err.message };
        refreshFacts();
        $("#place-edit-input", el)?.focus();
      } else {
        toast(err.message, "bad");
      }
    }
  };
  let placeSugSeq = 0;
  const fetchPlaceSuggestions = debounce(async (q) => {
    const mine = ++placeSugSeq;
    if (!placeEdit) return;
    if ((q || "").trim().length < 2) {
      placeEdit.suggestions = [];
      return;
    }
    try {
      const res = await api.get("/api/places/suggest", { q: q.trim() });
      if (!alive || mine !== placeSugSeq || !placeEdit) return;
      placeEdit.suggestions = res.items || [];
      const curInput = $("#place-edit-input", el);
      const start = curInput?.selectionStart;
      const end = curInput?.selectionEnd;
      refreshFacts();
      const nextInput = $("#place-edit-input", el);
      if (nextInput) {
        nextInput.focus({ preventScroll: true });
        try { if (start != null) nextInput.setSelectionRange(start, end); } catch { /* ignore */ }
      }
    } catch { /* ignore */ }
  }, 160);
  const saveGender = async (value, previous = null, undoing = false) => {
    const r = await api.post(`/api/person/${uid}/gender`, { gender: value });
    d.web.gender = r.gender;
    genderOpen = false;
    refreshFacts();
    notifyChange({ gender: r.gender?.gender || null });
    if (undoing) {
      toast(t("Desfeito"));
      return;
    }
    const msg = value === "f" ? t("Gênero salvo: mulher")
      : value === "m" ? t("Gênero salvo: homem")
      : value === "none" ? t("Gênero limpo")
      : t("Gênero voltou à estimativa automática");
    toast(msg, "", {
      label: t("Desfazer"),
      run: () => saveGender(r.previous ?? previous, null, true).catch((err) => toast(err.message, "bad")),
    });
  };
  const keepRoles = () => {
    if (sorted(draft) === sorted(startingRoles(d))) forget(uid, "roles");
    else pending(uid).roles = { ...draft };
  };
  let searchSeq = 0;
  const search = debounce(async (q) => {
    const mine = ++searchSeq;
    const resEl = $("#join-results", el);
    if (!q.trim()) { if (resEl) mount(resEl, ""); return; }
    try {
      const found = await api.get("/api/people", { q, size: 8 });
      const uids = found.rows.map((r) => r.uid).filter((u) => u !== uid);
      const minis = uids.length ? (await api.get("/api/people/mini", { uids: uids.join(",") })).people : [];
      const by = Object.fromEntries(minis.map((m) => [m.uid, m]));
      const target = $("#join-results", el);
      if (alive && mine === searchSeq && target) mount(target, joinResults(found.rows.map((r) => ({ ...r, mini: by[r.uid] })), uid));
    } catch (err) {
      toast(err.message, "bad");
    }
  }, 220);

  // The owner's lists: a chip puts this person in or takes them out at once, with "Desfazer".
  let addingList = false;
  const drawLists = () => mount($("#lists-wrap", el), listsCard(d, addingList));
  const putInList = async (listId, member, name) => {
    const r = await api.post(`/api/lists/${listId}/member`, { uid, member });
    const l = (d.web.lists || []).find((x) => x.id === listId);
    if (l) l.member = r.in_list ?? member;
    drawLists();
    toast(member ? t("Na lista “{name}”.", { name }) : t("Fora da lista “{name}”.", { name }), "", {
      label: t("Desfazer"),
      run: async () => {
        try {
          const back = await api.post(`/api/lists/${listId}/member`, { uid, member: r.before });
          if (l) l.member = back.in_list ?? r.before;
          drawLists();
        } catch (err) { toast(err.message, "bad"); }
      },
    });
  };
  el.addEventListener("click", async (e) => {
    const chip = e.target.closest("[data-list-toggle]");
    if (chip) {
      const l = (d.web.lists || []).find((x) => String(x.id) === chip.dataset.listToggle);
      if (!l) return;
      try { await putInList(l.id, !l.member, l.name); } catch (err) { toast(err.message, "bad"); }
      return;
    }
    if (e.target.closest("#list-new-open")) { addingList = true; drawLists(); $("#list-new-form input", el)?.focus(); return; }
    if (e.target.closest("#list-new-cancel")) { addingList = false; drawLists(); }
  });
  el.addEventListener("submit", async (e) => {
    if (e.target.id !== "list-new-form") return;
    e.preventDefault();
    try {
      const made = await api.post("/api/lists", { name: e.target.elements.name.value });
      d.web.lists = [...(d.web.lists || []), { id: made.id, name: made.name, member: null }];
      addingList = false;
      await putInList(made.id, true, made.name);
    } catch (err) { toast(err.message, "bad"); }
  });
  el.addEventListener("submit", (e) => {
    if (e.target.id !== "ask-person-form") return;
    e.preventDefault();
    const q = ($("#ask-person-q", el)?.value || "").trim();
    if (q.length < 3) return toast(t("Escreva a pergunta"), "bad");
    location.hash = `#/ask?${new URLSearchParams({ uid, q, go: "1" })}`;
  });
  el.addEventListener("submit", async (e) => {
    if (e.target.id === "name-edit-form") {
      e.preventDefault();
      if (!nameEdit || nameEdit.saving) return;
      const val = $("#name-edit-input", el)?.value ?? nameEdit.value ?? "";
      nameEdit.value = val;
      await saveName(val);
      return;
    }
    if (e.target.id === "place-edit-form") {
      e.preventDefault();
      if (!placeEdit || placeEdit.saving) return;
      const val = ($("#place-edit-input", el)?.value ?? placeEdit.value ?? "").trim();
      placeEdit.value = val;
      await savePlace({ place: val });
      return;
    }
    if (e.target.id !== "add-email-form" || !addingEmail || addingEmail.saving) return;
    e.preventDefault();
    const value = ($("#add-email-input", el)?.value ?? addingEmail.value ?? "").trim();
    addingEmail = { value, error: null, saving: true };
    refreshIdentities();
    try {
      await api.post(`/api/person/${uid}/add-email`, { email: value });
      addingEmail = null;
      toast(t("E-mail adicionado"));
      notifyChange({ email_changed: true });
      reloadSelf();
    } catch (err) {
      addingEmail = {
        value,
        saving: false,
        error: { message: err.message, code: err.code || "", other: err.data?.other || null },
      };
      refreshIdentities();
      $("#add-email-input", el)?.focus();
    }
  });
  el.addEventListener("keydown", (e) => {
    // (Escape closes the open editor only: in the side panel it must not close the panel too.)
    if (e.key === "Escape" && nameEdit) {
      e.preventDefault();
      e.stopPropagation();
      nameEdit = null;
      refreshHeader();
      $("#name-edit-open", el)?.focus();
      return;
    }
    if (e.key === "Escape" && placeEdit) {
      e.preventDefault();
      e.stopPropagation();
      const at = placeEdit.at;
      placeEdit = null;
      refreshFacts();
      $(`[data-place-toggle="${at}"]`, el)?.focus();
      return;
    }
    if (e.key === "Escape" && genderOpen) {
      e.preventDefault();
      e.stopPropagation();
      const at = genderOpen;
      genderOpen = false;
      refreshFacts();
      $(`[data-gender-toggle="${at}"]`, el)?.focus();
      return;
    }
    if (e.key === "Escape" && addingEmail && e.target.closest("#add-email-form")) {
      e.preventDefault();
      addingEmail = null;
      refreshIdentities();
      $("#add-email-open", el)?.focus();
    }
  });
  el.addEventListener("input", (e) => {
    if (e.target.id === "name-edit-input" && nameEdit) {
      nameEdit.value = e.target.value;
      nameEdit.error = null;
      return;
    }
    if (e.target.id === "place-edit-input" && placeEdit) {
      placeEdit.value = e.target.value;
      placeEdit.error = null;
      fetchPlaceSuggestions(e.target.value);
      return;
    }
    if (e.target.id === "join-q") return search(e.target.value);
    if (e.target.id === "add-email-input" && addingEmail) {
      addingEmail.value = e.target.value;
      if (addingEmail.error) {
        addingEmail.error = null;
        $(".add-email-error", el)?.remove();
      }
      return;
    }
    if (e.target.id !== "note") return;
    const saved = d.web.owner_said?.note || "";
    if (e.target.value === saved) forget(uid, "note");
    else pending(uid).note = e.target.value;
  });
  // The owner on how a person in common relates to this one: saved at once, the row redrawn in place.
  // One click saves the owner's word on a person in common; "Desfazer" puts back what was there.
  const setRelation = async (other, relation, previous, undoing = false) => {
    const r = await api.post("/api/relations", { a: uid, b: other, relation });
    const m = (d.mutual || []).find((x) => x.uid === other);
    if (m) {
      m.relation = r.relation;
      const row = el.querySelector(`li[data-mutual="${other}"]`);
      if (row) {
        const tmp = document.createElement("ul");
        mount(tmp, mutualRow(m, close, d.web.relations));
        row.replaceWith(tmp.firstElementChild);
      }
    }
    if (undoing) return toast(t("Desfeito"));
    toast(relation === null ? t("Resposta retirada") : relation === "nenhuma" ? t("Gravado: nenhuma relação entre os dois")
      : t("Gravado: {label}", { label: r.relation?.label || relation }), "",
    { label: t("Desfazer"), run: () => setRelation(other, previous, null, true).catch((err) => toast(err.message, "bad")) });
  };
  // His own kinship to this person (the "eu:" picker): saved with the roles that follow, then redrawn.
  const setKin = async (kind, previous, undoing = false) => {
    const r = await api.post(`/api/person/${uid}/parentesco`, { kind });
    if (undoing) toast(t("Desfeito"));
    else {
      toast(kind === null ? t("Parentesco retirado") : t("Gravado: {label}", { label: r.kin?.label || kind }), "",
        { label: t("Desfazer"), run: () => setKin(previous, null, true).catch((err) => toast(err.message, "bad")) });
    }
    notifyChange({ roles: r.roles, kind: "pessoa" });
    reloadSelf();
  };
  const ownerWord = (other) => {
    if (other.startsWith("eu:")) {
      const k = d.web.relations?.kin;
      return k?.band === "dono" ? k.relation : null;
    }
    const r = (d.mutual || []).find((x) => x.uid === other)?.relation;
    return r?.band === "dono" ? r.relation : null;
  };

  el.addEventListener("change", (e) => {
    const box = e.target.closest("input.pick");
    if (!box) return;
    const key = `${box.dataset.kind}\u0000${box.dataset.value}`;
    if (box.checked) picking.add(key); else picking.delete(key);
    refreshIdentities();
  });

  el.addEventListener("click", async (e) => {
    if (isDrawer && opts.onOpenUid && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey) {
      const link = e.target.closest('a[href^="#/p/"]');
      if (link && link.getAttribute("target") !== "_blank") {
        const m = link.getAttribute("href").match(/^#\/p\/([\w-]+)$/);
        if (m) { e.preventDefault(); opts.onOpenUid(m[1]); return; }
      }
    }
    const copy = e.target.closest("[data-copy]");
    if (copy) return copyText(copy.dataset.copy);
    if (e.target.closest("#name-edit-open")) {
      nameEdit = { value: d.name || "", error: null, saving: false };
      refreshHeader();
      const inp = $("#name-edit-input", el);
      if (inp) {
        inp.focus();
        try { inp.select(); } catch { /* ignore */ }
      }
      return;
    }
    if (e.target.closest("#name-edit-cancel")) {
      nameEdit = null;
      refreshHeader();
      $("#name-edit-open", el)?.focus();
      return;
    }
    const resetNameBtn = e.target.closest("#name-reset-orig");
    if (resetNameBtn) {
      resetNameBtn.disabled = true;
      try { await saveName(null); } finally { resetNameBtn.disabled = false; }
      return;
    }
    const placeToggle = e.target.closest("[data-place-toggle]");
    if (placeToggle) {
      const at = placeToggle.dataset.placeToggle === "head" ? "head" : "facts";
      if (placeEdit?.at === at) {
        placeEdit = null;
        refreshFacts();
      } else {
        const p = d.web.place || {};
        placeEdit = { at, value: placeEdit?.value ?? p.owner_said?.text ?? p.label ?? "", suggestions: [], error: null, saving: false };
        refreshFacts();
        $("#place-edit-input", el)?.focus();
      }
      return;
    }
    const pickPlace = e.target.closest("[data-place-pick]");
    if (pickPlace && placeEdit && !placeEdit.saving) {
      const chosen = pickPlace.dataset.placePick;
      placeEdit.value = chosen;
      await savePlace({ place: chosen });
      return;
    }
    if (e.target.closest("[data-place-clear]")) {
      await savePlace({ clear: true }, t("Lugar apagado"));
      return;
    }
    if (e.target.closest("[data-place-auto]")) {
      await savePlace({ place: null }, t("Lugar voltou à estimativa automática"));
      return;
    }
    const genderToggle = e.target.closest("[data-gender-toggle]");
    if (genderToggle) {
      const at = genderToggle.dataset.genderToggle === "head" ? "head" : "facts";
      genderOpen = genderOpen === at ? false : at;
      refreshFacts();
      return;
    }
    const gBtn = e.target.closest("[data-set-gender]");
    if (gBtn) {
      const rawVal = gBtn.dataset.setGender;
      const val = rawVal === "" ? null : rawVal;
      gBtn.disabled = true;
      try { await saveGender(val); } catch (err) { toast(err.message, "bad"); } finally { gBtn.disabled = false; }
      return;
    }
    const seg = e.target.closest(".seg button");
    if (seg) {
      const role = seg.parentElement.dataset.role;
      if (seg.dataset.v) draft[role] = seg.dataset.v; else delete draft[role];
      keepRoles();
      return refreshSaid();
    }
    if (e.target.closest("#other-role-toggle")) {
      pickerOpen = !pickerOpen;
      return refreshSaid();
    }
    const addRole = e.target.closest("[data-add-role]");
    if (addRole) {
      const role = addRole.dataset.addRole;
      if (ROLES.includes(role)) {
        draft[role] = "atual";
        extraRoles.add(role);
        pickerOpen = false;
        keepRoles();
        refreshSaid();
      }
      return;
    }
    if (e.target.closest("#add-email-open")) {
      addingEmail = { value: "", error: null, saving: false };
      picking = null;
      joining = false;
      refreshIdentities();
      return $("#add-email-input", el)?.focus();
    }
    if (e.target.closest("#add-email-cancel")) {
      addingEmail = null;
      refreshIdentities();
      return $("#add-email-open", el)?.focus();
    }
    if (e.target.closest("#split-open, [data-split-open]")) {
      picking = new Set();
      joining = false;
      addingEmail = null;
      refreshIdentities();
      return $("#ident-wrap", el)?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    if (e.target.closest("#split-cancel")) {
      picking = null;
      return refreshIdentities();
    }
    if (e.target.closest("#join-open")) {
      joining = true;
      picking = null;
      addingEmail = null;
      refreshIdentities();
      return $("#join-q", el)?.focus();
    }
    if (e.target.closest("#join-cancel")) {
      joining = false;
      return refreshIdentities();
    }
    try {
      const picked = relPickerClick(e, ownerWord);
      if (picked) {
        if (picked.toggled) return;
        picked.button.disabled = true;
        try {
          if (picked.key.startsWith("eu:")) await setKin(picked.relation, picked.previous);
          else await setRelation(picked.key, picked.relation, picked.previous);
        } finally { picked.button.disabled = false; }
        return;
      }
      const deduceButton = e.target.closest("#deduce");
      if (deduceButton) {
        deduceButton.disabled = true;
        const r = await api.post("/api/relations/deduce", {}).finally(() => { deduceButton.disabled = false; });
        toast(r.found
          ? tn(r.found, "{n} parentesco deduzido: aparece como “provável”; um clique confirma", "{n} parentescos deduzidos: aparecem como “provável”; um clique confirma")
          : t("Nada novo a deduzir dos parentescos que você marcou"));
        return reloadSelf();
      }
      const fb = e.target.closest(".fb button[data-verdict]");
      if (fb) {
        const box = fb.parentElement;
        const value = fb.classList.contains("on") ? null : fb.dataset.verdict;
        await api.post(`/api/person/${uid}/feedback`, { area: box.dataset.area, ref: box.dataset.ref, verdict: value });
        toast(value === "errado" ? (box.dataset.area === "fact" ? t("Marcado como errado: o fato sai do dossiê") : t("Marcado como errado"))
          : value === "ok" ? t("Marcado como certo") : t("Marca retirada"));
        if (box.dataset.area === "fact" && value === "errado") return reloadSelf();
        box.querySelectorAll("button").forEach((b) => {
          const on = b.dataset.verdict === value;
          b.classList.toggle("on", on);
          b.setAttribute("aria-pressed", String(on));
        });
        box.closest(".topic")?.classList.toggle("wrong", value === "errado");
        return;
      }
      const unwrong = e.target.closest("[data-unwrong]");
      if (unwrong) {
        await api.post(`/api/person/${uid}/feedback`, { area: "fact", ref: unwrong.dataset.unwrong, verdict: null });
        toast(t("O fato volta ao dossiê"));
        return reloadSelf();
      }
      if (e.target.closest("[data-confirm-joins]")) {
        const r = await api.post(`/api/person/${uid}/confirm-joins`, {});
        toast(renderMsg(r.message) || t("Confirmado"));
        return reloadSelf();
      }
      const ev = e.target.closest("[data-email-verdict]");
      if (ev) {
        const verdict = ev.dataset.emailVerdict || null;
        await api.post(`/api/person/${uid}/email`, { email: ev.dataset.email, verdict });
        toast(verdict === "ok" ? t("Confirmado: é o e-mail dela e funciona") : verdict === "morto" ? t("Marcado: não funciona mais")
          : t("Desfeito: as evidências voltaram a decidir"));
        notifyChange({ email_changed: true });
        return reloadSelf();
      }
      const rem = e.target.closest("[data-remove-email]");
      if (rem) {
        const address = rem.dataset.removeEmail;
        rem.disabled = true;
        try {
          await api.post(`/api/person/${uid}/remove-email`, { email: address });
        } finally { rem.disabled = false; }
        toast(t("E-mail removido"), "", {
          label: t("Desfazer"),
          run: async () => {
            try {
              await api.post(`/api/person/${uid}/add-email`, { email: address });
              toast(t("Desfeito"));
              notifyChange({ email_changed: true });
              reloadSelf();
            } catch (err) {
              toast(err.message, "bad");
            }
          },
        });
        notifyChange({ email_changed: true });
        return reloadSelf();
      }
      if (e.target.closest("#this-is-me")) {
        if (!confirm(t("Estes e-mails, telefones e contas são seus? Eles passam a ser você, e esta ficha deixa de existir."))) return;
        const r = await api.post(`/api/person/${uid}/this-is-me`, {});
        return applyAfterUndo({ message: r.message }, [uid], r.emails ? { identify: true } : {}, isDrawer ? reloadSelf : null);
      }
      const apply = e.target.closest("#apply-now");
      if (apply) {
        apply.disabled = true;
        try { await applyNow([uid], {}, isDrawer ? reloadSelf : null); } finally { apply.disabled = false; }
        return;
      }
      const rewriteStoryBtn = e.target.closest("#rewrite-story");
      if (rewriteStoryBtn) {
        await runLangRewrite({
          button: rewriteStoryBtn,
          box: $("#story-status", el),
          path: `/api/person/${uid}/story`,
          runningText: t("Reescrevendo a história…"),
          failedResult: (res) => !res.stories || res.other_language,
          doneToast: t("História reescrita"),
          onDone: (res) => reloadSelf(res.uid || uid),
        });
        return;
      }
      const rewriteTopicsBtn = e.target.closest("#rewrite-person-topics");
      if (rewriteTopicsBtn) {
        await runLangRewrite({
          button: rewriteTopicsBtn,
          box: $("#person-topics-status", el),
          path: "/api/topics/rewrite",
          failedResult: (res) => res.failed > 0 && res.other_language > 0,
          doneToast: t("Temas reescritos"),
          onDone: () => reloadSelf(),
        });
        return;
      }
      const writeBtn = e.target.closest("#write-story");
      if (writeBtn) {
        writeBtn.disabled = true;
        const statusEl = $("#story-status", el);
        const showStatus = (msg, cls = "") => {
          if (!alive || !el.isConnected || !statusEl) return;
          mount(statusEl, html`<div class="jobbar ${cls}">${cls ? icon(cls === "bad" ? "alert" : "check") : html`<span class="spin" aria-hidden="true"></span>`}<span class="jobbar-text">${msg}</span></div>`);
        };
        showStatus(t("Iniciando…"));
        let r;
        try {
          r = await api.post("/api/people/rebuild", { uid });
        } catch (err) {
          showStatus(err.message || t("Não foi possível iniciar agora."), "bad");
          toast(err.message, "bad");
          writeBtn.disabled = false;
          return;
        }
        const steps = [
          N_("Reconstruindo os dados…"),
          N_("Atualizando laços e círculos…"),
          N_("Revisando os papéis…"),
          N_("Escrevendo a história…"),
          N_("Pronto"),
        ];
        const job = await waitJob(r.job, (j) => {
          if (!alive || !el.isConnected) return false;
          const at = Math.min(j.done || 0, steps.length - 1);
          if (j.status === "running") showStatus(t(steps[at]));
        }, 500).catch((err) => ({ status: "error", error: err.message }));
        if (!alive || !el.isConnected) return;
        if (!job || job.status !== "done") {
          const msg = job?.error
            ? t("Não deu para escrever a história agora ({error}).", { error: job.error })
            : t("Não deu para escrever a história agora.");
          showStatus(msg, "bad");
          toast(msg, "bad");
          writeBtn.disabled = false;
          return;
        }
        const live = job.result?.uids?.[0] || uid;
        // The rebuild went through, but the story is there only if the local model answered.
        if (!job.result?.stories) {
          const msg = t("A história não foi escrita: o modelo local não respondeu. Veja se ele está ligado e tente de novo.");
          toast(msg, "bad");
          if (live !== uid) return reloadSelf(live);   // the person changed uid: the new page keeps the button
          showStatus(msg, "bad");
          writeBtn.disabled = false;
          return;
        }
        toast(t("História escrita"));
        return reloadSelf(live);
      }
      const prev = e.target.closest("[data-preview]");
      if (prev) {
        const box = el.querySelector(`#preview-${CSS.escape(prev.dataset.preview)}`);
        if (!box) return;
        if (!box.hidden) { box.hidden = true; return; }
        box.hidden = false;
        box.textContent = t("carregando…");
        try {
          const r = await api.get(`/api/person/${prev.dataset.preview}/preview`);
          mount(box, messagesPreview(r));
        } catch (err) { box.textContent = err.message; }
        return;
      }
      const join = e.target.closest("[data-join]");
      if (join) {
        join.disabled = true;
        const r = await api.post(`/api/person/${uid}/join`, { other: join.dataset.join })
          .finally(() => { join.disabled = false; });
        joining = false;
        addingEmail = null;
        const other = join.dataset.join;
        return applyAfterUndo(r, [uid, other], {}, isDrawer ? reloadSelf : null);
      }
      if (e.target.closest("#save-roles")) {
        // Exactly these roles: whatever is left at "não" stops counting, the model's guesses too.
        const r = await api.post(`/api/person/${uid}/roles`, { roles: draft });
        forget(uid, "roles");
        toast(Object.keys(draft).length ? t("Papéis salvos") : t("Salvo: nenhum destes papéis"));
        notifyChange({ roles: r.roles, owner_said: r.owner_said, not_person: r.not_person });
        return reloadSelf();
      }
      if (e.target.closest("#reset-roles")) {
        const r = await api.post(`/api/person/${uid}/roles`, { reset: true });
        forget(uid, "roles");
        toast(t("O modelo volta a decidir os papéis"));
        notifyChange({ roles: r.roles, owner_said: r.owner_said, not_person: r.not_person });
        return reloadSelf();
      }
      if (e.target.closest("#save-note")) {
        const r = await api.post(`/api/person/${uid}/note`, { note: $("#note", el)?.value ?? "" });
        Object.assign(d.web, r);
        forget(uid, "note");
        return toast(t("Nota salva"));
      }
      if (e.target.closest("#dnc")) {
        const r = await api.post(`/api/person/${uid}/dnc`, { value: !d.web.dnc });
        if (r.available === false) return toast(t("Ainda não disponível"), "bad");
        toast(r.dnc ? t("Não será mais sugerida") : t("Pode ser sugerida de novo"), "", r.undo?.length ? {
          label: t("Desfazer"),
          run: async () => {
            try {
              await api.post("/api/people/batch-undo", { undo: r.undo });
              notifyChange({ dnc: Boolean(r.undo[0]?.value) });
              reloadSelf();
              toast(t("Desfeito"));
            } catch (err) {
              toast(err.message, "bad");
            }
          },
        } : null);
        notifyChange({ dnc: r.dnc });
        return reloadSelf();
      }
      if (e.target.closest("#mark-is-person")) {
        const r = await api.post(`/api/person/${uid}/kind`, { kind: "pessoa" });
        const kept = unsaved.get(uid)?.roles;
        if (kept) delete kept.nao_pessoa;
        toast(t("Gravado: é uma pessoa"));
        notifyChange({ kind: "pessoa", roles: r.roles, not_person: r.not_person });
        return reloadSelf();
      }
      const kindBtn = e.target.closest("[data-kind]");
      if (kindBtn && kindBtn.closest(".owner-actions")) {
        const value = kindBtn.dataset.kind;
        if (value === (d.kind || d.web.kind || "pessoa")) return;
        const r = await api.post(`/api/person/${uid}/kind`, { kind: value });
        const kept = unsaved.get(uid)?.roles;  // an unsaved "não é pessoa" role goes when he says it is a person
        if (kept && value === "pessoa") delete kept.nao_pessoa;
        const kindMsg = {
          pessoa: N_("Gravado: é uma pessoa"),
          organizacao: N_("Gravado: é uma empresa. Saiu das pessoas e das contagens."),
          outro: N_("Gravado: não é pessoa nem empresa. Saiu das pessoas e das contagens."),
        };
        toast(t(kindMsg[value]));
        notifyChange({ kind: value, roles: r.roles, not_person: r.not_person });
        return reloadSelf();
      }
      if (e.target.closest("#split-go") && picking?.size) {
        const chosen = (d.identities || []).filter((i) => picking.has(`${i.kind}\u0000${i.value}`))
          .map((i) => ({ kind: i.kind, value: i.value }));
        const r = await api.post(`/api/person/${uid}/split`, { identities: chosen });
        if (r.available === false) return toast(t("Separar ainda não está disponível"), "bad");
        picking = null;
        return applyAfterUndo({
          ...r,
          message: renderMsg(r.message) || tn(r.n || chosen.length, "{n} identidade separada desta pessoa", "{n} identidades separadas desta pessoa"),
        }, [uid], {}, isDrawer ? reloadSelf : null);
      }
    } catch (err) {
      toast(err.message, "bad");
    }
  });
  return () => { alive = false; cleanups.forEach((f) => f()); if (!isDrawer) document.title = BRAND; };
}
