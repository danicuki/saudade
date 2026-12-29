// Home: who to reconnect with first, what needs the owner, compact temperature & layer summaries,
// and quieter active campaigns + sources (empty sections hide).
import { api, CHANNEL_LABEL, compact, html, icon, link, mount, N_, num, roleChip, score, setBadge, t, tHtml, tn, tx } from "../lib.js";
import { avatar } from "./people.js";

const SOURCE_EXTRA = { agenda: N_("Agenda") };

export function sourceName(kind) {
  return (Object.hasOwn(SOURCE_EXTRA, kind) ? t(SOURCE_EXTRA[kind]) : CHANNEL_LABEL[kind]) || kind;
}

// Lazy proxy kept for views (e.g. sources.js) that still read SOURCE_NAME[key].
export const SOURCE_NAME = new Proxy(SOURCE_EXTRA, {
  get(_target, key) {
    if (typeof key !== "string") return undefined;
    return Object.hasOwn(SOURCE_EXTRA, key) ? t(SOURCE_EXTRA[key]) : CHANNEL_LABEL[key];
  },
});

export function coverage(sources) {
  const dated = sources.filter((s) => s.first && s.last);
  if (!dated.length) return html`<p class="muted">${t("Nenhuma fonte com datas.")}</p>`;
  const lo = Math.min(...dated.map((s) => Number(s.first.slice(0, 4))));
  const hi = Math.max(...dated.map((s) => Number(s.last.slice(0, 4)))) + 1;
  const pos = (iso) => {
    const y = Number(iso.slice(0, 4)) + (Number(iso.slice(5, 7)) - 1) / 12;
    return (100 * (y - lo)) / (hi - lo);
  };
  const last = hi - 1;
  const mid = Math.round((lo + hi) / 2);
  const showMid = last - lo >= 6 && mid > lo && mid < last;
  return html`<div class="coverage-wrap"><div class="coverage">
    ${dated.map((s) => {
      const left = pos(s.first), right = pos(s.last);
      const count = s.messages || s.social_events || 0;
      return html`<span class="name">${sourceName(s.key)}</span>
        <span class="track" title="${s.first} → ${s.last}"><span class="span" style="left:${left.toFixed(2)}%;width:${Math.max(1, right - left).toFixed(2)}%"></span></span>
        <span class="n">${compact(count)}</span>`;
    })}
    <span class="axis"><span>${lo}</span>${showMid ? html`<span class="axis-mid">${mid}</span>` : ""}${last > lo ? html`<span>${last}</span>` : ""}</span>
  </div></div>`;
}

function reconnectCard(d) {
  const items = d.reconnect?.available ? d.reconnect.items || [] : [];
  if (!items.length) return "";
  return html`<section class="card reconnect-card" id="home-reconnect">
    <div class="card-head">
      <div>
        <h2>${t("Quem vale reencontrar")}</h2>
        <p class="card-sub">${t("quem já foi próximo, sem ex-parceiros nem quem você não quer contatar")}</p>
      </div>
      <a class="hint" href="#/outreach/new?kind=reconnect">${t("campanha com rascunhos")}</a>
    </div>
    <div class="reconnect-list">
      ${items.map((person) => {
        const ch = person.reach?.channel;
        const chLabel = (ch && CHANNEL_LABEL[ch]) || ch || "";
        const reachTitle = person.reach?.why ? `${person.reach.value || ""} · ${person.reach.why}` : (person.reach?.value || "");
        const why = person.reasons?.[0] || "";
        return html`<div class="reconnect-row" data-reconnect="${person.uid}">
          <div class="reconnect-who">
            <a class="reconnect-avatar" href="#/p/${person.uid}" aria-label="${person.name || t("(sem nome)")}">${avatar(person.name, person.main_role, "", person)}</a>
            <div class="reconnect-body">
              <div class="reconnect-top">
                <a class="reconnect-name" href="#/p/${person.uid}">${person.name || t("(sem nome)")}</a>
                ${person.roles?.[0] ? roleChip(person.roles[0]) : ""}
              </div>
              <p class="reconnect-why">${why}${person.peak ? html`${why ? " · " : ""}<span class="num">${t("auge {peak}", { peak: score(person.peak) })}</span>` : ""}</p>
            </div>
          </div>
          <div class="reconnect-actions">
            ${person.reach?.link ? html`<a class="btn sm" data-reconnect-reach href="${person.reach.link}" target="_blank" rel="noreferrer noopener" title="${reachTitle}">${icon(ch)}<span>${chLabel}</span></a>` : ""}
            <a class="btn ghost sm" data-reconnect-open href="#/p/${person.uid}">${t("Abrir ficha")}</a>
          </div>
        </div>`;
      })}
    </div>
  </section>`;
}

