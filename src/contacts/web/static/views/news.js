// What's new (#/news): people who appeared in the period (first conversation ever vs
// imported contact) and conversations that moved (closest first, with long-silence badges and
// group chats folded on their own quiet line).
//
// `last_seen` never advances on open or reload; it advances only when leaving this screen or
// clicking "Marcar tudo como visto".
import {
  $, api, CHANNEL_LABEL, channelIcon, date, hashQuery, html, icon, link, mount, N_, num, roleChip, setHashQuery, t, tn, toast,
} from "../lib.js";
import { sourceName } from "./home.js";
import { avatar } from "./people.js";
import { talkHref, todayQuery } from "./rewind.js";

const PAGE_LIMIT = 50;
const TODAY_ROWS = 3;   // years on the quiet "on this day" card
const PERIODS = [
  ["visita", N_("Desde a última visita")],
  ["7d", N_("7 dias")],
  ["30d", N_("30 dias")],
  ["90d", N_("90 dias")],
];
const PERIOD_SET = new Set(PERIODS.map(([k]) => k));

function readPeriod() {
  const q = hashQuery();
  const raw = (q.get("period") || "").trim();
  return PERIOD_SET.has(raw) ? raw : "visita";
}

function subtitleText(d) {
  const since = d.since_day ? date(d.since_day) : "–";
  if (d.period === "visita") {
    return d.first_visit
      ? t("Últimos 30 dias (primeira visita) · desde {date}", { date: since })
      : t("Desde a última visita ({date})", { date: since });
  }
  return t("Desde {date}", { date: since });
}

function newPersonRowHtml(p) {
  const name = p.name || p.hint || t("(sem nome)");
  const uidEnc = encodeURIComponent(p.uid);
  const srcList = (p.sources || []).map((s) => sourceName(s)).filter(Boolean);
  const proofBadge = p.proof === "conversa"
    ? html`<span class="chip news-proof news-proof-conv">${t("primeira conversa")}</span>`
    : html`<span class="chip news-proof news-proof-import">${srcList.length
      ? t("importado · {source}", { source: srcList.join(", ") })
      : t("importado agora")}</span>`;

  return html`<div class="news-row" data-news-person="${p.uid}" data-proof="${p.proof}">
    <div class="news-who">
      <a class="news-avatar" href="#/p/${uidEnc}" aria-label="${name}">${avatar(p.name, p.main_role, "", p)}</a>
      <div class="news-body">
        <div class="news-top">
          <a class="news-name" href="#/p/${uidEnc}">${name}</a>
          ${p.roles?.[0] ? roleChip(p.roles[0], { showP: false }) : ""}
          ${proofBadge}
        </div>
        <div class="news-meta">
          ${p.proof === "conversa" && p.channels?.length ? html`<span class="news-channels">${p.channels.map((ch) => channelIcon(ch))}</span>` : ""}
          ${p.proof === "conversa" && p.messages ? html`<span class="news-count num">${tn(p.messages, "{n} mensagem", "{n} mensagens")}</span>` : ""}
          ${p.day ? html`<span class="news-date muted num">${date(p.day)}</span>` : ""}
        </div>
      </div>
    </div>
    <div class="news-actions">
      <a class="btn ghost sm" data-news-msgs href="#/messages?person=${uidEnc}" title="${t("Ver mensagens")}" aria-label="${t("Ver mensagens")}">${icon("messages")}<span class="news-act-label">${t("Mensagens")}</span></a>
      <a class="btn ghost sm" data-news-open href="#/p/${uidEnc}" title="${t("Abrir ficha")}" aria-label="${t("Abrir ficha")}"><span class="news-act-label">${t("Abrir ficha")}</span>${icon("arrowRight", "news-act-arrow")}</a>
    </div>
  </div>`;
}

