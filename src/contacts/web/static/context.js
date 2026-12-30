// Shared rich-context component for Review (R6) and Profile (F4).
// Renders work/LinkedIn ("conexão desde…"), company domains, profile links, local card
// photos (never loading external images over the network), shared groups, recent email
// subjects, and recent conversations across channels with "abrir no Gmail" links.
import { CHANNEL_LABEL, html, icon, N_, num, SOURCE_LABEL, t, tn, vocab, voiceSampleLabel } from "./lib.js";
import { avatar } from "./views/people.js";

const GROUP_LABEL = vocab({ list: N_("lista de e-mail") });
const PROFILE_LABEL = vocab({
  linkedin: "LinkedIn", twitter: "Twitter/X", facebook: "Facebook", instagram: "Instagram",
  github: "GitHub", gravatar: "Gravatar", website: N_("Site"),
});

/** Local photo (served from `/api/people/<uid>/photo` or embedded `data:image/...`), else initials. */
export function personAvatar(ctx, name, role = null, size = "") {
  return avatar(name, role, size, ctx);
}

/** Work & LinkedIn details (title, company, "conexão desde…", e-mail domain with company). */
export function workLines(ctx, opts = {}) {
  const lines = [];
  const li = ctx?.linkedin;
  const shown = new Set();
  if (li && (li.title || li.org || li.connected_on)) {
    const what = [li.title, li.org].filter(Boolean).join(" · ");
    const meta = [li.connected_on ? t("conexão no LinkedIn desde {date}", { date: li.connected_on }) : "", li.when && !li.connected_on ? `LinkedIn ${li.when}` : ""].filter(Boolean).join(" · ");
    if (what) shown.add(what.toLowerCase());
    lines.push(html`<div class="line ctx-work">${icon("linkedin")}<span>${what || html`<span class="muted">LinkedIn</span>`}${meta ? html` <span class="muted small">${what ? "· " : ""}${meta}</span>` : ""}</span></div>`);
  }
  for (const w of ctx?.work || []) {
    if (w.origin === "linkedin" && li) continue;
    if (w.origin === "email" && !opts.showDomainsInWork) continue;
    const what = [w.title, w.org].filter(Boolean).join(" · ");
    if (!what || shown.has(what.toLowerCase())) continue;
    shown.add(what.toLowerCase());
    const meta = [SOURCE_LABEL[w.origin] || w.origin, w.when || ""].filter(Boolean).join(" · ");
    lines.push(html`<div class="line ctx-work">${icon("people")}<span>${what}${meta ? html` <span class="muted small">· ${meta}</span>` : ""}</span></div>`);
    if (lines.length >= (opts.maxWork || 3)) break;
  }
  for (const d of (ctx?.domains || []).slice(0, opts.maxDomains || 2)) {
    lines.push(html`<div class="line ctx-domain">${icon("building")}<span><span class="value">${d.domain}</span>${d.company ? html` · <strong>${d.company}</strong>` : ""}${d.when ? html` <span class="muted small">(${d.when})</span>` : ""}</span></div>`);
  }
  return lines;
}

/** Profile links already on the person's cards/identities. */
export function profileLinks(ctx, opts = {}) {
  const list = ctx?.profiles || [];
  if (!list.length) return "";
  const iconOf = (k) => (k === "linkedin" || k === "twitter" || k === "facebook" || k === "instagram" ? k : "external");
  return html`<div class="chips ctx-profiles">${list.slice(0, opts.max || 6).map((p) => html`<a class="chip ctx-prof" href="${p.url}" target="_blank" rel="noreferrer noopener"${opts.noTab ? html` tabindex="-1"` : ""} title="${p.value}">${icon(iconOf(p.kind))}${PROFILE_LABEL[p.kind] || p.kind}</a>`)}</div>`;
}