function todoCard(d, pendingMatches) {
  const hasMatches = d.matches.available && pendingMatches > 0;
  const hasUncertain = d.roles_uncertain > 0;
  const hasMissing = d.roles_missing.n > 0;
  if (!hasMatches && !hasUncertain && !hasMissing) return "";
  const missingTitle = d.roles_missing.of === 1
    ? tn(d.roles_missing.n, "{n} da pessoa mais presente está sem papel", "{n} da pessoa mais presente estão sem papel")
    : tn(d.roles_missing.n, "{n} das {of} pessoas mais presentes está sem papel", "{n} das {of} pessoas mais presentes estão sem papel",
      { of: num(d.roles_missing.of) });
  return html`<section class="card" id="home-todo">
    <div class="card-head"><h2>${t("O que precisa de você")}</h2><span class="hint">${t("só você sabe responder")}</span></div>
    <div class="todo">
      ${hasMatches ? html`<a class="todo-item" href="#/review/duplicates">
        <span class="todo-icon">${icon("merge")}</span>
        <span><p class="title">${tn(pendingMatches, "{n} par talvez seja a mesma pessoa", "{n} pares talvez sejam a mesma pessoa")}</p>
          <p class="sub">${t("Confirme ou separe; a decisão fica guardada e sobrevive a qualquer reprocessamento.")}</p></span>
        ${icon("arrowRight", "muted")}
      </a>` : ""}
      ${hasUncertain ? html`<a class="todo-item" href="#/review/roles">
        <span class="todo-icon">${icon("review")}</span>
        <span><p class="title">${tn(d.roles_uncertain, "{n} papel incerto entre as pessoas mais presentes", "{n} papéis incertos entre as pessoas mais presentes")}</p>
          <p class="sub">${t("O modelo ficou em dúvida (entre 35% e 65%). Um clique seu resolve.")}</p></span>
        ${icon("arrowRight", "muted")}
      </a>` : ""}
      ${hasMissing ? html`<div class="todo-item">
        <span class="todo-icon">${icon("people")}</span>
        <span><p class="title">${missingTitle}</p>
          <p class="sub">${t("Nem você nem o modelo disseram quem são. Abra e marque.")}</p>
          <span class="faces">${d.roles_missing.people.map((x) => html`<a href="#/p/${x.uid}">${x.name || t("(sem nome)")}</a>`)}</span></span>
        <a class="btn sm ghost" href="#/people?role=none&circle=ranking">${t("ver todas")}</a>
      </div>` : ""}
    </div>
  </section>`;
}

function temperatureStrip(p) {
  if (!p.total && !p.ranked) return "";
  const bands = [
    { key: "proximos", href: "#/people?circle=close", label: t("Próximos hoje"), n: p.proximos, hint: t("muito presentes na sua vida") },
    { key: "presentes", href: "#/people?circle=present", label: tx("círculo", "Presentes"), n: p.presentes, hint: t("em contato regular") },
    { key: "passado", href: "#/people?circle=past", label: t("Esfriaram"), n: p.passado, hint: t("já foram próximos, hoje não") },
    { key: "distantes", href: "#/people?circle=distant", label: tx("círculo", "Distantes"), n: p.distantes, hint: t("contato leve ao longo dos anos") },
  ];
  const nonEmpty = bands.filter((b) => b.n > 0);
  return html`<section class="card temp-strip-card" id="home-temperature">
    ${nonEmpty.length ? html`<div class="temp-bar-strip">${nonEmpty.map((b) => html`<a
      class="temp-seg temp-seg-${b.key}" href="${b.href}" style="flex-grow:${b.n}"
      title="${num(b.n)} · ${b.label} — ${b.hint}" aria-label="${b.label}: ${num(b.n)}"></a>`)}</div>` : ""}
    <div class="temp-strip">
      <a class="temp-stat" href="#/people?circle=ranking" title="${t("conversas que contam para o mapa")}">
        <span class="value num">${num(p.ranked)}</span><span class="label">${t("Com proximidade")}</span>
      </a>
      ${bands.map((b) => html`<a class="temp-stat temp-${b.key}" href="${b.href}" title="${b.hint}">
        <i class="dot temp-dot temp-${b.key}"></i><span class="value num">${num(b.n)}</span><span class="label">${b.label}</span>
      </a>`)}
    </div>
  </section>`;
}

