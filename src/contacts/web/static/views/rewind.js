// Rewind (#/rewind): the owner's life told in people. The cover shows every year as a bar,
// today's date in earlier years, who usually writes around this date and who marked each era.
// One year (#/rewind?year=YYYY) shows its numbers, its people, who arrived, who came back, who
// was missed and the year day by day. #/rewind?day=YYYY-MM-DD is the cover for another date.
//
// A reading screen: nothing here writes, and no button is the main one. The page stays mounted
// while the address changes: only the head, the strip's selection and the body are drawn again.
import {
  attachEraLanes, attachLifeStrip, attachYearGrid, CHANNEL_ORDER, eraLane, lifeStrip, yearGrid,
} from "../charts.js";
import {
  $, $$, api, bar, CHANNEL_LABEL, channelIcon, date, dayMonth, empty, hashQuery, html, icon, link, mount, num, roleChip, t,
  tn, toast,
} from "../lib.js";
import { avatar } from "./people.js";

const TODAY_GROUPS = 6;   // year groups of "on this day" shown before "show more"

const two = (v) => String(v).padStart(2, "0");
const isoDay = (y, m, d) => `${y}-${two(m)}-${two(d)}`;

/** What "on this day" asks the server: the date on this device's calendar (or the one given)
 *  and the device's offset from UTC, in minutes east. The server never guesses either. */
export function todayQuery(day = null) {
  const now = new Date();
  return { day: day || isoDay(now.getFullYear(), now.getMonth() + 1, now.getDate()), tz: -now.getTimezoneOffset() };
}

/** A real calendar day written as YYYY-MM-DD. */
function validDay(text) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text);
  if (!m) return false;
  const made = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
  return made.getUTCMonth() === Number(m[2]) - 1 && made.getUTCDate() === Number(m[3]);
}

/** What the address asks for: one year, or the cover (for a given day, else today). */
function readAddress() {
  const q = hashQuery();
  const year = (q.get("year") || "").trim();
  const day = (q.get("day") || "").trim();
  return { year: /^\d{4}$/.test(year) ? Number(year) : null, day: validDay(day) ? day : null };
}

const onRewind = () => (location.hash.slice(1) || "/").split("?")[0] === "/rewind";
/** The address of what a view shows. */
const addressOf = (view) => link("/rewind", view.year != null ? { year: view.year } : view.day ? { day: view.day } : {});
/** The name of a page in its history entry: a year, or the cover of a day. */
const placeOf = (view, data) => (view.year != null ? `year:${view.year}` : `day:${data?.day || ""}`);

const nameOf = (p) => p.name || p.hint || t("(sem nome)");
const profileHref = (p) => `#/p/${encodeURIComponent(p.uid)}`;

/** Where Messages opens for a row: the conversation at that moment, else that person's year. */
export function talkHref(p, year) {
  return p.thread
    ? link("/messages", { person: p.uid, thread: p.thread, at: p.at })
    : link("/messages", { person: p.uid, from: year, to: year });
}

// ---------------------------------------------------------------- rows

const talkAction = (href) => html`<a class="btn ghost sm" data-rewind-talk href="${href}" title="${t("Abrir a conversa")}" aria-label="${t("Abrir a conversa")}">${icon("messages")}<span class="news-act-label">${t("Abrir a conversa")}</span></a>`;
const profileAction = (p) => html`<a class="btn ghost sm" data-rewind-profile href="${profileHref(p)}" title="${t("Abrir ficha")}" aria-label="${t("Abrir ficha")}"><span class="news-act-label">${t("Abrir ficha")}</span>${icon("arrowRight", "news-act-arrow")}</a>`;

/** One person, in the row layout of What's new: `lead` before the avatar, `chips` beside the
 *  name, `meta` under it, then the line of words (filled later, as text) and the actions. */
