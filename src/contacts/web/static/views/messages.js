// Messages (#/messages): browse and search conversations across email and every messenger,
// filter by source (with live facets), person, text, period, direction, and groups.
// Message text never touches innerHTML: excerpts, subjects, and bodies are mounted strictly
// as DOM Text nodes and <mark> elements.
import { personAvatar } from "../context.js";
import {
  $, $$, api, bindPager, CHANNEL_LABEL, currentTag, date, debounce, empty, formatVoiceDuration,
  hashQuery, html, icon, monthYear, mount, N_, num, pagerHtml, setHashQuery, t, tHtml, tn, toast,
  vocab, voiceSampleLabel,
} from "../lib.js";
import { mountVoiceCard } from "./voice_card.js";

const SOURCES = ["email", "whatsapp", "signal", "telegram", "facebook", "linkedin", "twitter", "instagram", "icq"];
const SOURCE_SET = new Set(SOURCES);
const DIRS = new Set(["", "enviadas", "recebidas"]);
const GROUPS = new Set(["", "incluir", "excluir", "so"]);
const VOICE_MODES = new Set(["1", "audio"]);   // voice messages only; only those with their audio
const DATE_RE = /^\d{4}(?:-(?:0[1-9]|1[0-2]))?$/;
const PAGE_SIZE = 50;
const THREAD_WINDOW = 100;
const EMAIL_CLIP = 4000;
const DESKTOP_MQ = "(min-width: 861px)";

const KIND_LABEL = vocab({
  voice: N_("mensagem de voz"),
  media: N_("foto ou arquivo"),
  sticker: N_("figurinha"),
  call: N_("ligação"),
  contact: N_("contato compartilhado"),
  deleted: N_("mensagem apagada"),
  other: N_("outro item"),
});

let probeAudioEl = null;
function browserCanPlayAudio(mime) {
  if (!mime || typeof document === "undefined") return false;
  if (!probeAudioEl) probeAudioEl = document.createElement("audio");
  if (typeof probeAudioEl.canPlayType !== "function") return false;
  return Boolean(probeAudioEl.canPlayType(String(mime)));
}

// ---------------------------------------------------------------- safe text & <mark> nodes

const MN_RE = /\p{Mn}/gu;
const FOLD_EXTRA = { "\u00b5": "\u03bc", "\u017f": "s", "\u1e9b": "s" };

function foldChar(ch) {
  const stripped = ch.normalize("NFD").replace(MN_RE, "");
  if (!stripped) return "";
  let out = "";
  for (const c of stripped.toLowerCase()) {
    out += FOLD_EXTRA[c] || c;
  }
  return out;
}

function foldWithMap(str) {
  let folded = "";
  const map = [];
  for (let i = 0; i < str.length;) {
    const cp = str.codePointAt(i);
    const ch = String.fromCodePoint(cp);
    const base = cp < 128 ? ch.toLowerCase() : foldChar(ch);
    for (let k = 0; k < base.length; k++) map.push(i);
    folded += base;
    i += ch.length;
  }
  map.push(str.length);
  return { folded, map };
}

/** Populate `node` with plain Text nodes and <mark> elements around `query` matches (never innerHTML). */
export function fillHighlighted(node, value, query = "") {
  if (!node) return;
  node.replaceChildren();
  const str = String(value ?? "");
  if (!str) return;
  const needle = foldWithMap(String(query ?? "").trim()).folded;
  if (!needle) {
    node.append(document.createTextNode(str));
    return;
  }
  const { folded, map } = foldWithMap(str);
  let cursorFold = 0;
  let cursorOrig = 0;
  while (cursorFold < folded.length) {
    const hit = folded.indexOf(needle, cursorFold);
    if (hit < 0) break;
    const origStart = map[hit];
    const origEnd = map[Math.min(map.length - 1, hit + needle.length)];
    if (origStart > cursorOrig) {
      node.append(document.createTextNode(str.slice(cursorOrig, origStart)));
    }
    if (origEnd > origStart) {
      const mark = document.createElement("mark");
      mark.append(document.createTextNode(str.slice(origStart, origEnd)));
      node.append(mark);
      cursorOrig = origEnd;
    }
    cursorFold = hit + Math.max(1, needle.length);
  }
  if (cursorOrig < str.length) {
    node.append(document.createTextNode(str.slice(cursorOrig)));
  }
}

// ---------------------------------------------------------------- local date/time formatting

function localDayKey(ts) {
  if (!ts) return "";
  const dt = new Date(ts * 1000);
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
}

function formatLocalDay(ts) {
  if (!ts) return "";
  return new Intl.DateTimeFormat(currentTag(), { day: "numeric", month: "long", year: "numeric" }).format(new Date(ts * 1000));
}

function formatLocalTime(ts) {
  if (!ts) return "";
  return new Intl.DateTimeFormat(currentTag(), { hour: "2-digit", minute: "2-digit" }).format(new Date(ts * 1000));
}

function formatDateSpan(firstDay, lastDay) {
  if (!firstDay && !lastDay) return "–";
  if (!firstDay || firstDay === lastDay) return date(lastDay || firstDay);
  if (!lastDay) return date(firstDay);
  return `${date(firstDay)} – ${date(lastDay)}`;
}

// ---------------------------------------------------------------- hash state

function readHashState() {
  const q = hashQuery();
  const rawSrc = (q.get("source") || "").split(",").map((s) => s.trim().toLowerCase()).filter((s) => SOURCE_SET.has(s));
  const sources = [...new Set(rawSrc)];
  const pessoa = (q.get("person") || "").trim();
  const text = (q.get("q") || "").trim().slice(0, 200);
  const deRaw = (q.get("from") || "").trim();
  const ateRaw = (q.get("to") || "").trim();
  const de = DATE_RE.test(deRaw) ? deRaw : "";
  const ate = DATE_RE.test(ateRaw) ? ateRaw : "";
  const dirRaw = (q.get("dir") || "").trim();
  const dir = DIRS.has(dirRaw) ? dirRaw : "";
  const grpRaw = (q.get("groups") || "").trim();
  const grupos = GROUPS.has(grpRaw) && grpRaw !== "incluir" ? grpRaw : "";
  const vozRaw = (q.get("voice") || "").trim();
  const voz = VOICE_MODES.has(vozRaw) ? vozRaw : "";
  const rawPage = Number.parseInt(q.get("page") || "1", 10);
  const page = Number.isFinite(rawPage) && rawPage > 1 ? rawPage : 1;
  const conversa = (q.get("thread") || "").trim();
  // A moment inside the conversation (an epoch second), as Rewind links give it. It is read
  // but never written back (toHashParams): the first click inside Messages drops it. A number
  // too long to be a moment is ignored, as anything that is no number.
  const atRaw = (q.get("at") || "").trim();
  const at = /^\d{1,12}$/.test(atRaw) ? atRaw : "";
  return { sources, pessoa, q: text, de, ate, dir, grupos, voz, page, conversa, at };
}

