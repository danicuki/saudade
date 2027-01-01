"""What each person and the owner talk about, and who a new piece of writing fits.

Every unit (one personal email, or one day of a one-to-one chat; see `embed`)
already has a vector. Grouping all of them with k-means gives the subjects of
the archive. A local model names each group from the dozen units nearest its
centre, and judges each of those units on its own: is it about some content
(work, study, a project, an interest, personal news), or only greetings,
thanks, "ok, chego 10h" or ads? Such small talk forms groups too; a group where
fewer than half of the units are about content is flagged as noise, so it never
counts as anybody's interest. (Asked once whether a dozen units from six or
more people share one subject, the model said no for almost every group, and a
whole archive was left with a handful of subjects.)

A person's profile is the recency-weighted mean of the vectors of the units
exchanged with them (half-life three years, as in closeness: what they talk
about now counts most; small talk counts half), plus their share of each real
subject. The owner's own profile is kept per year, from what he wrote himself.

A new article is matched by embedding it with the same model and comparing it
with every person's vector, plus a little of how much the subjects it falls
into are the person's subjects. Both parts are turned into "how far above the
average person" (z-scores), so a score means the same for any text.

Measured (aggregates only):
- invented set, 36 people and 24 articles: with the Jina v5 classification model the
  "Query: " prefix ranked the right people a little better than "Document: " (MAP
  0.54 vs 0.51); nomic-embed-text with "clustering: " on both sides reached 0.69,
  so it replaced Jina (embed.py); centring the vectors did not help;
- a real personal archive, a few thousand recent units hidden and used as queries: recency
  weighting helps (MRR 0.29 vs 0.28); adding subject overlap lowers the rank
  (0.29 with none, 0.22 at weight 0.25). The cosine already carries the
  subject; clusters are coarse. So overlap gets a small weight and is used
  mainly to say which subject links a person to the text.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.request
from datetime import datetime, timezone

import numpy as np

from . import db, embed, i18n, interactions, kinds, markers
from .i18n import t

HALF_LIFE_DAYS = 1095        # three years
MIN_CHARS = 80               # shorter units ("ok", "valeu, chego já") carry no subject
K_CANDIDATES = (60, 80, 100)
REFIT_GROWTH = 0.10          # refit the clusters when the units grew this much since the last fit
SAMPLES = 12                 # units shown to the model per cluster
PER_SOURCE = 2               # at most this many of them from the same person or chat
SAMPLE_CHARS = 300
TOP_TOPICS = 8
LABEL_MODEL = "gemma4:26b-a4b-it-q8_0"
OLLAMA_CHAT = "http://127.0.0.1:11434/api/chat"
QUERY_PREFIX = embed.QUERY_PREFIX
TOPIC_WEIGHT = 0.1           # weight of subject overlap against vector similarity in `match` (see docstring)
NOISE_WEIGHT = 0.5           # units in noise clusters still count this much in a person's vector
SHRINK_UNITS = 3             # a person known from n units keeps n / (n + 3) of their score
NOISE_ALERT = 0.5            # warn when more than this share of the units falls in noise clusters
VERSION = 2                  # bump when the label or noise prompt changes, so clusters are relabelled

SCHEMA = """
CREATE TABLE IF NOT EXISTS topic_clusters (
    id INTEGER PRIMARY KEY,       -- 1 = largest cluster
    label TEXT,                   -- 2-4 words in the output language, from the local model; NULL until labelled
    size INTEGER NOT NULL,        -- units in the cluster
    centroid BLOB NOT NULL,       -- float32[embed.DIM], unit length
    sample_hash TEXT NOT NULL,    -- the units shown to the model; relabelled only when it changes
    is_noise INTEGER,             -- 1 = no real subject (greetings, logistics, newsletters); NULL = not judged
    p_subject REAL,               -- share of the samples the model judged to be about some content
    model TEXT,
    label_lang TEXT DEFAULT 'pt'  -- language `label` was written in ('pt' for older rows)
);
-- Every label the model gave, by sample: an interrupted run or a refit loses none of them.
CREATE TABLE IF NOT EXISTS topic_labels (
    sample_hash TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    is_noise INTEGER NOT NULL,
    p_subject REAL NOT NULL,
    model TEXT NOT NULL,
    label_lang TEXT DEFAULT 'pt'
);
CREATE TABLE IF NOT EXISTS person_vectors (
    uid TEXT PRIMARY KEY,
    vector BLOB NOT NULL,         -- float16[embed.DIM], unit length
    n_units INTEGER NOT NULL,
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS person_topics (
    uid TEXT NOT NULL,
    cluster_id INTEGER NOT NULL,
    share REAL NOT NULL,          -- recency-weighted share of the person's units with a real subject
    PRIMARY KEY (uid, cluster_id)
);
CREATE TABLE IF NOT EXISTS owner_topics (
    year INTEGER NOT NULL,
    cluster_id INTEGER NOT NULL,
    share REAL NOT NULL,          -- share of what the owner wrote that year (subjects only)
    PRIMARY KEY (year, cluster_id)
);
"""

UNIT_PEOPLE_SQL = """
SELECT u.id, pi.person_id FROM units u
JOIN message_addresses a ON a.message_id = u.message_id
 AND ((u.from_me = 0 AND a.role = 'from') OR (u.from_me = 1 AND a.role IN ('to', 'cc', 'bcc')))
JOIN addresses ad ON ad.id = a.address_id
JOIN identities i ON i.kind = 'email' AND i.value = ad.email
JOIN person_identities pi ON pi.identity_id = i.id
WHERE u.kind = 'email' AND u.vector IS NOT NULL
UNION
SELECT u.id, pr.person_id FROM units u
JOIN ({chat_pairs}) pr ON pr.thread_id = u.thread_id
WHERE u.kind = 'chat_day' AND u.vector IS NOT NULL
"""


def unit_people_sql(con) -> str:
    """(unit id, person id): the sender or the small-group recipients of an email; the one
    person a one-to-one chat is with (interactions.chat_pairs: a number two people share
    does not give both of them the chat's subjects)."""
    return UNIT_PEOPLE_SQL.replace("{chat_pairs}", interactions.chat_pairs(con))


# Share of each one-to-one chat day written by the owner ("EU:" lines).
OWNER_CHAT_SQL = """
SELECT thread_id, day, SUM(CASE WHEN from_me = 1 THEN LENGTH(said) ELSE 0 END), SUM(LENGTH(said))
FROM (SELECT m.thread_id, date(m.ts, 'unixepoch') AS day, m.from_me, {said} AS said
      FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id
      WHERE t.is_group = 0 AND m.ts IS NOT NULL)
WHERE said IS NOT NULL
GROUP BY 1, 2
"""


def owner_chat_sql(con) -> str:
    """(thread, day, characters the owner wrote or said, characters of both)."""
    return OWNER_CHAT_SQL.replace("{said}", interactions.said_sql(con, mark=False))


LABEL_SYSTEM = "Você dá nomes curtos e concretos a assuntos. Responda só com o nome, em português."
LABEL_PROMPT = (
    "Os trechos abaixo vêm de uma correspondência privada (e-mails e conversas) e foram agrupados por "
    "semelhança. Diga em 2 a 4 palavras, em português, o assunto que eles têm em comum (exemplos: "
    "'mercado imobiliário', 'receitas de bolo', 'futebol', 'viagens de bicicleta', 'combinar encontros'). "
    "Responda só com o nome do assunto, sem aspas e sem ponto final.\n\nTRECHOS:\n{samples}"
)
# Output prompts per interface language: PT stays byte-for-byte identical; IT and ES start from
# English with an explicit instruction to write in that language (docs/I18N.md).
LABEL_PROMPTS: dict[str, tuple[str, str]] = {
    "pt": (LABEL_SYSTEM, LABEL_PROMPT),
    "en": (
        "You give short, concrete names to topics. Reply with the name only, in English.",
        "The excerpts below come from private correspondence (emails and chats) and were grouped by "
        "similarity. State in 2 to 4 words, in English, the topic they have in common (examples: "
        "'real estate market', 'cake recipes', 'soccer', 'cycling trips', 'making plans'). "
        "Reply only with the topic name, with no quotes and no trailing period.\n\nEXCERPTS:\n{samples}",
    ),
    "it": (
        "You give short, concrete names to topics. Write in Italian. Reply with the name only, in Italian.",
        "The excerpts below come from private correspondence (emails and chats) and were grouped by "
        "similarity. State in 2 to 4 words, in Italian, the topic they have in common (examples: "
        "'real estate market', 'cake recipes', 'soccer', 'cycling trips', 'making plans'). "
        "Write in Italian. Reply only with the topic name, with no quotes and no trailing period.\n\nEXCERPTS:\n{samples}",
    ),
    "es": (
        "You give short, concrete names to topics. Write in Spanish. Reply with the name only, in Spanish.",
        "The excerpts below come from private correspondence (emails and chats) and were grouped by "
        "similarity. State in 2 to 4 words, in Spanish, the topic they have in common (examples: "
        "'real estate market', 'cake recipes', 'soccer', 'cycling trips', 'making plans'). "
        "Write in Spanish. Reply only with the topic name, with no quotes and no trailing period.\n\nEXCERPTS:\n{samples}",
    ),
}
# Asked of each sampled unit on its own, with a system prompt that does not assume one contact
# (a cluster mixes many people's mail and chats). Analysis language stays Portuguese (docs/I18N.md).
NOISE_SYSTEM = (
    "Você responde perguntas sobre trechos de uma correspondência privada (e-mails e conversas). "
    "Baseie-se só no que está escrito. Responda apenas com uma palavra: sim ou não."
)
NOISE_QUESTION = (
    "Este trecho trata de algum assunto de conteúdo (trabalho, estudo, projeto, interesse, notícia pessoal), "
    "e não só de cumprimento, agradecimento, combinar horário ou propaganda?"
)


def _output_lang(lang: str | None = None) -> str:
    """The language for generated topic labels: explicit `lang`, else the interface language."""
    if lang is None:
        return i18n.current()
    return i18n.negotiate(lang, among=i18n.SUPPORTED)


def label_prompts(lang: str | None = None) -> tuple[str, str]:
    """-> (system, user prompt template) for naming a topic cluster in `lang`."""
    return LABEL_PROMPTS[_output_lang(lang)]


def _sample_hash(model: str, unit_hashes: list[str], lang: str | None = None) -> str:
    """Hash of the representative samples, model and output language. Portuguese keeps the exact
    legacy hash (no language suffix) so existing PT databases never re-label."""
    code = _output_lang(lang)
    parts = [str(VERSION), model, *unit_hashes]
    if code != i18n.DEFAULT:
        parts.append(code)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def ensure_schema(con) -> None:
    db.ddl(con, SCHEMA)
    for table in ("topic_clusters", "topic_labels"):
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if cols and "label_lang" not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN label_lang TEXT DEFAULT 'pt'")


# --- local models -----------------------------------------------------------------

def chat(model: str, messages: list[dict], num_predict: int = 400, num_ctx: int = 8192,
         temperature: float = 0.2) -> str:
    """Text from a local model through Ollama. Cloud-hosted models and empty replies are refused."""
    from . import ollama

    ollama.check_local(model)
    think, predict = ollama.think_options(model, num_predict)
    body = json.dumps({
        "model": model, "stream": False, "think": think, "messages": messages,
        "options": {"temperature": temperature, "num_predict": predict, "num_ctx": num_ctx},
    }).encode()
    request = urllib.request.Request(OLLAMA_CHAT, body, {"Content-Type": "application/json"})
    with ollama.open_model(request, timeout=900) as response:
        return ollama.require_text(json.load(response))


def generate(model: str, system: str, prompt: str, **options) -> str:
    return chat(model, [{"role": "system", "content": system}, {"role": "user", "content": prompt}], **options)


def embed_text(text: str, prefix: str = QUERY_PREFIX) -> np.ndarray:
    """One unit-length float32 vector for a piece of writing. A long text is cut
    into unit-sized chunks (the size the archive was embedded at) and averaged."""
    from . import ollama

    if "cloud" in embed.MODEL.lower():
        raise SystemExit(t("Modelo '{model}' roda fora desta máquina; recusado.", model=embed.MODEL))
    flat = " ".join(text.split())
    chunks = [flat[i:i + embed.UNIT_CHARS] for i in range(0, min(len(flat), 12 * embed.UNIT_CHARS), embed.UNIT_CHARS)]
    body = json.dumps({"model": embed.MODEL, "input": [prefix + c for c in chunks or [""]], "truncate": True}).encode()
    request = urllib.request.Request(embed.OLLAMA, body, {"Content-Type": "application/json"})
    with ollama.open_model(request, timeout=300) as response:
        vectors = np.asarray(json.load(response)["embeddings"], dtype=np.float32)[:, :embed.DIM]
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True) + 1e-9
    vector = vectors.mean(0)
    return vector / (np.linalg.norm(vector) + 1e-9)


# --- clustering ---------------------------------------------------------------------

def _normalise(matrix: np.ndarray) -> np.ndarray:
    return matrix / (np.linalg.norm(matrix, axis=1, keepdims=True) + 1e-9)


def choose_k(vectors: np.ndarray, candidates=K_CANDIDATES, sample: int = 20000, seed: int = 0) -> int:
    """The k with the best silhouette on a sample, among those that do not
    leave many clusters nearly empty."""
    from sklearn.cluster import MiniBatchKMeans
    from sklearn.metrics import silhouette_score

    rng = np.random.default_rng(seed)
    part = vectors[rng.choice(len(vectors), min(sample, len(vectors)), replace=False)]
    best = None
    for k in candidates:
        if k * 5 > len(part):
            continue
        labels = MiniBatchKMeans(k, random_state=seed, batch_size=4096, n_init=3).fit_predict(part)
        tiny = float((np.bincount(labels, minlength=k) < 0.002 * len(part)).mean())
        score = silhouette_score(part, labels, metric="cosine", sample_size=min(6000, len(part)), random_state=seed)
        print("  " + t("k={k}: silhueta {score}, {pct} de grupos quase vazios",
                       k=k, score=f"{score:.3f}", pct=f"{100 * tiny:.0f}%"), flush=True)
        if tiny <= 0.1 and (best is None or score > best[0]):
            best = (score, k)
    return best[1] if best else min(candidates[0], max(2, len(vectors) // 20))


def fit(vectors: np.ndarray, k: int, seed: int = 0) -> np.ndarray:
    """-> unit-length centroids, largest cluster first."""
    from sklearn.cluster import MiniBatchKMeans

    model = MiniBatchKMeans(k, random_state=seed, batch_size=4096, n_init=3, max_iter=200).fit(vectors)
    centroids = _normalise(model.cluster_centers_.astype(np.float32))
    sizes = np.bincount(assign(vectors, centroids)[0], minlength=k)
    return centroids[np.argsort(-sizes, kind="stable")]


def assign(vectors: np.ndarray, centroids: np.ndarray, chunk: int = 20000) -> tuple[np.ndarray, np.ndarray]:
    """-> (index of the nearest centroid, cosine to it) for each vector."""
    best, sims = np.empty(len(vectors), dtype=np.int64), np.empty(len(vectors), dtype=np.float32)
    for start in range(0, len(vectors), chunk):
        s = vectors[start:start + chunk] @ centroids.T
        best[start:start + chunk] = s.argmax(1)
        sims[start:start + chunk] = s.max(1)
    return best, sims


def representatives(cluster: np.ndarray, sims: np.ndarray, source: np.ndarray, c: int,
                    n: int = SAMPLES, per_source: int = PER_SOURCE) -> list[int]:
    """Indices of the units nearest the centre of cluster `c`, at most
    `per_source` from the same person or chat, so one long thread cannot speak
    for the whole cluster."""
    members = np.flatnonzero(cluster == c)
    picked, used = [], {}
    for i in members[np.argsort(-sims[members], kind="stable")]:
        if used.get(source[i], 0) < per_source:
            used[source[i]] = used.get(source[i], 0) + 1
            picked.append(int(i))
            if len(picked) == n:
                break
    return picked


def unit_text(con, kind: str, key: str, message_id: int | None, thread_id: int | None) -> str:
    """The text a unit was embedded from, rebuilt like `embed` does (it is not stored)."""
    if kind == "email":
        row = con.execute("SELECT subject, body_new FROM messages WHERE id = ?", (message_id,)).fetchone()
        return embed._clip(f"{row[0] or ''}\n{row[1] or ''}") if row else ""
    start = int(datetime.fromisoformat(key.rsplit(":", 1)[1]).replace(tzinfo=timezone.utc).timestamp())
    lines = [f"{markers.who(from_me)}: {text}" for from_me, text in con.execute(
        f"SELECT m.from_me, {interactions.said_sql(con, mark=False)} AS said FROM chat_messages m"
        " WHERE m.thread_id = ? AND m.ts >= ? AND m.ts < ? AND said IS NOT NULL ORDER BY m.ts",
        (thread_id, start, start + 86400),
    )]
    return embed._clip("\n".join(lines))


def clean_label(text: str) -> str:
    line = next((x for x in text.strip().splitlines() if x.strip()), "")
    line = line.strip().strip("\"'“”*`").rstrip(".").strip()
    if ":" in line and len(line.split(":", 1)[1].strip()) > 2:  # "Assunto: futebol"
        line = line.split(":", 1)[1].strip().strip("\"'“”*")
    return " ".join(line.split()[:5])[:60]


def label_cluster(con, model: str, texts: list[str], lang: str | None = None,
                  p_subject: float | None = None) -> tuple[str, float]:
    """-> (short label, share of the samples that are about some content). Each sample is
    judged on its own (see the module docstring); the cluster is noise below one half.
    Noise detection stays in the analysis language (Portuguese); when `p_subject` is already
    known from another language for the same samples, it is reused without re-judging."""
    from .evaluate import noul

    system, template = label_prompts(lang)
    samples = "\n".join(f"{n}. {' '.join(text.split())[:SAMPLE_CHARS]}" for n, text in enumerate(texts, start=1))
    label = clean_label(generate(model, system, template.format(samples=samples), num_predict=24, temperature=0))
    if p_subject is None:
        # Same context size as the label call: a different one would make Ollama reload the model.
        about = [noul(model, text, NOISE_QUESTION, 8192, system=NOISE_SYSTEM) >= 0.5 for text in texts]
        p_subject = sum(about) / max(len(about), 1)
    return label, p_subject


# --- the whole build ----------------------------------------------------------------

def _units(con):
    """All embedded units with enough text: metadata arrays and the float32 matrix."""
    ids, kinds, keys, ts, from_me, mids, tids, hashes, blobs = ([] for _ in range(9))
    for row in con.execute(
        "SELECT id, kind, key, ts, from_me, message_id, thread_id, text_hash, vector FROM units"
        " WHERE vector IS NOT NULL AND n_chars >= ? ORDER BY id",
        (MIN_CHARS,),
    ):
        for column, value in zip((ids, kinds, keys, ts, from_me, mids, tids, hashes, blobs), row):
            column.append(value)
    matrix = np.frombuffer(b"".join(blobs), dtype=np.float16).reshape(len(ids), embed.DIM).astype(np.float32)
    return {"id": np.asarray(ids, dtype=np.int64), "kind": kinds, "key": keys,
            "ts": np.asarray([ts_val or 0 for ts_val in ts], dtype=np.int64), "from_me": from_me,
            "message_id": mids, "thread_id": tids, "hash": hashes}, matrix


def _recency(ts: np.ndarray, now: int) -> np.ndarray:
    age_days = np.clip(now - ts, 0, None) / 86400
    return 0.5 ** (age_days / HALF_LIFE_DAYS)


def _owner_share(con, units: dict) -> np.ndarray:
    """How much of each unit the owner wrote: email from him 1, to him 0, a chat day his share of the text."""
    days = {f"chat:{tid}:{d}": mine / total for tid, d, mine, total in con.execute(owner_chat_sql(con)) if total}
    return np.asarray([
        float(fm or 0) if kind == "email" else days.get(key, 0.0)
        for kind, key, fm in zip(units["kind"], units["key"], units["from_me"])
    ], dtype=np.float32)


def build(con=None, labels: bool = True, refit: bool = False, k: int | None = None,
          model: str = LABEL_MODEL, now: int | None = None, lang: str | None = None,
          on_progress=None) -> dict:
    own = con is None
    con = con or db.connect()
    ensure_schema(con)
    started = time.monotonic()
    now = now or int(time.time())
    out_lang = _output_lang(lang)
    units, X = _units(con)
    n_short = con.execute("SELECT COUNT(*) FROM units WHERE vector IS NOT NULL AND n_chars < ?", (MIN_CHARS,)).fetchone()[0]
    print(t("{n} unidades com texto suficiente ({short} quase vazias ficaram de fora).",
            n=i18n.fmt_num(len(X)), short=i18n.fmt_num(n_short)), flush=True)
    if not len(X):
        if own:
            con.close()
        return {"k": 0, "labelled": 0, "reused": 0, "failed": 0, "other_language": 0}

    # 1. Clusters: refit only when asked, on the first run, or when the archive grew a lot.
    old = con.execute("SELECT id, centroid FROM topic_clusters ORDER BY id").fetchall()
    fitted_on = int(db.get_meta(con, "topics_fit_units", 0))
    other_model = db.get_meta(con, "topics_fit_space") != embed.SPACE  # centroids of another model mean nothing here
    if refit or k or not old or other_model or len(X) > fitted_on * (1 + REFIT_GROWTH):
        k = k or choose_k(X)
        print(t("Agrupando em {k} temas…", k=k), flush=True)
        centroids = fit(X, k)
        fitted_on = len(X)
    else:
        centroids = np.stack([np.frombuffer(blob, dtype=np.float32) for _, blob in old])
        print(t("Mantendo os {k} temas já agrupados (use --refit para refazer).", k=len(centroids)), flush=True)
    cluster, sims = assign(X, centroids)
    k = len(centroids)

    # 2. Who each unit is about: email sender or small-group recipients; the other side of a chat.
    me = {r[0] for r in con.execute("SELECT id FROM people WHERE is_me = 1")}
    uid_of = {pid: uid for pid, uid in con.execute(   # person profiles: people only
        f"SELECT p.id, p.uid FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}")}
    row_of = {unit_id: n for n, unit_id in enumerate(units["id"].tolist())}
    pairs = [(row_of[u], p) for u, p in con.execute(unit_people_sql(con)) if u in row_of and p not in me and p in uid_of]
    source = np.asarray([f"t{tid}" if kind == "chat_day" else f"m{mid}" for kind, tid, mid in
                         zip(units["kind"], units["thread_id"], units["message_id"])], dtype=object)
    for r, p in pairs:  # an email's source is the person on the other side, when known
        if units["kind"][r] == "email":
            source[r] = f"p{p}"

    # 3. Labels and noise flags, redone only for clusters whose sample (or output language) changed.
    known = {
        h: (label, noise, p, m, lbl_lang or i18n.DEFAULT)
        for h, label, noise, p, m, lbl_lang in con.execute(
            "SELECT sample_hash, label, is_noise, p_subject, model, label_lang FROM topic_labels"
        )
    }
    rows, labelled, reused, failed = [], 0, 0, 0
    if on_progress:
        on_progress(0, k)
    from . import ollama

    with ollama.logged_step("topics", con, lazy=True):
        for c in range(k):
            picked = representatives(cluster, sims, source, c)
            unit_hashes = [units["hash"][i] for i in picked]
            # By text, not by unit key: a re-import renumbers messages and chats, and the same
            # samples under new numbers must not be labelled again. Output language enters only
            # when non-Portuguese so existing PT databases keep their hashes unchanged.
            digest = _sample_hash(model, unit_hashes, out_lang)
            fallback = None
            if digest not in known:
                for cand in (i18n.DEFAULT, *i18n.SUPPORTED):
                    if cand == out_lang:
                        continue
                    other = _sample_hash(model, unit_hashes, cand)
                    if other in known:
                        fallback = (other, *known[other])
                        break
            label = noise = p_subject = used_model = label_lang = None
            used_hash = digest
            if digest in known:
                label, noise, p_subject, used_model, label_lang = known[digest]
                reused += 1
            elif labels and picked:
                ollama.mark_step_used()
                texts = [unit_text(con, units["kind"][i], units["key"][i], units["message_id"][i], units["thread_id"][i])
                         for i in picked]
                prior_p = fallback[3] if fallback else None
                try:
                    label, p_subject = label_cluster(con, model, texts, lang=out_lang, p_subject=prior_p)
                except SystemExit:
                    raise
                except Exception as exc:
                    failed += 1
                    if failed <= 3:
                        print("  " + t("falha ao nomear um tema ({error}); seguindo", error=type(exc).__name__), flush=True)
                    if fallback:
                        used_hash, label, noise, p_subject, used_model, label_lang = fallback
                else:
                    noise, used_model, label_lang = int(p_subject < 0.5), model, out_lang
                    con.execute(
                        "INSERT OR REPLACE INTO topic_labels(sample_hash, label, is_noise, p_subject, model, label_lang)"
                        " VALUES (?, ?, ?, ?, ?, ?)",
                        (digest, label, noise, p_subject, model, label_lang),
                    )
                    known[digest] = (label, noise, p_subject, model, label_lang)
                    con.commit()
                    labelled += 1
                    if labelled % 10 == 0:
                        print("  " + t("{n} temas nomeados…", n=labelled), flush=True)
            elif fallback:
                # Never erase existing labels in another language when running without the model.
                used_hash, label, noise, p_subject, used_model, label_lang = fallback
            rows.append((c + 1, label, int((cluster == c).sum()), centroids[c].astype(np.float32).tobytes(),
                         used_hash, noise, p_subject, used_model, label_lang))
            if on_progress:
                on_progress(c + 1, k)
    noisy = np.asarray([r[5] == 1 for r in rows])

    # 4. People: recency-weighted mean vector and subject shares.
    recency = _recency(units["ts"], now)
    by_person: dict[int, list[int]] = {}
    for r, p in pairs:
        by_person.setdefault(p, []).append(r)
    vectors, shared = [], []
    for p, members in by_person.items():
        members = np.asarray(sorted(set(members)))
        real = members[~noisy[cluster[members]]]
        # Small talk weighs little in the vector (a mixed cluster flagged as noise
        # still holds some subject), and nothing in the subject shares.
        w = recency[members] * np.where(noisy[cluster[members]], NOISE_WEIGHT, 1.0)
        v = (w[:, None] * X[members]).sum(0)
        v /= np.linalg.norm(v) + 1e-9
        vectors.append((uid_of[p], v.astype(np.float16).tobytes(), len(members), now))
        if len(real):
            shares = np.bincount(cluster[real], weights=recency[real], minlength=k) / recency[real].sum()
            for c in np.argsort(-shares)[:TOP_TOPICS]:
                if shares[c] > 0:
                    shared.append((uid_of[p], int(c) + 1, round(float(shares[c]), 4)))

    # 5. The owner, year by year, from what he wrote.
    mine = _owner_share(con, units) * ~noisy[cluster]
    years = np.asarray([datetime.fromtimestamp(ts_val, timezone.utc).year if ts_val > 0 else 0 for ts_val in units["ts"]])
    owner_rows = []
    for year in sorted(set(years[mine > 0].tolist()) - {0}):
        here = (years == year) & (mine > 0)
        shares = np.bincount(cluster[here], weights=mine[here], minlength=k) / mine[here].sum()
        owner_rows += [(year, int(c) + 1, round(float(shares[c]), 4)) for c in np.argsort(-shares)[:15] if shares[c] >= 0.01]

    # 6. Everything is written at once, and only now: the write lock is never held while a model
    # answers, and a run stopped before this point leaves the clusters and what they were fitted on.
    con.execute("DELETE FROM topic_clusters")
    con.executemany(
        "INSERT INTO topic_clusters(id, label, size, centroid, sample_hash, is_noise, p_subject, model, label_lang)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    db.set_meta(con, "topics_fit_units", fitted_on)
    db.set_meta(con, "topics_fit_space", embed.SPACE)
    con.execute("DELETE FROM person_vectors")
    con.execute("DELETE FROM person_topics")
    con.executemany("INSERT OR REPLACE INTO person_vectors VALUES (?, ?, ?, ?)", vectors)
    con.executemany("INSERT OR REPLACE INTO person_topics VALUES (?, ?, ?)", shared)
    con.execute("DELETE FROM owner_topics")
    con.executemany("INSERT INTO owner_topics VALUES (?, ?, ?)", owner_rows)
    db.set_meta(con, "topics_built_at", now)
    db.set_meta(con, "topics_label_lang", out_lang)
    con.commit()
    _cache.clear()

    n_labelled = sum(r[1] is not None for r in rows)
    in_noise = float(noisy[cluster].mean())
    print(t(
        "Pronto em {minutes} min: {k} temas ({labelled_total} com nome: {labelled} agora, {reused} já nomeados; "
        "{noise} são ruído, com {noise_pct} das unidades; {failed} falhas). {people} pessoas com perfil de temas; "
        "{years} anos no seu próprio perfil.",
        minutes=f"{(time.monotonic() - started) / 60:.1f}", k=k, labelled_total=n_labelled,
        labelled=labelled, reused=reused, noise=int(noisy.sum()), noise_pct=f"{100 * in_noise:.0f}%",
        failed=failed, people=i18n.fmt_num(len(vectors)), years=len({r[0] for r in owner_rows}),
    ))
    if in_noise > NOISE_ALERT:
        print(t(
            "Aviso: {pct} das unidades caíram em temas marcados como ruído, e os temas de cada "
            "pessoa saem só do resto. Confira os temas com `contacts topics --show`.",
            pct=f"{100 * in_noise:.0f}%",
        ))
    other_left = other_language_count(con, lang=out_lang)
    if own:
        con.close()
    return {"k": k, "labelled": labelled, "reused": reused, "failed": failed, "other_language": other_left}


# --- reading it back ------------------------------------------------------------------

def _has_label_lang(con) -> bool:
    return "label_lang" in {r[1] for r in con.execute("PRAGMA table_info(topic_clusters)")}


def topics_of(con, uid: str, limit: int = TOP_TOPICS, lang: str | None = None) -> list[dict]:
    """A person's subjects, as the dossier wants them:
    [{"label", "share", "label_lang", "other_language"}]."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'person_topics'").fetchone():
        return []
    want = _output_lang(lang)
    lang_col = "COALESCE(c.label_lang, 'pt')" if _has_label_lang(con) else "'pt'"
    return [
        {"label": label, "share": share, "label_lang": lbl_lang, "other_language": lbl_lang != want}
        for label, share, lbl_lang in con.execute(
            f"SELECT c.label, t.share, {lang_col} FROM person_topics t JOIN topic_clusters c ON c.id = t.cluster_id"
            " WHERE t.uid = ? AND c.label IS NOT NULL AND COALESCE(c.is_noise, 0) = 0 ORDER BY t.share DESC LIMIT ?",
            (uid, limit),
        )
    ]


def list_clusters(con, lang: str | None = None, include_noise: bool = True) -> list[dict]:
    """All topic clusters with language metadata: whether each label is in another language
    than `lang` (default: the interface language)."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'topic_clusters'").fetchone():
        return []
    want = _output_lang(lang)
    lang_col = "COALESCE(label_lang, 'pt')" if _has_label_lang(con) else "'pt'"
    where = "" if include_noise else "WHERE COALESCE(is_noise, 0) = 0"
    return [
        {
            "id": cid, "label": label, "size": size, "is_noise": bool(noise),
            "label_lang": lbl_lang if label else None,
            "other_language": bool(label and lbl_lang != want),
        }
        for cid, label, size, noise, lbl_lang in con.execute(
            f"SELECT id, label, size, is_noise, {lang_col} FROM topic_clusters {where} ORDER BY size DESC, id"
        )
    ]


def other_language_count(con, lang: str | None = None, include_noise: bool = False) -> int:
    """How many labelled topic clusters are in a language other than `lang` (default: interface)."""
    return sum(1 for c in list_clusters(con, lang=lang, include_noise=include_noise) if c["other_language"])


_cache: dict = {}


def _load(con) -> dict:
    """Person vectors, subject shares and centroids, read once per build (by uid:
    person ids are looked up on every call, since `contacts people` renumbers them)."""
    path = con.execute("PRAGMA database_list").fetchone()[2]
    stamp = (path, db.get_meta(con, "topics_built_at"), db.get_meta(con, "topics_label_lang"))
    kept = _cache.get("data")
    if kept and kept["stamp"] == stamp:
        return kept
    clusters = con.execute("SELECT id, label, is_noise, centroid FROM topic_clusters ORDER BY id").fetchall()
    people = con.execute("SELECT uid, n_units, vector FROM person_vectors ORDER BY uid").fetchall()
    index = {uid: n for n, (uid, _, _) in enumerate(people)}
    shares = np.zeros((len(people), max(len(clusters), 1)), dtype=np.float32)
    for uid, c, share in con.execute("SELECT uid, cluster_id, share FROM person_topics"):
        if uid in index and 1 <= c <= len(clusters):
            shares[index[uid], c - 1] = share
    data = dict(
        stamp=stamp,
        uid=[p[0] for p in people],
        n_units=np.asarray([p[1] for p in people], dtype=np.float32),
        vectors=np.frombuffer(b"".join(p[2] for p in people), dtype=np.float16)
        .reshape(len(people), embed.DIM).astype(np.float32),
        shares=shares,
        labels=[c[1] for c in clusters],
        real=np.asarray([c[2] != 1 for c in clusters], dtype=bool),
        centroids=np.stack([np.frombuffer(c[3], dtype=np.float32) for c in clusters]) if clusters
        else np.zeros((0, embed.DIM), dtype=np.float32),
    )
    _cache["data"] = data       # a new dict each time: another request may still be reading the last one
    return data


def _z(values: np.ndarray) -> np.ndarray:
    return (values - values.mean()) / (values.std() + 1e-9)


def score_vector(data: dict, query: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """-> (score 0-1 per person, index of the cluster that links them to the query or -1).

    Similarity and subject overlap are each expressed as standard deviations
    above the average person, mixed, damped for people known from few units,
    and mapped to 0-1: 0 = no more related than anyone, 1 = four or more
    deviations above."""
    cos = data["vectors"] @ query
    weights = np.zeros(len(data["labels"]), dtype=np.float32)
    if data["real"].any():
        sims = data["centroids"] @ query
        sims[~data["real"]] = -np.inf
        top = np.argsort(-sims)[:3]
        weights[top] = np.exp((sims[top] - sims[top[0]]) / 0.02)
        weights /= weights.sum()
    contribution = data["shares"] * weights
    overlap = contribution.sum(1)
    mixed = (_z(cos) + TOPIC_WEIGHT * (_z(overlap) if overlap.any() else 0)) / (1 + TOPIC_WEIGHT)
    mixed *= data["n_units"] / (data["n_units"] + SHRINK_UNITS)
    link = np.where(overlap > 0, contribution.argmax(1), -1)
    return np.clip(mixed / 4, 0, 1), link


def match(con, text: str, limit: int = 200) -> list[tuple[int, str, float, str | None]]:
    """People a new piece of writing fits, best first:
    [(person_id, uid, score 0-1, label of the subject that links them or None)]."""
    from . import ollama

    data = _load(con)
    if not len(data["uid"]):
        return []
    with ollama.logged_step("topics", con):
        scores, link = score_vector(data, embed_text(text))
    person_id = dict(con.execute(f"SELECT p.uid, p.id FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"))
    found = []
    for i in np.argsort(-scores):
        if scores[i] <= 0 or len(found) == limit:
            break
        if (pid := person_id.get(data["uid"][i])) is not None:
            found.append((pid, data["uid"][i], round(float(scores[i]), 4),
                          data["labels"][link[i]] if link[i] >= 0 else None))
    return found


def print_match(text: str, limit: int = 30) -> None:
    """Who a text fits. Prints names: run it yourself."""
    con = db.connect()
    for person_id, _uid, score, label in match(con, text, limit):
        name = con.execute("SELECT name FROM people WHERE id = ?", (person_id,)).fetchone()[0]
        print(f"{score:5.2f}  {name or t('(sem nome)')}" + (f"  [{label}]" if label else ""))
    con.close()


def print_summary() -> None:
    """Aggregate view: the archive's subjects and the owner's over time (labels, no names)."""
    con = db.connect()
    ensure_schema(con)
    want = _output_lang()
    noise_tag = t("ruído")
    other_tag = t("outra língua")
    for cluster in list_clusters(con, lang=want, include_noise=True):
        flag = f"{noise_tag:<6}" if cluster["is_noise"] else "      "
        suffix = f"  [{other_tag}: {cluster['label_lang']}]" if cluster["other_language"] else ""
        print(f"{cluster['id']:4}  {cluster['size']:7,}  {flag}{cluster['label'] or t('(sem nome)')}{suffix}")
    con.close()


# --- command line -----------------------------------------------------------------------

def register(sub) -> list[str]:
    p = sub.add_parser("topics", help=t("agrupa o histórico em temas; temas de cada pessoa e os seus ao longo dos anos"))
    p.add_argument("--no-labels", action="store_true", help=t("não chama o modelo para dar nome aos temas"))
    p.add_argument("--refit", action="store_true", help=t("refaz o agrupamento mesmo que o arquivo não tenha crescido"))
    p.add_argument("-k", type=int, default=None, help=t("número de temas (padrão: escolhido entre 60, 80 e 100)"))
    p.add_argument("--model", default=LABEL_MODEL)
    p.add_argument("--show", action="store_true",
                   help=t("mostra os temas já calculados (mostra conteúdo: rode você mesmo)"))
    p.add_argument("--match", metavar=t("TEXTO"), default=None,
                   help=t("para quem um texto novo interessa; TEXTO ou @arquivo.txt (mostra nomes: rode você mesmo)"))
    p.add_argument("-n", type=int, default=30, help=t("quantas pessoas mostrar com --match"))
    return ["topics"]


def run(args) -> None:
    if args.show:
        print_summary()
    elif args.match:
        text = args.match
        if text.startswith("@"):
            from pathlib import Path

            text = Path(text[1:]).read_text()
        print_match(text, args.n)
    else:
        build(labels=not args.no_labels, refit=args.refit, k=args.k, model=args.model)