function personRow(p, { lead = "", chips = "", meta = "", words = null, actions = "" } = {}) {
  const name = nameOf(p);
  return html`<div class="news-row rewind-row" data-uid="${p.uid}">
    <div class="news-who">
      ${lead}
      <a class="news-avatar" href="${profileHref(p)}" tabindex="-1" aria-hidden="true">${avatar(p.name, p.main_role, "", p)}</a>
      <div class="news-body">
        <div class="news-top">
          <a class="news-name" href="${profileHref(p)}">${name}</a>
          ${p.roles?.[0] ? roleChip(p.roles[0], { showP: false }) : ""}
          ${chips}
        </div>
        ${meta ? html`<div class="news-meta">${meta}</div>` : ""}
        ${words != null ? html`<span class="rewind-words" data-w="${words}"></span>` : ""}
      </div>
    </div>
    ${actions ? html`<div class="news-actions">${actions}</div>` : ""}
  </div>`;
}

/** Under a list shorter than its count: how many people it leaves out. Nobody is named. */
const moreLine = (total, rows) => (total > rows.length
  ? html`<p class="rewind-more muted small" data-rewind-more>${tn(total - rows.length, "e mais {n} pessoa", "e mais {n} pessoas")}</p>` : "");

const cardHead = (title, sub, hint = "") => html`<div class="card-head">
  <div><h2>${title}</h2>${sub ? html`<p class="card-sub">${sub}</p>` : ""}</div>
  ${hint ? html`<span class="hint num">${hint}</span>` : ""}
</div>`;

// ---------------------------------------------------------------- the cover

/** `words` collects each row's line of message text; the page writes them with textContent. */
function todayHtml(today, words, showAll) {
  const groups = today.years || [];
  const counted = tn(today.total_years, "Você falou com alguém nesta data em {n} ano do seu arquivo.", "Você falou com alguém nesta data em {n} anos do seu arquivo.");
  if (!groups.length) {
    // Nothing to list: the date is still said, with one quiet sentence. People who count but
    // are not named leave their years in the sentence above, and no row.
    return html`<section class="card" id="rewind-today">
      ${cardHead(t("Neste dia, {date}", { date: dayMonth(today.day) }), today.total_years > 0 ? counted : "")}
      ${today.total_years > 0 ? "" : html`<p class="rewind-none muted">${t("Nenhuma conversa nesta data em anos anteriores.")}</p>`}
    </section>`;
  }
  const later = showAll ? 0 : Math.max(0, groups.length - TODAY_GROUPS);
  const keep = (text) => words.push(text) - 1;   // the place of a row's words in the list
  return html`<section class="card" id="rewind-today">
    ${cardHead(t("Neste dia, {date}", { date: dayMonth(today.day) }), counted)}
    <div class="rewind-years">
      ${groups.map((g, i) => html`<div class="rewind-year" data-year="${g.year}" ${later && i >= TODAY_GROUPS ? "hidden" : ""}>
        <div class="rewind-year-head">
          <a href="${link("/rewind", { year: g.year })}"><strong class="num">${g.year}</strong></a>
          <span class="muted small">${tn(g.years_ago, "há {n} ano", "há {n} anos")}</span>
        </div>
        <div class="rewind-year-rows">
          <div class="news-list">
            ${(g.people || []).map((p) => personRow(p, {
              chips: p.first ? html`<span class="chip news-proof news-proof-conv">${t("primeira conversa")}</span>` : "",
              meta: html`<span class="news-ch-single" title="${CHANNEL_LABEL[p.channel] || p.channel}">${channelIcon(p.channel)}<span class="news-count num">${tn(p.messages, "{n} mensagem", "{n} mensagens")}</span></span>`,
              words: p.words?.text ? keep(p.words.mine ? t("Você: {text}", { text: p.words.text }) : p.words.text) : null,
              actions: talkAction(talkHref(p, g.year)),
            }))}
          </div>
          ${g.more > 0 ? html`<p class="rewind-more muted small">${tn(g.more, "e mais {n} pessoa", "e mais {n} pessoas")}</p>` : ""}
        </div>
      </div>`)}
    </div>
    ${later ? html`<div class="news-more-row" id="rewind-more-row">
      <button class="btn ghost" type="button" id="rewind-more-years">${tn(later, "Mostrar mais {n} ano", "Mostrar mais {n} anos")}</button>
    </div>` : ""}
  </section>`;
}