function convRowHtml(p) {
  const name = p.name || p.hint || t("(sem nome)");
  const uidEnc = encodeURIComponent(p.uid);
  const channels = p.channels || [];
  const multi = channels.length > 1;
  const single = channels.length === 1 ? channels[0] : null;
  const silenceTitle = p.prev_day
    ? t("Última mensagem anterior em {date}", { date: date(p.prev_day) })
    : "";

  return html`<div class="news-row" data-news-conv="${p.uid}">
    <div class="news-who">
      <a class="news-avatar" href="#/p/${uidEnc}" aria-label="${name}">${avatar(p.name, p.main_role, "", p)}</a>
      <div class="news-body">
        <div class="news-top">
          <a class="news-name" href="#/p/${uidEnc}">${name}</a>
          ${p.roles?.[0] ? roleChip(p.roles[0], { showP: false }) : ""}
          ${p.silence_years >= 1 ? html`<span class="chip news-silence" data-silence-years="${p.silence_years}" title="${silenceTitle}">${tn(p.silence_years, "depois de {n} ano", "depois de {n} anos")}</span>` : ""}
        </div>
        <div class="news-meta">
          ${single
            ? html`<span class="news-ch-single" title="${CHANNEL_LABEL[single.channel] || single.channel}">${channelIcon(single.channel)}<span class="news-count num">${tn(p.messages, "{n} mensagem", "{n} mensagens")}</span></span>`
            : html`<span class="news-count num">${tn(p.messages, "{n} mensagem", "{n} mensagens")}</span>${multi ? html`<span class="news-ch-list">${channels.map((c) => html`<span class="news-ch-pill" title="${CHANNEL_LABEL[c.channel] || c.channel}: ${tn(c.messages, "{n} mensagem", "{n} mensagens")}">${channelIcon(c.channel)}<span class="num">${num(c.messages)}</span></span>`)}</span>` : ""}`}
          ${p.last_day ? html`<span class="news-date muted num">${date(p.last_day)}</span>` : ""}
        </div>
      </div>
    </div>
    <div class="news-actions">
      <a class="btn ghost sm" data-news-msgs href="#/messages?person=${uidEnc}" title="${t("Ver mensagens")}" aria-label="${t("Ver mensagens")}">${icon("messages")}<span class="news-act-label">${t("Mensagens")}</span></a>
      <a class="btn ghost sm" data-news-open href="#/p/${uidEnc}" title="${t("Abrir ficha")}" aria-label="${t("Abrir ficha")}"><span class="news-act-label">${t("Abrir ficha")}</span>${icon("arrowRight", "news-act-arrow")}</a>
    </div>
  </div>`;
}

function groupsDisclosureHtml(state, busyMore) {
  if (!state.groupsTotal) return "";
  const rem = state.groupsTotal - state.groupItems.length;
  return html`<details class="news-groups" id="news-groups" ${state.groupsOpen ? "open" : ""}>
    <summary class="news-groups-sum">
      <span class="news-groups-lead">${icon("group")}<span>${tn(state.groupsTotal, "{n} grupo ativo no período", "{n} grupos ativos no período")}</span></span>
      <span class="muted small num">${tn(state.groupsTotalMessages, "{n} mensagem", "{n} mensagens")}</span>
    </summary>
    <div class="news-groups-list">
      ${state.groupItems.map((g) => html`<a class="news-group-row" data-news-group="${g.thread_id}" href="#/messages?groups=only&thread=${encodeURIComponent(g.thread_id)}">
        <span class="news-group-who">${channelIcon(g.channel)}<span class="news-group-title">${g.title || t("(grupo sem título)")}</span></span>
        <span class="news-group-meta muted small num">
          <span>${tn(g.messages, "{n} mensagem", "{n} mensagens")}</span>
          ${g.last_day ? html`<span>·</span><span>${date(g.last_day)}</span>` : ""}
        </span>
      </a>`)}
      ${state.groupsHasMore ? html`<div class="news-more-row">
        <button class="btn ghost sm" type="button" id="news-more-groups" ${busyMore ? "disabled" : ""}>${t("Ver mais ({n})", { n: num(Math.min(PAGE_LIMIT, rem)) })}</button>
      </div>` : ""}
    </div>
  </details>`;
}

/** The quiet card at the end of the page: today's date in the oldest years of the archive, one
 *  person each, and the way into Rewind. Names only: no message text here. */
function todayCardHtml(today) {
  const years = (today?.years || []).filter((g) => g.people?.length);
  if (!years.length) return "";
  return html`<section class="card quiet-card" id="news-today">
    <div class="card-head">
      <div>
        <h2>${t("Neste dia")}</h2>
        <p class="card-sub">${tn(today.total_years, "Você falou com alguém nesta data em {n} ano do seu arquivo.", "Você falou com alguém nesta data em {n} anos do seu arquivo.")}</p>
      </div>
    </div>
    <div class="news-today-list">
      ${years.slice(0, TODAY_ROWS).map((g) => {
        const p = g.people[0];
        return html`<a class="news-today-row" data-news-today="${g.year}" href="${talkHref(p, g.year)}">
          ${avatar(p.name, p.main_role, "", p)}
          <span class="news-today-name">${p.name || p.hint || t("(sem nome)")}</span>
          <span class="news-today-when muted small num">${tn(g.years_ago, "há {n} ano", "há {n} anos")}</span>
        </a>`;
      })}
    </div>
    <a class="news-today-open" href="${link("/rewind")}">${t("Abrir a Retrospectiva")}</a>
  </section>`;
}