function listKeyOf(st) {
  return JSON.stringify([st.sources, st.pessoa, st.q, st.de, st.ate, st.dir, st.grupos, st.voz, st.page]);
}

function toHashParams(st) {
  return {
    source: st.sources.length ? st.sources.join(",") : "",
    person: st.pessoa || "",
    q: st.q || "",
    from: st.de || "",
    to: st.ate || "",
    dir: st.dir || "",
    groups: st.grupos && st.grupos !== "incluir" ? st.grupos : "",
    voice: st.voz || "",
    page: st.page > 1 ? String(st.page) : "",
    thread: st.conversa || "",
  };
}

function hasAnyFilter(st) {
  return Boolean(st.sources.length || st.pessoa || st.q || st.de || st.ate || st.dir || st.grupos || st.voz);
}

function dateStartNum(val) {
  if (!val) return null;
  const [y, m] = val.split("-");
  return Number(y) * 100 + Number(m || 1);
}

function dateEndNum(val) {
  if (!val) return null;
  const [y, m] = val.split("-");
  return Number(y) * 100 + Number(m || 12);
}

// ---------------------------------------------------------------- templates

function personMiniMeta(row, mini) {
  const parts = [];
  const org = mini?.linkedin?.org || mini?.work?.[0]?.org || "";
  if (org) parts.push(org);
  if (mini?.first && mini?.last) {
    const y0 = mini.first.slice(0, 4);
    const y1 = mini.last.slice(0, 4);
    parts.push(y0 === y1 ? y0 : `${y0}–${y1}`);
  }
  const msgs = (mini?.n_mail || 0) + (mini?.n_chat || 0);
  if (msgs) parts.push(tn(msgs, "{n} mensagem", "{n} mensagens"));
  else if (mini?.n_groups) parts.push(tn(mini.n_groups, "{n} grupo", "{n} grupos"));
  return parts.join(" · ");
}

function personSuggestionsHtml(items) {
  if (!items) return "";
  if (!items.length) {
    return html`<div class="msg-person-menu"><div class="msg-person-empty muted small">${t("Nenhuma pessoa encontrada.")}</div></div>`;
  }
  return html`<div class="msg-person-menu" role="listbox">${items.map((item) => {
    const meta = personMiniMeta(item, item.mini);
    return html`<button type="button" class="msg-person-opt" role="option" data-pick-person="${item.uid}">
      ${personAvatar({ ...(item.mini || {}), uid: item.uid, has_photo: item.has_photo, circle: item.circle, today: item.today, peak: item.peak }, item.name, item.main_role, "sm")}
      <span class="msg-person-opt-body">
        <strong class="msg-person-opt-name">${item.name || item.hint || t("(sem nome)")}</strong>
        ${meta ? html`<span class="muted small">${meta}</span>` : ""}
      </span>
    </button>`;
  })}</div>`;
}

function sourceChipsHtml(st, facets) {
  const allCount = SOURCES.reduce((acc, src) => acc + (facets?.[src] || 0), 0);
  const allOn = st.sources.length === 0;
  return html`<div class="msg-sources" role="group" aria-label="${t("Filtrar por fonte")}">
    <button type="button" class="msg-src-chip ${allOn ? "on" : ""}" data-src-all aria-pressed="${allOn ? "true" : "false"}">
      <span>${t("Todas")}</span><span class="count num">${num(allCount)}</span>
    </button>
    ${SOURCES.map((src) => {
      const n = facets?.[src] || 0;
      const on = st.sources.includes(src);
      return html`<button type="button" class="msg-src-chip ${on ? "on" : ""} ${!n && !on ? "zero" : ""}"
        data-src="${src}" aria-pressed="${on ? "true" : "false"}">
        <i class="dot k-${src}"></i><span>${CHANNEL_LABEL[src] || src}</span><span class="count num">${num(n)}</span>
      </button>`;
    })}
  </div>`;
}

function filtersInnerHtml(st, threadsData) {
  const facets = threadsData?.facets || {};
  const activePerson = threadsData?.person || (st.pessoa ? { uid: st.pessoa, name: st.pessoa } : null);
  return html`${sourceChipsHtml(st, facets)}
    <div class="msg-controls-row">
      <div class="search msg-search">
        ${icon("search")}
        <input type="search" id="msg-q" value="${st.q}" maxlength="200"
          placeholder="${t("Buscar nas mensagens…")}" aria-label="${t("Buscar nas mensagens")}">
      </div>

      <div class="msg-person-box" id="msg-person-box">
        ${activePerson ? html`<span class="msg-person-pill">
          ${icon("people")}
          <a class="msg-person-pill-name" href="#/p/${encodeURIComponent(activePerson.uid)}">${activePerson.name || t("(sem nome)")}</a>
          <button type="button" class="msg-pill-clear" id="msg-person-clear"
            title="${t("Remover filtro de pessoa")}" aria-label="${t("Remover filtro de pessoa")}">${icon("x")}</button>
        </span>` : html`<div class="msg-person-input-wrap">
          ${icon("people")}
          <input type="text" id="msg-person-q" autocomplete="off"
            placeholder="${t("Filtrar por pessoa…")}" aria-label="${t("Filtrar por pessoa")}">
          <div id="msg-person-results"></div>
        </div>`}
      </div>

      <div class="msg-dates">
        <label class="msg-date-field">
          <span class="muted small">${t("De")}</span>
          <input type="text" id="msg-de" value="${st.de}" maxlength="7" inputmode="numeric"
            placeholder="${t("AAAA-MM")}" aria-label="${t("Data inicial (AAAA ou AAAA-MM)")}">
        </label>
        <label class="msg-date-field">
          <span class="muted small">${t("Até")}</span>
          <input type="text" id="msg-ate" value="${st.ate}" maxlength="7" inputmode="numeric"
            placeholder="${t("AAAA-MM")}" aria-label="${t("Data final (AAAA ou AAAA-MM)")}">
        </label>
      </div>
    </div>

    <div class="msg-toggles-row">
      <div class="msg-toggle-group">
        <span class="filter-group-label muted small">${t("Direção")}</span>
        <div class="seg" role="group" aria-label="${t("Direção")}">
          <button type="button" data-dir="" class="${!st.dir ? "on" : ""}">${t("Todas")}</button>
          <button type="button" data-dir="enviadas" class="${st.dir === "enviadas" ? "on" : ""}">${t("Enviadas")}</button>
          <button type="button" data-dir="recebidas" class="${st.dir === "recebidas" ? "on" : ""}">${t("Recebidas")}</button>
        </div>
      </div>

      <div class="msg-toggle-group">
        <span class="filter-group-label muted small">${t("Grupos")}</span>
        <div class="seg" role="group" aria-label="${t("Grupos")}">
          <button type="button" data-grupos="" class="${!st.grupos ? "on" : ""}">${t("Incluir")}</button>
          <button type="button" data-grupos="excluir" class="${st.grupos === "excluir" ? "on" : ""}">${t("Excluir")}</button>
          <button type="button" data-grupos="so" class="${st.grupos === "so" ? "on" : ""}">${t("Só grupos")}</button>
        </div>
      </div>

      ${st.voz || threadsData?.voice?.messages ? html`<div class="msg-toggle-group" id="msg-voice-filter">
        <span class="filter-group-label muted small">${t("Voz")}</span>
        <div class="seg" role="group" aria-label="${t("Mensagens de voz")}">
          <button type="button" data-voz="" class="${!st.voz ? "on" : ""}">${t("Tudo")}</button>
          <button type="button" data-voz="1" class="${st.voz === "1" ? "on" : ""}"
            title="${t("Só as conversas com mensagens de voz, uma mensagem de voz por vez")}">${t("Só voz")}</button>
          ${st.voz === "audio" || threadsData?.voice?.audio ? html`<button type="button" data-voz="audio" class="${st.voz === "audio" ? "on" : ""}"
            title="${t("Só as mensagens de voz que vieram com o arquivo de áudio e podem ser ouvidas aqui")}">${t("Com áudio")}</button>` : ""}
        </div>
        ${!st.voz && threadsData?.voice?.audio ? html`<a class="btn ghost sm" id="msg-voice-sources-link" href="#/sources" title="${t("Transcrever mensagens de voz em Fontes")}">${icon("mic")}${t("Transcrever…")}</a>` : ""}
      </div>` : ""}

      ${hasAnyFilter(st) ? html`<button type="button" class="btn ghost sm" id="msg-clear-filters">${icon("x")}${t("Limpar filtros")}</button>` : ""}
    </div>`;
}