function traditionsHtml(today) {
  const rows = today.traditions || [];
  if (!rows.length) return "";
  const year = Number(String(today.day).slice(0, 4));
  return html`<section class="card" id="rewind-traditions">
    ${cardHead(t("Nesta época do ano"), t("Pessoas que costumam escrever para você por volta desta data."))}
    <div class="news-list">
      ${rows.map((p) => personRow(p, {
        chips: p.this_year
          ? html`<span class="chip rewind-kept" data-this-year="1">${icon("check")}${t("já se falaram este ano")}</span>`
          : html`<span class="chip rewind-due" data-this-year="0">${t("este ano, ainda não")}</span>`,
        meta: html`<span class="num">${tn(p.seasons, "em {n} ano diferente, desde {year}", "em {n} anos diferentes, desde {year}", { year: p.first_year })}</span>`,
        actions: html`${talkAction(talkHref(p, p.last_year || year))}${profileAction(p)}`,
      }))}
    </div>
  </section>`;
}

function erasHtml(life) {
  const lanes = life.eras?.lanes || [];
  if (!lanes.length) return "";
  const from = life.span.first, to = life.span.last;
  return html`<section class="card" id="rewind-eras">
    ${cardHead(t("Quem marcou cada época"), t("As pessoas mais presentes de cada fase da sua vida, da mais antiga à mais recente."))}
    <div class="era-lanes">
      <div class="era-lane era-axis-row" aria-hidden="true">
        <span></span>
        <div class="era-axis num"><span>${from}</span><i></i><span>${to}</span></div>
      </div>
      ${lanes.map((lane) => html`<div class="era-lane" data-uid="${lane.uid}">
        <div class="era-who">
          <a class="news-avatar" href="${profileHref(lane)}" tabindex="-1" aria-hidden="true">${avatar(lane.name, lane.main_role, "", lane)}</a>
          <div class="era-name">
            <a class="news-name" href="${profileHref(lane)}">${nameOf(lane)}</a>
            <span class="era-meta muted small num">
              <span>${lane.from === lane.to ? lane.from : `${lane.from}–${lane.to}`}</span>
              ${lane.first_years ? html`<span>${tn(lane.first_years, "{n} ano em 1º lugar", "{n} anos em 1º lugar")}</span>` : ""}
            </span>
          </div>
        </div>
        <div class="chart-wrap era-chart">${eraLane(lane, { from, to, max: life.eras.max_days })}</div>
      </div>`)}
    </div>
    <div class="legend era-legend">
      <span>${t("altura: dias com contato no ano")}</span>
      <span><i class="k-era-first"></i>${t("1º lugar no ano")}</span>
      <span><i class="k-era-top"></i>${t("2º ou 3º lugar")}</span>
      <span><i class="k-era-other"></i>${t("outros anos com contato")}</span>
    </div>
  </section>`;
}

function howHtml(life, open) {
  return html`<details class="how-it-works" id="rewind-how" ${open ? "open" : ""}>
    <summary>${t("Como a Retrospectiva conta")}</summary>
    <div class="how-body">
      <p class="tag-note">${t("Só entram pessoas com quem houve conversa nos dois sentidos. Empresas, listas e grupos ficam de fora.")}</p>
      <p class="tag-note">${t("Os anos seguem o horário universal (UTC), como no dossiê e em Mensagens. “Neste dia” usa o fuso deste aparelho.")}</p>
      <p class="tag-note">${life.shows_kept_out
        ? t("Quem você deixou de fora aparece na história de cada ano, mas nunca nas sugestões. Isso muda em Preferências.")
        : t("Quem você deixou de fora (não contatar, bloqueados, ex-parceiros) conta nos números, mas não aparece pelo nome. Isso muda em Preferências.")}</p>
    </div>
  </details>`;
}

// ---------------------------------------------------------------- one year

