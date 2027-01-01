# Training a model on a personal archive: is it viable?

## 1. Short answer

**Training Gemma or Qwen on your conversations so it "knows" your past is not a viable path.**
Fine-tuning can imitate writing style, but it cannot reliably answer factual questions about
"when", "who", and "what".

- **Pretraining from scratch is out of the question.** A multi-decade personal archive holds on
  the order of ~25–100M tokens; trained from scratch on that volume, a model cannot even hold a
  coherent conversation. The two realistic options are adapting an existing model (Gemma or
  Qwen) or having the model search the archive.
- **Why fine-tuning on facts fails.** Language models absorb new facts slowly during
  fine-tuning, and the more new facts they absorb, the more they hallucinate (Gekhman, 2024).
  In a personal archive, almost every fact appears only once. A related theoretical result
  points in the same direction (Kalai et al., 2025): for calibrated base models facing
  arbitrary, patternless facts, the hallucination rate is bounded below near the fraction of
  facts seen once. That theorem does not directly model LoRA or RAG — it serves here as an
  analogy rather than a proved lower bound — but empirically the problem holds. Worse, a fact
  baked into weights carries no source citation and cannot be deleted later.
- **What works.** A local assistant that **searches** the archive, reads the relevant passages,
  and answers **with citations** — or says nothing was found. Technically, this is a retrieval
  agent (RAG). On EnronQA, a public benchmark over real email, retrieval scored 0.92–0.93 while
  LoRA scored 0.00–0.79 even when trained directly on question-answer pairs (and the authors
  note that EnronQA's retrieval step is relatively easy).
- **What Saudade already has.** The hardest foundation is already built: resolved
  people with stable `uid`s, unified interaction timelines, closeness scores, dated roles, and
  relationship stories. What is needed on top is a question-oriented search index and a
  tool-using loop.
- **Where fine-tuning still helps.** A small LoRA helps with **how** to write or read, not with
  storing facts: drafting messages in the user's own voice, reading retrieved passages
  carefully, calling tools reliably, and saying "I don't know". **A style LoRA is cheap enough
  to test early:** roughly ~1 day on a 3B model (Section 3).

**Setting expectations.** Specific point questions ("what did X tell me about Y?") tend to work
well. Temporal questions and multi-conversation syntheses ("how did our discussion of Z
evolve?") will often come back incomplete regardless of method.

- Academic memory systems from 2024–25 score ~60–75% (Zep with GPT-4o reached 71.2% on
  LongMemEval).
- Commercial systems in 2026 reach ~86% in independent reproductions (Redis, using GPT-4o) and
  self-report 90–96%.
- Every one of those benchmarks uses frontier cloud models on clean English synthetic datasets.
  With a local 26B MoE model over messy, multilingual personal archives, expect noticeably
  lower numbers.

---

## 2. Options side by side

To anchor timing estimates on consumer local hardware, the table below uses published throughput
numbers from a unified-memory AMD GPU workstation (64 GB VRAM, Radeon 8060S on ROCm; see
Section 7):

- Qwen2.5-3B on 3.1M tokens × 3 epochs took ~17 h (~150 tok/s).
- Qwen2.5-7B took 42 h (~60 tok/s).
- Qwen3.5-9B ran out of memory during training.

The remaining figures are **order-of-magnitude estimates** for an illustrative ~25M-token
multi-decade personal archive on comparable local hardware.

| Option | What it is | Good for | Accuracy on objective facts (dates, who, when) | Hallucination risk | Cites sources? | Estimated cost & time on local 64 GB GPU | Effort |
|---|---|---|---|---|---|---|---|
| **A. Fine-tuning on raw conversations** | LoRA over raw message text | Imitating the user's writing style and voice | Low. In Ovadia et al., Mistral-7B went from 0.481 to 0.504 with plain fine-tuning and 0.588 with paraphrases, while RAG reached 0.875. Fine-tuning + RAG (0.81–0.83) scored **below** RAG alone. A Hackernoon report on fine-tuning over personal Telegram chats likewise found good style mimicry but poor context tracking. | **High.** The model learns to state personal claims confidently (Kang, 2024). | No | ~25M tokens on a 7–8B model at ~60 tok/s: **~5 days per epoch** (estimate). | Medium. Consumer ROCm training stacks can be fragile. |
| **B. Fine-tuning on synthetic Q&A** | Local model generates Q&A pairs from the archive; LoRA trains on them | Answer format, tool calls, saying "I don't know" | Low to medium. On EnronQA (5k–20k facts), LoRA scored 0.00–0.79 vs. 0.92–0.93 for RAG. | **High** for novel facts (Gekhman) | No | Generating 1–5M tokens: ~5.5–27 h. Training an 8B model: ~5–23 h per epoch (estimate). | Medium |
| **C. Continued pretraining with synthetic augmentation** (EntiGraph, SMT, Active Reading) | Rewrite the archive hundreds of ways and train on the synthetic corpus | "Closed-book" recall over a small corpus | Medium on book-reading benchmarks, poor on exact dates. EntiGraph: 56.2% closed-book vs. 60.4% RAG alone and ~62.6% combined. SMT: ~2–4% **relative** gain over RAG in 5 of 6 settings. | Medium to high | Poorly. Requires extra metadata to link facts back to sources. | Published recipes generate 100–400× the source corpus. On ~25M tokens, even **10×** is 250M tokens: ~69 days single-stream at ~42 tok/s (~10 days at ~300 tok/s batched, unverified), plus **~7 weeks** of 8B training. **100×** would take years. **Infeasible.** | Very high |
| **D. RAG / search agent over the archive** | Full-text + vector index and fixed SQLite tools; local model reads and cites | Facts, dates, who said what, exact counts | **Best available.** Point email lookup (EnronQA): BM25 puts the right passage in the top 5 ~88% of the time; GPT-4o answers ~81% (open 8B models score lower). Long-term memory: ~60–75% (academic, 2024–25), ~86% (reproduced, 2026, GPT-4o). Temporal reasoning remains hard. | Low to medium. Mitigated by mandatory citations and "not found". | **Yes**, and each citation links to the message | Indexing: FTS5 in minutes; vectors in ~1 h (nomic) or ~3–5 h (Qwen3-Embedding-0.6B). Answering: ~20–60 s (estimate). | ~16 dev days for core |
| **E. Hybrid (recommended)** | D + dated fact layer + optional small LoRA for style and reading | Everything above, cited and updated incrementally | Same as D plus targeted gains. Fact-enriched index keys: +9.4% recall, +5.4% end-to-end accuracy. Temporal query expansion: +6.8–11.3% recall with GPT-4o (small or zero gain with small local models). Contextualized chunks + BM25 + reranking: −67% retrieval failures (−49% without reranker) in Anthropic's Claude study; locally, context headers come from SQLite metadata or the local LLM. RAFT-style reader tuning. | Lowest among all options | Yes | D + background fact extraction (~1–2 GPU days per ~50k passages) + optional LoRA (hours to ~1 day) | D + ~10 optional days |

**Why a long context window does not solve it.** Gemma 4 26B-A4B accepts 256K tokens — roughly
1% of a large multi-decade archive. Filling the window would take 3–4 minutes per question, and
accuracy drops well before the limit: on LongMemEval, accuracy falls by 30–60% compared to
passing only the relevant conversations.

---

## 3. Recommendation: what to build and in what order

### Core architecture: search + agent inside Saudade

The topic-clustering index (`units`) was designed to group themes and match people to articles,
not to answer factual questions. For question answering over a long personal archive, it has
clear structural limits:

- Only a subset of personal text is indexed for topic clustering.
- Each unit is truncated at 1,200 characters, cutting off long emails and busy chat days.
- Group chats are excluded, even though they often hold a large share of chat text.
- There is no full-text keyword index.
- Vectors use the `clustering:` prefix — a measured choice for topics and outreach matching
  (0.69 MAP vs. 0.54 for Jina on the project's topic benchmark), whereas question answering
  needs a separate index using `search_query:` and `search_document:`. In addition, nomic v1.5
  is primarily English-trained, while personal archives often mix other languages.

**Build order** (estimated in working days of development):

1. **Passages with stable keys (2 d).** `memoria.py` writes to a separate `data/memoria.db`.
   Because it is completely rebuildable from `contacts.db`, it stays out of backups.
   - Emails split into ~1,500-character passages instead of truncated.
   - Chats split into sessions at 2-hour gaps of silence.
   - Typical scale for a multi-decade archive: a few hundred thousand passages.
   - Each passage gets a metadata header (date, channel, participants, subject or group title)
     built directly from SQLite without calling the LLM.
2. **Keyword search (1 d).** Diacritic-insensitive SQLite FTS5 (~0.2–0.5 GB on a large
   archive).
3. **Semantic search (1.5 d).** Dedicated search vectors, separate from topic vectors so
   neither overwrites the other. The default is `embeddinggemma:300m` (~0.6 GB, 768 numbers per
   passage, 100+ languages), chosen by measuring on a mostly Portuguese archive: 300 questions
   written by the local model from sampled passages, searched among a few thousand passages (the
   right ones, the best word matches of each question, and random ones). Share of questions with
   the right passage among the first 10, by meaning alone:

   | Model | First | First 10 | Relative speed |
   |---|---|---|---|
   | `embeddinggemma:300m` | 75% | 94% | 0.9 |
   | `embeddinggemma-2` | 72% | 92% | 0.7 |
   | `bge-m3` | 72% | 92% | 0.5 |
   | `nomic-embed-text` (mostly English) | 47% | 71% | 1 |
   | words only, no model | 34% | 68% | – |

   `qwen3-embedding:0.6b` was at least twice as slow and was not measured to the end. A small
   pool makes every number higher than on a whole archive; the order of the models is what counts.
   **A name is a hint, not a filter.** In more than half of those questions, the person named was
   not in the conversation that held the answer (someone else told it). Limiting the search to the
   conversations with the person named hid the right passage; using the name as search words
   doubled what the words search finds. Only a person chosen on the screen limits the search.
4. **Hybrid retrieval (1.5 d).** Combine keyword and vector rankings with Reciprocal Rank
   Fusion (RRF), filter by person, date range, and channel, and parse dates in code.
5. **Fixed tools (2 d).** `find_person`, `person_timeline`, `count_messages`,
   `search_messages`, `read_passage`, `last_conversations`, `owed_replies`. The model **never
   writes raw SQL**: even frontier models solve only ~40% of full Spider 2.0 and ~53% of
   Spider 2.0-Lite on real schemas (2026 leaderboard; up from 21% at launch in 2024).
6. **Router and agent loop (2.5 d).**
   - Structural questions ("first time", "how many", "in what year") go straight to SQL.
   - People lists ("emails of people who sent me more than 3 messages and to whom I sent more
     than 3", "the 200 closest people who speak Portuguese", "the most important person in my
     life today") go to a fixed tool with typed filters (`people_query.find`) parsed by rules.
     When rules leave a number or word unused, or match no rule, the local model returns a
     typed JSON plan (tool + filters) validated in code; rule-parsed constraints take
     precedence. Answers state what was understood (`"I understood: …"`), what came from the
     model (`"Read by the local model: …; check it"`), and what could not be used
     (`"Not used: …"`). The UI renders a table with email copy buttons, or — for single-person
     superlatives — the person, why, and runners-up.
   - Open-ended content questions go to the retrieval loop.
   - Every citation must match a passage key actually returned by a tool in that run.
   - "Not found" is a first-class valid answer.
   - Newer facts supersede older ones ("present weighs more than past").
7. **Evaluation harness (3 d).** See Section 4.
8. **Ask screen, passage viewer, and "Ask about this person" box on Profile (2.5 d).**

**Core total: ~16 days**, plus ~2 days to connect with outreach drafts and profiles.

**Layers beyond single-passage retrieval (decided order: 1 → 2 → 4 → 3):**

1. **Layer 1 — Person correspondence sheets (`sheets.py`, built).** `contacts sheets` (`fichas`)
   reads missing ~24k-char correspondence blocks across every person (`kinds.PERSON_ONLY`) with at
   least `sheets_min_messages` (default 20) one-to-one messages in a single year, closest first,
   reusing `story_notes` (same reader model, language, prompts, and content-addressed `block_hash`
   as relationship stories so no block is ever read twice) under a bounded per-update time budget
   (`sheets_budget_minutes`, default 20 min). During `memoria.index()`, each note line is grounded
   in code — without a model — to the `passages` that hold the lines the reader numbered
   (`sheet_notes`, `sheet_notes_fts` in `data/memoria.db`); a note whose number, date or "not" does
   not agree with its messages stays marked `backed = 0` ("unbacked") and is never shown.
2. **Layer 2 — Year sheets (`sheets.py`, built).** Content-hashed annual summaries (`year_sheets`
   in `contacts.db`, `sheet_years` in `data/memoria.db`) written from the backed notes of the most
   present people and short dated samples of the most active group chats in each year (split into
   chronological parts when needed; closed years skip with zero model calls unless inputs changed).
   Every sentence cites `[N1, N2...]` items resolving to real `passages`, and uncited sentences are
   cut in code. Questions with no subject of their own (a year, a decade, "over time", "how did our
   friendship change") in `memoria._open` receive chronological period notes and year sheets
   before raw passages, while every answer resolves `[Nk]` citations in code back to the underlying
   message passages.
3. **Layer 4 — Subject lists with proof (`subject_people.py`) and research mode (`research.py`), built.** A
   question for people by what their messages tell ("who has done a silent retreat") gives a list
   where every person carries the message that shows it, checked one by one by the local model. Asking
   about eight people at once was measured too: it lost a quarter or more of the right people and,
   with the check each one still needs, saved little time. A broad question can also be researched in
   depth: several searches, findings that point at their messages, and the path it took.
4. **Layer 3 — Dated facts (`life_facts.py`, built).** Jobs, studies, homes, trips, and family events
   with a beginning and an end, taken from the notes of Layer 1, linked to their messages, and
   corrected by the owner on **Profile** ("Life line"). "When did Ana change jobs?" is told from
   them at once, with no model.

Other optional extensions:

- tweet text indexing;
- attachment text (PDFs) extracted from the mbox;
- opt-in IMAP email sync (off by default).

**What is reused from Saudade:**

- stable person `uid`s and resolved identities;
- rules linking every message to a person;
- `interactions`, `closeness`, and current/past roles;
- sensitive-passage filters in `evidence.py`;
- `evaluate.noul` yes/no probability scoring as reranker or judge;
- single-GPU job queue;
- hard block against `:cloud` models.

### Where a LoRA still makes sense, and when

| Use case | Training data | Worth doing when |
|---|---|---|
| **User's voice in outreach drafts** | **Only text sent by the user**, so third-party writing never enters the weights. In a multi-decade archive, sent text is typically a few million tokens across email and one-on-one chat. | **Most realistic short-term fine-tuning experiment.** At a few million tokens (~1–1.5× the dev.to benchmark corpus), training takes **~1 day on a 3B model** (3 epochs) or ~2.5–3 days on a 7B model. Worth trying if prompted drafts sound generic. |
| **RAFT-style reader** (reading retrieved passages, ignoring distractors, citing accurately) | Question + passages + answer triples generated by the evaluation harness | When retrieval finds the right passage but the local model misreads it. On HotpotQA, RAFT scored 35.3 vs. 6.4 for plain domain fine-tuning. |
| **Tool use and abstention ("I don't know")** | Synthetic questions, including unanswerable examples labeled as "not found" | When the local model struggles with tool sequencing or guesses when evidence is missing. In Gekhman et al., abstention training reached 61.8% precision on answered questions while answering ~59% (vs. 43% answering all): a precision-coverage trade-off. |

**Apple Silicon Mac as a secondary training option.** `mlx-lm` can train a style LoRA locally
on an Apple Silicon Mac without blocking the main machine's Ollama queue, preserving full local
privacy. With 32 GB or more of unified memory, a 3–8B LoRA fits comfortably.

**Decision rule.** Never train a LoRA before building a reference question set and measuring
retrieval alone; otherwise there is no way to tell whether fine-tuning helped. An
EntiGraph-style experiment over distilled summaries (stories and profiles, ~1–5M tokens) is
possible, though in the paper EntiGraph + RAG beat RAG alone by only a few points — keep it
last, if at all.

**Practical hardware caveats** (for example, on Linux workstations with unified-memory AMD GPUs
such as Strix Halo / `gfx1151`):

- **Official framework support.**
  - Default PyTorch wheels target CUDA; training on AMD requires a separate ROCm environment.
  - ROCm 10.2.0 release notes (2026-11-18) list official PyTorch support on `gfx1151` **for
    Windows only**; Linux training relies on community or nightly builds (TheRock, `kyuz0`
    containers).
  - Unsloth Studio AMD training support for Gemma 4 is still listed as upcoming.
  - Setting up a separate ROCm training environment is optional and up to the user.
- Ollama bundles its own ROCm runtime for inference, so local inference works out of the box
  even where PyTorch training does not.
- **Unified memory tuning.**
  - BIOS-allocated VRAM (e.g., 64 GB) is not a hard ceiling on ROCm: with 64 GB UMA, ROCm can
    address ~95 GB (64 GB VRAM + ~31 GB GTT).
  - Raising GTT (`ttm.pages_limit`) or lowering UMA can expose ~90–110 GB at the cost of host
    CPU RAM; community Strix Halo fine-tuning guides report ~80 GB peak usage during training.
- **Linux kernel stability.**
  - Red Hat bug 2457514 documents full system hangs (SMU/firmware) on Strix Halo under kernels
    6.19.10 through 6.19.13, even under sustained inference (`llama.cpp`, `vLLM`).
  - The `amdgpu.no_vpe_idle_pg=1` workaround helps only partially; community guides recommend
    kernel 7.0.x for multi-day training runs (alongside 30–60 min checkpoints).

---

## 4. Pilot: measure before investing further

**Estimated duration: ~2 weeks** (~10 working days). The pilot implements a minimal version of
steps 1–6 plus the evaluation command, running 100% locally and printing **aggregate numbers
only** in the terminal.

**Evaluation sets:**

1. **Structured questions generated from SQLite.** First and last contact, primary channel,
   peak year, annual message counts, negative checks, and nonexistent people, sampled from
   active contacts (20+ messages across 3+ years).
2. **Content questions.** The local model writes questions from sampled passages; keep only
   questions answerable with the passage and unanswerable without it. Measures retrieval recall
   with no manual labeling.
3. **User-written benchmark.** 100–150 questions and reference answers written by the user on
   their own archive, covering all question types (including unanswerable ones) in the real
   mix of languages they use.
4. **Local judge.** A second local model distinct from the answering model, calibrated against
   ~100 user-graded answers.

**Target thresholds.** These are engineering targets to calibrate during the pilot, not
literature baselines (published benchmarks all evaluate frontier cloud models on English test
sets):

| Metric | Target to proceed |
|---|---|
| Structured questions (via router + SQL) | ≥ 95% exact |
| Search Recall@10 on content questions | ≥ 85% (reference: BM25 Recall@5 is ~88% on EnronQA) |
| Best search setup vs. existing topic vectors (nomic `clustering:`) | Clear gain in head-to-head comparison |
| Accuracy on user point questions | ≥ 75% |
| Valid citations (point to a real returned passage supporting the claim) | 100% valid keys; ≥ 90% support the answer |
| Unanswerable questions answered with "not found" | ≥ 80% |
| Local judge agreement with user labels | ≥ 85% |
| Median response latency | ≤ 60 s |

**Estimated pilot GPU time:**

- generate and filter ~600 content questions: ~1–1.5 h;
- full evaluation run of 400 questions: ~4.5 h;
- retrieval-only comparisons: minutes.

**What the pilot tells us.** Which question types work reliably, whether failures come from
retrieval, reading, or temporal reasoning, and whether any LoRA has a concrete gap worth
targeting.

---

## 5. Connecting the archive to the present

The search index updates incrementally on `contacts update` (or `contacts memory index`) via
content hashes (`text_hash` for FTS5 headers + bodies, and `body_hash` — stripped of chat speaker
prefixes — for vector validity, so renaming or merging a person updates keyword search without
invalidating email or single-part chat vectors). On the **Ask** screen, the user can turn on
meaning search (with measured speed/ETA, cooperative stop/resume, missing-model download via the
local-AI route, and an option to switch from an older active embedding model to the current
default while keeping search on the active model until the rebuild finishes) and mark any answer
right or wrong (`ask_verdict` in `contacts.db`, deduplicated by `live_uid`, included in
`OWNER_TABLES` backups and excluded from disguised demos; re-evaluated in aggregate by
`contacts memory evaluate --with-model`). Daily new volume is small — typically up to a few hundred chat
messages and a few dozen interactions per day — while Takeout email stays static until the next
Takeout import. A fine-tuned model, by contrast, is a frozen snapshot: retraining risks
forgetting, and deleting facts from weights does not work.

- **Outreach drafts.**
  - Without passage search, drafts receive a general sample of snippets
    (`evidence.general_sample`), which already strips passages flagged as sensitive (romance,
    finances, health, layoffs).
  - With passage search, drafts can receive **passages where you and that person discussed the
    article's topic** — the most immediate product improvement.
  - Requirement: topic-matched passages **must pass through the exact same sensitive-passage
    filter**, enforced by tests.
- **Profile.** Gains latest conversation snippets, owed-reply indicators, and the "Ask about
  this person" box.
- **Present weighs more than past.** Facts carry dates so newer facts supersede older ones. On
  StateMemBench, explicit state tracking improved accuracy by +15 to +32 points (+32 to +67
  with added context).
- **Freshness.** Email answers cover up to the latest Takeout; messengers cover up to the
  latest import or relay delivery.

**Everyday example questions:**

| Category | Question | Difficulty |
|---|---|---|
| Structural | "When did I first exchange a message with X, and on which channel?" | **Easy** (SQL) |
| Structural | "How many messages did I exchange with X per year?" | **Easy** (exact count) |
| Structural | "Who did I talk to the most in 2012?" | **Easy** |
| Present | "Who do I owe a reply to for over 30 days?" | **Easy to medium** |
| Point lookup | "What did X tell me about the cycling trip?" | **Medium** (retrieval-dependent) |
| Point lookup | "In which conversation did someone recommend book Y?" | **Medium** |
| Present / action | "For this article on gardening, which current contacts have discussed it with me, and what did they say?" | **Medium** |
| Present / action | "Before I call X: summarize our last conversation and anything left open." | **Medium** |
| Temporal / state change | "When did X change jobs, and where do they work today?" | **Hard** (fact updating) |
| Multi-conversation | "How did my conversations with X about photography evolve from 2020 to 2024?" | **Medium to hard** (fed by chronological person sheets grounded in passages; deeper multi-search research mode next) |
| Thematic aggregation | "Who are the people I talked with the most about gardening?" | **Hard** (needs subject lists with passage proof, Layer 4) |
| Overview | "What was my 2009 mostly about?" | **Medium to hard** (fed by passage-grounded year sheets and period notes) |
| Unanswerable | "When did I meet [nonexistent person]?" | Test case: must answer "not found" |

Countable facts (interactions, dates) come back exact. Topic counts are approximate. Temporal
and multi-conversation syntheses are often partial: for comparison, Zep with GPT-4o scored
62.4% on temporal and 57.9% on multi-session questions, and local models score lower.

---

## 6. Risks and limits

**Privacy**
- Everything runs locally: Ollama, SQLite, and FTS5, with zero cloud calls.
- A model fine-tuned on personal messages becomes a **compressed, extractable copy of those
  messages**, including third-party speech (Carlini, 2021). Any trained weights must be
  protected like `contacts.db` and never published.
- **Weights cannot selectively forget** (TOFU). In an index, deleting a message is deleting a
  row.

**Third-party privacy**
- Group chats often represent a large fraction of chat text, much of it people talking to one
  another rather than to the user. Group search can be toggled (`--no-groups` / "include
  groups").
- Any style LoRA must train **only on messages sent by the user**, ideally from one-on-one
  conversations.
- Any retrieval feeding outreach drafts inherits the sensitive-passage filter.

**Wrong answers**
- Local models are weaker than frontier cloud models at multi-step tool use and temporal
  reasoning.
- Mandatory citations and "not found" reduce hallucination risk without eliminating misreads.
- Any local evaluation judge must be calibrated against user labels.

**Prompt injection**
- Newsletters and spam inside an email archive can contain instructions aimed at an LLM.
- Agent tools are strictly read-only, with no network access and no message-sending capability.
  Bulk mail stays excluded from passages by default.

**Technical edge cases**
- `interactions.day` is stored in UTC, while users live in a local time zone ahead of or behind
  UTC, so late-night messages can land on the adjacent calendar day.
- SQLite FTS5 has no built-in stemmer for languages such as Portuguese; prefix stem matching or
  query expansion handles inflections.

**Hardware**
- Sharing one local GPU means long training runs would block normal Saudade jobs for
  hours or days unless offloaded to a second machine.
- On Linux with newer unified-memory AMD GPUs (`gfx1151`), PyTorch training support remains
  experimental (`bitsandbytes` wheels, FlashAttention-2, MoE kernels, `bf16` NaNs), and kernels
  6.19.10–6.19.13 have known SMU hangs under sustained load (7.0.x recommended).
- Gemma 4 26B-A4B (MoE) is a poor candidate for local LoRA (>40 GB required, QLoRA
  discouraged); a 12B model takes ~67 GB in `bf16` LoRA (fits only with expanded GTT) or ~26 GB
  in QLoRA.

**Open questions for the pilot:**
- how reliably local Gemma or Qwen models follow a 3–6 tool loop across languages;
- which multilingual embedding model performs best on real personal archives;
- measured 8B LoRA training throughput on local hardware (verifiable with a 15–30 min smoke
  test);
- practical unified-memory footprint for style LoRA training on Apple Silicon.

---

## 7. References

**Fact learning in model weights**
- Gekhman et al., *Does Fine-Tuning LLMs on New Knowledge Encourage Hallucinations?*, EMNLP 2024. https://arxiv.org/abs/2405.05904
- Ovadia et al., *Fine-Tuning or Retrieval? Comparing Knowledge Injection in LLMs*, 2023/2024. https://arxiv.org/abs/2312.05934
- Kandpal et al., *Large Language Models Struggle to Learn Long-Tail Knowledge*, ICML 2023. https://arxiv.org/abs/2211.08411
- Soudani et al., *Fine Tuning vs. Retrieval Augmented Generation for Less Popular Knowledge*, 2024. https://arxiv.org/abs/2403.01432
- Kalai, Nachum, Vempala, Zhang, *Why Language Models Hallucinate*, 2025. https://arxiv.org/abs/2509.04664
- Berglund et al., *The Reversal Curse*, ICLR 2024. https://arxiv.org/abs/2309.12288
- Allen-Zhu & Li, *Physics of Language Models 3.1*, ICML 2024. https://arxiv.org/abs/2309.14316 ; *3.3*, 2024. https://arxiv.org/abs/2404.05405
- Yang et al., *Synthetic Continued Pretraining* (EntiGraph), ICLR 2025. https://arxiv.org/abs/2409.07431
- Han et al., *Synthetic Mixed Training*, 2026. https://arxiv.org/abs/2603.23562
- Lin et al. (Meta), *Learning Facts at Scale with Active Reading*, 2025. https://arxiv.org/abs/2508.09494
- Abonizio et al., *Comparing Knowledge Injection Methods for LLMs in a Low-Resource Regime*, 2025. https://arxiv.org/abs/2508.06178
- Jiang et al., *Instruction-tuned Language Models are Better Knowledge Learners*, ACL 2024. https://arxiv.org/abs/2402.12847
- Sun et al., *How new data permeates LLM knowledge and how to dilute it*, 2025. https://arxiv.org/abs/2504.09522
- Kang et al., *Unfamiliar Finetuning Examples Control How LMs Hallucinate*, 2024. https://arxiv.org/abs/2403.05612
- Biderman et al., *LoRA Learns Less and Forgets Less*, TMLR 2024. https://arxiv.org/abs/2405.09673
- Lin et al., *Continual Learning via Sparse Memory Finetuning*, 2025. https://arxiv.org/abs/2510.15103 ; Berges et al., *Memory Layers at Scale*. https://arxiv.org/abs/2412.09764
- Gupta et al., *Model Editing at Scale leads to Gradual and Catastrophic Forgetting*, ACL 2024 Findings. https://arxiv.org/abs/2401.07453
- Maini et al., *TOFU*, 2024. https://arxiv.org/abs/2401.06121
- Carlini et al., *Extracting Training Data from LLMs*, 2021. https://arxiv.org/abs/2012.07805

**Context compression into weights**
- Sun & Choi, *End-to-End Test-Time Training for Long Context*. https://arxiv.org/abs/2512.23675
- Eyuboglu et al., *Cartridges*. https://arxiv.org/abs/2506.06266
- Zweiger et al., *SEAL*. https://arxiv.org/abs/2506.10943

**Retrieval, memory, and evaluation**
- Zhang et al., *RAFT*, 2024. https://arxiv.org/abs/2403.10131
- Jin et al., *Search-R1*, 2025. https://arxiv.org/abs/2503.09516
- Wu et al., *LongMemEval*, ICLR 2025. https://arxiv.org/abs/2410.10813
- Maharana et al., *LoCoMo*, 2024. https://arxiv.org/abs/2402.17753
- Chhikara et al., *Mem0*, 2025. https://arxiv.org/abs/2504.19413
- Rasmussen et al., *Zep*, 2025. https://arxiv.org/abs/2501.13956 ; Graphiti. https://github.com/getzep/graphiti
- Redis, *Agent Memory Benchmark Report*, 2026. https://redis.io/resources/agent-memory-benchmark-report/
- Mei et al., *ATM-Bench*, 2026. https://arxiv.org/abs/2603.01990 ; Cheng et al., *LifeBench*, 2026. https://arxiv.org/abs/2603.03781
- Zheng et al., *LifeDialBench*, ACL 2026 Findings. https://arxiv.org/abs/2604.11182
- Tan et al. (Meta), *TimelineQA*, ACL 2023 Findings. https://arxiv.org/abs/2306.01069
- *TReMu*, ACL 2025 Findings. https://arxiv.org/abs/2502.01630
- Ryan et al., *EnronQA*, 2025. https://arxiv.org/abs/2505.00263
- Biswal et al., *Text2SQL is Not Enough (TAG)*, 2024. https://arxiv.org/abs/2408.14717
- Lei et al., *Spider 2.0*, 2024, and current leaderboard. https://arxiv.org/abs/2411.07763 ; https://spider2-sql.github.io/
- Fan et al., *Can Agent Memory Systems Track Evolving State?*, 2026. https://arxiv.org/abs/2608.19652
- Sun et al., *Rethinking How to Remember (TriMem)*, 2026. https://arxiv.org/abs/2605.19952
- Gutiérrez et al., *HippoRAG 2*, ICML 2025. https://arxiv.org/abs/2502.14802 ; Edge et al., *GraphRAG*. https://arxiv.org/abs/2404.16130
- Microsoft Research, *LazyGraphRAG*. https://www.microsoft.com/en-us/research/blog/lazygraphrag/
- Sarthi et al., *RAPTOR*, 2024. https://arxiv.org/abs/2401.18059
- Anthropic, *Contextual Retrieval*, 2024. https://www.anthropic.com/news/contextual-retrieval
- Letta, *Benchmarking AI Agent Memory*, 2025 (self-reported). https://www.letta.com/blog/benchmarking-ai-agent-memory
- Thakur et al., *BEIR*, 2021. https://arxiv.org/abs/2104.08663 ; Cormack et al., *Reciprocal Rank Fusion*, SIGIR 2009. https://plg.uwaterloo.ca/~gvcormac/cormacksigir09-rrf.pdf
- Liu et al., *Lost in the Middle*, TACL. https://arxiv.org/abs/2307.03172 ; Modarressi et al., *NoLiMa*, ICML 2025. https://arxiv.org/abs/2502.05167
- Zheng et al., *Judging LLM-as-a-Judge*, NeurIPS 2023. https://arxiv.org/abs/2306.05685
- Greshake et al., *Indirect Prompt Injection*, 2023. https://arxiv.org/abs/2302.12173

**Models, embeddings, and full-text search**
- Zhang et al., *Qwen3 Embedding*, 2025. https://arxiv.org/abs/2506.05176
- Nomic, `nomic-embed-text-v1.5` and `v2-moe` model cards. https://huggingface.co/nomic-ai/nomic-embed-text-v1.5 ; https://huggingface.co/nomic-ai/nomic-embed-text-v2-moe
- SQLite FTS5. https://www.sqlite.org/fts5.html
- Gemma 4 model card. https://ai.google.dev/gemma/docs/core/model_card_4

**Hardware and tooling**
- AMD ROCm 10.2.0 release notes. https://rocm.docs.amd.com/en/docs-10.2.0/about/release-notes.html
- AMD fine-tuning playbooks. https://developer.amd.com/playbooks/pytorch-finetuning ; https://developer.amd.com/playbooks/unsloth-llms-finetuning
- Unsloth, AMD. https://unsloth.ai/docs/basics/amd ; Gemma 4. https://unsloth.ai/docs/models/gemma-4/train
- kyuz0, *amd-strix-halo-llm-finetuning*. https://github.com/kyuz0/amd-strix-halo-llm-finetuning
- *strix-halo-llm-finetune-guide*. https://github.com/h34v3nzc0dex/strix-halo-llm-finetune-guide
- Red Hat bug 2457514 (kernel 6.19.x hangs). https://bugzilla.redhat.com/show_bug.cgi?id=2457514
- ROCm/TheRock #9198. https://github.com/ROCm/TheRock/issues/9198
- Ollama: import. https://docs.ollama.com/import ; tool support. https://ollama.com/blog/tool-support ; rerank (issue #4510). https://github.com/ollama/ollama/issues/4510
- `mlx-lm` LoRA. https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/LORA.md

**Reports on fine-tuning over personal chat archives**
- dev.to, *I trained an LLM on 75k of my own messages* (style only; facts came from a separate model; Radeon 8060S timing measurements). https://dev.to/niclydon/i-trained-an-llm-on-75k-of-my-own-messages-so-it-would-stop-writing-like-a-chatbot-1dpi
- Hackernoon, *I fine-tuned an LLM with my Telegram chat history*, 2024. https://hackernoon.com/i-fine-tuned-an-llm-with-my-telegram-chat-history-heres-what-i-learned