function pageHtml(state, busyMore) {
  const d = state.data;
  const isEmpty = !state.peopleTotal && !state.convTotal && !state.groupsTotal;
  const canMarkSeen = !(d.period === "visita" && isEmpty && !d.first_visit);
  const remPeople = state.peopleTotal - state.peopleItems.length;
  const remConv = state.convTotal - state.convItems.length;

  const peopleCard = state.peopleTotal > 0 ? html`<section class="card news-card" id="news-people">
    <div class="card-head">
      <h2>${t("Pessoas novas")}</h2>
      <span class="hint num">${tn(state.peopleTotal, "{n} pessoa", "{n} pessoas")}</span>
    </div>
    <div class="news-list">
      ${state.peopleItems.map(newPersonRowHtml)}
    </div>
    ${state.peopleHasMore ? html`<div class="news-more-row">
      <button class="btn ghost sm" type="button" id="news-more-people" ${busyMore ? "disabled" : ""}>${t("Ver mais ({n})", { n: num(Math.min(PAGE_LIMIT, remPeople)) })}</button>
    </div>` : ""}
  </section>` : "";

  const convCard = (state.convTotal > 0 || state.groupsTotal > 0) ? html`<section class="card news-card" id="news-conversations">
    ${state.convTotal > 0 ? html`<div class="card-head">
      <div>
        <h2>${t("Conversas que andaram")}</h2>
        <p class="card-sub">${t("mais próximas primeiro")}</p>
      </div>
      <span class="hint num">${tn(state.convTotal, "{n} pessoa", "{n} pessoas")}</span>
    </div>
    <div class="news-list">
      ${state.convItems.map(convRowHtml)}
    </div>
    ${state.convHasMore ? html`<div class="news-more-row">
      <button class="btn ghost sm" type="button" id="news-more-conv" ${busyMore ? "disabled" : ""}>${t("Ver mais ({n})", { n: num(Math.min(PAGE_LIMIT, remConv)) })}</button>
    </div>` : ""}` : ""}
    ${groupsDisclosureHtml(state, busyMore)}
  </section>` : "";

  return html`<div class="page news-page">
    <div class="page-head">
      <div>
        <h1>${t("Novidades")}</h1>
        <p class="sub">${subtitleText(d)}</p>
      </div>
      ${canMarkSeen ? html`<div class="actions">
        <button class="btn" type="button" id="news-mark-seen">${icon("check")}${t("Marcar tudo como visto")}</button>
      </div>` : ""}
    </div>

    <div class="seg news-periods" role="tablist" aria-label="${t("Período")}">
      ${PERIODS.map(([code, labelKey]) => {
        const on = d.period === code;
        return html`<button type="button" role="tab" class="${on ? "on" : ""}" data-period="${code}" aria-selected="${on ? "true" : "false"}">${t(labelKey)}</button>`;
      })}
    </div>

    ${isEmpty
      ? html`<p class="news-empty muted" id="news-empty">${t("Nada novo desde {date}.", { date: d.since_day ? date(d.since_day) : "–" })}</p>`
      : html`${peopleCard}${convCard}`}
    ${todayCardHtml(state.today)}
  </div>`;
}