function heroHtml(y) {
  const tot = y.totals;
  const before = y.year - 1;
  const diff = tot.people - tot.people_prev;
  const versus = !tot.people_prev ? ""
    : diff > 0 ? tn(diff, "{n} a mais que em {year}", "{n} a mais que em {year}", { year: before })
      : diff < 0 ? tn(-diff, "{n} a menos que em {year}", "{n} a menos que em {year}", { year: before })
        : t("igual a {year}", { year: before });
  const tiles = [
    ["people", t("Pessoas"), tot.people, versus],
    ["days", t("Dias com contato"), tot.days, tn(tot.days_total, "de {n} dia", "de {n} dias")],
    ["in", t("Recebidas"), tot.n_in, ""],
    ["out", t("Enviadas"), tot.n_out, ""],
  ];
  if (tot.calls > 0) tiles.push(["calls", t("Ligações"), tot.calls, ""]);
  // Stacked in the palette's order, so two neighbours never look alike.
  const order = (c) => (CHANNEL_ORDER.includes(c.channel) ? CHANNEL_ORDER.indexOf(c.channel) : CHANNEL_ORDER.length);
  const channels = (y.channels || []).filter((c) => c.n > 0).sort((a, b) => order(a) - order(b));
  const key = (c) => (CHANNEL_ORDER.includes(c.channel) ? c.channel : "other");
  return html`<section class="rewind-hero" id="rewind-hero">
    <div class="tiles rewind-tiles n${tiles.length}">
      ${tiles.map(([code, label, value, foot]) => html`<div class="card tile" data-tile="${code}">
        <span class="label">${label}</span>
        <span class="value">${num(value)}</span>
        ${foot ? html`<span class="foot">${foot}</span>` : ""}
      </div>`)}
    </div>
    ${channels.length ? html`<div class="card rewind-channels">
      <h2>${t("Mensagens por canal")}</h2>
      <div class="rewind-mix" aria-hidden="true">
        ${channels.map((c) => html`<span class="k-${key(c)}" style="flex-grow:${c.n}"></span>`)}
      </div>
      <div class="legend">
        ${channels.map((c) => html`<span data-channel="${c.channel}"><i class="k-${key(c)}"></i>${CHANNEL_LABEL[c.channel] || c.channel}<b class="num">${num(c.n)}</b></span>`)}
      </div>
    </div>` : ""}
  </section>`;
}

/** How a person moved in the year's ranking: an icon and a number, the sentence for who asks. */
function moveChip(p) {
  const n = p.delta;
  const [glyph, said, shown] = p.move === "first" ? ["sparkle", t("primeiro ano"), t("primeiro ano")]
    : p.move === "back" ? ["undo", t("de volta"), t("de volta")]
      : p.move === "down" ? ["arrowDown", tn(n, "desceu {n} posição", "desceu {n} posições"), num(n)]
        : p.move === "up" && n ? ["arrowUp", tn(n, "subiu {n} posição", "subiu {n} posições"), num(n)]
          : p.move === "up" ? ["arrowUp", t("subiu"), ""]
            : ["minus", t("mesma posição"), ""];
  return html`<span class="chip rewind-move" data-move="${p.move}" role="img" title="${said}" aria-label="${said}">${icon(glyph)}${shown ? html`<span class="num">${shown}</span>` : ""}</span>`;
}

function peopleHtml(y) {
  const rows = y.people || [];
  if (!rows.length) return "";
  const most = Math.max(...rows.map((p) => p.days), 1);
  return html`<section class="card" id="rewind-people">
    ${cardHead(t("As pessoas de {year}", { year: y.year }), t("Com quem você mais conversou, pelos dias de contato."))}
    <div class="news-list">
      ${rows.map((p) => personRow(p, {
        lead: html`<span class="rewind-rank num" role="img" aria-label="${t("posição {n}", { n: p.rank })}">${p.rank}</span>`,
        chips: moveChip(p),
        meta: html`<span class="rewind-days">${bar(p.days, most)}<span class="num">${tn(p.days, "{n} dia", "{n} dias")}</span></span>
          <span class="news-count num">${p.n > 0 || !p.calls ? tn(p.n, "{n} mensagem", "{n} mensagens") : tn(p.calls, "{n} ligação", "{n} ligações")}</span>
          ${p.channels?.length ? html`<span class="news-channels">${p.channels.map((ch) => channelIcon(ch))}</span>` : ""}`,
        actions: html`<a class="btn ghost sm" data-rewind-msgs href="${link("/messages", { person: p.uid, from: y.year, to: y.year })}" title="${t("Ver mensagens")}" aria-label="${t("Ver mensagens")}">${icon("messages")}<span class="news-act-label">${t("Ver mensagens")}</span></a>`,
      }))}
    </div>
  </section>`;
}

