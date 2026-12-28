// "Seus endereços de e-mail" (Preferences → Você): every address the system takes as the
// owner's, where each one came from, the ones waiting for his word, and a field to add more.
// Each change is written at once; messages and people follow when he applies it (one job).
import { $, api, html, mount, N_, num, t, tn, toast } from "../lib.js";

const ORIGIN = {
  seed: N_("informado por você"),
  sent: N_("achado nas suas mensagens enviadas"),
  name: N_("tem o seu nome"),
  owner: N_("marcado por você numa ficha"),
};

/** Draw the editor into `host`. `help` is the setting's own explanation and `example` its
 *  sample address. `onSeeds(list)` tells the screen what the typed list is now; `onApply()`
 *  starts the job that applies the changes (the screen shows its progress). Returns
 *  `{ refresh }`, to read the list again after that job. */
export function mountOwnAddresses(host, signal, { help = "", example = "", onSeeds = null, onApply = null } = {}) {
  let info = null;
  let touched = false;      // changed in this visit: offer to apply even before the server notices
  let busy = false;
  let showNot = false;

  const meta = (a) => {
    const parts = [t(ORIGIN[a.origin] || ORIGIN.seed)];
    if (a.n_sent) parts.push(tn(a.n_sent, "{n} mensagem enviada", "{n} mensagens enviadas"));
    if (a.state === "review" && !a.counts) parts.push(t("ainda não conta como seu"));
    return parts.join(" · ");
  };

  const row = (a) => html`<li class="own-addr-row" data-own-addr-row="${a.email}">
    <code class="own-addr-mail">${a.email}</code>
    <span class="tag-note">${meta(a)}</span>
    <span class="own-addr-actions">
      ${a.state !== "mine" ? html`<button class="btn sm" type="button" data-own-addr="mine" data-email="${a.email}">${t("É meu")}</button>` : ""}
      ${a.state !== "not_mine" ? html`<button class="btn ghost sm" type="button" data-own-addr="not_mine" data-email="${a.email}">${t("Não é meu")}</button>` : ""}
    </span>
  </li>`;

  function draw() {
    if (!info) return;
    const typed = $("#own-addr-new", host)?.value || "";
    const by = (state) => info.addresses.filter((a) => a.state === state);
    const mine = by("mine");
    const review = by("review");
    const notMine = by("not_mine");
    mount(host, html`<div class="own-addr" id="own-addresses">
      <span class="set-label">${t("Seus endereços de e-mail")}</span>
      ${mine.length ? html`<ul class="own-addr-list" id="own-addr-mine">${mine.map(row)}</ul>` : ""}
      ${review.length ? html`<p class="section-title">${t("A conferir")} <span class="num">${num(review.length)}</span></p>
        <p class="tag-note">${t("O sistema achou estes endereços. Diga se são seus.")}</p>
        <ul class="own-addr-list" id="own-addr-review">${review.map(row)}</ul>` : ""}
      ${notMine.length ? html`<details class="own-addr-not" id="own-addr-not" ${showNot ? "open" : ""}>
        <summary>${tn(notMine.length, "{n} endereço que você disse que não é seu", "{n} endereços que você disse que não são seus")}</summary>
        <ul class="own-addr-list">${notMine.map(row)}</ul>
      </details>` : ""}
      <form class="own-addr-add" id="own-addr-add">
        <input type="text" id="own-addr-new" value="${typed}" autocomplete="off" autocapitalize="none" spellcheck="false"
          aria-label="${t("Outro endereço seu")}" placeholder="${example ? t("outro endereço seu, ex.: {example}", { example }) : t("outro endereço seu")}">
        <button class="btn sm" type="submit">${t("Adicionar")}</button>
      </form>
      <p class="tag-note">${help} ${t("Pode colar vários de uma vez, separados por vírgula ou espaço.")}</p>
      ${info.needs_apply || touched ? html`<div class="flag-note own-addr-apply" id="own-addr-apply" role="status">
        <span>${t("As mudanças passam a valer quando as pessoas forem refeitas.")}</span>
        <button class="btn sm" type="button" data-own-addr-apply>${t("Aplicar agora")}</button>
      </div>` : ""}
    </div>`);
  }

  function took(answer, message) {
    info = answer;
    touched = true;
    if (onSeeds) onSeeds(answer.seeds || []);
    draw();
    toast(message);
  }

  async function send(body, message, after = null) {
    if (busy) return;
    busy = true;
    try {
      const answer = await api.post("/api/preferences/me", body);
      if (signal?.aborted) return;
      if (after) after();
      took(answer, typeof message === "function" ? message(answer) : message);
    } catch (err) {
      toast(err.message, "bad");
    } finally {
      busy = false;
    }
  }

  host.addEventListener("submit", (e) => {
    if (e.target.id !== "own-addr-add") return;
    e.preventDefault();
    const input = $("#own-addr-new", host);
    const emails = (input?.value || "").trim();
    if (!emails) { input?.focus(); return; }
    const before = new Set((info?.addresses || []).filter((a) => a.state === "mine").map((a) => a.email));
    send({ action: "add", emails }, (answer) => {
      const n = answer.addresses.filter((a) => a.state === "mine" && !before.has(a.email)).length;
      return n ? tn(n, "Endereço adicionado.", "{n} endereços adicionados.") : t("Estes endereços já estavam na sua lista.");
    }, () => { if (input) input.value = ""; });
  }, { signal });

  host.addEventListener("toggle", (e) => {
    if (e.target.id === "own-addr-not") showNot = e.target.open;
  }, { capture: true, signal });

  host.addEventListener("click", (e) => {
    const say = e.target.closest("[data-own-addr]");
    if (say) {
      const mine = say.dataset.ownAddr === "mine";
      send({ action: mine ? "mine" : "not_mine", email: say.dataset.email },
        mine ? t("Gravado: este endereço é seu.") : t("Gravado: este endereço não é seu."));
      return;
    }
    if (e.target.closest("[data-own-addr-apply]") && onApply) onApply();
  }, { signal });

  async function refresh({ applied = false } = {}) {
    try {
      const answer = await api.get("/api/preferences/me");
      if (signal?.aborted) return;
      info = answer;
      if (applied) touched = false;
      draw();
    } catch {
      // the list stays as it was; the next visit reads it again
    }
  }

  refresh();
  return { refresh };
}