// Who the people are, as one compact stacked bar + numbers-first legend; organisations and lists apart.
function layers(d) {
  if (!d.layers?.length || (!d.people.total && !d.orgs && !d.lists)) return "";
  const nonEmpty = d.layers.map((l, i) => ({ ...l, tone: i })).filter((l) => l.n > 0);
  const orgHint = t("bancos, lojas, instituições, atendimento, robôs: não contam como pessoas");
  const listHint = t("endereços de grupo, para muitos: não contam como pessoas");
  const showSplit = !d.people.everyone_pref && d.people.stored > 0;
  const scopeSub = showSplit
    ? html`<p class="card-sub">${tHtml("{known} · {stored}", {
      known: html`<a href="#/people">${tn(d.people.known, "{n} na lista de pessoas", "{n} na lista de pessoas")}</a>`,
      stored: html`<a href="#/people?scope=all">${tn(d.people.stored, "{n} guardada sem conversa direta", "{n} guardadas sem conversa direta")}</a>`,
    })}</p>`
    : "";
  return html`<section class="card layers-card" id="home-layers">
    <div class="card-head">
      <div>
        <h2>${tn(d.people.total, "Quem é esta pessoa", "Quem são as {n} pessoas")}</h2>
        ${scopeSub}
      </div>
      <span class="hint">${t("as camadas somam o total; cada pessoa está em uma só")}</span>
    </div>
    ${nonEmpty.length ? html`<div class="layers-bar">${nonEmpty.map((l) => html`<a
      class="layers-seg layer-tone-${l.tone}" href="${link("/people", { layer: l.key })}" style="flex-grow:${l.n}"
      title="${num(l.n)} · ${l.label} — ${l.hint}" aria-label="${l.label}: ${num(l.n)}"></a>`)}</div>` : ""}
    <div class="layers layers-legend">
      ${d.layers.map((l, i) => html`<a class="layer" href="${link("/people", { layer: l.key })}" title="${l.hint}">
        <i class="dot layer-dot layer-tone-${i}"></i><span class="n num">${num(l.n)}</span><span class="label">${l.label}</span></a>`)}
      <a class="layer apart" href="#/companies" title="${orgHint}">
        <span class="n num">${num(d.orgs)}</span><span class="label">${t("empresas e serviços")}</span></a>
      <span class="layer apart" title="${listHint}">
        <span class="n num">${num(d.lists)}</span><span class="label">${t("listas de e-mail")}</span></span>
    </div>
    <details class="how-it-works layers-how">
      <summary>${t("Como funciona")}</summary>
      <div class="how-body layers-how-body">
        ${d.layers.map((l, i) => html`<p class="layers-how-row"><i class="dot layer-dot layer-tone-${i}"></i><b>${l.label}:</b> <span>${l.hint}</span></p>`)}
        <p class="layers-how-row"><b>${t("empresas e serviços")}:</b> <span>${orgHint}</span></p>
        <p class="layers-how-row"><b>${t("listas de e-mail")}:</b> <span>${listHint}</span></p>
      </div>
    </details>
  </section>`;
}

function campaignRow(c) {
  const sent = (c.by_status?.enviado || 0) + (c.by_status?.respondeu || 0) + (c.by_status?.aceitou || 0);
  return html`<a href="#/outreach/${c.id}" class="todo-item">
    <span class="todo-icon">${icon("share")}</span>
    <span><p class="title">${c.title}</p><p class="sub">${tn(c.n, "{sent} de {n} enviado", "{sent} de {n} enviados", { sent: num(sent) })} · ${tn(c.n_drafts, "{n} rascunho", "{n} rascunhos")}</p></span>
    ${icon("arrowRight", "muted")}</a>`;
}