function arrivalsHtml(y) {
  const fresh = y.new || [];
  const back = y.back || [];
  const freshCard = fresh.length ? html`<section class="card" id="rewind-new">
    ${cardHead(t("Chegaram em {year}", { year: y.year }), t("Pessoas com quem você falou pela primeira vez neste ano."),
      tn(y.new_total, "{n} pessoa", "{n} pessoas"))}
    <div class="news-list">
      ${fresh.map((p) => personRow(p, {
        meta: html`<span class="num">${t("desde {date}", { date: date(p.first_day) })}</span>
          <span class="num">${tn(p.days, "{n} dia", "{n} dias")}</span>
          <span class="num">${tn(p.years_active, "{n} ano de contato", "{n} anos de contato")}</span>`,
        actions: talkAction(talkHref(p, y.year)),
      }))}
    </div>
    ${moreLine(y.new_total, fresh)}
  </section>` : "";
  const backCard = back.length ? html`<section class="card" id="rewind-back">
    ${cardHead(t("Reencontros"), t("De volta depois de dois anos ou mais de silêncio."), tn(y.back_total, "{n} pessoa", "{n} pessoas"))}
    <div class="news-list">
      ${back.map((p) => personRow(p, {
        chips: p.silent_years >= 1 ? html`<span class="chip news-silence">${tn(p.silent_years, "depois de {n} ano", "depois de {n} anos")}</span>` : "",
        meta: html`<span class="num">${t("voltou em {date}", { date: date(p.back_day) })}</span>`,
        actions: talkAction(talkHref(p, y.year)),
      }))}
    </div>
    ${moreLine(y.back_total, back)}
  </section>` : "";
  if (freshCard && backCard) return html`<div class="grid cols-2 rewind-pair">${freshCard}${backCard}</div>`;
  return html`${freshCard}${backCard}`;
}

function missedHtml(y) {
  const rows = y.missed || [];
  if (!rows.length) return "";
  const sub = y.partial
    ? t("Presentes nos três anos anteriores, ainda sem contato em {year}.", { year: y.year })
    : t("Presentes nos três anos anteriores, sem nenhum contato em {year}.", { year: y.year });
  return html`<section class="card" id="rewind-missed">
    ${cardHead(t("Fizeram falta"), sub, tn(y.missed_total, "{n} pessoa", "{n} pessoas"))}
    <div class="news-list">
      ${rows.map((p) => personRow(p, {
        meta: html`<span class="num">${tn(p.days_before, "{n} dia de contato antes", "{n} dias de contato antes")}</span>
          ${p.back_year
            ? html`<a class="chip rewind-came-back" href="${link("/rewind", { year: p.back_year })}">${t("voltou em {year}", { year: p.back_year })}</a>`
            : html`<span class="num" data-quiet-since>${t("sem contato desde {date}", { date: date(p.last_day) })}</span>`}`,
        actions: profileAction(p),
      }))}
    </div>
    ${moreLine(y.missed_total, rows)}
    ${rows.some((p) => !p.back_year) ? html`<div class="news-more-row">
      <a class="rewind-reconnect" href="${link("/outreach/new", { kind: "reconectar" })}">${t("Ver sugestões para reconectar")}</a>
    </div>` : ""}
  </section>`;
}

/** The busiest day of a year, when it stands out: a day with one person is like every other. */
const busiestDay = (y) => (y.records?.busiest?.people >= 2 ? y.records.busiest : null);

function rhythmHtml(y) {
  if (!y.days?.length) return "";
  const busiest = busiestDay(y);
  const streak = y.records?.streak;
  return html`<section class="card" id="rewind-rhythm">
    ${cardHead(t("O ano, dia a dia"), t("Cada quadrado é um dia; quanto mais forte, mais pessoas."))}
    <div class="rewind-rhythm">
      <div class="rewind-grid-box">
        <div class="chart-wrap year-grid" id="rewind-grid"></div>
        <div id="rewind-grid-legend"></div>
      </div>
      ${busiest || streak ? html`<div class="rewind-records">
        ${busiest ? html`<p data-record="busiest">${tn(busiest.people, "O dia mais cheio foi {date}: {n} pessoa.", "O dia mais cheio foi {date}: {n} pessoas.", { date: dayMonth(busiest.day) })}</p>` : ""}
        ${streak ? html`<p data-record="streak">${tn(streak.days, "A sequência mais longa: {n} dia seguido com {name}, de {from} a {to}.", "A sequência mais longa: {n} dias seguidos com {name}, de {from} a {to}.",
          { name: nameOf(streak), from: dayMonth(streak.from), to: dayMonth(streak.to) })}
          <a class="rewind-record-link" href="${profileHref(streak)}">${t("Abrir ficha")}</a></p>` : ""}
      </div>` : ""}
    </div>
  </section>`;
}

