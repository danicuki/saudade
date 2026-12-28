// "Seus dados neste computador" (Preferences, in the desktop app only): where everything is
// kept, a button that opens the folder, and "erase everything and start over". Nothing here is
// offered when the pages come from a terminal's server or from a developer's checkout.
import { $, api, currentTag, html, icon, mount, ownsData, t, toast } from "../lib.js";

// What the server takes as "yes, erase": a fixed code, never the word the person types.
const ERASE_CODE = "erase-everything";

function fmtSize(bytes) {
  const b = Math.max(0, Number(bytes || 0));
  const fmt = (n, digits) => new Intl.NumberFormat(currentTag(), { maximumFractionDigits: digits }).format(n);
  if (b >= 1024 ** 3) return t("{n} GB", { n: fmt(b / 1024 ** 3, 1) });
  if (b >= 1024 ** 2) return t("{n} MB", { n: fmt(b / 1024 ** 2, 1) });
  return t("{n} KB", { n: fmt(Math.max(1, Math.round(b / 1024)), 0) });
}

/** Draw the card into `host`. `signal` aborts what is pending when the screen is left. */
export async function mountOwnData(host, signal) {
  if (!host || !ownsData()) return;
  let info;
  try {
    info = await api.get("/api/desktop/data");
  } catch {
    return;   // not the app's own folder after all: no card
  }
  if (signal?.aborted) return;
  let asking = false;
  let leaving = false;

  const word = () => t("APAGAR");

  function draw() {
    if (leaving) {
      mount(host, html`<section class="card own-data" id="own-data" role="status">
        <div class="card-head"><h2>${t("Seus dados neste computador")}</h2></div>
        <p>${t("O Saudade vai fechar agora e apagar tudo. Depois ele abre de novo, como no primeiro dia. Se não abrir sozinho, abra pelo ícone.")}</p>
      </section>`);
      return;
    }
    mount(host, html`<section class="card own-data" id="own-data">
      <div class="card-head"><h2>${t("Seus dados neste computador")}</h2></div>
      <p>${t("Tudo o que o Saudade sabe fica numa pasta só, neste computador: a base, as suas decisões, as cópias de segurança e os arquivos que você trouxe.")}</p>
      <div class="own-data-where">
        <code class="own-data-path" id="own-data-path">${info.folder}</code>
        <span class="tag-note num" id="own-data-size">${t("{size} em disco", { size: fmtSize(info.bytes) })}</span>
        <button class="btn sm" type="button" data-own-open>${icon("external")}${t("Abrir a pasta")}</button>
      </div>
      <p class="tag-note">${t("Apagar o aplicativo não apaga esta pasta: ao instalar de novo, o Saudade continua de onde parou. Para guardar uma cópia, feche o Saudade e copie a pasta inteira.")}</p>
      ${asking ? html`<div class="own-data-confirm" id="own-data-confirm">
        <p class="flag-note">${icon("alert")} <span>${t("Isto apaga a base, as suas decisões (quem é a mesma pessoa, papéis, relações), as cópias de segurança e os arquivos que você trouxe para o Saudade. Os arquivos originais que você baixou em outras pastas não são tocados. Não dá para desfazer.")}</span></p>
        <label class="own-data-word">
          <span>${t("Para confirmar, escreva {word}:", { word: word() })}</span>
          <input type="text" id="own-data-word" autocomplete="off" autocapitalize="characters" spellcheck="false">
        </label>
        <div class="own-data-actions">
          <button class="btn danger" type="button" data-own-erase disabled>${icon("x")}${t("Apagar tudo e fechar o Saudade")}</button>
          <button class="btn ghost" type="button" data-own-cancel>${t("Cancelar")}</button>
        </div>
      </div>` : html`<div class="own-data-actions">
        <button class="btn sm danger" type="button" data-own-ask>${icon("x")}${t("Apagar tudo e começar do zero…")}</button>
      </div>`}
    </section>`);
    if (asking) $("#own-data-word", host)?.focus();
  }

  host.addEventListener("input", (e) => {
    if (e.target.id !== "own-data-word") return;
    const typed = e.target.value.trim().toLocaleUpperCase(currentTag());
    $("[data-own-erase]", host).disabled = typed !== word();
  }, { signal });

  host.addEventListener("click", async (e) => {
    if (e.target.closest("[data-own-open]")) {
      api.post("/api/desktop/reveal", {}).catch((err) => toast(err.message, "bad"));
      return;
    }
    if (e.target.closest("[data-own-ask]")) { asking = true; draw(); return; }
    if (e.target.closest("[data-own-cancel]")) { asking = false; draw(); return; }
    const erase = e.target.closest("[data-own-erase]");
    if (!erase || erase.disabled) return;
    erase.disabled = true;
    try {
      await api.post("/api/desktop/start-over", { confirm: ERASE_CODE });
      leaving = true;
      draw();
    } catch (err) {
      toast(err.message, "bad");
      erase.disabled = false;
    }
  }, { signal });

  draw();
}