function threadListPaneHtml(threadsData, openId) {
  if (!threadsData) {
    return html`<div class="loading">${t("Carregando…")}</div>`;
  }
  const list = threadsData.threads || [];
  if (!list.length) {
    return empty(
      t("Nenhuma conversa encontrada."),
      t("Experimente mudar os filtros ou limpar a busca."),
    );
  }
  const pager = threadsData.total > threadsData.size
    ? html`<div class="pager msg-list-pager" id="msg-pager">${pagerHtml({
        page: threadsData.page,
        size: threadsData.size,
        total: threadsData.total,
        count: list.length,
      })}</div>`
    : "";

  return html`<ul class="msg-thr-list" role="listbox" aria-label="${t("Conversas")}">
    ${list.map((thr, idx) => {
      const isOpen = thr.id === openId;
      const who = thr.is_group
        ? html`<span class="msg-thr-name">${icon("group")}${thr.title || t("Grupo sem nome")}</span>`
        : thr.person?.uid
          ? html`<span class="msg-thr-name"><a class="msg-person-link" href="#/p/${encodeURIComponent(thr.person.uid)}">${thr.person.name || thr.title || t("(sem nome)")}</a>${thr.participants?.length > 1 ? html`<span class="muted small"> +${num(thr.participants.length - 1)}</span>` : ""}</span>`
          : html`<span class="msg-thr-name">${thr.title || t("(sem nome)")}</span>`;

      return html`<li class="msg-thr-item ${isOpen ? "active" : ""}" data-open-thread="${thr.id}"
        role="option" tabindex="0" aria-selected="${isOpen ? "true" : "false"}">
        <div class="msg-thr-top">
          ${who}
          <span class="msg-src-badge"><i class="dot k-${thr.source}"></i>${CHANNEL_LABEL[thr.source] || thr.source}</span>
        </div>
        ${thr.subject ? html`<div class="msg-thr-subj" data-thr-subj="${idx}"></div>` : ""}
        <div class="msg-thr-snip ${thr.snippet ? "" : "muted italic"}" data-thr-snip="${idx}"></div>
        <div class="msg-thr-foot muted small">
          <span class="num">${tn(thr.count, "{n} mensagem", "{n} mensagens")}</span>
          <span aria-hidden="true">·</span>
          <span class="num">${formatDateSpan(thr.first_day, thr.last_day)}</span>
        </div>
      </li>`;
    })}
  </ul>${pager}`;
}

function hydrateThreadListText(root, threadsData, q) {
  const list = threadsData?.threads || [];
  list.forEach((thr, idx) => {
    if (thr.subject) {
      fillHighlighted($(`[data-thr-subj="${idx}"]`, root), thr.subject, q);
    }
    const snipNode = $(`[data-thr-snip="${idx}"]`, root);
    if (!snipNode) return;
    if (thr.snippet) {
      fillHighlighted(snipNode, thr.snippet, q);
    } else if (thr.snippet_kind === "voice") {
      snipNode.replaceChildren(document.createTextNode(voiceSampleLabel(thr.snippet_seconds)));
    } else if (thr.snippet_kind && thr.snippet_kind !== "text") {
      snipNode.replaceChildren(document.createTextNode(KIND_LABEL[thr.snippet_kind] || KIND_LABEL.other));
    } else {
      snipNode.replaceChildren(document.createTextNode(t("(sem texto)")));
    }
  });
}

function addrPersonHtml(addr) {
  if (!addr) return t("Desconhecido");
  if (addr.is_me) return addr.name ? `${addr.name} (${t("você")})` : t("você");
  const labelText = addr.name || addr.email || t("Desconhecido");
  if (addr.uid) {
    return html`<a href="#/p/${encodeURIComponent(addr.uid)}">${labelText}</a>`;
  }
  return labelText;
}