/** Recent conversations across channels (subjects + snippets, with "abrir no Gmail" for email). */
export function conversationList(r, opts = {}) {
  const max = opts.max || 8;
  const clip = opts.clip || 220;
  const items = (r?.items || []).slice(0, max);
  if (!items.length) return "";
  const tab = opts.noTab ? -1 : null;
  return html`<ul class="msgs ctx-msgs">${items.map((x) => {
    const isVoice = x.kind === "voice";
    const rawText = isVoice ? voiceSampleLabel(x.seconds) : (x.text || "");
    const text = rawText.length > clip ? `${rawText.slice(0, clip - 1)}…` : rawText;
    const showBody = text && text !== x.subject;
    return html`<li class="${x.from_me ? "mine" : ""}">
      <span class="ctx-msg-head muted small"><span>${x.day} · ${CHANNEL_LABEL[x.channel] || x.channel} · ${x.from_me ? t("você") : t("a pessoa")}</span>
        ${x.gmail ? html`<a class="gmail-link" href="${x.gmail}" target="_blank" rel="noreferrer noopener" ${tab != null ? html`tabindex="${tab}"` : ""} title="${t("abrir esta conversa no Gmail (só no seu navegador)")}">${t("abrir no Gmail")} ${icon("external")}</a>` : ""}</span>
      ${x.subject ? html`<span class="ctx-subject">${x.subject}</span>` : ""}
      ${showBody ? html`<span class="ctx-snippet ${isVoice ? "muted italic" : ""}">${text}</span>` : ""}
    </li>`;
  })}</ul>
  ${r.total ? html`<p class="muted small">${r.first
    ? tn(r.total, "{n} mensagem recente, desde {year}.", "{n} mensagens registradas, desde {year}.", { year: r.first.slice(0, 4) })
    : tn(r.total, "{n} mensagem recente.", "{n} mensagens registradas.")}</p>` : ""}`;
}

/** Compact "tudo na cara do gol" block inside a review card (R6): hides empty sections. */
export function reviewGlance(r, opts = {}) {
  const maxGroups = opts.maxGroups || 8;
  const maxMsgs = opts.maxMessages || 5;
  const maxSubjects = opts.maxSubjects || 4;
  const groups = (r?.groups || []).slice(0, maxGroups);
  const moreGroups = Math.max(r?.n_groups ?? 0, groups.length) - groups.length;
  const subjects = (r?.email_subjects || []).slice(0, maxSubjects);
  const msgs = conversationList(r, { max: maxMsgs, clip: 160, noTab: true });
  const parts = [];

  if (subjects.length) {
    parts.push(html`<span class="section-title">${t("últimos e-mails")}</span>
      <ul class="ctx-subjects">${subjects.map((s) => html`<li>
        <span class="t" title="${s.subject}">${s.subject}</span>
        <span class="meta">${(s.day || "").slice(0, 7)}${s.gmail ? html` · <a class="gmail-link" href="${s.gmail}" target="_blank" rel="noreferrer noopener" tabindex="-1" title="${t("abrir no Gmail")}">Gmail</a>` : ""}</span>
      </li>`)}</ul>`);
  }
  if (groups.length) {
    parts.push(html`<span class="section-title">${t("grupos em comum · {n}", { n: num(r.n_groups || groups.length) })}</span>
      <ul class="glance-groups">${groups.map((g) => html`<li>
        <span class="t">${g.title || html`<span class="muted">${t("grupo sem nome")}</span>`}</span>
        <span class="src">${GROUP_LABEL[g.source] || CHANNEL_LABEL[g.source] || g.source}</span>
        <span class="meta">${g.n_members ? tn(g.n_members, "{n} pessoa", "{n} pessoas") : ""}${g.n_members && g.last ? " · " : ""}${g.last ? g.last.slice(0, 4) : ""}</span>
      </li>`)}</ul>
      ${moreGroups > 0 ? html`<p class="muted small">${t("e mais {n}", { n: num(moreGroups) })}</p>` : ""}`);
  }
  if (msgs) {
    parts.push(html`<span class="section-title">${t("últimas mensagens")}</span><div class="preview">${msgs}</div>`);
  }
  if (!parts.length) {
    return html`<p class="muted small">${t("Sem grupos nem conversas registradas.")}</p>`;
  }
  return html`${parts}`;
}

/** Dossier "Conversas recentes" card (F4): subjects and openings across channels with Gmail link. */
export function dossierRecentCard(r, opts = {}) {
  const list = conversationList(r, { max: 10, clip: 240, noTab: false });
  const more = opts.more || "";
  if (!list && !more) return "";
  if (!list) {
    return html`<section class="card ctx-recent-card">
      <div class="card-head"><h2>${t("Conversas")}</h2>${more}</div>
    </section>`;
  }
  return html`<section class="card ctx-recent-card">
    <div class="card-head"><h2>${t("Conversas recentes")}</h2>${more || html`<span class="hint">${t("últimas mensagens de cada canal")}</span>`}</div>
    ${list}
  </section>`;
}