export async function render(el) {
  let alive = true;
  let fetchAc = null;
  let busyMore = false;
  let highWaterNow = null;
  let markedExplicitly = false;

  const state = {
    period: readPeriod(),
    data: null,
    peopleTotal: 0,
    peopleItems: [],
    peopleHasMore: false,
    convTotal: 0,
    convItems: [],
    convHasMore: false,
    groupsTotal: 0,
    groupsTotalMessages: 0,
    groupItems: [],
    groupsHasMore: false,
    groupsOpen: false,
    today: null,   // "on this day" (Rewind), once it arrives
  };

  function draw() {
    if (!alive || !state.data) return;
    const prevGroups = $("#news-groups", el);
    if (prevGroups) state.groupsOpen = prevGroups.open;
    mount(el, pageHtml(state, busyMore));
  }

  async function loadPeriod(period) {
    fetchAc?.abort();
    const ac = new AbortController();
    fetchAc = ac;
    state.period = period;
    const res = await api.get("/api/news", {
      period,
      limit: PAGE_LIMIT,
    }, { signal: ac.signal });
    if (!alive || ac.signal.aborted) return;
    if (res.now) highWaterNow = Math.max(highWaterNow || 0, Number(res.now));
    state.data = res;
    state.peopleTotal = res.new_people.total;
    state.peopleItems = res.new_people.items || [];
    state.peopleHasMore = Boolean(res.new_people.has_more);
    state.convTotal = res.conversations.total;
    state.convItems = res.conversations.items || [];
    state.convHasMore = Boolean(res.conversations.has_more);
    state.groupsTotal = res.groups.total;
    state.groupsTotalMessages = res.groups.total_messages || 0;
    state.groupItems = res.groups.items || [];
    state.groupsHasMore = Boolean(res.groups.has_more);
    draw();
  }

  async function loadMore(which) {
    const shown = state.data;
    if (busyMore || !shown) return;
    busyMore = true;
    draw();
    try {
      const params = { period: state.period, limit: PAGE_LIMIT };
      if (which === "people") params.people_offset = state.peopleItems.length;
      else if (which === "conv") params.conv_offset = state.convItems.length;
      else if (which === "groups") params.groups_offset = state.groupItems.length;
      const res = await api.get("/api/news", params);
      if (!alive || state.data !== shown) return;   // another period is on screen now: not its rows
      if (which === "people") {
        state.peopleItems = [...state.peopleItems, ...(res.new_people.items || [])];
        state.peopleTotal = res.new_people.total;
        state.peopleHasMore = Boolean(res.new_people.has_more);
      } else if (which === "conv") {
        state.convItems = [...state.convItems, ...(res.conversations.items || [])];
        state.convTotal = res.conversations.total;
        state.convHasMore = Boolean(res.conversations.has_more);
      } else if (which === "groups") {
        state.groupsOpen = true;
        state.groupItems = [...state.groupItems, ...(res.groups.items || [])];
        state.groupsTotal = res.groups.total;
        state.groupsTotalMessages = res.groups.total_messages || 0;
        state.groupsHasMore = Boolean(res.groups.has_more);
      }
    } catch (err) {
      if (alive) toast(err.message, "bad");
    } finally {
      busyMore = false;
      draw();
    }
  }

  async function handleMarkSeen() {
    const btn = $("#news-mark-seen", el);
    if (btn) btn.disabled = true;
    try {
      const res = await api.post("/api/news/seen", highWaterNow ? { at: highWaterNow } : {});
      markedExplicitly = true;
      if (!alive) return;
      await loadPeriod(state.period);
      toast(t("Marcado como visto."), "", {
        label: t("Desfazer"),
        run: async () => {
          try {
            await api.post("/api/news/seen", { restore: res.previous_seen ?? null });
            markedExplicitly = false;
            if (alive) await loadPeriod(state.period);
          } catch (err) {
            toast(err.message, "bad");
          }
        },
      });
    } catch (err) {
      if (btn && btn.isConnected) btn.disabled = false;
      toast(err.message, "bad");
    }
  }

  function onHashChange() {
    if (!alive) return;
    const path = (location.hash.slice(1) || "/").split("?")[0];
    if (path !== "/news") return;
    const next = readPeriod();
    if (next !== state.period) {
      loadPeriod(next).catch((err) => {
        if (alive && err.name !== "AbortError") toast(err.message, "bad");
      });
    }
  }

  el.addEventListener("click", (e) => {
    const pBtn = e.target.closest("[data-period]");
    if (pBtn) {
      const code = pBtn.dataset.period;
      if (!PERIOD_SET.has(code) || code === state.period) return;
      setHashQuery("/news", { period: code === "visita" ? "" : code }, false);
      onHashChange();
      return;
    }
    if (e.target.closest("#news-mark-seen")) {
      handleMarkSeen();
      return;
    }
    if (e.target.closest("#news-more-people")) {
      loadMore("people");
      return;
    }
    if (e.target.closest("#news-more-conv")) {
      loadMore("conv");
      return;
    }
    if (e.target.closest("#news-more-groups")) {
      loadMore("groups");
    }
  });

  el.addEventListener("toggle", (e) => {
    if (e.target.id === "news-groups") {
      state.groupsOpen = e.target.open;
    }
  }, true);

  window.addEventListener("hashchange", onHashChange);

  await loadPeriod(state.period);

  // "On this day" comes after the page and never holds it back; without it the page is whole.
  api.get("/api/rewind/today", todayQuery()).then((res) => {
    if (!alive || !res?.years?.length) return;
    state.today = res;
    // Added at the end, in place: nothing already on screen is drawn again.
    if (!$("#news-today", el)) $(".news-page", el)?.insertAdjacentHTML("beforeend", String(todayCardHtml(res)));
  }).catch(() => {});

  return () => {
    alive = false;
    window.removeEventListener("hashchange", onHashChange);
    fetchAc?.abort();
    const nextPath = (location.hash.slice(1) || "/").split("?")[0];
    if (nextPath !== "/news" && highWaterNow && !markedExplicitly) {
      api.post("/api/news/seen", { at: highWaterNow }).catch(() => {});
    }
  };
}
