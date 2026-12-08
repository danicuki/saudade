// Home: the headline numbers, what needs the owner, campaigns in progress, the sources.
import { api, CHANNEL_LABEL, compact, html, icon, mount, N_, num, setBadge, t, tHtml, tn, tx } from "../lib.js";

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

function tile(href, label, value, foot, temp = "") {
  return html`<a class="card tile${temp ? ` temp-tile temp-${temp}` : ""}" href="${href}">
    <span class="label">${temp ? html`<i class="dot temp-dot temp-${temp}"></i>` : ""}${label}</span>
    <span class="value num">${num(value)}</span>
    <span class="foot">${foot}</span></a>`;
}

// Who the people are, as layers that add up to the total; organisations and lists apart.
function layers(d) {
  if (!d.layers) return "";
  return html`<section class="card layers-card">
    <div class="card-head"><h2>${tn(d.people.total, "Quem é esta pessoa", "Quem são as {n} pessoas")}</h2>
      <span class="hint">${t("as camadas somam o total; cada pessoa está em uma só")}</span></div>
    <div class="layers">${d.layers.map((l) => html`<a class="layer" href="#/pessoas?layer=${l.key}">
        <span class="n">${num(l.n)}</span><span class="what"><b>${l.label}</b><small>${l.hint}</small></span></a>`)}
      <a class="layer apart" href="#/empresas"><span class="n">${num(d.orgs)}</span>
        <span class="what"><b>${t("empresas e serviços")}</b><small>${t("bancos, lojas, instituições, atendimento, robôs: não contam como pessoas")}</small></span></a>
      <span class="layer apart"><span class="n">${num(d.lists)}</span>
        <span class="what"><b>${t("listas de e-mail")}</b><small>${t("endereços de grupo, para muitos: não contam como pessoas")}</small></span></span>
    </div></section>`;
}

function campaignRow(c) {
  const sent = (c.by_status?.enviado || 0) + (c.by_status?.respondeu || 0) + (c.by_status?.aceitou || 0);
  return html`<a href="#/divulgar/${c.id}" class="todo-item">
    <span class="todo-icon">${icon("share")}</span>
    <span><p class="title">${c.title}</p><p class="sub">${tn(c.n, "{sent} de {n} enviado", "{sent} de {n} enviados", { sent: num(sent) })} · ${tn(c.n_drafts, "{n} rascunho", "{n} rascunhos")}</p></span>
    ${icon("arrowRight", "muted")}</a>`;
}

export async function render(el) {
  const d = await api.get("/api/home");
  const p = d.people;
  const pendingMatches = d.matches.available ? d.matches.n : 0;
  setBadge("review", pendingMatches + d.roles_uncertain);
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
  const missingTitle = d.roles_missing.of === 1
    ? tn(d.roles_missing.n, "{n} da pessoa mais presente está sem papel", "{n} da pessoa mais presente estão sem papel")
    : tn(d.roles_missing.n, "{n} das {of} pessoas mais presentes está sem papel", "{n} das {of} pessoas mais presentes estão sem papel",
      { of: num(d.roles_missing.of) });

  mount(el, html`<div class="page">
    <div class="page-head">
      <div>
        <h1>${t("Início")}</h1>
        <p class="sub">${subText}</p>
      </div>
      <div class="actions">
        <a class="btn primary" href="#/divulgar/nova">${icon("share")}${t("Divulgar algo")}</a>
        <a class="btn" href="#/revisar/duplicatas">${icon("merge")}${t("Revisar duplicatas")}</a>
        <a class="btn" href="#/divulgar/nova?tipo=reconectar" title="${t("quem já foi próximo, sem ex-parceiros nem quem você não quer contatar")}">${icon("heart")}${t("Reconectar")}</a>
      </div>
    </div>

    ${layers(d)}

    <div class="tiles">
      ${tile("#/pessoas?circle=ranking", t("Com proximidade"), p.ranked, t("conversas que contam para o mapa"))}
      ${tile("#/pessoas?circle=proximos", t("Próximos hoje"), p.proximos, t("muito presentes na sua vida"), "proximos")}
      ${tile("#/pessoas?circle=presentes", tx("círculo", "Presentes"), p.presentes, t("em contato regular"), "presentes")}
      ${tile("#/pessoas?circle=passado", t("Esfriaram"), p.passado, t("já foram próximos, hoje não"), "passado")}
      ${tile("#/pessoas?circle=distantes", tx("círculo", "Distantes"), p.distantes, t("contato leve ao longo dos anos"), "distantes")}
    </div>

    <div class="grid cols-main">
      <div class="stack">
        <section class="card">
          <div class="card-head"><h2>${t("O que precisa de você")}</h2><span class="hint">${t("só você sabe responder")}</span></div>
          <div class="todo">
            <a class="todo-item" href="#/revisar/duplicatas">
              <span class="todo-icon">${icon("merge")}</span>
              <span>${d.matches.available
                ? html`<p class="title">${tn(pendingMatches, "{n} par talvez seja a mesma pessoa", "{n} pares talvez sejam a mesma pessoa")}</p>
                       <p class="sub">${t("Confirme ou separe; a decisão fica guardada e sobrevive a qualquer reprocessamento.")}</p>`
                : html`<p class="title">${t("Revisão de duplicatas")}</p><p class="sub">${t("ainda não disponível nesta base")}</p>`}</span>
              ${icon("arrowRight", "muted")}
            </a>
            <a class="todo-item" href="#/revisar/papeis">
              <span class="todo-icon">${icon("review")}</span>
              <span><p class="title">${tn(d.roles_uncertain, "{n} papel incerto entre as pessoas mais presentes", "{n} papéis incertos entre as pessoas mais presentes")}</p>
                <p class="sub">${t("O modelo ficou em dúvida (entre 35% e 65%). Um clique seu resolve.")}</p></span>
              ${icon("arrowRight", "muted")}
            </a>
            <div class="todo-item">
              <span class="todo-icon">${icon("people")}</span>
              <span><p class="title">${missingTitle}</p>
                <p class="sub">${t("Nem você nem o modelo disseram quem são. Abra e marque.")}</p>
                <span class="faces">${d.roles_missing.people.map((x) => html`<a href="#/p/${x.uid}">${x.name || t("(sem nome)")}</a>`)}</span></span>
              <a class="btn sm ghost" href="#/pessoas?role=sem_papel&circle=ranking">${t("ver todas")}</a>
            </div>
          </div>
        </section>

        <section class="card">
          <div class="card-head"><h2>${t("Campanhas em andamento")}</h2><a class="hint" href="#/divulgar">${t("todas")}</a></div>
          ${!d.campaigns.available ? html`<p class="muted">${t("Divulgação ainda não disponível nesta base.")}</p>`
            : active.length ? html`<div class="todo">${active.slice(0, 5).map(campaignRow)}</div>`
            : html`<p class="muted">${tHtml("Nenhuma campanha. {share} ou {reconnect}.", {
              share: html`<a href="#/divulgar/nova">${t("Divulgar algo")}</a>`,
              reconnect: html`<a href="#/divulgar/nova?tipo=reconectar">${t("reconectar com quem esfriou")}</a>`,
            })}</p>`}
        </section>
      </div>

      <section class="card">
        <div class="card-head"><h2>${t("Fontes")}</h2><a class="hint" href="#/fontes">${t("detalhes")}</a></div>
        ${coverage(d.sources)}
        <p class="tag-note" style="margin-top:12px">${t("Barras: do primeiro ao último registro de cada fonte. Números: mensagens (ou sinais, nas redes).")}</p>
      </section>
    </div>
  </div>`);
}