export async function render(el) {
  const d = await api.get("/api/home");
  const p = d.people;
  const pendingMatches = d.matches.available ? d.matches.n : 0;
  setBadge("review", pendingMatches + d.roles_uncertain);

  if (!p.total && !d.orgs && !d.lists && !(d.sources && d.sources.length)) {
    mount(el, html`<div class="page">
      <div class="page-head">
        <div>
          <h1>${t("Início")}</h1>
          <p class="sub">${t("Mapa privado das pessoas da sua vida, só neste computador.")}</p>
        </div>
      </div>
      <section class="card home-empty-invite" id="home-empty">
        <div class="empty">
          ${icon("sources")}
          <p><strong>${t("Seu mapa ainda está vazio.")}</strong></p>
          <p class="muted">${t("Traga suas exportações de e-mail, agenda, mensageiros ou redes sociais passo a passo. Tudo fica guardado apenas neste computador.")}</p>
          <p class="empty-actions"><a class="btn primary" id="home-bring-data" href="#/welcome">${icon("upload")}${t("Trazer meus dados")}</a></p>
        </div>
      </section>
    </div>`);
    return;
  }

  const active = d.campaigns.available ? d.campaigns.items.filter((c) => c.status !== "encerrada") : [];
  const firstYear = d.sources.map((s) => s.first).filter(Boolean).sort()[0]?.slice(0, 4);
  const years = firstYear ? new Date().getFullYear() - Number(firstYear) : null;
  const peopleText = tn(p.total, "{n} pessoa", "{n} pessoas");
  const sourcesText = tn(d.sources.length, "{n} fonte", "{n} fontes");
  const subText = years
    ? tn(years, "{people} em {n} ano de conversa, de {sources}. Empresas e listas ficam à parte.",
      "{people} em {n} anos de conversa, de {sources}. Empresas e listas ficam à parte.",
      { people: peopleText, sources: sourcesText })
    : t("{people}, de {sources}. Empresas e listas ficam à parte.", { people: peopleText, sources: sourcesText });

  const campaignsCard = d.campaigns.available && active.length ? html`<section class="card quiet-card" id="home-campaigns">
    <div class="card-head"><h2>${t("Campanhas em andamento")}</h2><a class="hint" href="#/outreach">${t("todas")}</a></div>
    <div class="todo compact-todo">${active.slice(0, 5).map(campaignRow)}</div>
  </section>` : "";

  const sourcesCard = d.sources?.length ? html`<section class="card quiet-card" id="home-sources">
    <div class="card-head"><h2>${t("Fontes")}</h2><a class="hint" href="#/sources">${t("detalhes")}</a></div>
    ${coverage(d.sources)}
    <p class="tag-note" style="margin-top:10px">${t("Barras: do primeiro ao último registro de cada fonte. Números: mensagens (ou sinais, nas redes).")}</p>
  </section>` : "";

  mount(el, html`<div class="page">
    <div class="page-head">
      <div>
        <h1>${t("Início")}</h1>
        <p class="sub">${subText}</p>
      </div>
      <div class="actions">
        <a class="btn primary" href="#/outreach/new">${icon("share")}${t("Divulgar algo")}</a>
      </div>
    </div>

    <div id="home-reconnect-slot" hidden></div>
    ${todoCard(d, pendingMatches)}
    ${temperatureStrip(p)}
    ${layers(d)}
    ${campaignsCard && sourcesCard ? html`<div class="grid cols-2 home-quiet">${campaignsCard}${sourcesCard}</div>` : html`${campaignsCard}${sourcesCard}`}
  </div>`);

  // "Who to reconnect with" weighs every person, so it arrives after the rest of Home and takes
  // its place at the top; with nobody to suggest, the placeholder just goes away.
  const slot = el.querySelector("#home-reconnect-slot");
  api.get("/api/home/reconnect").then((reconnect) => {
    if (!slot.isConnected) return;
    const box = mount(document.createElement("div"), reconnectCard({ reconnect }));
    slot.replaceWith(...box.childNodes);
  }).catch(() => slot.remove());
}