/** The last day of a year still going on (its `days_total`-th day), as an ISO day. */
function lastDaySoFar(y) {
  if (!y.partial || !y.totals?.days_total) return null;
  return new Date(Date.UTC(y.year, 0, y.totals.days_total)).toISOString().slice(0, 10);
}

// ---------------------------------------------------------------- the page

function headHtml(life, view, data) {
  const { first, last } = life.span;
  const year = view.year;
  const years = [];
  for (let y = last; y >= first; y--) years.push(y);
  if (year != null && (year < first || year > last)) years.push(year);   // a year outside the archive still has its name here
  years.sort((a, b) => b - a);
  // The server says the neighbours: for a year outside the archive, its nearest year.
  const prev = year == null ? null : data?.prev ?? null;
  const next = year == null ? null : data?.next ?? null;
  const step = (to, id, label, glyph) => (to != null
    ? html`<a class="btn ghost sm" id="${id}" href="${link("/rewind", { year: to })}" title="${label}" aria-label="${label}">${icon(glyph)}</a>`
    : html`<button class="btn ghost sm" id="${id}" type="button" disabled aria-label="${label}">${icon(glyph)}</button>`);
  const span = last - first + 1;
  const sub = year == null
    ? tn(span, "{n} ano da sua vida em pessoas, de {from} a {to}.", "{n} anos da sua vida em pessoas, de {from} a {to}.", { from: first, to: last })
    : !data || data.empty ? ""
      : data.partial
        ? tn(data.totals.people, "Até agora, você conversou com {n} pessoa. Dias com contato: {days}.", "Até agora, você conversou com {n} pessoas. Dias com contato: {days}.", { days: num(data.totals.days) })
        : tn(data.totals.people, "Você conversou com {n} pessoa em {days} dos {total} dias do ano.", "Você conversou com {n} pessoas em {days} dos {total} dias do ano.",
          { days: num(data.totals.days), total: num(data.totals.days_total) });
  return html`<div>
      ${year != null ? html`<a class="rewind-crumb" id="rewind-crumb" href="${link("/rewind")}">${t("Retrospectiva")}</a>` : ""}
      <h1 id="rewind-title" class="${year != null ? "num" : ""}">${year != null ? year : t("Retrospectiva")}</h1>
      ${sub ? html`<p class="sub">${sub}</p>` : ""}
    </div>
    <div class="actions rewind-travel">
      ${year != null ? step(prev, "rewind-prev", t("Ano anterior"), "arrowLeft") : ""}
      <select id="rewind-year" aria-label="${t("Ir para o ano")}">
        <option value="" ${year == null ? "selected" : ""}>${t("Toda a vida")}</option>
        ${years.map((y) => html`<option value="${y}" ${y === year ? "selected" : ""}>${y}</option>`)}
      </select>
      ${year != null ? step(next, "rewind-next", t("Próximo ano"), "arrowRight") : ""}
    </div>`;
}