function readerPaneHtml(thread, { loadingThread, errThread, q, voz, hitIndex, expandedEmails, personUid, personName, showAllPeople, hadOtherPeople }) {
  const backBtn = html`<button type="button" class="btn sm msg-back-btn" id="msg-back">
    ${icon("arrowLeft")}${t("Voltar para a lista")}
  </button>`;

  if (loadingThread) {
    return html`<div class="msg-reader-mobile-top">${backBtn}</div><div class="loading">${t("Carregando…")}</div>`;
  }
  if (errThread) {
    return html`<div class="msg-reader-mobile-top">${backBtn}</div>
      <div class="empty error-box">${icon("alert")}<p>${errThread}</p></div>`;
  }
  if (!thread) {
    return html`<div class="empty msg-reader-empty">
      ${icon("messages")}
      <p>${t("Escolha uma conversa à esquerda para ler as mensagens.")}</p>
    </div>`;
  }

  const msgs = thread.messages || [];
  const activeMonth = msgs.length
    ? new Date(msgs[0].ts * 1000).toISOString().slice(0, 7)
    : "";
  const matches = thread.matches || [];
  const seeking = Boolean(q || voz);   // a search text, or the voice filter: both walk hits
  const currentHitId = seeking && matches[hitIndex] ? matches[hitIndex].id : null;

  const titleNode = thread.is_group
    ? html`<div class="msg-reader-who">
        ${icon("group")}
        <div>
          <h2>${thread.title || t("Grupo sem nome")}</h2>
          ${thread.n_members ? html`<p class="muted small">${tn(thread.n_members, "{n} participante", "{n} participantes")}</p>` : ""}
        </div>
      </div>`
    : thread.person?.uid
      ? html`<div class="msg-reader-who">
          ${personAvatar(thread.person, thread.person.name || thread.title, null, "sm")}
          <div>
            <h2><a href="#/p/${encodeURIComponent(thread.person.uid)}">${thread.person.name || thread.title || t("(sem nome)")}</a></h2>
            ${thread.source === "email" && thread.participants?.length > 1
              ? html`<p class="muted small">${thread.participants.slice(1).map((p, i) => html`${i ? ", " : ""}${p.uid ? html`<a href="#/p/${encodeURIComponent(p.uid)}">${p.name || p.email}</a>` : (p.name || p.email)}`)}</p>`
              : ""}
          </div>
        </div>`
      : html`<div class="msg-reader-who"><div><h2>${thread.title || t("(sem nome)")}</h2></div></div>`;

  const items = [];
  let prevDay = "";
  msgs.forEach((m, idx) => {
    const dayKey = localDayKey(m.ts);
    if (dayKey && dayKey !== prevDay) {
      prevDay = dayKey;
      items.push(html`<div class="msg-day-sep"><span>${formatLocalDay(m.ts)}</span></div>`);
    }
    const isHit = currentHitId !== null && m.id === currentHitId;
    if (thread.source === "email") {
      const toList = m.to?.length
        ? m.to.map((rcpt, i) => html`${i ? ", " : ""}${addrPersonHtml(rcpt)}`)
        : [m.from_me ? t("destinatário") : t("você")];
      const clipped = m.text && m.text.length > EMAIL_CLIP && !expandedEmails.has(m.id);
      items.push(html`<article class="msg-email ${m.from_me ? "mine" : "theirs"} ${isHit ? "is-hit" : ""}" data-msg-id="${m.id}">
        <header class="msg-email-head">
          <div class="msg-email-subj" data-msg-subj="${idx}"></div>
          <div class="msg-email-meta small">
            <span class="msg-email-fromto">${addrPersonHtml(m.from)} <span class="muted" aria-hidden="true">→</span> ${toList}</span>
            <span class="msg-email-right muted">
              <time class="num">${formatLocalTime(m.ts)}</time>
              ${m.gmail ? html`<a class="gmail-link" href="${m.gmail}" target="_blank" rel="noreferrer noopener"
                title="${t("abrir esta conversa no Gmail (só no seu navegador)")}">${t("abrir no Gmail")} ${icon("external")}</a>` : ""}
            </span>
          </div>
        </header>
        <div class="msg-text msg-email-body" data-msg-body="${idx}"></div>
        ${clipped ? html`<div class="msg-email-more">
          <button type="button" class="btn ghost sm" data-expand-msg="${m.id}">${t("Mostrar tudo")}</button>
        </div>` : ""}
      </article>`);
    } else {
      const showSender = thread.is_group && !m.from_me;
      const senderNode = showSender
        ? (m.sender?.uid
            ? html`<a class="msg-sender" href="#/p/${encodeURIComponent(m.sender.uid)}">${m.sender.name || t("Participante")}</a>`
            : html`<span class="msg-sender">${m.sender?.name || t("Participante")}</span>`)
        : "";
      const isVoice = m.kind === "voice";
      let voiceBlock = "";
      if (isVoice) {
        const dur = formatVoiceDuration(m.seconds);
        const hasAudio = Boolean(m.has_file && m.sha256);
        const headText = hasAudio
          ? (dur ? t("Mensagem de voz · {duration}", { duration: dur }) : t("Mensagem de voz"))
          : (dur
              ? t("Mensagem de voz · {duration} · o áudio não veio neste arquivo", { duration: dur })
              : t("Mensagem de voz · o áudio não veio neste arquivo"));
        if (hasAudio) {
          const voiceUrl = `/api/voice/${encodeURIComponent(m.sha256)}`;
          const fallbackLink = !browserCanPlayAudio(m.mime);
          // A format this browser does not play is saved, not opened: the app's own window is the
          // only one it has, and a link to the file would take the person away from the screen.
          const voiceFileName = `voice-${String(m.sha256).slice(0, 8)}${m.ext ? `.${m.ext}` : ""}`;
          voiceBlock = html`<div class="msg-voice">
            <div class="msg-voice-head">${icon("mic")}<span>${headText}</span></div>
            <audio class="msg-voice-player" controls preload="none" src="${voiceUrl}"></audio>
            ${fallbackLink ? html`<a class="msg-voice-open small" href="${voiceUrl}" download="${voiceFileName}">${icon("download")}${t("Baixar o áudio")}</a>` : ""}
          </div>`;
        } else {
          voiceBlock = html`<div class="msg-voice msg-voice-missing">
            <div class="msg-voice-head">${icon("mic")}<span>${headText}</span></div>
          </div>`;
        }
      }
      const nonText = !isVoice && m.kind && m.kind !== "text"
        ? html`<span class="msg-kind-pill">${KIND_LABEL[m.kind] || KIND_LABEL.other}</span>`
        : "";
      items.push(html`<div class="msg-row ${m.from_me ? "mine" : "theirs"}" data-msg-id="${m.id}">
        <div class="msg-bubble ${isVoice ? "is-voice" : ""} ${isHit ? "is-hit" : ""}">
          ${senderNode}
          ${voiceBlock}
          ${nonText}
          ${m.text ? html`<div class="msg-text" data-msg-body="${idx}"></div>` : ""}
          ${isVoice && m.transcript ? html`<div class="msg-voice-tr">
            <div class="msg-text msg-voice-tr-text" data-msg-transcript="${idx}"></div>
            <span class="msg-voice-tr-note">${t("transcrito neste computador")}</span>
          </div>` : ""}
          <time class="msg-time muted num">${formatLocalTime(m.ts)}</time>
        </div>
      </div>`);
    }
  });

  const hiddenOther = Number(thread.hidden_other_people || 0);
  let scopeNote = "";
  if (personUid && hiddenOther > 0) {
    const showBtn = html`<button type="button" class="link-btn" id="msg-show-all">${t("mostrar")}</button>`;
    scopeNote = html`<p class="msg-scope-note" id="msg-scope-note">${tn(
      hiddenOther,
      "{n} mensagem desta conversa é com outras pessoas: {action}",
      "{n} mensagens desta conversa são com outras pessoas: {action}",
      { action: showBtn },
    )}</p>`;
  } else if (personUid && showAllPeople && hadOtherPeople) {
    const matchedParticipant = thread.participants?.find((p) => p.uid === personUid);
    const filteredName = personName
      || (thread.person?.uid === personUid ? thread.person.name : "")
      || matchedParticipant?.name
      || t("(sem nome)");
    const onlyBtn = html`<button type="button" class="link-btn" id="msg-show-person">${t(
      "mostrar só as mensagens com {name}",
      { name: filteredName },
    )}</button>`;
    scopeNote = html`<p class="msg-scope-note" id="msg-scope-note">${tHtml("Mostrando toda a conversa: {action}", { action: onlyBtn })}</p>`;
  }

  return html`<header class="msg-reader-head">
    <div class="msg-reader-top">
      ${backBtn}
      ${titleNode}
      <div class="msg-reader-badges">
        <span class="msg-src-badge"><i class="dot k-${thread.source}"></i>${CHANNEL_LABEL[thread.source] || thread.source}</span>
        <span class="muted small num">${tn(thread.total, "{n} mensagem", "{n} mensagens")}</span>
      </div>
    </div>

    ${(thread.months?.length > 1 || (seeking && matches.length)) ? html`<div class="msg-reader-bar">
      ${thread.months?.length > 1 ? html`<label class="msg-month-jump">
        <span class="muted small">${t("Ir para")}</span>
        <select id="msg-month" aria-label="${t("Ir para o mês")}">
          ${thread.months.map((ym) => html`<option value="${ym}" ${ym === activeMonth ? "selected" : ""}>${monthYear(ym)}</option>`)}
        </select>
      </label>` : ""}

      ${seeking && matches.length ? html`<div class="msg-hit-nav">
        <span class="small num">${voz && !q
          ? t("Mensagem de voz {cur} de {total}", { cur: num(hitIndex + 1), total: num(thread.total_matches || matches.length) })
          : t("Achado {cur} de {total}", { cur: num(hitIndex + 1), total: num(thread.total_matches || matches.length) })}</span>
        <button type="button" class="btn sm" id="msg-hit-prev" ${matches.length < 2 ? "disabled" : ""}
          title="${t("Achado anterior")}" aria-label="${t("Achado anterior")}">${icon("arrowLeft")}${t("Anterior")}</button>
        <button type="button" class="btn sm" id="msg-hit-next" ${matches.length < 2 ? "disabled" : ""}
          title="${t("Achado seguinte")}" aria-label="${t("Achado seguinte")}">${t("Seguinte")}${icon("arrowRight")}</button>
      </div>` : ""}
    </div>` : ""}
  </header>
  ${scopeNote}

  <div class="msg-stream" id="msg-stream">
    ${thread.has_before && thread.prev_cursor ? html`<div class="msg-cursor-row">
      <button type="button" class="btn sm" id="msg-load-before">${icon("arrowLeft")}${t("Mensagens anteriores")}</button>
    </div>` : ""}

    ${items.length ? items : empty(t("Sem mensagens nesta faixa."))}

    ${thread.has_after && thread.next_cursor ? html`<div class="msg-cursor-row">
      <button type="button" class="btn sm" id="msg-load-after">${t("Mensagens seguintes")}${icon("arrowRight")}</button>
    </div>` : ""}
  </div>`;
}

