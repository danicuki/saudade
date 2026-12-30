// The page's addresses, in English whatever the language of the interface:
// "#/review/quality", "#/people?circle=close". The rest of the page works with the codes the
// server uses; this file is the only place that translates between the two, and the only one
// that knows the Portuguese addresses of older versions, so a bookmark still opens its screen.

// Filter values: the server's code -> what the address shows. A code not listed is shown as it is.
const VALUES = {
  circle: { proximos: "close", presentes: "present", passado: "past", distantes: "distant", fora: "none" },
  view: { esfriaram: "cooled_off", sem_papel: "no_role", sem_email_ok: "no_email", duplicatas: "duplicates" },
  role: {
    familia: "family", amigo: "friend", socio: "business_partner", equipe: "team", colega: "colleague", academico: "academic",
    negocios: "business", prestador: "provider", conhecido: "acquaintance", nao_pessoa: "company", sem_papel: "none",
  },
  layer: {
    conversou: "talked", so_voce: "only_you", so_elas: "only_them", so_grupos: "only_groups", so_listas: "only_lists",
    so_contatos: "only_contacts",
  },
  gender: { f: "women", m: "men", none: "unknown" },
  country: { none: "unknown" },
  city: { none: "unknown" },
  dir: { enviadas: "sent", recebidas: "received" },
  groups: { incluir: "include", excluir: "exclude", so: "only" },
  mode: { pares: "pairs", lote: "batch", estrelas: "stars", homonimos: "namesakes" },
  kind: { artigo: "article", livro: "book", evento: "event", reconectar: "reconnect" },
  period: { visita: "visit" },
};
const CODES = Object.fromEntries(Object.entries(VALUES).map(([key, words]) =>
  [key, new Map(Object.entries(words).map(([code, word]) => [word, code]))]));

// Addresses of older versions.
const OLD_PAGES = {
  novidades: "news", pessoas: "people", pessoa: "p", mensagens: "messages", mapa: "map", circulos: "circles", listas: "lists",
  lacos: "ties", empresas: "companies", revisar: "review", divulgar: "outreach", fontes: "sources", perguntar: "ask",
  preferencias: "preferences",
};
const OLD_PARTS = {
  review: { duplicatas: "duplicates", papeis: "roles", juncoes: "merged", relacoes: "relations", qualidade: "quality" },
  outreach: { nova: "new" },
};
const OLD_KEYS = {
  fonte: "source", pessoa: "person", de: "from", ate: "to", grupos: "groups", conversa: "thread", periodo: "period",
  par: "pair", modo: "mode", tipo: "kind",
};

const own = (table, key) => (table && Object.hasOwn(table, key) ? table[key] : undefined);
const word = (key, value) => own(own(VALUES, key), value) ?? value;
const code = (key, value) => own(CODES, key)?.get(value) ?? value;

/** The address of a screen: link("/people", { circle: "proximos" }) -> "#/people?circle=close". Empty filters stay out. */
export function link(path, params = {}) {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null && v !== false)
    .map(([k, v]) => [k, word(k, String(v))])).toString();
  return `#${path}${q ? "?" + q : ""}`;
}

/** The filters of an address ("#/people?circle=close"), as the codes the server uses. */
export function linkQuery(hash) {
  const i = hash.indexOf("?");
  const q = new URLSearchParams(i >= 0 ? hash.slice(i + 1) : "");
  return new URLSearchParams([...q].map(([k, v]) => [k, code(k, v)]));
}

/** An address of an older version, in Portuguese, as it is today; any other comes back untouched. */
export function currentLink(hash) {
  const i = hash.indexOf("?");
  const path = i >= 0 ? hash.slice(0, i) : hash;
  const parts = path.split("/");   // "#/revisar/papeis" -> ["#", "revisar", "papeis"]
  parts[1] = own(OLD_PAGES, parts[1]) ?? parts[1];
  if (parts.length > 2) parts[2] = own(own(OLD_PARTS, parts[1]), parts[2]) ?? parts[2];
  const before = i >= 0 ? [...new URLSearchParams(hash.slice(i + 1))] : [];
  const after = before.map(([k, v]) => {
    const key = own(OLD_KEYS, k) ?? k;
    return [key, word(key, v)];
  });
  const same = JSON.stringify(before) === JSON.stringify(after);
  return parts.join("/") + (i < 0 ? "" : same ? hash.slice(i) : `?${new URLSearchParams(after)}`);
}

/** Rewrite an old address in place, before any screen reads it (no extra step in the browser's history). */
export function adoptOldLink() {
  const now = currentLink(location.hash);
  if (now !== location.hash) history.replaceState(history.state, "", now);
}
