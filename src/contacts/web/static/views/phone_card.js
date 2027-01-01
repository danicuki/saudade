// "iPhone" (Preferences): open the door to the owner's iPhone app, show the code that pairs a
// phone, and the phones that have access. Each change is written at once (docs/IPHONE.md).
import { $, api, copyText, currentTag, html, icon, mount, raw, t, toast } from "../lib.js";

const POLL_MS = 2000;

const day = (seconds) => new Intl.DateTimeFormat(currentTag(), { dateStyle: "medium", timeStyle: "short" })
  .format(new Date(seconds * 1000));

/** Draw the card into `host`; answers whether there is one (the demonstration has none).
 *  `signal` aborts what is pending when the screen is left. */
export async function mountPhoneCard(host, signal) {
  let info;
  try {
    info = await api.get("/api/phone");
  } catch {
    return false;
  }
  if (signal.aborted || info.demo) return false;
  let pairing = null;       // { link, svg, until } while a code is on the screen
  let timer = 0;
  let busy = false;

  signal.addEventListener("abort", () => clearTimeout(timer));

  const problem = () => {
    if (!info.on || info.open) return "";
    return info.error === "port"
      ? t("A porta {port} está ocupada por outro programa neste computador. Feche-o e ligue de novo.", { port: info.port })
      : t("Não consegui abrir o acesso neste computador.");
  };

  const code = () => html`<div class="phone-code" id="phone-code">
    <div class="phone-qr" role="img" aria-label="${t("Código QR para emparelhar o iPhone")}">${raw(pairing.svg)}</div>
    <div class="phone-code-text">
      <p><strong>${t("Abra o Saudade no iPhone e aponte a câmera para este código.")}</strong></p>
      <p class="tag-note">${t("Vale para um telefone só, até {when}. Quem ler este código vê tudo o que você vê aqui: não o mostre a ninguém.", { when: day(pairing.until) })}</p>
      <p class="tag-note">${t("O telefone precisa estar na mesma rede que este computador, ou numa rede privada sua (a Tailscale, por exemplo). Se ele não encontrar o computador, veja se o firewall daqui deixa entrar a porta {port}.", { port: info.port })}</p>
      <div class="phone-actions">
        <button class="btn sm" type="button" data-phone-copy>${icon("copy")}${t("Copiar o link")}</button>
        <button class="btn ghost sm" type="button" data-phone-hide>${t("Fechar")}</button>
      </div>
    </div>
  </div>`;

  const row = (p) => html`<li class="phone-row">
    <span><strong>${p.name}</strong> <span class="tag-note">${t("usado pela última vez em {when}", { when: day(p.seen || p.created) })}</span></span>
    <button class="btn ghost sm" type="button" data-phone-remove="${p.id}" data-name="${p.name}">${t("Remover")}</button>
  </li>`;

  function draw() {
    mount(host, html`<section class="card phone-card" id="phone-card">
      <div class="card-head"><h2>iPhone</h2></div>
      <p>${t("Use o Saudade no seu iPhone, em casa ou longe. Os dados continuam neste computador: o telefone só mostra, por uma ligação cifrada, direto entre os dois.")}</p>
      <label class="check set-switch"><input type="checkbox" data-phone-on ${info.on ? "checked" : ""} ${busy ? "disabled" : ""}>
        <span>${t("Deixar entrar os iPhones que eu emparelhar")}</span></label>
      ${problem() ? html`<p class="flag-note" role="alert">${icon("alert")} <span>${problem()}</span></p>` : ""}
      ${info.open && pairing ? code() : ""}
      ${info.phones.length ? html`<ul class="phone-list">${info.phones.map(row)}</ul>` : ""}
      ${info.open && !pairing ? html`<div class="phone-actions">
        <button class="btn ${info.phones.length ? "" : "primary"}" type="button" data-phone-add ${busy ? "disabled" : ""}>${icon("plus")}${t("Adicionar um iPhone")}</button>
      </div>` : ""}
    </section>`);
  }

  async function change(path, body) {
    if (busy) return null;
    busy = true;
    draw();
    try {
      return await api.post(path, body);
    } catch (err) {
      toast(err.message, "bad");
      return null;
    } finally {
      busy = false;
    }
  }

  // While a code is on the screen: see the phone come in, and take away a code that is too old.
  function watch() {
    clearTimeout(timer);
    if (!pairing || signal.aborted) return;
    timer = setTimeout(async () => {
      const shown = pairing;
      try {
        const now = await api.get("/api/phone");
        if (signal.aborted || pairing !== shown) return;
        const before = new Set(info.phones.map((p) => p.id));
        const came = now.phones.find((p) => !before.has(p.id));
        info = now;
        if (came || !now.waiting) {
          pairing = null;
          draw();
          toast(came ? t("{name} já tem acesso", { name: came.name }) : t("O código venceu. Gere outro para emparelhar."), came ? "good" : "");
          return;
        }
      } catch { /* the server restarts or is busy: ask again */ }
      watch();
    }, POLL_MS);
  }

  host.addEventListener("change", async (e) => {
    if (!e.target.matches("[data-phone-on]")) return;
    const on = e.target.checked;
    pairing = null;
    clearTimeout(timer);
    info = (await change("/api/phone", { on })) || info;
    draw();
  }, { signal });

  host.addEventListener("click", async (e) => {
    if (e.target.closest("[data-phone-add]")) {
      pairing = await change("/api/phone/code", {});
      draw();
      $("[data-phone-hide]", host)?.focus();
      watch();
      return;
    }
    if (e.target.closest("[data-phone-hide]")) { pairing = null; clearTimeout(timer); draw(); return; }
    if (e.target.closest("[data-phone-copy]")) {
      copyText(pairing.link);
      return;
    }
    const remove = e.target.closest("[data-phone-remove]");
    if (!remove || !window.confirm(t("Tirar o acesso de {name}? Para usar de novo, será preciso emparelhar.", { name: remove.dataset.name }))) return;
    info = (await change("/api/phone/remove", { id: remove.dataset.phoneRemove })) || info;
    draw();
  }, { signal });

  draw();
  return true;
}