function hydrateReaderText(root, thread, q, expandedEmails) {
  if (!thread?.messages?.length) return;
  thread.messages.forEach((m, idx) => {
    if (thread.source === "email") {
      const subjEl = $(`[data-msg-subj="${idx}"]`, root);
      if (subjEl) {
        fillHighlighted(subjEl, m.subject || t("(sem assunto)"), q);
      }
      const bodyEl = $(`[data-msg-body="${idx}"]`, root);
      if (bodyEl) {
        const full = m.text || "";
        const shown = full.length > EMAIL_CLIP && !expandedEmails.has(m.id)
          ? `${full.slice(0, EMAIL_CLIP)}…`
          : full;
        fillHighlighted(bodyEl, shown, q);
      }
    } else {
      if (m.text) {
        const bodyEl = $(`[data-msg-body="${idx}"]`, root);
        if (bodyEl) fillHighlighted(bodyEl, m.text, q);
      }
      if (m.kind === "voice" && m.transcript) {
        const trEl = $(`[data-msg-transcript="${idx}"]`, root);
        if (trEl) fillHighlighted(trEl, m.transcript, q);
      }
    }
  });
}

// ---------------------------------------------------------------- main view controller

export async function render(el) {
  let alive = true;
  let state = readHashState();
  let lastListKey = "";
  let threadsData = null;
  let openThreadId = "";
  let openPersonUid = "";
  let showAllPeople = false;
  let hadOtherPeople = false;
  let currentThread = null;
  let loadingThread = false;
  let errThread = "";
  let hitIndex = 0;
  const expandedEmails = new Set();

  let listAc = null;
  let threadAc = null;
  const viewAc = new AbortController();
  let voiceStripMounted = false;
  let voiceStripCtl = null;
  let personSearchSeq = 0;
  let drawnList = null;   // the threadsData on screen, to keep the list's scroll while it is the same
  let shownAt = "";       // the address's moment the open conversation was loaded at, if any

  const isDesktop = () => window.matchMedia(DESKTOP_MQ).matches;
  /** How to open the address's conversation: at the address's moment, when it gives one. */
  const atMoment = (tid) => (state.at && tid === state.conversa ? { around: `${state.at}:0`, scrollTs: Number(state.at) } : {});

  mount(el, html`<div class="page msg-page">
    <div class="page-head">
      <div>
        <h1>${t("Mensagens")}</h1>
        <p class="sub" id="msg-sub">${t("Carregando…")}</p>
      </div>
    </div>
    <div id="msg-filters-slot">
      <section class="card msg-filters ${state.conversa ? "mobile-collapse" : ""}" id="msg-filters-card">
        <div id="msg-filters-body" style="display:contents"></div>
        <div id="msg-voice-host" style="display:none"></div>
      </section>
    </div>
    <div class="msg-split ${state.conversa ? "has-open" : ""}" id="msg-split">
      <section class="card flush msg-list-pane" id="msg-list-pane"></section>
      <section class="card flush msg-reader-pane" id="msg-reader-pane"></section>
    </div>
  </div>`);
  const voiceStrip = $("#msg-voice-host", el);

  bindPager($("#msg-list-pane", el), {
    getPage: () => state.page,
    getTotal: () => threadsData?.total || 0,
    size: PAGE_SIZE,
    onPage: (nextPage) => navigate({ ...state, page: nextPage, conversa: "" }),
  });

  function updateSubtitle() {
    const subEl = $("#msg-sub", el);
    if (!subEl) return;
    if (!threadsData) {
      subEl.textContent = t("Carregando…");
      return;
    }
    const parts = [
      tn(threadsData.total, "{n} conversa", "{n} conversas"),
      state.voz
        ? tn(threadsData.total_messages || 0, "{n} mensagem de voz", "{n} mensagens de voz")
        : tn(threadsData.total_messages || 0, "{n} mensagem", "{n} mensagens"),
    ];
    subEl.textContent = parts.join(" · ");
  }

  function drawFilters() {
    const slot = $("#msg-filters-slot", el);
    const card = $("#msg-filters-card", el);
    const body = $("#msg-filters-body", el);
    if (!slot || !card || !body) return;
    const focusedId = document.activeElement?.id;
    const selStart = document.activeElement?.selectionStart;
    const selEnd = document.activeElement?.selectionEnd;
    card.classList.toggle("mobile-collapse", Boolean(state.conversa));
    mount(body, filtersInnerHtml(state, threadsData));
    if (state.voz) {
      if (voiceStrip) voiceStrip.style.display = "contents";
      if (!voiceStripMounted && voiceStrip) {
        voiceStripMounted = true;
        voiceStripCtl = mountVoiceCard(voiceStrip, viewAc.signal, {
          mode: "strip",
          onDone: () => {
            if (alive) loadList();
          },
        });
      }
    } else if (voiceStrip) {
      const openDlg = $("[data-voice-models-dialog]", voiceStrip);
      if (openDlg?.open) openDlg.close();
      voiceStrip.style.display = "none";
    }
    if (focusedId && (focusedId === "msg-q" || focusedId === "msg-de" || focusedId === "msg-ate")) {
      const input = $(`#${focusedId}`, body);
      if (input) {
        input.focus({ preventScroll: true });
        try { if (selStart != null) input.setSelectionRange(selStart, selEnd); } catch { /* ignore */ }
      }
    }
  }

  function drawList() {
    const pane = $("#msg-list-pane", el);
    if (!pane) return;
    const sameList = drawnList === threadsData;
    const scrolled = $(".msg-thr-list", pane)?.scrollTop || 0;
    mount(pane, threadListPaneHtml(threadsData, openThreadId));
    hydrateThreadListText(pane, threadsData, state.q);
    drawnList = threadsData;
    const list = $(".msg-thr-list", pane);
    if (list) {
      if (sameList) list.scrollTop = scrolled;   // opening a conversation does not move the list
      else {                                     // a new list starts at the top, or where the open conversation is
        const open = $(".msg-thr-item.active", list);
        if (open && open.offsetTop + open.offsetHeight > list.clientHeight) list.scrollTop = open.offsetTop - list.clientHeight / 3;
      }
    }
    const split = $("#msg-split", el);
    if (split) split.classList.toggle("has-open", Boolean(state.conversa));
  }

  function drawReader({ scrollMode = "none", scrollMsgId = null } = {}) {
    const pane = $("#msg-reader-pane", el);
    if (!pane) return;
    mount(pane, readerPaneHtml(currentThread, {
      loadingThread,
      errThread,
      q: state.q,
      voz: state.voz,
      hitIndex,
      expandedEmails,
      personUid: state.pessoa,
      personName: threadsData?.person?.name || "",
      showAllPeople,
      hadOtherPeople,
    }));
    hydrateReaderText(pane, currentThread, state.q, expandedEmails);

    const stream = $("#msg-stream", pane);
    if (!stream) return;
    if (scrollMsgId != null) {
      const target = $(`[data-msg-id="${CSS.escape(String(scrollMsgId))}"]`, stream);
      if (target) {
        if (isDesktop()) {
          const streamRect = stream.getBoundingClientRect();
          const targetRect = target.getBoundingClientRect();
          stream.scrollTop += (targetRect.top - streamRect.top) - (stream.clientHeight / 3);
        } else {
          target.scrollIntoView({ block: "center" });
        }
        return;
      }
    }
    if (scrollMode === "bottom") {
      stream.scrollTop = stream.scrollHeight;
    } else if (scrollMode === "top") {
      stream.scrollTop = 0;
    }
  }

  function navigate(nextState, replace = false) {
    state = { ...nextState, at: "" };   // a choice made here leaves the moment the address came with
    setHashQuery("/messages", toHashParams(state), replace);
    syncFromState();
  }

  async function loadThread(tid, opts = {}) {
    if (!tid) {
      threadAc?.abort();
      openThreadId = "";
      openPersonUid = "";
      showAllPeople = false;
      hadOtherPeople = false;
      currentThread = null;
      loadingThread = false;
      errThread = "";
      drawList();
      drawReader();
      return;
    }
    threadAc?.abort();
    const ac = new AbortController();
    threadAc = ac;
    const activePersonUid = state.pessoa || "";
    const switchingThread = tid !== openThreadId || activePersonUid !== openPersonUid;
    openThreadId = tid;
    openPersonUid = activePersonUid;
    if (switchingThread) {
      expandedEmails.clear();
      hitIndex = 0;
      showAllPeople = false;
      hadOtherPeople = false;
    } else if (opts.showAll !== undefined) {
      showAllPeople = Boolean(opts.showAll);
    }
    shownAt = opts.scrollTs ? String(opts.scrollTs) : "";
    loadingThread = true;
    errThread = "";
    drawList();
    drawReader();

    try {
      const params = {
        id: tid,
        limit: THREAD_WINDOW,
        person: activePersonUid,
        all: activePersonUid && showAllPeople ? "1" : "",
        q: state.q || "",
        voice: state.voz || "",
        before: opts.before || "",
        after: opts.after || "",
        around: opts.around || "",
        month: opts.month || "",
      };
      const res = await api.get("/api/messages/thread", params, { signal: ac.signal });
      if (!alive || ac.signal.aborted) return;
      currentThread = res;
      if (Number(res.hidden_other_people || 0) > 0) {
        hadOtherPeople = true;
      }
      loadingThread = false;
      if (opts.hitIndex != null) {
        hitIndex = opts.hitIndex;
      } else if ((state.q || state.voz) && res.matches?.length) {
        const focusIdx = res.focus_id != null ? res.matches.findIndex((m) => m.id === res.focus_id) : 0;
        hitIndex = focusIdx >= 0 ? focusIdx : 0;
      } else {
        hitIndex = 0;
      }
      // Opened at a moment: the first message from then on (the window's last, if none is later).
      const atMsgId = opts.scrollTs
        ? (res.messages?.find((m) => m.ts >= opts.scrollTs) ?? res.messages?.at(-1))?.id
        : null;
      const focusMsgId = opts.scrollMsgId ?? atMsgId
        ?? ((state.q || state.voz) && res.matches?.[hitIndex] ? res.matches[hitIndex].id : res.focus_id);
      const defaultScroll = opts.scrollMode || (res.source === "email" ? "top" : "bottom");
      drawReader({ scrollMode: defaultScroll, scrollMsgId: focusMsgId });
    } catch (err) {
      if (!alive || ac.signal.aborted) return;
      loadingThread = false;
      currentThread = null;
      errThread = err.message || t("Não foi possível abrir esta conversa.");
      drawReader();
    }
  }

  async function loadList() {
    listAc?.abort();
    const ac = new AbortController();
    listAc = ac;
    const keyNow = listKeyOf(state);
    lastListKey = keyNow;

    try {
      const res = await api.get("/api/messages/threads", {
        source: state.sources.length ? state.sources.join(",") : "",
        person: state.pessoa || "",
        q: state.q || "",
        from: state.de || "",
        to: state.ate || "",
        dir: state.dir || "",
        groups: state.grupos || "",
        voice: state.voz || "",
        page: state.page,
        size: PAGE_SIZE,
      }, { signal: ac.signal });
      if (!alive || ac.signal.aborted) return;
      threadsData = res;
      updateSubtitle();
      drawFilters();

      const desiredThread = state.conversa
        || (isDesktop() && res.threads?.length ? res.threads[0].id : "");
      if (desiredThread) {
        await loadThread(desiredThread, atMoment(desiredThread));
      } else {
        openThreadId = "";
        currentThread = null;
        loadingThread = false;
        errThread = "";
        drawList();
        drawReader();
      }
    } catch (err) {
      if (!alive || ac.signal.aborted) return;
      threadsData = { total: 0, total_messages: 0, page: 1, size: PAGE_SIZE, facets: {}, threads: [] };
      updateSubtitle();
      drawFilters();
      const pane = $("#msg-list-pane", el);
      if (pane) mount(pane, html`<div class="empty error-box">${icon("alert")}<p>${err.message}</p></div>`);
      openThreadId = "";
      currentThread = null;
      drawReader();
    }
  }

  function syncFromState() {
    const split = $("#msg-split", el);
    if (split) split.classList.toggle("has-open", Boolean(state.conversa));
    const nextKey = listKeyOf(state);
    if (nextKey !== lastListKey || !threadsData) {
      loadList();
      return;
    }
    const desired = state.conversa || (isDesktop() && threadsData.threads?.length ? threadsData.threads[0].id : "");
    const moment = atMoment(desired);
    if (desired !== openThreadId || (moment.scrollTs && state.at !== shownAt)) {
      loadThread(desired, moment);
    } else {
      drawList();
    }
  }

  // Person autocomplete using /api/people + /api/people/mini
  const searchPeople = debounce(async (term) => {
    const seq = ++personSearchSeq;
    const box = $("#msg-person-results", el);
    if (!box) return;
    const trimmed = term.trim();
    if (!trimmed) {
      mount(box, "");
      return;
    }
    try {
      const found = await api.get("/api/people", { q: trimmed, size: 8 });
      const rows = found.rows || [];
      const uids = rows.map((r) => r.uid);
      const minis = uids.length ? (await api.get("/api/people/mini", { uids: uids.join(",") })).people : [];
      if (!alive || seq !== personSearchSeq) return;
      const byUid = Object.fromEntries((minis || []).map((m) => [m.uid, m]));
      const target = $("#msg-person-results", el);
      if (target) mount(target, personSuggestionsHtml(rows.map((r) => ({ ...r, mini: byUid[r.uid] }))));
    } catch {
      if (alive && seq === personSearchSeq && $("#msg-person-results", el)) mount($("#msg-person-results", el), "");
    }
  }, 200);

  const debouncedQuery = debounce((val) => {
    if (!alive) return;
    const trimmed = val.trim().slice(0, 200);
    if (trimmed === state.q) return;
    navigate({ ...state, q: trimmed, page: 1, conversa: "" }, true);
  }, 280);

  function applyDateChange() {
    const deInput = $("#msg-de", el);
    const ateInput = $("#msg-ate", el);
    const rawDe = (deInput?.value || "").trim();
    const rawAte = (ateInput?.value || "").trim();
    if (rawDe && !DATE_RE.test(rawDe)) {
      toast(t("Use AAAA ou AAAA-MM na data inicial (ex.: 2002 ou 2002-05)."), "bad");
      if (deInput) deInput.value = state.de;
      return;
    }
    if (rawAte && !DATE_RE.test(rawAte)) {
      toast(t("Use AAAA ou AAAA-MM na data final (ex.: 2003 ou 2003-12)."), "bad");
      if (ateInput) ateInput.value = state.ate;
      return;
    }
    if (rawDe && rawAte && dateStartNum(rawDe) > dateEndNum(rawAte)) {
      toast(t("A data inicial precisa vir antes da data final."), "bad");
      return;
    }
    if (rawDe === state.de && rawAte === state.ate) return;
    navigate({ ...state, de: rawDe, ate: rawAte, page: 1, conversa: "" }, false);
  }

  function stepSearchHit(delta) {
    const matches = currentThread?.matches || [];
    if (!matches.length) return;
    const nextIdx = (hitIndex + delta + matches.length) % matches.length;
    const hit = matches[nextIdx];
    const inLoaded = (currentThread.messages || []).some((m) => m.id === hit.id);
    if (inLoaded) {
      hitIndex = nextIdx;
      drawReader({ scrollMsgId: hit.id });
    } else {
      loadThread(openThreadId, { around: `${hit.ts}:${hit.id}`, hitIndex: nextIdx, scrollMsgId: hit.id });
    }
  }

  // Pause any other playing voice note when starting playback on one
  el.addEventListener("play", (e) => {
    if (e.target?.tagName === "AUDIO") {
      for (const a of $$("audio", el)) {
        if (a !== e.target && !a.paused) a.pause();
      }
    }
  }, true);

  // Event delegation on `el`
  el.addEventListener("input", (e) => {
    if (e.target.id === "msg-q") {
      debouncedQuery(e.target.value);
    } else if (e.target.id === "msg-person-q") {
      searchPeople(e.target.value);
    }
  });

  el.addEventListener("change", (e) => {
    if (e.target.id === "msg-de" || e.target.id === "msg-ate") {
      applyDateChange();
    } else if (e.target.id === "msg-month" && openThreadId) {
      loadThread(openThreadId, { month: e.target.value, scrollMode: "top" });
    }
  });

  el.addEventListener("keydown", (e) => {
    if (e.target.id === "msg-q" && e.key === "Enter") {
      e.preventDefault();
      const trimmed = e.target.value.trim().slice(0, 200);
      navigate({ ...state, q: trimmed, page: 1, conversa: "" }, false);
    } else if ((e.target.id === "msg-de" || e.target.id === "msg-ate") && e.key === "Enter") {
      e.preventDefault();
      applyDateChange();
    } else if (e.target.id === "msg-person-q" && e.key === "Escape") {
      const box = $("#msg-person-results", el);
      if (box) mount(box, "");
    } else if (e.target.matches?.("[data-open-thread]") && (e.key === "Enter" || e.key === " ")) {
      if (e.target.closest("a")) return;
      e.preventDefault();
      navigate({ ...state, conversa: e.target.dataset.openThread }, false);
    }
  });

  el.addEventListener("click", (e) => {
    // Allow normal navigation when clicking a person link or Gmail link
    if (e.target.closest("a")) return;

    if (e.target.closest("[data-src-all]")) {
      if (state.sources.length) navigate({ ...state, sources: [], page: 1, conversa: "" }, false);
      return;
    }
    const srcBtn = e.target.closest("[data-src]");
    if (srcBtn) {
      const code = srcBtn.dataset.src;
      const next = state.sources.includes(code)
        ? state.sources.filter((s) => s !== code)
        : [...state.sources, code];
      navigate({ ...state, sources: next, page: 1, conversa: "" }, false);
      return;
    }
    const pickPerson = e.target.closest("[data-pick-person]");
    if (pickPerson) {
      const uid = pickPerson.dataset.pickPerson;
      navigate({ ...state, pessoa: uid, page: 1, conversa: "" }, false);
      return;
    }
    if (e.target.closest("#msg-person-clear")) {
      navigate({ ...state, pessoa: "", page: 1, conversa: "" }, false);
      return;
    }
    const dirBtn = e.target.closest("[data-dir]");
    if (dirBtn) {
      const nextDir = dirBtn.dataset.dir;
      if (nextDir !== state.dir) navigate({ ...state, dir: nextDir, page: 1, conversa: "" }, false);
      return;
    }
    const grpBtn = e.target.closest("[data-grupos]");
    if (grpBtn) {
      const nextGrp = grpBtn.dataset.grupos;
      if (nextGrp !== state.grupos) navigate({ ...state, grupos: nextGrp, page: 1, conversa: "" }, false);
      return;
    }
    const vozBtn = e.target.closest("[data-voz]");
    if (vozBtn) {
      const nextVoz = vozBtn.dataset.voz;
      if (nextVoz !== state.voz) navigate({ ...state, voz: nextVoz, page: 1, conversa: "" }, false);
      return;
    }
    if (e.target.closest("#msg-clear-filters")) {
      navigate({ sources: [], pessoa: "", q: "", de: "", ate: "", dir: "", grupos: "", voz: "", page: 1, conversa: "" }, false);
      return;
    }
    const thrItem = e.target.closest("[data-open-thread]");
    if (thrItem) {
      const tid = thrItem.dataset.openThread;
      if (tid !== state.conversa) {
        navigate({ ...state, conversa: tid }, false);
      } else if (tid !== openThreadId) {
        loadThread(tid);
      }
      return;
    }
    if (e.target.closest("#msg-back")) {
      navigate({ ...state, conversa: "" }, false);
      return;
    }
    if (e.target.closest("#msg-show-all") && openThreadId) {
      loadThread(openThreadId, { showAll: true });
      return;
    }
    if (e.target.closest("#msg-show-person") && openThreadId) {
      loadThread(openThreadId, { showAll: false });
      return;
    }
    if (e.target.closest("#msg-load-before") && currentThread?.prev_cursor) {
      loadThread(openThreadId, { before: currentThread.prev_cursor, scrollMode: "bottom" });
      return;
    }
    if (e.target.closest("#msg-load-after") && currentThread?.next_cursor) {
      loadThread(openThreadId, { after: currentThread.next_cursor, scrollMode: "top" });
      return;
    }
    if (e.target.closest("#msg-hit-prev")) {
      stepSearchHit(-1);
      return;
    }
    if (e.target.closest("#msg-hit-next")) {
      stepSearchHit(1);
      return;
    }
    const expBtn = e.target.closest("[data-expand-msg]");
    if (expBtn) {
      expandedEmails.add(Number(expBtn.dataset.expandMsg));
      drawReader();
      return;
    }
    // Close person autocomplete dropdown when clicking outside
    if (!e.target.closest("#msg-person-box")) {
      const box = $("#msg-person-results", el);
      if (box && box.childNodes.length) mount(box, "");
    }
  });

  const onHash = () => {
    if ((location.hash.slice(1) || "/").split("?")[0] !== "/messages") return;
    state = readHashState();
    const qIn = $("#msg-q", el);
    if (qIn && qIn.value !== state.q) qIn.value = state.q;
    syncFromState();
  };
  window.addEventListener("hashchange", onHash);

  const mq = window.matchMedia(DESKTOP_MQ);
  const onMq = () => {
    if (!alive) return;
    if (mq.matches && !openThreadId && threadsData?.threads?.length) {
      loadThread(threadsData.threads[0].id);
    }
  };
  mq.addEventListener("change", onMq);

  drawFilters();
  await loadList();

  return () => {
    alive = false;
    viewAc.abort();
    listAc?.abort();
    threadAc?.abort();
    window.removeEventListener("hashchange", onHash);
    mq.removeEventListener("change", onMq);
  };
}