export async function render(el) {
  let alive = true;
  let life = null;
  let wanted = readAddress();   // what the address asks for
  let view = wanted;            // what is on screen: `data` answers it
  let data = null;              // one year, or "on this day"; null until the first answer
  let ac = null;
  let drawn = false;
  let drawnWidth = 0;
  let allYears = false;         // "show more years" was pressed for this day
  let raf = 0;
  const cleanups = [];

  /** The reader's place (how far down, and whether every year of "on this day" is open), kept
   *  in this page's own history entry before leaving it: Back from a conversation or from
   *  another year returns to it, and a fresh visit starts at the top. */
  function keepPlace() {
    if (!data) return;
    try {
      history.replaceState({ ...history.state, rewind: { of: placeOf(view, data), all: allYears, y: Math.round(window.scrollY) } }, "");
    } catch { /* no history to write to: the page opens at its top */ }
  }

  const goYear = (year) => { keepPlace(); location.hash = link("/rewind", { year }); };

  /** The strip and the day grid, at the width they have now; the lanes get their tooltip. */
  function drawCharts() {
    for (const undo of cleanups.splice(0)) undo();
    const page = $(".rewind-page", el);
    if (!page) return;
    drawnWidth = page.clientWidth;
    const strip = $("#rewind-strip-chart", el);
    // Travelling with the keyboard: the focus stays on the year it was on.
    const focused = strip?.contains(document.activeElement) ? document.activeElement.dataset.year : "";
    const chart = strip && lifeStrip(life.years, { width: strip.clientWidth, selected: view.year, stop: focused ? Number(focused) : null });
    if (chart) {
      mount(strip, chart.svg);
      mount($("#rewind-strip-legend", el), chart.legend);
      cleanups.push(attachLifeStrip(strip, chart.rows, goYear));
      if (focused) $(`.year-hit[data-year="${focused}"]`, strip)?.focus({ preventScroll: true });
    }
    const grid = $("#rewind-grid", el);
    const days = grid && yearGrid(data.days, {
      width: grid.clientWidth,
      year: data.year,
      busiest: busiestDay(data)?.day,
      until: lastDaySoFar(data),
      monthHref: (m) => link("/messages", { from: `${data.year}-${two(m)}`, to: `${data.year}-${two(m)}` }),
    });
    if (days) {
      mount(grid, days.svg);
      mount($("#rewind-grid-legend", el), days.legend);
      cleanups.push(attachYearGrid(grid, days.cells));
    }
    const lanes = $(".era-lanes", el);
    if (lanes) cleanups.push(attachEraLanes(lanes, goYear));
  }

  function drawHead() {
    const head = $("#rewind-head", el);
    // Travelling from the arrows or the select: the focus stays on the control used.
    const held = head.contains(document.activeElement) ? document.activeElement.id : "";
    mount(head, headHtml(life, view, data));
    if (!held) return;
    const again = $(`#${held}`, head);
    (again && !again.disabled ? again : $("#rewind-year", head))?.focus({ preventScroll: true });
  }

  /** `place`: where the reader was on this page (from `keepPlace`), when coming back to it. */
  function draw(place = null) {
    const body = $("#rewind-body", el);
    if (!body) return;
    const howOpen = Boolean($("#rewind-how", el)?.open);
    const within = body.contains(document.activeElement);   // a link of the body brought the reader here
    drawHead();
    const words = [];
    if (view.year != null) {
      mount(body, data.empty
        ? html`<section class="card" id="rewind-empty">${empty(t("Nenhuma conversa em {year}.", { year: view.year }))}</section>`
        : html`${heroHtml(data)}${peopleHtml(data)}${arrivalsHtml(data)}${missedHtml(data)}${rhythmHtml(data)}${howHtml(life, howOpen)}`);
    } else {
      mount(body, html`${todayHtml(data, words, allYears)}${traditionsHtml(data)}${erasHtml(life)}${howHtml(life, howOpen)}`);
    }
    // What the body shows now: one year, or the cover for a day.
    body.dataset.year = view.year != null ? view.year : "";
    body.dataset.day = view.year != null ? "" : data.day || "";
    // Message text never goes through the HTML templates: it is written as text.
    for (const node of $$(".rewind-words", body)) node.textContent = words[Number(node.dataset.w)] ?? "";
    drawCharts();
    // The link that was followed went away with the old body: the new one takes the focus, so
    // the next Tab is its first row and a screen reader hears where it is (the title names it).
    if (drawn && within && !el.contains(document.activeElement)) body.focus({ preventScroll: true });
    if (place) {
      window.scrollTo(0, place.y);
      requestAnimationFrame(() => { if (alive && $("#rewind-body", el) === body) window.scrollTo(0, place.y); });
    } else if (drawn) {
      window.scrollTo(0, 0);   // another year is another page: it starts at its top
    }
    drawn = true;
  }

  /** The second call: one year, or the date in earlier years. `life` is already here. */
  async function load(asked) {
    ac?.abort();
    const mine = new AbortController();
    ac = mine;
    let res;
    try {
      res = asked.year != null
        ? await api.get("/api/rewind/year", { year: asked.year }, { signal: mine.signal })
        : await api.get("/api/rewind/today", todayQuery(asked.day), { signal: mine.signal });
    } catch (err) {
      if (!alive || mine.signal.aborted) return;
      // A year or a day the server does not take is ignored: the cover, for today.
      if ((err.code === "invalid_year" || err.code === "invalid_day") && (asked.year != null || asked.day)) {
        wanted = { year: null, day: null };
        await load(wanted);
        return;
      }
      wanted = view;   // still on the page shown
      if (data && onRewind()) {
        // The address goes back to what is shown, and so does the select: asking for the same
        // year again is then a change of address, and it is tried again.
        history.replaceState(history.state, "", addressOf(view));
        drawHead();
      }
      throw err;
    }
    if (!alive || mine.signal.aborted) return;
    view = asked;
    data = res;
    // Coming back to this page (Back from a conversation, or from another year): its place.
    const kept = onRewind() ? history.state?.rewind : null;
    const place = kept && kept.of === placeOf(view, data) ? kept : null;
    allYears = Boolean(place?.all);
    draw(place);
  }

  function onHashChange() {
    if (!alive || !life?.span) return;
    if (!onRewind()) return;
    const next = readAddress();
    if (next.year === wanted.year && next.day === wanted.day) return;
    wanted = next;
    load(next).catch((err) => { if (alive) toast(err.message, "bad"); });
  }

  const observer = new ResizeObserver(() => {
    if (raf) return;
    // Next frame, so drawing a chart never resizes the page inside the observer's own round.
    raf = requestAnimationFrame(() => {
      raf = 0;
      const page = $(".rewind-page", el);
      if (page?.isConnected && Math.abs(page.clientWidth - drawnWidth) > 8) drawCharts();
    });
  });

  const stop = () => {
    alive = false;
    ac?.abort();
    window.removeEventListener("hashchange", onHashChange);
    if (raf) cancelAnimationFrame(raf);
    observer.disconnect();
    for (const undo of cleanups.splice(0)) undo();
  };

  el.addEventListener("change", (e) => {
    if (e.target.id !== "rewind-year") return;
    keepPlace();
    location.hash = e.target.value ? link("/rewind", { year: e.target.value }) : link("/rewind");
  });
  el.addEventListener("click", (e) => {
    if (e.target.closest("a[href]")) keepPlace();   // leaving by a link: Back finds this place again
    if (!e.target.closest("#rewind-more-years")) return;
    allYears = true;
    const later = $$("#rewind-today .rewind-year[hidden]", el);
    for (const group of later) group.hidden = false;
    $("#rewind-more-row", el)?.remove();
    later[0]?.querySelector("a")?.focus({ preventScroll: true });
  });
  window.addEventListener("hashchange", onHashChange);

  try {
    // First, alone: after an upgrade this call may rebuild the stream once.
    life = await api.get("/api/rewind/life");
    if (!alive || !onRewind()) return stop;   // left for another screen meanwhile: nothing to draw
    if (!life.span) {
      mount(el, html`<div class="page rewind-page">
        <div class="page-head"><div><h1>${t("Retrospectiva")}</h1></div></div>
        <section class="card" id="rewind-empty">${empty(t("Ainda não há conversas para contar."), t("Importe suas fontes e volte aqui."))}</section>
      </div>`);
      return stop;
    }
    // The address may have changed while the first call was on its way: it is read again.
    wanted = readAddress();
    view = wanted;
    // The strip needs nothing else: it shows while the second call is on its way.
    mount(el, html`<div class="page rewind-page">
      <div class="page-head" id="rewind-head"></div>
      <section class="card" id="rewind-strip">
        ${cardHead(t("Sua vida, ano a ano"), t("Cada barra é um ano: as pessoas com quem você conversou. Escolha um ano para abrir."))}
        <div class="chart-wrap life-strip" id="rewind-strip-chart"></div>
        <div id="rewind-strip-legend"></div>
      </section>
      <div class="rewind-body" id="rewind-body" role="region" aria-labelledby="rewind-title" tabindex="-1"><div class="loading">${t("Carregando…")}</div></div>
    </div>`);
    drawHead();
    drawCharts();
    observer.observe($(".rewind-page", el));
    await load(wanted);
  } catch (err) {
    stop();
    throw err;
  }
  return stop;
}
