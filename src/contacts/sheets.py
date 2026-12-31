"""Dated person correspondence sheets and year sheets for Ask (`contacts sheets` / `fichas`).

Shares `story_notes` (the exact same reader model, language, prompts, and content-addressed
block hashes) with `story.py` so every block read for a relationship story serves Ask and
every block read for Ask serves a future relationship story without calling the model twice.

Eligibility: all people (`kinds.PERSON_ONLY`, never the owner or companies) who exchanged at
least `sheets_min_messages` (default 20) one-to-one messages in any single UTC year, ordered
closest first (`MAX(today, peak * 0.6)`). Reading is interruptible and resumable block by
block, bounded by `--limit N` (blocks) or `--minutes M` (time budget per update in
`pipeline.py`, default `sheets_budget_minutes` = 20 min, never unlimited).

Every note line in `story_notes` is grounded deterministically (without calling any generative
model) against `memoria.db`'s `passages` of that person in the note's month (or in the source
block's date span when only a year is given), restricted to passages whose text actually
appears inside the source block, weighted by inverse document frequency (rarer content words
weigh more) and optional vector cosine similarity when search vectors exist. Notes below the
measured proof floor are marked `backed = 0` ("sem prova") and are never cited as facts.

For each active year, `write_year_sheets` writes a short factual summary ("O ano") from the
backed notes of the people most present in that year and the most active group chats, splitting
into chronological parts when the year's notes exceed `YEAR_PART_CHARS` and caching by input
hash so closed years are never recomputed unless their inputs changed. Every sentence must cite
valid `[N1, N2...]` items (which resolve to `passage_keys`); sentences lacking a valid citation
or failing date/claim safety checks are removed in code.
"""

from __future__ import annotations

import calendar
import contextlib
import hashlib
import json
import math
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import numpy as np

from . import db, evidence, i18n, interactions, kinds, lexicon, markers, ollama, settings, story, story_notes, topics
from .i18n import N_, t, tn
from .identity import norm_name

SECONDS_PER_BLOCK = 18.0   # initial estimate per ~24k-char block before measurement on this computer
GROUNDING_VERSION = "2"
YEAR_VERSION = 1
MAX_NOTE_PASSAGES = 3
BLOCK_TOKEN_OVERLAP_MIN = 0.60
MIN_IDF_COVERAGE = 0.25
SINGLE_WORD_COVERAGE_MIN = 0.45
VEC_WITH_LEX_MIN = 0.45
VEC_ONLY_MIN = 0.62

YEAR_MAX_PEOPLE = 30
YEAR_MAX_NOTES_PER_PERSON = 18
YEAR_MAX_GROUPS = 8
YEAR_MIN_GROUP_MESSAGES = 2
YEAR_SNIPPETS_PER_GROUP = 3
YEAR_PART_CHARS = 18_000
YEAR_PREDICT = 650
YEAR_MIN_READY_NOTES = 3
YEAR_BUDGET_SHARE = 0.25

WIDE_PERIOD_DAYS = 300
WIDE_MAX_NOTES = 24
POINT_MAX_NOTES = 4

_WIDE_EVOLUTION_RE = re.compile(
    r"\bao longo d[eo]s?\s+(?:tempo|anos)\b"
    r"|\bcom o tempo\b|\bcomo\s+(?:mudou|mudaram|evoluiu|evoluiram)\b"
    r"|\b(?:mudou|evoluiu|transformou)\s+(?:minha|nossa|o|a)\b"
    r"|\bevolucao\b|\btrajetoria\b|\bfases\s+d[aeo]\b|\bpanorama\b"
    r"|\bover\s+(?:time|the\s+years)\b|\bthrough\s+the\s+years\b|\bacross\s+the\s+years\b"
    r"|\bhow\s+(?:did|has|have)\b.{0,50}\b(?:chang\w*|evolv\w*)\b"
    r"|\bevolution\s+of\b|\bnel\s+tempo\b|\bnegli\s+anni\b|\ba\s+lo\s+largo\b"
)
_RELATIONSHIP_RE = re.compile(
    r"\b(?:minha|nossa)\s+(?:relacao|amizade|historia|convivencia)\b"
    r"|\brelacionamento\s+com\b|\brelacao\s+com\b|\bamizade\s+com\b|\bhistoria\s+com\b"
    r"|\bquem\s+(?:e|foi)\b"
    r"|\b(?:my|our)\s+(?:relationship|friendship|history|story)\b"
    r"|\b(?:relationship|friendship|history)\s+with\b"
    r"|\bwho\s+(?:is|was)\b"
)
_FRAMING_TERMS = frozenset({
    "mudou", "mudaram", "mudanca", "evoluiu", "evoluiram", "evolucao", "transformou",
    "relacao", "relacionamento", "amizade", "historia", "convivencia", "trajetoria",
    "fases", "fase", "panorama", "resumo", "resuma", "resumir", "longo", "tempo", "anos",
    "vida", "aconteceu", "aconteceram", "geral", "tudo",
    "change", "changed", "evolve", "evolved", "evolution", "relationship", "friendship",
    "history", "story", "summary", "summarize", "summarise", "happened", "mostly", "life",
    "time", "years", "overall",
})
_MULTI_CITE_GROUP_RE = re.compile(r"\[(\s*[PN]\d{1,4}(?:\s*[,;/]\s*[PN]\d{1,4})+\s*)\]")
_BRACKET_HANDLE_RE = re.compile(r"\[\s*([PN]\d{1,4})\s*\]")
_DUP_NUM_CITE_RE = re.compile(r"(\[\d+\])(?:\s*\1)+")

YEAR_SCHEMA = """
CREATE TABLE IF NOT EXISTS year_sheets (
    year INTEGER NOT NULL,
    lang TEXT NOT NULL,
    model TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    text TEXT NOT NULL,
    sentences TEXT NOT NULL,      -- JSON [{"text": "...", "passage_keys": ["e:...", ...]}]
    created_at INTEGER NOT NULL,
    PRIMARY KEY (year, lang)
);
"""

_ORIG_PREPARE_PERSON = story_notes.prepare_person

MEMORIA_SCHEMA = """
CREATE TABLE IF NOT EXISTS sheet_notes (
    id INTEGER PRIMARY KEY,
    uid TEXT NOT NULL,
    when_date TEXT NOT NULL,      -- 'YYYY-MM-DD', 'YYYY-MM', 'YYYY-MM..YYYY-MM', or 'YYYY'
    sort_day TEXT NOT NULL,       -- 'YYYY-MM-DD' start for chronological ordering and range queries
    end_day TEXT NOT NULL,        -- 'YYYY-MM-DD' end (inclusive)
    text TEXT NOT NULL,           -- clean note text without leading bullet/date
    block_hash TEXT NOT NULL,     -- story_notes.block_hash of origin
    passage_keys TEXT NOT NULL,   -- JSON list of supporting passages.key ([] when backed = 0)
    score REAL NOT NULL,          -- proof score
    backed INTEGER NOT NULL       -- 1 = proven by passage_keys; 0 = 'sem prova' (never cited alone)
);
CREATE INDEX IF NOT EXISTS idx_sheet_notes_uid ON sheet_notes(uid, sort_day);
CREATE INDEX IF NOT EXISTS idx_sheet_notes_day ON sheet_notes(sort_day, backed);
CREATE INDEX IF NOT EXISTS idx_sheet_notes_block ON sheet_notes(block_hash);
CREATE VIRTUAL TABLE IF NOT EXISTS sheet_notes_fts USING fts5(
    text, content='sheet_notes', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS sheet_notes_ai AFTER INSERT ON sheet_notes WHEN new.backed = 1 BEGIN
    INSERT INTO sheet_notes_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS sheet_notes_ad AFTER DELETE ON sheet_notes WHEN old.backed = 1 BEGIN
    INSERT INTO sheet_notes_fts(sheet_notes_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS sheet_notes_au AFTER UPDATE ON sheet_notes BEGIN
    INSERT INTO sheet_notes_fts(sheet_notes_fts, rowid, text)
        SELECT 'delete', old.id, old.text WHERE old.backed = 1;
    INSERT INTO sheet_notes_fts(rowid, text)
        SELECT new.id, new.text WHERE new.backed = 1;
END;
CREATE TABLE IF NOT EXISTS sheet_years (
    id INTEGER PRIMARY KEY,
    year INTEGER NOT NULL,
    lang TEXT NOT NULL,
    ord INTEGER NOT NULL,
    text TEXT NOT NULL,
    passage_keys TEXT NOT NULL,   -- JSON list of verified existing passages.key
    UNIQUE (year, lang, ord)
);
CREATE INDEX IF NOT EXISTS idx_sheet_years_year ON sheet_years(year, lang);
CREATE TABLE IF NOT EXISTS sheet_person_state (
    uid TEXT PRIMARY KEY,
    con_fp TEXT NOT NULL,
    passages_fp TEXT NOT NULL,
    vec_fp TEXT NOT NULL,
    block_slots TEXT NOT NULL     -- JSON [[bh_ml1, bh_ml2, ...], ...]
);
CREATE TABLE IF NOT EXISTS sheet_blocks (
    block_hash TEXT PRIMARY KEY,
    uid TEXT NOT NULL,
    notes_hash TEXT NOT NULL,
    passages_fp TEXT NOT NULL,
    vec_stamp TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sheet_note_vectors (
    space TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    vector BLOB NOT NULL,
    PRIMARY KEY (space, text_hash)
) WITHOUT ROWID;
CREATE VIRTUAL TABLE IF NOT EXISTS passages_vocab USING fts5vocab(passages_fts, 'row');
"""

# ------------------------------------------------------------------ Year sheet prompts (pt, en, it, es)

YEAR_SYSTEM_PT = (
    "Você escreve um resumo curto e factual de um ano da vida do dono de um arquivo privado de mensagens, "
    "usando só as notas numeradas fornecidas. Não invente nem deduza vínculos. "
    "Responda só com o resumo, em português do Brasil, citando em cada frase as notas usadas ([N1], [N2]...)."
)
_YEAR_SYSTEM_EN = (
    "You write a short, factual summary of one year in the life of the owner of a private message archive, "
    "using only the numbered notes provided. Do not invent or infer ties. "
    "Reply only with the summary, in {lang_name}, citing in every sentence the notes used ([N1], [N2]...)."
)
YEAR_SYSTEM_BY_LANG: dict[str, str] = {
    "pt": YEAR_SYSTEM_PT,
    "en": _YEAR_SYSTEM_EN.format(lang_name="English"),
    "it": _YEAR_SYSTEM_EN.format(lang_name="Italian"),
    "es": _YEAR_SYSTEM_EN.format(lang_name="Spanish"),
}

YEAR_PROMPT_PT = f"""Escreva um resumo curto e factual do ano de {{year}} (3 a 6 frases em um único parágrafo, sem título e sem lista) a partir das notas numeradas abaixo:
- Destaque os principais acontecimentos, projetos, trabalho, estudos, viagens, mudanças, eventos e conversas marcantes do ano, em ordem aproximada de tempo, tratando o dono do arquivo ({markers.ME}) por "você" e citando as outras pessoas pelo nome.
- OBRIGATÓRIO: termine CADA frase com os códigos entre colchetes das notas que a sustentam, como [N1] ou [N2, N5]. Frases sem código válido serão descartadas.
- REGRAS: afirme SÓ o que está escrito nas notas. Não deduza parentesco, namoro/casamento nem sociedade por palavras de carinho, sobrenome igual ou menções a terceiros. O que estiver marcado como "em grupo" aconteceu num grupo de conversa, nunca em conversa a dois. Não escreva sobre o que falta nem copie e-mails, telefones ou endereços.

NOTAS DE {{year}} ({markers.ME} = você, dono do arquivo):
{{notes}}"""

_YEAR_PROMPT_EN = f"""Write a short, factual summary of the year {{year}} (3 to 6 sentences in a single paragraph, with no heading and no list) from the numbered notes below:
- Highlight the main events, projects, work, studies, trips, moves, gatherings, and notable conversations of the year in rough chronological order, addressing the archive owner ({markers.ME}) as "you" and naming other people.
- MANDATORY: end EVERY sentence with the bracketed codes of the notes that support it, such as [N1] or [N2, N5]. Sentences without a valid code will be discarded.
- RULES: state ONLY what is explicitly written in the notes. Do not infer kinship, dating/marriage, or business partnership from affectionate words, shared surnames, or mentions of third parties. Anything marked "in group" took place in a group chat, never one-on-one. Do not write about what is missing and do not copy email addresses, phone numbers, or street addresses.

NOTES FROM {{year}} ({markers.ME} = you, archive owner):
{{notes}}"""

YEAR_PROMPT_BY_LANG: dict[str, str] = {
    "pt": YEAR_PROMPT_PT,
    "en": _YEAR_PROMPT_EN,
    "it": _YEAR_PROMPT_EN + "\n\nWrite in Italian.",
    "es": _YEAR_PROMPT_EN + "\n\nWrite in Spanish.",
}

YEAR_PART_PROMPT_PT = f"""Resuma esta parte das notas do ano de {{year}} em 2 a 4 frases curtas e factuais (sem título e sem lista), tratando o dono do arquivo ({markers.ME}) por "você", citando as pessoas pelo nome e terminando CADA frase com os códigos das notas que a sustentam ([N1], [N2, N4]...). Afirme só o que está escrito, não deduza vínculos e mantenha explícito o que ocorreu em grupo:

PARTE DAS NOTAS DE {{year}} ({markers.ME} = você, dono do arquivo):
{{notes}}"""

_YEAR_PART_PROMPT_EN = f"""Summarize this part of the notes from {{year}} in 2 to 4 concise, factual sentences (with no heading and no list), addressing the archive owner ({markers.ME}) as "you", naming other people, and ending EVERY sentence with the codes of the notes that support it ([N1], [N2, N4]...). State only what is written, do not infer ties, and keep explicit anything that took place in a group:

PART OF THE NOTES FROM {{year}} ({markers.ME} = you, archive owner):
{{notes}}"""

YEAR_PART_PROMPT_BY_LANG: dict[str, str] = {
    "pt": YEAR_PART_PROMPT_PT,
    "en": _YEAR_PART_PROMPT_EN,
    "it": _YEAR_PART_PROMPT_EN + "\n\nWrite in Italian.",
    "es": _YEAR_PART_PROMPT_EN + "\n\nWrite in Spanish.",
}

# ------------------------------------------------------------------ regexes & helpers

_NOTE_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?"
    r"((?:19|20)\d\d(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?)?"
    r"(?:\s*(?:\.\.|–|—|\ba\b|\bto\b|-)\s*(?:19|20)\d\d(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?)?)?)"
    r"\s*[:\-–—]\s*(.+?)\s*$",
    re.I,
)
_SINGLE_DATE_RE = re.compile(r"^((?:19|20)\d\d)(?:-(0[1-9]|1[0-2])(?:-([0-2]\d|3[01]))?)?$")
_RANGE_SPLIT_RE = re.compile(r"\s*(?:\.\.|–|—|\ba\b|\bto\b)\s*|(?<=\d)-(?=(?:19|20)\d\d)")
_BLOCK_STAMP_RE = re.compile(r"\[((?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01]))\s+([^\]]+)\]")
_SPEAKER_PREFIX_RE = re.compile(r"^[^:\n]{1,40}:\s*", re.M)
_SECTION_HEAD_RE = re.compile(r"^\[[^\]]+\]$")
_NOTE_CODE_RE = re.compile(r"\b(N\d{1,4})\b")
_POST_PUNCT_CITE_RE = re.compile(
    r"([.!?])\s*(\[(?:N\d{1,4}(?:[\s,;/e&and]+N\d{1,4})*)\](?:\s*\[(?:N\d{1,4}(?:[\s,;/e&and]+N\d{1,4})*)\])*)"
)
_BRACKET_NOTE_CITE_RE = re.compile(r"\[\s*(N\d{1,4}(?:[\s,;/e&and]+N\d{1,4})*)\s*\]")
_CONTACT_TOKEN_RE = re.compile(rf"\b{re.escape(markers.CONTACT)}\b")

_NOTE_META_WORDS = frozenset({
    "eu", "contato", "dono", "arquivo", "archive", "owner", "contact",
    "mensagem", "mensagens", "message", "messages", "email", "emails",
    "conversa", "conversas", "conversaram", "conversou", "chat", "chats",
    "whatsapp", "telegram", "signal", "linkedin", "facebook", "instagram", "twitter", "icq",
    "disse", "contou", "falou", "falaram", "comentou", "escreveu", "enviou", "mandou",
    "perguntou", "respondeu", "mencionou", "lembrou", "combinou", "combinaram", "trocaram",
    "pediu", "ofereceu", "citou", "relatou", "explicou", "avisou", "confirmou", "agradeceu",
    "cumprimentos", "cumprimento", "combinacoes", "combinacao", "rapidas", "rapidos", "rapida", "rapido",
    "relevantes", "relevante", "fatos", "fato", "apenas", "somente", "periodo", "bloco", "linha",
    "resumindo", "resumo", "registro", "registrada", "registrado", "nenhuma", "nenhum",
    "sobre", "entre", "para", "como", "onde", "quando", "disso", "isso", "este", "esta", "esse", "essa",
    "mes", "meses", "ano", "anos", "dia", "dias", "semana", "semanas",
    "said", "told", "spoke", "talked", "wrote", "sent", "asked", "replied", "mentioned", "recalled",
    "discussed", "exchanged", "requested", "offered", "noted", "explained", "confirmed", "thanked",
    "greetings", "quick", "scheduling", "relationship", "facts", "period", "block", "only", "no",
    "month", "months", "year", "years", "week", "weeks", "day", "days", "transcrito", "audio",
})
_VERB_SUFFIXES = ("aram", "eram", "iram", "ando", "endo", "indo", "ou", "ei", "eu", "iu")


@dataclass(frozen=True)
class ParsedNote:
    when_date: str
    mode: str        # 'day' | 'month' | 'range' | 'year'
    sort_day: str
    end_day: str
    win_start: str   # inclusive ISO date with ±1 day UTC boundary slack
    win_end: str     # inclusive ISO date with ±1 day UTC boundary slack
    exact_day: str | None
    text: str


@dataclass(frozen=True)
class _BlockFilter:
    first_day: str
    last_day: str
    days: frozenset[str]
    tokens: frozenset[str]


@dataclass(frozen=True)
class YearInputItem:
    sort_day: str
    kind_order: int      # 0 = person note, 1 = group excerpt
    actor_key: str
    line: str
    passage_keys: tuple[str, ...]
    person_id: int | None = None


def ensure_schema(con: sqlite3.Connection) -> None:
    db.ddl(con, YEAR_SCHEMA)


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def _person_only_sql(con) -> str:
    cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    return f"p.is_me = 0 AND {kinds.PERSON_ONLY}" if "kind" in cols else "p.is_me = 0"


def min_messages_setting(override: int | None = None) -> int:
    val = int(override) if override is not None else int(settings.get("sheets_min_messages"))
    return max(1, val)


def budget_minutes_setting(override: int | None = None) -> int | None:
    if override is None:
        return None
    return max(1, int(override))


def seconds_per_block(con) -> tuple[float, bool]:
    """`(seconds_per_block, is_measured)` from `meta['sheet_block_seconds']`, else fallback."""
    if _has(con, "meta"):
        raw = db.get_meta(con, "sheet_block_seconds")
        if raw is not None:
            try:
                return max(0.01, float(raw)), True
            except (TypeError, ValueError):
                pass
    return float(SECONDS_PER_BLOCK), False


def _ensure_interactions_if_possible(con) -> None:
    if all(_has(con, tbl) for tbl in ("people", "person_identities", "chat_threads", "chat_messages", "meta")):
        interactions.ensure(con)


def eligible_people(con, *, min_messages: int | None = None) -> list[tuple[int, str]]:
    """`[(person_id, uid), ...]` for all `PERSON_ONLY` contacts with `>= min_messages` in a
    single UTC year, ordered closest first."""
    if not _has(con, "people"):
        return []
    min_msgs = min_messages_setting(min_messages)
    _ensure_interactions_if_possible(con)
    person_where = _person_only_sql(con)
    has_close = _has(con, "closeness")
    close_join = " LEFT JOIN closeness c ON c.person_id = p.id" if has_close else ""
    close_rank = "MAX(COALESCE(c.today, 0.0), COALESCE(c.peak, 0.0) * 0.6)" if has_close else "0.0"

    if _has(con, "interaction_years"):
        rows = con.execute(
            f"""SELECT p.id, p.uid
                FROM people p
                JOIN (
                    SELECT person_id, MAX(n_in + n_out) AS best_year, SUM(n_in + n_out) AS total_msgs
                    FROM interaction_years
                    GROUP BY person_id
                    HAVING MAX(n_in + n_out) >= ?
                ) iy ON iy.person_id = p.id
                {close_join}
                WHERE {person_where}
                ORDER BY {close_rank} DESC, iy.total_msgs DESC, p.id ASC""",
            (min_msgs,),
        ).fetchall()
        return [(int(pid), str(uid)) for pid, uid in rows if uid]

    if _has(con, "interactions"):
        rows = con.execute(
            f"""SELECT p.id, p.uid
                FROM people p
                JOIN (
                    SELECT person_id, MAX(cnt) AS best_year, SUM(cnt) AS total_msgs
                    FROM (
                        SELECT person_id, substr(day, 1, 4) AS yr, COUNT(*) AS cnt
                        FROM interactions
                        WHERE kind != 'call' AND day IS NOT NULL
                        GROUP BY person_id, yr
                    )
                    GROUP BY person_id
                    HAVING MAX(cnt) >= ?
                ) iy ON iy.person_id = p.id
                {close_join}
                WHERE {person_where}
                ORDER BY {close_rank} DESC, iy.total_msgs DESC, p.id ASC""",
            (min_msgs,),
        ).fetchall()
        return [(int(pid), str(uid)) for pid, uid in rows if uid]

    return []


def _person_lang(uid: str, out_lang: str, known_stories: dict, *, lang_forced: bool) -> str:
    p_lang = out_lang
    if not lang_forced and uid in known_stories and story.has_safety_filters(known_stories[uid][3]):
        p_lang = known_stories[uid][3]
    return p_lang if p_lang in story_notes.READER_SYSTEM_BY_LANG else "en"


# ------------------------------------------------------------------ Step 2: grounding notes in passages


def ensure_memoria_schema(mem: sqlite3.Connection) -> None:
    db.ddl(mem, MEMORIA_SCHEMA)


def _month_end(year: int, month: int) -> str:
    last = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-{last:02d}"


def _shift_iso_day(iso_day: str, delta_days: int) -> str:
    try:
        return (date.fromisoformat(iso_day[:10]) + timedelta(days=delta_days)).isoformat()
    except ValueError:
        return iso_day[:10]


def _date_bounds(spec: str, blk: story_notes.Block) -> tuple[str, str, str, str | None] | None:
    """Parse a single date token (`YYYY-MM-DD`, `YYYY-MM`, or `YYYY`) ->
    `(mode, sort_day, end_day, exact_day)`."""
    m = _SINGLE_DATE_RE.match(spec.strip())
    if not m:
        return None
    yr = int(m.group(1))
    mo = int(m.group(2)) if m.group(2) else None
    dy = int(m.group(3)) if m.group(3) else None
    if mo is not None and dy is not None:
        max_d = calendar.monthrange(yr, mo)[1]
        dy = min(dy, max_d)
        exact = f"{yr:04d}-{mo:02d}-{dy:02d}"
        return "day", exact, exact, exact
    if mo is not None:
        return "month", f"{yr:04d}-{mo:02d}-01", _month_end(yr, mo), None
    y_start, y_end = f"{yr:04d}-01-01", f"{yr:04d}-12-31"
    b_start = blk.first_day[:10] if blk.first_day else y_start
    b_end = blk.last_day[:10] if blk.last_day else y_end
    start = max(y_start, b_start) if b_start <= y_end and b_end >= y_start else b_start
    end = min(y_end, b_end) if b_start <= y_end and b_end >= y_start else b_end
    if start > end:
        start, end = b_start, b_end
    return "year", start, end, None


def parse_note_lines(notes_text: str, blk: story_notes.Block) -> list[ParsedNote]:
    """Parse raw `story_notes.notes` lines of one block into dated `ParsedNote` items."""
    out: list[ParsedNote] = []
    for raw in (notes_text or "").splitlines():
        line = " ".join(raw.split()).strip()
        if not line or _SECTION_HEAD_RE.match(line):
            continue
        m = _NOTE_LINE_RE.match(line)
        if not m:
            continue
        raw_when, body = m.group(1).strip(), m.group(2).strip()
        if not body:
            continue
        parts = [p.strip() for p in _RANGE_SPLIT_RE.split(raw_when) if p.strip()]
        if len(parts) == 1:
            parsed = _date_bounds(parts[0], blk)
            if parsed is None:
                continue
            mode, sort_day, end_day, exact_day = parsed
            when_norm = exact_day if mode == "day" else (sort_day[:7] if mode == "month" else parts[0][:4])
            if mode == "day":
                ym_start = f"{exact_day[:7]}-01"
                ym_end = _month_end(int(exact_day[:4]), int(exact_day[5:7]))
                win_start, win_end = _shift_iso_day(ym_start, -1), _shift_iso_day(ym_end, 1)
            else:
                win_start, win_end = _shift_iso_day(sort_day, -1), _shift_iso_day(end_day, 1)
        else:
            p1 = _date_bounds(parts[0], blk)
            p2 = _date_bounds(parts[-1], blk)
            if p1 is None or p2 is None:
                continue
            sort_day = min(p1[1], p2[1])
            end_day = max(p1[2], p2[2])
            if blk.first_day and blk.last_day:
                if sort_day < blk.first_day[:10] <= end_day:
                    sort_day = blk.first_day[:10]
                if sort_day <= blk.last_day[:10] < end_day:
                    end_day = blk.last_day[:10]
            mode = "range"
            exact_day = None
            w1 = parts[0][:7] if len(parts[0]) >= 7 else parts[0][:4]
            w2 = parts[-1][:7] if len(parts[-1]) >= 7 else parts[-1][:4]
            when_norm = f"{w1}..{w2}" if w1 != w2 else w1
            win_start, win_end = _shift_iso_day(sort_day, -1), _shift_iso_day(end_day, 1)

        out.append(ParsedNote(
            when_date=when_norm,
            mode=mode,
            sort_day=sort_day,
            end_day=end_day,
            win_start=win_start,
            win_end=win_end,
            exact_day=exact_day,
            text=body,
        ))
    return out


def _note_stem(token: str) -> str:
    from . import memoria

    s = memoria.stem(token)
    for suf in _VERB_SUFFIXES:
        if token.endswith(suf) and len(token) - len(suf) >= 4:
            cand = token[: -len(suf)]
            if len(cand) < len(s):
                s = cand
            break
    return s


def _strip_passage_speakers(kind: str, title: str | None, body: str) -> str:
    cleaned = _SPEAKER_PREFIX_RE.sub("", body or "") if kind != "email" else (body or "")
    return f"{title}\n{cleaned}" if title else cleaned


def _prepare_block_filter(blk: story_notes.Block) -> _BlockFilter:
    from . import memoria

    stamps = _BLOCK_STAMP_RE.findall(blk.text or "")
    days = {d for d, _ch in stamps}
    flat_blk = memoria.flat(blk.text or "")
    tokens = frozenset(re.findall(r"[a-z0-9]{3,}", flat_blk))
    return _BlockFilter(
        first_day=blk.first_day[:10] if blk.first_day else "",
        last_day=blk.last_day[:10] if blk.last_day else "",
        days=frozenset(days),
        tokens=tokens,
    )


def _passage_in_block(p_info: dict, bf: _BlockFilter) -> bool:
    """True only when passage `p_info` falls in `bf`'s dates AND its message words appear in `blk.text`."""
    s_day, e_day = p_info["start_day"], p_info["end_day"]
    if bf.first_day and e_day < _shift_iso_day(bf.first_day, -1):
        return False
    if bf.last_day and s_day > _shift_iso_day(bf.last_day, 1):
        return False
    if bf.days:
        if s_day not in bf.days and e_day not in bf.days:
            if _shift_iso_day(s_day, -1) not in bf.days and _shift_iso_day(e_day, 1) not in bf.days:
                return False
    words = p_info["block_words"]
    if not words:
        return False
    hits = sum(1 for w in words if w in bf.tokens)
    return (hits / len(words)) >= BLOCK_TOKEN_OVERLAP_MIN


def _note_content_terms(note_text: str, person_tokens: set[str], when_date: str) -> list[str]:
    from . import memoria

    month_words = set(memoria.MONTHS)
    date_nums = set(re.findall(r"\d+", when_date))
    seen: set[str] = set()
    out: list[str] = []
    for tok in re.findall(r"[a-z0-9]+", memoria.flat(note_text)):
        if tok in seen or tok in person_tokens or tok in _NOTE_META_WORDS or tok in memoria.STOPWORDS or tok in month_words:
            continue
        if tok.isdigit():
            if tok in date_nums or len(tok) < 2:
                continue
        elif len(tok) < 3:
            continue
        seen.add(tok)
        out.append(tok)
    return out


def _ground_note(
    note: ParsedNote,
    candidates: list[dict],
    person_tokens: set[str],
    *,
    n_docs: int,
    doc_freq: Counter[str],
    stem_freq: Counter[str],
    note_vec: np.ndarray | None = None,
    vecs_by_pid: dict[int, np.ndarray] | None = None,
) -> tuple[list[str], float, bool]:
    """Score candidate passages of the person in the note's window and return
    `(supporting_passage_keys, best_score, is_backed)`."""
    in_window = [
        p for p in candidates
        if p["end_day"] >= note.win_start and p["start_day"] <= note.win_end
    ]
    if not in_window:
        return [], 0.0, False

    terms = _note_content_terms(note.text, person_tokens, note.when_date)
    if not terms and note_vec is None:
        return [], 0.0, False

    def _idf(tok: str) -> float:
        return math.log(1.0 + (n_docs + 1.0) / (doc_freq.get(tok, 0) + 1.0))

    def _stem_idf(st: str) -> float:
        return math.log(1.0 + (n_docs + 1.0) / (stem_freq.get(st, 0) + 1.0))

    term_stems = [(w, _note_stem(w) if len(w) >= 5 and not w.isdigit() else w) for w in terms]
    total_note_idf = sum(_idf(w) for w in terms)

    scored: list[tuple[float, bool, str, int]] = []
    best_raw = 0.0
    rare_doc_cap = max(3, n_docs // 4)

    for p in in_window:
        p_tokens: set[str] = p["tokens"]
        p_stems: set[str] = p["stems"]
        exact_hits: list[str] = []
        stem_hits: list[tuple[str, str]] = []
        for w, st in term_stems:
            if w in p_tokens:
                exact_hits.append(w)
            elif len(st) >= 4 and st in p_stems:
                stem_hits.append((w, st))

        n_matched = len(exact_hits) + len(stem_hits)
        lex_idf = sum(_idf(w) for w in exact_hits) + sum(0.85 * _stem_idf(st) for _, st in stem_hits)
        coverage = (lex_idf / total_note_idf) if total_note_idf > 1e-9 else 0.0

        vec_sim = 0.0
        if note_vec is not None and vecs_by_pid and p["id"] in vecs_by_pid:
            vec_sim = max(0.0, float(note_vec @ vecs_by_pid[p["id"]]))

        day_bonus = 0.0
        if note.exact_day:
            if p["start_day"] <= note.exact_day <= p["end_day"]:
                day_bonus = 0.20
            elif _shift_iso_day(p["start_day"], -1) <= note.exact_day <= _shift_iso_day(p["end_day"], 1):
                day_bonus = 0.08

        raw_score = lex_idf + (3.0 * vec_sim if vec_sim > 0 else 0.0) + day_bonus
        if raw_score > best_raw:
            best_raw = raw_score

        lex_ok = False
        if n_matched >= 2 and coverage >= MIN_IDF_COVERAGE:
            lex_ok = True
        elif n_matched == 1 and len(terms) <= 3 and coverage >= SINGLE_WORD_COVERAGE_MIN:
            tok = exact_hits[0] if exact_hits else stem_hits[0][0]
            df_val = doc_freq.get(tok, 0) if exact_hits else stem_freq.get(stem_hits[0][1], 0)
            if len(tok) >= 5 and df_val <= rare_doc_cap:
                lex_ok = True

        vec_ok = (vec_sim >= VEC_ONLY_MIN) or (n_matched >= 1 and vec_sim >= VEC_WITH_LEX_MIN)
        if lex_ok or vec_ok:
            scored.append((raw_score, p["key"], p["ts"]))

    if not scored:
        return [], round(best_raw, 4), False

    scored.sort(key=lambda r: (-r[0], r[2], r[1]))
    top_score = scored[0][0]
    floor = top_score * 0.55
    chosen = [key for sc, key, _ts in scored if sc >= floor][:MAX_NOTE_PASSAGES]
    return chosen, round(top_score, 4), True


def _short_hash(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _compute_sheets_stamp(con: sqlite3.Connection, mem: sqlite3.Connection, space: str) -> tuple[str, bool]:
    """Capture `(base_stamp, has_vecs_in_space)` using lightweight metadata/index reads BEFORE
    sync reads note bodies or passages."""
    notes_h = "0"
    if _has(con, "story_notes"):
        nh = hashlib.sha256()
        for bh, mdl, lg, cat, nlen, head in con.execute(
            "SELECT block_hash, model, lang, created_at, length(notes), substr(notes, 1, 80)"
            " FROM story_notes ORDER BY block_hash"
        ):
            nh.update(f"{bh}|{mdl}|{lg}|{cat}|{nlen}|{head}\n".encode())
        notes_h = nh.hexdigest()[:16]
    years_h = "0"
    if _has(con, "year_sheets"):
        yh = hashlib.sha256()
        for yr, lg, mdl, ih, cat in con.execute(
            "SELECT year, lang, model, input_hash, created_at FROM year_sheets ORDER BY year, lang"
        ):
            yh.update(f"{yr}|{lg}|{mdl}|{ih}|{cat}\n".encode())
        years_h = yh.hexdigest()[:16]
    p_cnt = p_max = a_cnt = pi_cnt = 0
    if _has(con, "people"):
        p_cnt, p_max = con.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM people").fetchone()
    if _has(con, "uid_alias"):
        a_cnt = con.execute("SELECT COUNT(*) FROM uid_alias").fetchone()[0]
    if _has(con, "person_identities"):
        pi_cnt = con.execute("SELECT COUNT(*) FROM person_identities").fetchone()[0]
    idx_at = mem.execute("SELECT value FROM meta WHERE key = 'indexed_at'").fetchone()
    m_cnt, m_max = mem.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM passages").fetchone()
    vec_v = mem.execute("SELECT value FROM meta WHERE key = 'vectors_version'").fetchone()
    has_v = bool(mem.execute("SELECT 1 FROM vectors WHERE space = ? LIMIT 1", (space,)).fetchone())
    prep_tag = 0 if story_notes.prepare_person is _ORIG_PREPARE_PERSON else id(story_notes.prepare_person)
    stamp = (
        f"{GROUNDING_VERSION}|{notes_h}|{years_h}|{p_cnt}:{p_max}:{a_cnt}:{pi_cnt}|"
        f"{idx_at[0] if idx_at else ''}|{m_cnt}:{m_max}|"
        f"{space}:{int(has_v)}:{vec_v[0] if vec_v else '0'}|{prep_tag}"
    )
    return stamp, has_v


def _project_year_sheets_to_memoria(con: sqlite3.Connection, mem: sqlite3.Connection) -> int:
    """Copy verified `year_sheets` sentences from `contacts.db` into `memoria.db`'s `sheet_years`,
    checking only the cited passage keys via `passages.key`'s index."""
    mem.execute("DELETE FROM sheet_years")
    if not _has(con, "year_sheets"):
        return 0
    y_rows = con.execute("SELECT year, lang, sentences FROM year_sheets ORDER BY year ASC, lang ASC").fetchall()
    if not y_rows:
        return 0
    parsed_years: list[tuple[int, str, list[dict]]] = []
    wanted_keys: set[str] = set()
    for yr, lg, sents_json in y_rows:
        try:
            sents = json.loads(sents_json or "[]")
        except ValueError:
            continue
        items = [it for it in sents if isinstance(it, dict)]
        if items:
            parsed_years.append((int(yr), str(lg), items))
            for it in items:
                for k in it.get("passage_keys") or ():
                    if k:
                        wanted_keys.add(str(k))
    if not wanted_keys:
        return 0
    live_keys: set[str] = set()
    wanted_list = sorted(wanted_keys)
    for start in range(0, len(wanted_list), 900):
        chunk = wanted_list[start : start + 900]
        live_keys.update(
            k for (k,) in mem.execute(
                "SELECT key FROM passages WHERE key IN (SELECT value FROM json_each(?))",
                (json.dumps(chunk),),
            )
        )
    if not live_keys:
        return 0
    inserts: list[tuple] = []
    for yr, lg, items in parsed_years:
        ord_n = 0
        for item in items:
            txt = str(item.get("text") or "").strip()
            pks = list(dict.fromkeys(str(k) for k in (item.get("passage_keys") or ()) if str(k) in live_keys))
            if txt and pks:
                ord_n += 1
                inserts.append((yr, lg, ord_n, txt, json.dumps(pks)))
    if inserts:
        mem.executemany(
            "INSERT OR REPLACE INTO sheet_years(year, lang, ord, text, passage_keys) VALUES (?, ?, ?, ?, ?)",
            inserts,
        )
    return len(inserts)


def _fill_vocab_freqs(
    mem: sqlite3.Connection,
    terms: list[str],
    n_docs: int,
    df_cache: dict[str, int],
    stem_df_cache: dict[str, int],
) -> None:
    missing_t = [w for w in terms if w not in df_cache]
    if missing_t:
        for w in missing_t:
            df_cache[w] = 0
        for start in range(0, len(missing_t), 200):
            batch = missing_t[start : start + 200]
            for term, doc in mem.execute(
                f"SELECT term, doc FROM passages_vocab WHERE term IN ({','.join('?' * len(batch))})",
                batch,
            ):
                df_cache[str(term)] = int(doc)
    for w in terms:
        st = _note_stem(w) if len(w) >= 5 and not w.isdigit() else w
        if st in stem_df_cache:
            continue
        if len(st) < 4 or st.isdigit():
            stem_df_cache[st] = df_cache.get(st, 0)
        else:
            hi = st[:-1] + chr(ord(st[-1]) + 1)
            row = mem.execute(
                "SELECT COALESCE(SUM(doc), 0) FROM passages_vocab WHERE term >= ? AND term < ?",
                (st, hi),
            ).fetchone()
            stem_df_cache[st] = min(n_docs, int(row[0] or 0))


def _load_person_passages(mem: sqlite3.Connection, uids: list[str]) -> list[dict]:
    from . import memoria

    p_ids = [
        int(pid)
        for (pid,) in mem.execute(
            f"SELECT DISTINCT passage_id FROM passage_people WHERE uid IN ({','.join('?' * len(uids))})"
            " ORDER BY ts ASC, passage_id ASC",
            uids,
        )
    ]
    if not p_ids:
        return []
    out: list[dict] = []
    for start in range(0, len(p_ids), 900):
        chunk = p_ids[start : start + 900]
        rows = {
            int(pid): (key, kind, ts, ts_end, title, body)
            for pid, key, kind, ts, ts_end, title, body in mem.execute(
                f"SELECT id, key, kind, ts, ts_end, title, body FROM passages"
                f" WHERE id IN ({','.join('?' * len(chunk))}) AND kind != 'group'",
                chunk,
            )
        }
        for pid in chunk:
            row = rows.get(pid)
            if row is None:
                continue
            key, kind, ts, ts_end, title, body = row
            raw_msg = _strip_passage_speakers(kind, title, body)
            flat_msg = memoria.flat(raw_msg)
            all_words = re.findall(r"[a-z0-9]{3,}", flat_msg)
            tok_set = set(all_words)
            out.append({
                "id": pid,
                "key": key,
                "ts": ts,
                "start_day": datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d"),
                "end_day": datetime.fromtimestamp(ts_end, timezone.utc).strftime("%Y-%m-%d"),
                "block_words": [w for w in all_words if w not in ("audio", "transcrito")],
                "tokens": tok_set,
                "stems": {_note_stem(w) if len(w) >= 5 and not w.isdigit() else w for w in tok_set},
            })
    return out


def _sync_counts(mem: sqlite3.Connection) -> dict[str, int]:
    total_n, backed_n = mem.execute(
        "SELECT COUNT(*), COALESCE(SUM(backed = 1), 0) FROM sheet_notes"
    ).fetchone()
    total_n, backed_n = int(total_n or 0), int(backed_n or 0)
    years_n = int(mem.execute("SELECT COUNT(*) FROM sheet_years").fetchone()[0] or 0)
    return {
        "notes": total_n,
        "backed": backed_n,
        "unbacked": total_n - backed_n,
        "year_sentences": years_n,
    }


def sync_memoria(
    con: sqlite3.Connection,
    mem: sqlite3.Connection,
    *,
    embedder=None,
    space: str | None = None,
    today: str | None = None,
    use_gpu: bool = False,
) -> dict[str, int]:
    """Incrementally sync `sheet_notes`, `sheet_notes_fts`, and `sheet_years` in `memoria.db`
    from `story_notes`, `year_sheets`, and `passages`, processing one person at a time and
    only re-grounding new or changed blocks. Model-free unless `use_gpu=True`."""
    import itertools
    from . import memoria

    ensure_memoria_schema(mem)
    eff_space = space or memoria.active_space(mem)
    # Take the stamp BEFORE reading any notes, people, or passages.
    base_stamp, has_vecs = _compute_sheets_stamp(con, mem, eff_space)
    stored_row = mem.execute("SELECT value FROM meta WHERE key = 'sheets_stamp'").fetchone()
    stored_stamp = str(stored_row[0]) if stored_row else ""
    if use_gpu and has_vecs:
        if stored_stamp == f"{base_stamp}|gpu1":
            return _sync_counts(mem)
    elif stored_stamp in (f"{base_stamp}|gpu1", f"{base_stamp}|gpu0"):
        return _sync_counts(mem)

    stored_notes: dict[str, tuple[str, str]] = {}
    model_langs: list[tuple[str, str]] = []
    if _has(con, "story_notes"):
        seen_ml: set[tuple[str, str]] = set()
        for bh, mdl, lg, ntxt in con.execute("SELECT block_hash, model, lang, notes FROM story_notes"):
            if ntxt:
                stored_notes[str(bh)] = (str(ntxt), _short_hash(ntxt))
            pair = (str(mdl), str(lg))
            if pair not in seen_ml:
                seen_ml.add(pair)
                model_langs.append(pair)

    has_year_rows = _has(con, "year_sheets") and bool(
        con.execute("SELECT 1 FROM year_sheets LIMIT 1").fetchone()
    )
    if (not stored_notes or not _has(con, "people")) and not has_year_rows:
        mem.execute("BEGIN IMMEDIATE")
        try:
            mem.execute("DELETE FROM sheet_notes")
            mem.execute("DELETE FROM sheet_blocks")
            mem.execute("DELETE FROM sheet_person_state")
            mem.execute("DELETE FROM sheet_years")
            mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (f"{base_stamp}|gpu1",))
            mem.commit()
        except BaseException:
            if mem.in_transaction:
                mem.rollback()
            raise
        return {"notes": 0, "backed": 0, "unbacked": 0, "year_sentences": 0}

    with contextlib.suppress(SystemExit):
        pref_model = story.reader_model()
        pref_lang, _ = story.output_language()
        if (pref_model, pref_lang) in model_langs:
            model_langs.remove((pref_model, pref_lang))
            model_langs.insert(0, (pref_model, pref_lang))

    idx_at_r = mem.execute("SELECT value FROM meta WHERE key = 'indexed_at'").fetchone()
    m_cnt, m_max = mem.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM passages").fetchone()
    vec_v_r = mem.execute("SELECT value FROM meta WHERE key = 'vectors_version'").fetchone()
    mem_fp = f"{idx_at_r[0] if idx_at_r else ''}|{m_cnt}:{m_max}|{eff_space}:{int(has_vecs)}:{vec_v_r[0] if vec_v_r else '0'}"
    prev_mem_fp_r = mem.execute("SELECT value FROM meta WHERE key = 'sheets_mem_fp'").fetchone()
    mem_changed = (not prev_mem_fp_r) or (str(prev_mem_fp_r[0]) != mem_fp)

    prev_person_state = {
        str(u): (str(cfp), str(pfp), str(vfp), str(bs))
        for u, cfp, pfp, vfp, bs in mem.execute(
            "SELECT uid, con_fp, passages_fp, vec_fp, block_slots FROM sheet_person_state"
        )
    }
    prev_blocks = {
        str(bh): (str(u), str(nh), str(pfp), str(vs))
        for bh, u, nh, pfp, vs in mem.execute(
            "SELECT block_hash, uid, notes_hash, passages_fp, vec_stamp FROM sheet_blocks"
        )
    }

    raw_uid_pfp: dict[str, tuple[str, str]] = {}
    if mem_changed and m_cnt > 0:
        cur = mem.execute(
            "SELECT pp.uid, p.id, p.text_hash,"
            " CASE WHEN v.passage_id IS NOT NULL THEN 1 ELSE 0 END"
            " FROM passage_people pp"
            " JOIN passages p ON p.id = pp.passage_id"
            " LEFT JOIN vectors v ON v.space = ? AND v.passage_id = p.id AND v.text_hash = p.text_hash"
            " WHERE p.kind != 'group'"
            " ORDER BY pp.uid, p.id",
            (eff_space,),
        )
        for raw_u, grp in itertools.groupby(cur, key=lambda r: r[0]):
            ph = hashlib.sha256()
            vh = hashlib.sha256()
            for _u, pid, th, hv in grp:
                ph.update(f"{pid}:{th}\n".encode())
                if hv:
                    vh.update(f"{pid}:{th}\n".encode())
            raw_uid_pfp[str(raw_u)] = (ph.hexdigest()[:16], vh.hexdigest()[:16])

    all_active_bhs: set[str] = set()
    live_uids: set[str] = set()
    person_state_upserts: list[tuple[str, str, str, str, str]] = []
    block_deletes: list[str] = []
    block_inserts: dict[str, tuple[tuple[str, str, str, str, str], list[tuple]]] = {}
    new_note_vecs: list[tuple[str, str, bytes]] = []
    any_vec_pending = False
    embed_failed = False

    if m_cnt > 0 and stored_notes and _has(con, "people"):
        alias_by_live: dict[str, list[str]] = {}
        if _has(con, "uid_alias"):
            for old_u, live_u in con.execute("SELECT old_uid, uid FROM uid_alias ORDER BY old_uid"):
                alias_by_live.setdefault(str(live_u), []).append(str(old_u))

        idents_by_pid: dict[int, list[int]] = {}
        if _has(con, "person_identities"):
            for pid, iid in con.execute("SELECT person_id, identity_id FROM person_identities ORDER BY person_id, identity_id"):
                idents_by_pid.setdefault(int(pid), []).append(int(iid))

        inter_by_pid: dict[int, tuple[int, int, int]] = {}
        has_inter_rows = _has(con, "interactions") and bool(con.execute("SELECT 1 FROM interactions LIMIT 1").fetchone())
        if has_inter_rows:
            for pid, icnt, ichars, imax in con.execute(
                "SELECT person_id, COUNT(*), COALESCE(SUM(chars), 0), COALESCE(MAX(ts), 0)"
                " FROM interactions WHERE kind != 'call' GROUP BY person_id"
            ):
                inter_by_pid[int(pid)] = (int(icnt), int(ichars), int(imax))

        person_where = story._person_only_sql(con)
        inter_filter = (
            " AND EXISTS (SELECT 1 FROM interactions i WHERE i.person_id = p.id AND i.kind != 'call')"
            if has_inter_rows else ""
        )
        people_rows = con.execute(
            f"SELECT p.id, p.uid, p.name FROM people p WHERE {person_where}{inter_filter} ORDER BY p.id"
        ).fetchall()

        today_iso = today or date.today().isoformat()
        open_yr = today_iso[:4]
        ml_key = ",".join(f"{m}:{l}" for m, l in model_langs)
        custom_prep = 0 if story_notes.prepare_person is _ORIG_PREPARE_PERSON else id(story_notes.prepare_person)
        has_any_cached_nvecs = has_vecs and bool(
            mem.execute("SELECT 1 FROM sheet_note_vectors WHERE space = ? LIMIT 1", (eff_space,)).fetchone()
        )

        todo_people: list[tuple[int, str, str, list[str], str, str, story_notes.PreparedPerson | None, list[tuple[int, str]]]] = []

        for person_id, raw_uid, name in people_rows:
            if not raw_uid:
                continue
            uid = str(raw_uid)
            pid = int(person_id)
            live_uids.add(uid)
            uids = [uid, *alias_by_live.get(uid, ())]
            prev_ps = prev_person_state.get(uid)

            if not mem_changed and prev_ps is not None:
                p_fp, v_fp = prev_ps[1], prev_ps[2]
            else:
                p_parts = [raw_uid_pfp.get(u, ("0", "0")) for u in uids]
                p_fp = _short_hash(*(x[0] for x in p_parts))
                v_fp = _short_hash(*(x[1] for x in p_parts))

            con_fp = _short_hash(
                pid, name or "", uids, idents_by_pid.get(pid, ()),
                inter_by_pid.get(pid, ()) if has_inter_rows else p_fp,
                open_yr, ml_key, custom_prep,
            )

            prep_cached: story_notes.PreparedPerson | None = None
            if prev_ps is not None and prev_ps[0] == con_fp:
                block_slots: list[list[str]] = json.loads(prev_ps[3])
                if prev_ps[1] != p_fp or prev_ps[2] != v_fp:
                    person_state_upserts.append((uid, con_fp, p_fp, v_fp, prev_ps[3]))
            else:
                prep_cached = story_notes.prepare_person(con, pid, today=today_iso)
                block_slots = [[blk.digest(mdl, lg) for mdl, lg in model_langs] for blk in prep_cached.blocks]
                person_state_upserts.append((uid, con_fp, p_fp, v_fp, json.dumps(block_slots)))

            matched_slots: list[tuple[int, str]] = []
            seen_person_bh: set[str] = set()
            for slot_idx, slot_hashes in enumerate(block_slots):
                bh = next((h for h in slot_hashes if h in stored_notes), None)
                if bh is not None and bh not in seen_person_bh:
                    seen_person_bh.add(bh)
                    matched_slots.append((slot_idx, bh))
                    all_active_bhs.add(bh)

            if not matched_slots:
                continue

            want_vec_stamp = f"{eff_space}:{v_fp}" if has_vecs else ""
            dirty_slots: list[tuple[int, str]] = []
            for slot_idx, bh in matched_slots:
                sb = prev_blocks.get(bh)
                notes_h = stored_notes[bh][1]
                if sb is not None and sb[0] == uid and sb[1] == notes_h and sb[2] == p_fp:
                    if not has_vecs:
                        continue
                    if sb[3] == want_vec_stamp:
                        continue
                    if not use_gpu:
                        if sb[3] != "" and prev_ps is not None and prev_ps[2] == v_fp:
                            any_vec_pending = True
                            continue
                        if sb[3] == "" and not has_any_cached_nvecs:
                            any_vec_pending = True
                            continue
                dirty_slots.append((slot_idx, bh))

            if dirty_slots:
                todo_people.append((pid, uid, name or "", uids, p_fp, v_fp, prep_cached, dirty_slots))

        if todo_people:
            n_docs = int(mem.execute("SELECT COUNT(*) FROM passages WHERE kind != 'group'").fetchone()[0] or 0)
            df_cache: dict[str, int] = {}
            stem_df_cache: dict[str, int] = {}
            v_model, _doc_p, query_p, v_dim = memoria.parse_space(eff_space)
            emb_fn = embedder or memoria.ollama_embed
            cached_nvecs_mem: dict[str, np.ndarray] = {}

            step_ctx = (
                ollama.logged_step("memoria: vetores", con, lazy=True)
                if (use_gpu and has_vecs)
                else contextlib.nullcontext()
            )
            with step_ctx:
                for pid, uid, name, uids, p_fp, v_fp, prep_cached, dirty_slots in todo_people:
                    prep = prep_cached if prep_cached is not None else story_notes.prepare_person(con, pid, today=today_iso)
                    if not prep.blocks:
                        continue
                    person_passages = _load_person_passages(mem, uids)
                    person_vecs: dict[int, np.ndarray] = {}
                    if has_vecs and person_passages:
                        pp_ids = [p["id"] for p in person_passages]
                        for s_i in range(0, len(pp_ids), 900):
                            chunk_ids = pp_ids[s_i : s_i + 900]
                            for passage_id, blob in mem.execute(
                                f"SELECT v.passage_id, v.vector FROM vectors v"
                                f" JOIN passages p ON p.id = v.passage_id AND p.text_hash = v.text_hash"
                                f" WHERE v.space = ? AND v.passage_id IN ({','.join('?' * len(chunk_ids))})",
                                (eff_space, *chunk_ids),
                            ):
                                arr = np.frombuffer(blob, dtype=np.float16)
                                if len(arr) == v_dim:
                                    person_vecs[int(passage_id)] = arr.astype(np.float32)

                    person_tokens = set(norm_name(name).split())
                    parsed_by_bh: list[tuple[str, list[ParsedNote], list[dict]]] = []
                    needed_ths: dict[str, str] = {}
                    for slot_idx, bh in dirty_slots:
                        if slot_idx >= len(prep.blocks):
                            continue
                        blk = prep.blocks[slot_idx]
                        parsed_lines = parse_note_lines(stored_notes[bh][0], blk)
                        bf = _prepare_block_filter(blk)
                        block_passages = [p for p in person_passages if _passage_in_block(p, bf)] if parsed_lines else []
                        parsed_by_bh.append((bh, parsed_lines, block_passages))
                        if has_vecs:
                            for pnote in parsed_lines:
                                nth = _short_hash(pnote.text)
                                if nth not in cached_nvecs_mem:
                                    needed_ths[nth] = pnote.text

                    if has_vecs and needed_ths:
                        th_list = list(needed_ths)
                        for s_i in range(0, len(th_list), 900):
                            ch_th = th_list[s_i : s_i + 900]
                            for th_k, blob in mem.execute(
                                f"SELECT text_hash, vector FROM sheet_note_vectors"
                                f" WHERE space = ? AND text_hash IN ({','.join('?' * len(ch_th))})",
                                (eff_space, *ch_th),
                            ):
                                arr = np.frombuffer(blob, dtype=np.float16)
                                if len(arr) == v_dim:
                                    cached_nvecs_mem[str(th_k)] = arr.astype(np.float32)

                        missing_ths = [th_k for th_k in th_list if th_k not in cached_nvecs_mem]
                        if missing_ths:
                            if use_gpu and not embed_failed:
                                ollama.mark_step_used()
                                try:
                                    for s_i in range(0, len(missing_ths), 64):
                                        batch_th = missing_ths[s_i : s_i + 64]
                                        batch_txt = [query_p + needed_ths[k] for k in batch_th]
                                        vecs_arr = emb_fn(batch_txt, v_model, v_dim)
                                        if len(vecs_arr) != len(batch_th):
                                            raise ValueError("unexpected embedding batch length")
                                        for k, v_row in zip(batch_th, vecs_arr):
                                            v32 = np.asarray(v_row, dtype=np.float32)
                                            cached_nvecs_mem[k] = v32
                                            new_note_vecs.append((eff_space, k, v32.astype(np.float16).tobytes()))
                                except (Exception, SystemExit):
                                    embed_failed = True
                                    any_vec_pending = True
                            else:
                                any_vec_pending = True

                    want_vec_stamp = f"{eff_space}:{v_fp}" if has_vecs else ""
                    for bh, parsed_lines, block_passages in parsed_by_bh:
                        block_rows: list[tuple] = []
                        all_block_vecs_ready = True
                        new_backed_here = 0
                        for pnote in parsed_lines:
                            terms = _note_content_terms(pnote.text, person_tokens, pnote.when_date)
                            if terms and n_docs > 0:
                                _fill_vocab_freqs(mem, terms, n_docs, df_cache, stem_df_cache)
                            n_vec = None
                            if has_vecs:
                                nth = _short_hash(pnote.text)
                                n_vec = cached_nvecs_mem.get(nth)
                                if n_vec is None:
                                    all_block_vecs_ready = False
                            p_keys, score, is_backed = _ground_note(
                                pnote,
                                block_passages,
                                person_tokens,
                                n_docs=max(1, n_docs),
                                doc_freq=df_cache,
                                stem_freq=stem_df_cache,
                                note_vec=n_vec,
                                vecs_by_pid=person_vecs if n_vec is not None else None,
                            )
                            if is_backed and p_keys:
                                backed_int = 1
                                new_backed_here += 1
                            else:
                                backed_int = 0
                                p_keys = []
                            block_rows.append((
                                uid,
                                pnote.when_date,
                                pnote.sort_day,
                                pnote.end_day,
                                pnote.text,
                                bh,
                                json.dumps(p_keys),
                                score,
                                backed_int,
                            ))

                        if embed_failed and bh in prev_blocks:
                            old_backed_here = int(
                                mem.execute(
                                    "SELECT COUNT(*) FROM sheet_notes WHERE block_hash = ? AND backed = 1", (bh,)
                                ).fetchone()[0]
                                or 0
                            )
                            if new_backed_here < old_backed_here:
                                continue

                        eff_vec_stamp = want_vec_stamp if (has_vecs and all_block_vecs_ready) else ""
                        if has_vecs and not all_block_vecs_ready:
                            any_vec_pending = True
                        block_inserts[bh] = (
                            (bh, uid, stored_notes[bh][1], p_fp, eff_vec_stamp),
                            block_rows,
                        )

                    del person_passages, person_vecs

    stale_bhs = [bh for bh in prev_blocks if bh not in all_active_bhs]
    block_deletes.extend(stale_bhs)
    stale_uids = [u for u in prev_person_state if u not in live_uids]

    mem.execute("BEGIN IMMEDIATE")
    try:
        if new_note_vecs:
            mem.executemany(
                "INSERT OR REPLACE INTO sheet_note_vectors(space, text_hash, vector) VALUES (?, ?, ?)",
                new_note_vecs,
            )
        for bh in block_deletes:
            mem.execute("DELETE FROM sheet_notes WHERE block_hash = ?", (bh,))
            mem.execute("DELETE FROM sheet_blocks WHERE block_hash = ?", (bh,))
        for bh, (sb_row, note_rows) in block_inserts.items():
            mem.execute("DELETE FROM sheet_notes WHERE block_hash = ?", (bh,))
            if note_rows:
                mem.executemany(
                    "INSERT INTO sheet_notes(uid, when_date, sort_day, end_day, text, block_hash, passage_keys, score, backed)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    note_rows,
                )
            mem.execute(
                "INSERT OR REPLACE INTO sheet_blocks(block_hash, uid, notes_hash, passages_fp, vec_stamp)"
                " VALUES (?, ?, ?, ?, ?)",
                sb_row,
            )
        for u in stale_uids:
            mem.execute("DELETE FROM sheet_person_state WHERE uid = ?", (u,))
        if person_state_upserts:
            mem.executemany(
                "INSERT OR REPLACE INTO sheet_person_state(uid, con_fp, passages_fp, vec_fp, block_slots)"
                " VALUES (?, ?, ?, ?, ?)",
                person_state_upserts,
            )
        _project_year_sheets_to_memoria(con, mem)
        mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_mem_fp', ?)", (mem_fp,))
        if not embed_failed:
            gpu_suffix = "|gpu0" if (has_vecs and any_vec_pending) else "|gpu1"
            mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (base_stamp + gpu_suffix,))
        mem.commit()
    except BaseException:
        if mem.in_transaction:
            mem.rollback()
        raise

    return _sync_counts(mem)


# ------------------------------------------------------------------ Step 3: Year sheets ("O ano")


def year_input_hash(model: str, lang: str, year: int, items: list[YearInputItem]) -> str:
    canonical = json.dumps([[it.sort_day, it.kind_order, it.actor_key, it.line] for it in items], ensure_ascii=False)
    payload = f"{YEAR_VERSION}|{model}|{lang}|{year}|{canonical}"
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def _name_contact_in_note(note_text: str, person_name: str) -> str:
    clean_name = (person_name or "").strip() or markers.CONTACT
    return _CONTACT_TOKEN_RE.sub(clean_name, note_text)


def extract_verified_year_sentences(
    raw_text: str,
    code_to_keys: dict[str, list[str]],
    *,
    lang: str = "pt",
    allowed_dates_text: str = "",
    code_to_roles: dict[str, set[str]] | None = None,
    supported_roles: set[str] | None = None,
) -> list[dict]:
    """Parse model year-summary prose, keeping ONLY sentences that cite at least one bracketed
    valid `[Nk]` present in `code_to_keys` (with non-empty `passage_keys`) and pass empty-doubt,
    date, and per-cited-person guarded-claim checks. Strips `[Nk]` markers from clean prose."""
    if not raw_text or not raw_text.strip() or not code_to_keys:
        return []
    eff_lang, _ = story.output_language(lang)
    empty_doubt = story.EMPTY_DOUBT_BY_LANG[eff_lang]
    keep_fact = story.KEEP_FACT_BY_LANG.get(eff_lang, story.KEEP_FACT)
    fallback_supp = supported_roles if supported_roles is not None else set()

    cleaned = re.sub(r"^\s*#+.*$", "", raw_text, flags=re.M).replace("**", "")
    # Pull post-punctuation `[N1]` before the period so sentence splitting never detaches it.
    cleaned = _POST_PUNCT_CITE_RE.sub(r" \2\1", cleaned)

    candidates: list[str] = []
    for line in cleaned.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line.strip())
        if not line:
            continue
        for piece in re.split(r"(?<=[.!?])\s+", line):
            piece = " ".join(piece.split()).strip()
            if piece:
                candidates.append(piece)

    kept: list[dict] = []
    for cand in candidates:
        bracket_groups = _BRACKET_NOTE_CITE_RE.findall(cand)
        found_codes = list(dict.fromkeys(c for grp in bracket_groups for c in _NOTE_CODE_RE.findall(grp)))
        valid_codes = [c for c in found_codes if c in code_to_keys and code_to_keys[c]]
        if not valid_codes:
            continue

        prose = _BRACKET_NOTE_CITE_RE.sub("", cand)
        prose = re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"\s{2,}", " ", prose)).strip(" ,;:-–—")
        if not prose:
            continue
        if prose[-1] not in ".!?":
            prose += "."
        if len(prose.split()) < 2:
            continue
        if empty_doubt.search(prose) and not keep_fact.search(prose):
            continue
        if allowed_dates_text and story.unbacked_dates(prose, allowed_dates_text):
            continue
        if code_to_roles is not None:
            sent_supp: set[str] = set()
            for c in valid_codes:
                sent_supp |= code_to_roles.get(c, set())
        else:
            sent_supp = fallback_supp
        if story.unsupported(prose, sent_supp, lang=eff_lang):
            continue

        p_keys = list(dict.fromkeys(pk for c in valid_codes for pk in code_to_keys[c] if pk))
        if not p_keys:
            continue
        entry: dict = {"text": prose, "passage_keys": p_keys}
        if code_to_roles is not None:
            entry["roles"] = sent_supp
        kept.append(entry)
    return kept


def _collect_year_inputs(
    con: sqlite3.Connection,
    mem: sqlite3.Connection,
    *,
    lang: str = "pt",
) -> dict[int, list[YearInputItem]]:
    """Build `{year: [YearInputItem, ...]}` across all years that have backed person notes in
    `sheet_notes` or active group conversations in `passages`."""
    ensure_memoria_schema(mem)
    eff_lang, _ = story.output_language(lang)
    person_where = _person_only_sql(con)

    people_by_uid: dict[str, tuple[int, str]] = {}
    pid_to_uid: dict[int, str] = {}
    if _has(con, "people"):
        for pid, uid, name in con.execute(f"SELECT p.id, p.uid, p.name FROM people p WHERE {person_where}"):
            if uid:
                people_by_uid[str(uid)] = (int(pid), (name or "").strip() or str(uid))
                pid_to_uid[int(pid)] = str(uid)

    # Presence ranking per year: `{year: {uid: rank_tuple}}`.
    presence_by_year: dict[int, dict[str, tuple[int, int]]] = {}
    if _has(con, "interaction_years"):
        for pid, yr, days, n_in, n_out in con.execute(
            "SELECT person_id, year, days, n_in, n_out FROM interaction_years WHERE (n_in + n_out) > 0"
        ):
            u = pid_to_uid.get(int(pid))
            if u:
                presence_by_year.setdefault(int(yr), {})[u] = (int(days), int(n_in + n_out))
    elif _has(con, "interactions"):
        for pid, yr_s, days, msgs in con.execute(
            "SELECT person_id, substr(day, 1, 4), COUNT(DISTINCT day), COUNT(*)"
            " FROM interactions WHERE kind != 'call' AND day IS NOT NULL GROUP BY 1, 2"
        ):
            if yr_s and str(yr_s).isdigit():
                u = pid_to_uid.get(int(pid))
                if u:
                    presence_by_year.setdefault(int(yr_s), {})[u] = (int(days), int(msgs))

    # Gather backed notes per `(year, uid)`.
    notes_by_year_uid: dict[int, dict[str, list[tuple[str, str, str, list[str]]]]] = {}
    for uid, when_date, sort_day, end_day, txt, pk_json in mem.execute(
        "SELECT uid, when_date, sort_day, end_day, text, passage_keys FROM sheet_notes"
        " WHERE backed = 1 ORDER BY sort_day ASC, id ASC"
    ):
        if uid not in people_by_uid:
            continue
        pks = [str(k) for k in json.loads(pk_json or "[]") if k]
        if not pks:
            continue
        y1 = int(sort_day[:4]) if sort_day[:4].isdigit() else 0
        y2 = int(end_day[:4]) if end_day[:4].isdigit() else y1
        if y1 < 1970:
            continue
        for yr in range(y1, max(y1, min(y2, y1 + 5)) + 1):
            notes_by_year_uid.setdefault(yr, {}).setdefault(str(uid), []).append(
                (str(when_date), str(sort_day), str(txt), pks)
            )

    # Gather active group passages per year from `memoria.db`.
    group_rows = mem.execute(
        "SELECT key, channel, ts, title, n_messages, body, src FROM passages"
        " WHERE kind = 'group' ORDER BY ts ASC, part ASC"
    ).fetchall()
    groups_by_year: dict[int, dict[str, list[tuple[int, str, str, str, int, str]]]] = {}
    for key, ch, ts, title, n_msgs, body, src in group_rows:
        day_s = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
        yr = int(day_s[:4])
        if yr < 1970:
            continue
        g_id = str(src or f"{ch}:{title or ''}")
        groups_by_year.setdefault(yr, {}).setdefault(g_id, []).append(
            (int(ts), day_s, str(ch), str(title or ""), int(n_msgs or 1), f"{key}\x00{body}")
        )

    all_years = sorted(set(notes_by_year_uid) | set(groups_by_year))
    out: dict[int, list[YearInputItem]] = {}

    for yr in all_years:
        year_items: list[YearInputItem] = []

        # 1. Top people in year `yr` who have backed notes.
        by_uid = notes_by_year_uid.get(yr, {})
        pres = presence_by_year.get(yr, {})
        ranked_uids = sorted(
            by_uid,
            key=lambda u: (-pres.get(u, (0, len(by_uid[u])))[0], -pres.get(u, (0, len(by_uid[u])))[1], u),
        )[:YEAR_MAX_PEOPLE]

        for u in ranked_uids:
            pid, pname = people_by_uid[u]
            u_notes = by_uid[u]
            if len(u_notes) > YEAR_MAX_NOTES_PER_PERSON:
                # Even chronological spread across the year for heavy correspondents.
                step = len(u_notes) / YEAR_MAX_NOTES_PER_PERSON
                u_notes = [u_notes[int(i * step)] for i in range(YEAR_MAX_NOTES_PER_PERSON)]
            for when_d, s_day, n_txt, pks in u_notes:
                named_txt = _name_contact_in_note(n_txt, pname)
                clamped_day = max(f"{yr:04d}-01-01", min(f"{yr:04d}-12-31", s_day))
                line = f"{when_d} · {pname}: {named_txt}"
                year_items.append(YearInputItem(
                    sort_day=clamped_day,
                    kind_order=0,
                    actor_key=u,
                    line=line,
                    passage_keys=tuple(pks),
                    person_id=pid,
                ))

        # 2. Most active group chats in year `yr` (filtering sensitive passages BEFORE picking).
        g_map = groups_by_year.get(yr, {})
        if g_map:
            arch_langs = lexicon.langs("archive")
            ranked_groups = []
            for g_id, entries in g_map.items():
                total_g_msgs = sum(e[4] for e in entries)
                if total_g_msgs < YEAR_MIN_GROUP_MESSAGES:
                    continue
                safe_entries = [
                    e for e in entries
                    if not evidence.is_sensitive(f"{e[3]}\n{e[5].partition('\x00')[2]}", arch_langs)
                ]
                if safe_entries:
                    ranked_groups.append((total_g_msgs, g_id, safe_entries))
            ranked_groups.sort(key=lambda r: (-r[0], r[1]))
            for total_g_msgs, g_id, entries in ranked_groups[:YEAR_MAX_GROUPS]:
                if len(entries) <= YEAR_SNIPPETS_PER_GROUP:
                    picked = entries
                else:
                    idxs = sorted({
                        round(i * (len(entries) - 1) / (YEAR_SNIPPETS_PER_GROUP - 1))
                        for i in range(YEAR_SNIPPETS_PER_GROUP)
                    })
                    picked = [entries[i] for i in idxs]
                for _ts_val, day_s, ch, g_title, _nm, key_and_body in picked:
                    p_key, _, raw_body = key_and_body.partition("\x00")
                    snippet = " / ".join(" ".join(ln.split()) for ln in raw_body.splitlines() if ln.strip())
                    if len(snippet) > 260:
                        snippet = snippet[:259] + "…"
                    title_lbl = g_title or ("sem nome" if eff_lang == "pt" else "unnamed")
                    if eff_lang == "pt":
                        line = f"{day_s} · em grupo '{title_lbl}' ({ch}, {total_g_msgs} mensagens no ano): {snippet}"
                    else:
                        line = f"{day_s} · in group '{title_lbl}' ({ch}, {total_g_msgs} messages in year): {snippet}"
                    year_items.append(YearInputItem(
                        sort_day=day_s,
                        kind_order=1,
                        actor_key=g_id,
                        line=line,
                        passage_keys=(p_key,),
                        person_id=None,
                    ))

        if year_items:
            year_items.sort(key=lambda it: (it.sort_day, it.kind_order, it.actor_key, it.line))
            out[yr] = year_items
    return out


def _split_year_parts(
    items: list[YearInputItem],
    *,
    part_chars: int = YEAR_PART_CHARS,
) -> list[list[YearInputItem]]:
    parts: list[list[YearInputItem]] = []
    cur: list[YearInputItem] = []
    size = 0
    for it in items:
        line_len = len(it.line) + 8
        if cur and size + line_len > part_chars:
            parts.append(cur)
            cur = []
            size = 0
        cur.append(it)
        size += line_len
    if cur:
        parts.append(cur)
    return parts


def _summarize_numbered_entries(
    w_model: str,
    eff_lang: str,
    year: int,
    entries: list[tuple[str, tuple[str, ...] | list[str], set[str]]],
    *,
    prompt_template: str,
    ask_chat,
) -> list[dict]:
    numbered_lines = [f"[N{idx}] {line}" for idx, (line, _pks, _roles) in enumerate(entries, 1)]
    code_to_keys = {f"N{idx}": list(pks) for idx, (_line, pks, _roles) in enumerate(entries, 1)}
    code_to_roles = {f"N{idx}": set(roles) for idx, (_line, _pks, roles) in enumerate(entries, 1)}
    notes_block = "\n".join(numbered_lines)
    messages = [
        {"role": "system", "content": YEAR_SYSTEM_BY_LANG[eff_lang]},
        {"role": "user", "content": prompt_template.format(year=year, notes=notes_block)},
    ]
    raw = ask_chat(w_model, messages, num_predict=YEAR_PREDICT, num_ctx=story_notes.NOTE_CTX, temperature=0.1)
    allowed_dates_text = f"{year}\n{notes_block}"
    return extract_verified_year_sentences(
        raw,
        code_to_keys,
        lang=eff_lang,
        allowed_dates_text=allowed_dates_text,
        code_to_roles=code_to_roles,
    )


def write_year_sheets(
    con: sqlite3.Connection,
    mem: sqlite3.Connection | None = None,
    *,
    model: str | None = None,
    lang: str | None = None,
    years: list[int] | None = None,
    pending_years: set[int] | None = None,
    min_ready_notes: int = YEAR_MIN_READY_NOTES,
    part_chars: int = YEAR_PART_CHARS,
    deadline: float | None = None,
    should_stop=None,
    chat=None,
    today: str | None = None,
    synced: bool = False,
) -> dict[str, int]:
    """Write or refresh `year_sheets` for years whose inputs changed, most recent year first.
    Closed years with unchanged inputs skip with zero model calls."""
    from . import memoria

    ensure_schema(con)
    w_model = story.writer_model(model)
    eff_lang, _ = story.output_language(lang)
    ask_chat = chat or topics.chat
    today_iso = today or date.today().isoformat()

    own_mem = mem is None
    if mem is None:
        mem = memoria.connect()
    try:
        if not synced:
            if not mem.execute("SELECT 1 FROM passages LIMIT 1").fetchone():
                memoria.index(con=con, mem=mem, quiet=True)
            else:
                sync_memoria(con, mem, today=today_iso)

        inputs_by_year = _collect_year_inputs(con, mem, lang=eff_lang)
        if years is not None:
            wanted = set(int(y) for y in years)
            inputs_by_year = {y: its for y, its in inputs_by_year.items() if y in wanted}
        if pending_years:
            inputs_by_year = {
                y: its for y, its in inputs_by_year.items()
                if y not in pending_years or len(its) >= min_ready_notes
            }

        existing = {
            int(yr): (str(mdl), str(ih))
            for yr, mdl, ih in con.execute(
                "SELECT year, model, input_hash FROM year_sheets WHERE lang = ?", (eff_lang,)
            )
        }

        roles_cache: dict[int, set[str]] = {}

        def _roles_for_item(it: YearInputItem) -> set[str]:
            if it.person_id is None:
                return set()
            if it.person_id not in roles_cache:
                roles_cache[it.person_id] = story.roles(con, it.person_id, lang=eff_lang)[2]
            return roles_cache[it.person_id]

        written = current = failed = empty_cut = 0
        stopped = False

        with ollama.logged_step("fichas", con, lazy=True):
            for yr in sorted(inputs_by_year, reverse=True):
                if (
                    (should_stop is not None and should_stop())
                    or (deadline is not None and time.monotonic() >= deadline)
                ):
                    stopped = True
                    break

                items = inputs_by_year[yr]
                in_hash = year_input_hash(w_model, eff_lang, yr, items)
                if existing.get(yr) == (w_model, in_hash):
                    current += 1
                    continue

                parts = _split_year_parts(items, part_chars=part_chars)
                ollama.mark_step_used()
                try:
                    if len(parts) == 1:
                        entries = [(it.line, it.passage_keys, _roles_for_item(it)) for it in parts[0]]
                        raw_sents = _summarize_numbered_entries(
                            w_model,
                            eff_lang,
                            yr,
                            entries,
                            prompt_template=YEAR_PROMPT_BY_LANG[eff_lang],
                            ask_chat=ask_chat,
                        )
                    else:
                        part_sents: list[dict] = []
                        for part in parts:
                            if (
                                (should_stop is not None and should_stop())
                                or (deadline is not None and time.monotonic() >= deadline)
                            ):
                                stopped = True
                                break
                            p_entries = [(it.line, it.passage_keys, _roles_for_item(it)) for it in part]
                            part_sents.extend(_summarize_numbered_entries(
                                w_model,
                                eff_lang,
                                yr,
                                p_entries,
                                prompt_template=YEAR_PART_PROMPT_BY_LANG[eff_lang],
                                ask_chat=ask_chat,
                            ))
                        if stopped:
                            break
                        if part_sents:
                            merge_entries = [
                                (f"{yr}: {s['text']}", s["passage_keys"], set(s.get("roles") or ()))
                                for s in part_sents
                            ]
                            raw_sents = _summarize_numbered_entries(
                                w_model,
                                eff_lang,
                                yr,
                                merge_entries,
                                prompt_template=YEAR_PROMPT_BY_LANG[eff_lang],
                                ask_chat=ask_chat,
                            )
                        else:
                            raw_sents = []
                except SystemExit:
                    raise
                except Exception:
                    failed += 1
                    continue

                sents = [{"text": s["text"], "passage_keys": s["passage_keys"]} for s in raw_sents]

                clean_text = " ".join(s["text"] for s in sents)
                if not sents:
                    empty_cut += 1
                con.execute(
                    "INSERT OR REPLACE INTO year_sheets(year, lang, model, input_hash, text, sentences, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (yr, eff_lang, w_model, in_hash, clean_text, json.dumps(sents, ensure_ascii=False), int(time.time())),
                )
                con.commit()
                written += 1

        if written > 0:
            eff_space = memoria.active_space(mem)
            prev_row = mem.execute("SELECT value FROM meta WHERE key = 'sheets_stamp'").fetchone()
            gpu_tail = "|gpu0" if (prev_row and str(prev_row[0]).endswith("|gpu0")) else "|gpu1"
            stamp_before, _ = _compute_sheets_stamp(con, mem, eff_space)
            mem.execute("BEGIN IMMEDIATE")
            try:
                _project_year_sheets_to_memoria(con, mem)
                mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (stamp_before + gpu_tail,))
                mem.commit()
            except BaseException:
                if mem.in_transaction:
                    mem.rollback()
                raise

        return {
            "written": written,
            "current": current,
            "failed": failed,
            "empty_cut": empty_cut,
            "stopped": int(stopped),
        }
    finally:
        if own_mem:
            mem.close()


# ------------------------------------------------------------------ Step 4: Ask (`memoria._open`) integration


def is_wide_or_relationship(question: str, plan: dict) -> bool:
    """True when an open question spans a wide period (>= ~1 year / decade / 'ao longo do tempo' /
    'como mudou') or asks about the relationship/history with a person."""
    from . import memoria

    period = plan.get("period")
    if period and (int(period["end"]) - int(period["start"])) >= WIDE_PERIOD_DAYS * 86400:
        return True
    q_flat = " ".join(re.findall(r"[a-z0-9']+", memoria.flat(question)))
    if _WIDE_EVOLUTION_RE.search(q_flat):
        return True
    if plan.get("match") and (_RELATIONSHIP_RE.search(q_flat) or not plan.get("terms")):
        return True
    return False


def _filter_passage_keys_for_plan(
    mem: sqlite3.Connection,
    keys: list[str],
    filt: dict,
    cache: dict[str, tuple[int, int, str, str] | None],
) -> list[tuple[str, int]]:
    """Return `[(key, passage_id), ...]` for `keys` that exist in `mem` and satisfy `filt`'s
    channel and group constraints."""
    unknown = [k for k in keys if k not in cache]
    if unknown:
        for start in range(0, len(unknown), 500):
            batch = unknown[start : start + 500]
            found = {
                k: (int(pid), int(ts), str(ch), str(kind))
                for pid, k, ts, ch, kind in mem.execute(
                    f"SELECT id, key, ts, channel, kind FROM passages WHERE key IN ({','.join('?' * len(batch))})",
                    batch,
                )
            }
            for k in batch:
                cache[k] = found.get(k)
    want_ch = filt.get("channel")
    groups_mode = filt.get("groups")
    out: list[tuple[str, int]] = []
    for k in keys:
        info = cache.get(k)
        if info is None:
            continue
        pid, _ts, ch, kind = info
        if want_ch and ch != want_ch:
            continue
        if groups_mode is False and kind == "group":
            continue
        if groups_mode == "only" and kind != "group":
            continue
        out.append((k, pid))
    return out


def _even_chronological_sample(items: list[dict], limit: int) -> list[dict]:
    """Keep up to `limit` chronological items, always preserving the earliest and latest and
    picking the highest-scored items across intermediate time slices."""
    if len(items) <= limit or limit <= 0:
        return list(items[: max(0, limit)])
    if limit == 1:
        return [items[-1]]
    if limit == 2:
        return [items[0], items[-1]]
    middle = items[1:-1]
    slots = limit - 2
    picked = [items[0]]
    width = len(middle) / slots
    used_idx: set[int] = set()
    for b in range(slots):
        lo = int(b * width)
        hi = max(lo + 1, int((b + 1) * width))
        window = [(middle[idx].get("score", 0.0), idx) for idx in range(lo, min(hi, len(middle))) if idx not in used_idx]
        if window:
            best_idx = max(window, key=lambda r: (r[0], -r[1]))[1]
            used_idx.add(best_idx)
            picked.append(middle[best_idx])
    picked.append(items[-1])
    picked.sort(key=lambda it: (it["sort_day"], it["ord"]))
    return picked


def _match_terms_score(text: str, terms: list[str]) -> int:
    from . import memoria

    if not terms:
        return 0
    toks = set(re.findall(r"[a-z0-9]{2,}", memoria.flat(text)))
    stems = {_note_stem(w) if len(w) >= 5 and not w.isdigit() else w for w in toks}
    hits = 0
    for term in terms:
        st = _note_stem(term) if len(term) >= 5 and not term.isdigit() else term
        if term in toks or (len(st) >= 4 and st in stems):
            hits += 1
    return hits


def open_context(
    memoria_obj,
    question: str,
    plan: dict,
    lang: str = "pt",
) -> tuple[bool, dict[str, dict], list[int]]:
    """Select chronological backed notes and year-sheet sentences for `memoria._open`.
    Returns `(notes_first, notes_shown_by_N_code, supporting_passage_ids)`.
    Returns `(False, {}, [])` immediately when the archive has no backed sheets."""
    from . import memoria

    mem = memoria_obj.mem
    has_notes = _has(mem, "sheet_notes") and bool(
        mem.execute("SELECT 1 FROM sheet_notes WHERE backed = 1 LIMIT 1").fetchone()
    )
    has_years = _has(mem, "sheet_years") and bool(
        mem.execute("SELECT 1 FROM sheet_years LIMIT 1").fetchone()
    )
    if not has_notes and not has_years:
        return False, {}, []

    wide = is_wide_or_relationship(question, plan)
    filt = plan["filt"]
    match = plan.get("match")
    terms = list(plan.get("terms") or ())
    topic_terms = [w for w in terms if w not in _FRAMING_TERMS]

    if not wide and not terms:
        return False, {}, []

    start_day = datetime.fromtimestamp(filt["start"], timezone.utc).strftime("%Y-%m-%d") if filt.get("start") is not None else None
    end_day = datetime.fromtimestamp(max(0, filt["end"] - 1), timezone.utc).strftime("%Y-%m-%d") if filt.get("end") is not None else None
    start_year = int(start_day[:4]) if start_day else None
    end_year = int(end_day[:4]) if end_day else None

    people_names: dict[str, str] = {}
    if _has(memoria_obj.con, "people"):
        for u, nm in memoria_obj.con.execute("SELECT uid, name FROM people WHERE uid IS NOT NULL"):
            people_names[str(u)] = (nm or "").strip() or str(u)

    pk_cache: dict[str, tuple[int, int, str, str] | None] = {}
    selected: list[dict] = []
    ord_counter = 0

    # 1. Year sheets (`sheet_years`) enter when no single person is pinned (or in wide archive questions).
    if has_years and match is None and filt.get("groups") != "only":
        y_where, y_args = [], []
        if start_year is not None:
            y_where.append("year >= ?")
            y_args.append(start_year)
        if end_year is not None:
            y_where.append("year <= ?")
            y_args.append(end_year)
        y_sql = (
            "SELECT year, lang, ord, text, passage_keys FROM sheet_years"
            + (f" WHERE {' AND '.join(y_where)}" if y_where else "")
            + " ORDER BY year ASC, ord ASC"
        )
        raw_y = mem.execute(y_sql, y_args).fetchall()
        # Prefer `lang` per year if present, else the first available language for that year.
        langs_by_yr: dict[int, str] = {}
        for yr, lg, _o, _tx, _pk in raw_y:
            if yr not in langs_by_yr or lg == lang:
                langs_by_yr[yr] = lg
        year_candidates: list[dict] = []
        search_t = topic_terms if wide else (topic_terms or terms)
        for yr, lg, o_num, txt, pk_json in raw_y:
            if langs_by_yr.get(yr) != lg:
                continue
            valid_pairs = _filter_passage_keys_for_plan(mem, json.loads(pk_json or "[]"), filt, pk_cache)
            if not valid_pairs:
                continue
            t_hits = _match_terms_score(txt, search_t) if search_t else 1
            if search_t and t_hits == 0:
                continue
            ord_counter += 1
            lbl = f"Resumo de {yr}" if lang == "pt" else f"{yr} summary"
            year_candidates.append({
                "kind": "year",
                "sort_day": f"{int(yr):04d}-00-{int(o_num):02d}",
                "ord": ord_counter,
                "score": float(t_hits) + 1.0,
                "line": f"{lbl}: {txt}",
                "passage_keys": [k for k, _ in valid_pairs],
                "passage_ids": [pid for _, pid in valid_pairs],
            })
        if wide:
            selected.extend(_even_chronological_sample(year_candidates, 10))
        elif year_candidates:
            year_candidates.sort(key=lambda it: (-it["score"], it["sort_day"]))
            selected.extend(year_candidates[:2])

    # 2. Person note lines (`sheet_notes` with `backed = 1`).
    if has_notes and filt.get("groups") != "only":
        n_where = ["sn.backed = 1"]
        n_args: list = []
        if match:
            uids = memoria_obj.uids_for(match["uid"])
            n_where.append(f"sn.uid IN ({','.join('?' * len(uids))})")
            n_args.extend(uids)
        if start_day is not None:
            n_where.append("sn.end_day >= ?")
            n_args.append(start_day)
        if end_day is not None:
            n_where.append("sn.sort_day <= ?")
            n_args.append(end_day)

        search_t = topic_terms if wide else (topic_terms or terms)
        note_rows = []
        if search_t:
            fts_q = memoria.fts_match(search_t)
            if fts_q:
                sql = (
                    "SELECT sn.id, sn.uid, sn.when_date, sn.sort_day, sn.text, sn.passage_keys, sn.score"
                    " FROM sheet_notes_fts JOIN sheet_notes sn ON sn.id = sheet_notes_fts.rowid"
                    f" WHERE sheet_notes_fts MATCH ? AND {' AND '.join(n_where)}"
                    " ORDER BY bm25(sheet_notes_fts) ASC, sn.sort_day ASC LIMIT 80"
                )
                with contextlib.suppress(sqlite3.OperationalError):
                    note_rows = mem.execute(sql, (fts_q, *n_args)).fetchall()

        if wide and not note_rows and (not topic_terms or match):
            # Panorama of the period or relationship: gather all backed notes in scope.
            sql = (
                "SELECT sn.id, sn.uid, sn.when_date, sn.sort_day, sn.text, sn.passage_keys, sn.score"
                f" FROM sheet_notes sn WHERE {' AND '.join(n_where)}"
                " ORDER BY sn.sort_day ASC, sn.id ASC"
            )
            note_rows = mem.execute(sql, n_args).fetchall()

        note_candidates: list[dict] = []
        for rank_idx, (nid, u, when_d, s_day, txt, pk_json, sc) in enumerate(note_rows):
            valid_pairs = _filter_passage_keys_for_plan(mem, json.loads(pk_json or "[]"), filt, pk_cache)
            if not valid_pairs:
                continue
            pname = people_names.get(str(u)) or (match["name"] if match else str(u))
            named_txt = _name_contact_in_note(str(txt), pname)
            ord_counter += 1
            t_hits = _match_terms_score(named_txt, search_t) if search_t else 0
            note_candidates.append({
                "id": int(nid),
                "kind": "note",
                "sort_day": str(s_day),
                "ord": ord_counter,
                "score": float(t_hits) * 3.0 + float(sc or 0.0) - rank_idx * 0.001,
                "line": f"{when_d} · {pname}: {named_txt}",
                "passage_keys": [k for k, _ in valid_pairs],
                "passage_ids": [pid for _, pid in valid_pairs],
            })

        if wide:
            rem = max(4, WIDE_MAX_NOTES - len(selected))
            if search_t and len(note_candidates) > rem:
                note_candidates.sort(key=lambda it: (-it["score"], it["sort_day"]))
                picked_notes = sorted(note_candidates[:rem], key=lambda it: (it["sort_day"], it["ord"]))
            else:
                note_candidates.sort(key=lambda it: (it["sort_day"], it["ord"]))
                picked_notes = _even_chronological_sample(note_candidates, rem)
            selected.extend(picked_notes)
        else:
            rem = max(0, POINT_MAX_NOTES - len(selected))
            note_candidates.sort(key=lambda it: (-it["score"], it["sort_day"]))
            selected.extend(note_candidates[:rem])

    if not selected:
        return False, {}, []

    # Sort all selected notes strictly in chronological order (`em ordem de data`).
    selected.sort(key=lambda it: (it["sort_day"], it["ord"]))
    cap = WIDE_MAX_NOTES if wide else POINT_MAX_NOTES
    selected = selected[:cap]

    notes_shown: dict[str, dict] = {}
    supporting_pids: list[int] = []
    seen_pids: set[int] = set()
    for idx, item in enumerate(selected, 1):
        notes_shown[f"N{idx}"] = item
        for pid in item["passage_ids"][:1]:
            if pid not in seen_pids:
                seen_pids.add(pid)
                supporting_pids.append(pid)
    return wide, notes_shown, supporting_pids


def blend_wide_passages(sheet_pids: list[int], search_pids: list[int], *, k: int = 8) -> list[int]:
    """Combine passages backing chronological notes with hybrid search passages so a wide
    question sees passages spanning the period alongside any exact query hits."""
    if not sheet_pids:
        return list(search_pids)
    if len(sheet_pids) <= max(2, k // 2):
        sampled = list(sheet_pids)
    else:
        slots = max(2, k - min(len(search_pids), k // 2))
        idxs = sorted({round(i * (len(sheet_pids) - 1) / max(1, slots - 1)) for i in range(slots)})
        sampled = [sheet_pids[i] for i in idxs]
    return list(dict.fromkeys([*search_pids[: max(2, k // 2)], *sampled, *search_pids, *sheet_pids]))


def extend_notes_for_search(
    memoria_obj,
    q_terms: list[str],
    filt: dict,
    lang: str,
    notes_shown: dict[str, dict],
    *,
    notes_first: bool = False,
) -> None:
    """Add up to 2 newly matched backed notes on a follow-up `buscar` turn, keeping existing `N` codes fixed."""
    from . import memoria

    max_total = WIDE_MAX_NOTES if notes_first else (POINT_MAX_NOTES + 2)
    if not q_terms or len(notes_shown) >= max_total:
        return
    mem = memoria_obj.mem
    if not _has(mem, "sheet_notes") or not _has(mem, "sheet_notes_fts"):
        return
    fts_q = memoria.fts_match(q_terms)
    if not fts_q:
        return
    have_ids = {it.get("id") for it in notes_shown.values() if it.get("id") is not None}
    n_where = ["sn.backed = 1"]
    n_args: list = [fts_q]
    if filt.get("uid"):
        uids = memoria_obj.uids_for(filt["uid"])
        n_where.append(f"sn.uid IN ({','.join('?' * len(uids))})")
        n_args.extend(uids)
    if filt.get("start") is not None:
        n_where.append("sn.end_day >= ?")
        n_args.append(datetime.fromtimestamp(filt["start"], timezone.utc).strftime("%Y-%m-%d"))
    if filt.get("end") is not None:
        n_where.append("sn.sort_day <= ?")
        n_args.append(datetime.fromtimestamp(max(0, filt["end"] - 1), timezone.utc).strftime("%Y-%m-%d"))

    sql = (
        "SELECT sn.id, sn.uid, sn.when_date, sn.sort_day, sn.text, sn.passage_keys, sn.score"
        " FROM sheet_notes_fts JOIN sheet_notes sn ON sn.id = sheet_notes_fts.rowid"
        f" WHERE sheet_notes_fts MATCH ? AND {' AND '.join(n_where)}"
        " ORDER BY bm25(sheet_notes_fts) ASC, sn.sort_day ASC LIMIT 6"
    )
    try:
        rows = mem.execute(sql, n_args).fetchall()
    except sqlite3.OperationalError:
        return
    if not rows:
        return

    people_names = {}
    if _has(memoria_obj.con, "people"):
        people_names = {
            str(u): (nm or "").strip() or str(u)
            for u, nm in memoria_obj.con.execute("SELECT uid, name FROM people WHERE uid IS NOT NULL")
        }
    pk_cache: dict[str, tuple[int, int, str, str] | None] = {}
    added = 0
    for nid, u, when_d, s_day, txt, pk_json, sc in rows:
        if int(nid) in have_ids:
            continue
        valid_pairs = _filter_passage_keys_for_plan(mem, json.loads(pk_json or "[]"), filt, pk_cache)
        if not valid_pairs:
            continue
        pname = people_names.get(str(u), str(u))
        named_txt = _name_contact_in_note(str(txt), pname)
        code = f"N{len(notes_shown) + 1}"
        notes_shown[code] = {
            "id": int(nid),
            "kind": "note",
            "sort_day": str(s_day),
            "ord": len(notes_shown) + 1,
            "score": float(sc or 0.0),
            "line": f"{when_d} · {pname}: {named_txt}",
            "passage_keys": [k for k, _ in valid_pairs],
            "passage_ids": [pid for _, pid in valid_pairs],
        }
        have_ids.add(int(nid))
        added += 1
        if added >= 2 or len(notes_shown) >= max_total:
            break


def format_notes_section(
    notes_shown: dict[str, dict],
    shown_passages: dict[str, dict],
    *,
    notes_first: bool = False,
) -> str:
    """Format `notes_shown` in chronological order for `memoria._prompt`, showing any matching
    `Pk` codes alongside `[Nk]`."""
    p_by_key = {p["key"]: ph for ph, p in shown_passages.items()}
    ordered = sorted(notes_shown.items(), key=lambda kv: (kv[1]["sort_day"], kv[1]["ord"]))
    lines: list[str] = []
    for nh, item in ordered:
        linked_p = [p_by_key[pk] for pk in item["passage_keys"] if pk in p_by_key]
        tag = f"{nh} -> {', '.join(linked_p)}" if linked_p else nh
        lines.append(f"- [{tag}] {item['line']}")
    heading = (
        "NOTAS DO PERÍODO (do mais antigo ao mais recente):"
        if notes_first
        else "NOTAS RELACIONADAS (do mais antigo ao mais recente):"
    )
    return heading + "\n" + "\n".join(lines)


def resolve_open_citations(
    memoria_obj,
    reply: dict,
    shown_passages: dict[str, dict],
    notes_shown: dict[str, dict],
) -> tuple[str | None, list[dict], bool]:
    """Verify `reply['citacoes']` against `shown_passages` (`P1..`) and `notes_shown` (`N1..`),
    resolving every cited note to the underlying real `passages` in `memoria.db` (never the note
    itself). Returns `(formatted_answer_or_None, cited_passage_dicts, had_any_valid_citation)`."""
    from . import memoria

    raw_cites = reply.get("citacoes")
    raw_list = raw_cites if isinstance(raw_cites, list) else []
    handles: list[str] = []
    for entry in raw_list:
        for tok in re.split(r"[\s,;]+", str(entry).strip().strip("[]()")):
            if tok and tok not in handles:
                handles.append(tok)

    shown_by_key = {p["key"]: p for p in shown_passages.values()}
    cited_passages: list[dict] = []
    num_by_pid: dict[int, int] = {}
    handle_to_nums: dict[str, list[int]] = {}

    def _fetch_by_key(p_key: str) -> dict | None:
        if p_key in shown_by_key:
            return shown_by_key[p_key]
        loaded = memoria.read_passage(memoria_obj, p_key)
        if loaded is not None:
            shown_by_key[p_key] = loaded
        return loaded

    for h in handles:
        if h in shown_passages:
            p = shown_passages[h]
            if p["id"] not in num_by_pid:
                cited_passages.append(p)
                num_by_pid[p["id"]] = len(cited_passages)
            handle_to_nums[h] = [num_by_pid[p["id"]]]
        elif h in notes_shown:
            nums: list[int] = []
            for pk in notes_shown[h]["passage_keys"]:
                p = _fetch_by_key(pk)
                if p is None:
                    continue
                if p["id"] not in num_by_pid:
                    cited_passages.append(p)
                    num_by_pid[p["id"]] = len(cited_passages)
                n_val = num_by_pid[p["id"]]
                if n_val not in nums:
                    nums.append(n_val)
            if nums:
                handle_to_nums[h] = nums

    if not cited_passages:
        return None, [], False

    raw_answer = str(reply.get("resposta") or "").strip()
    if not raw_answer:
        return None, cited_passages, True

    # If a `Pk` in `shown_passages` points to the exact passage already cited via an `Nk` (or vice
    # versa), allow inline `[Pk]` / `[Nk]` references to map to that same verified citation number.
    for ph, p in shown_passages.items():
        if p["id"] in num_by_pid:
            handle_to_nums.setdefault(ph, [num_by_pid[p["id"]]])
    for nh, item in notes_shown.items():
        if nh not in handle_to_nums:
            mapped = [
                num_by_pid[shown_by_key[pk]["id"]]
                for pk in item["passage_keys"]
                if pk in shown_by_key and shown_by_key[pk]["id"] in num_by_pid
            ]
            if mapped:
                handle_to_nums[nh] = list(dict.fromkeys(mapped))

    # Expand `[N1, N2]` -> `[N1][N2]`, replace bracketed `[Nk]`/`[Pk]` (and bare `Pk` only, NEVER
    # bare `Nk` so terms like "N95" or "rodovia N1" remain untouched), and strip invalid `[N99]`/`[P99]`.
    expanded = _MULTI_CITE_GROUP_RE.sub(
        lambda m: "".join(f"[{c.strip()}]" for c in re.split(r"[,;/]", m.group(1)) if c.strip()),
        raw_answer,
    )

    def _sub_handle(m: re.Match) -> str:
        code = m.group(1)
        nums = handle_to_nums.get(code)
        if not nums:
            return ""
        return "".join(f"[{n}]" for n in nums)

    cleaned = _BRACKET_HANDLE_RE.sub(_sub_handle, expanded)
    cleaned = markers.PASSAGE_CODE.sub(_sub_handle, cleaned)
    cleaned = _DUP_NUM_CITE_RE.sub(r"\1", cleaned)
    cleaned = re.sub(r"\s+([.,;:])", r"\1", re.sub(r"[ \t]{2,}", " ", cleaned)).strip()
    return cleaned, cited_passages, True


# ------------------------------------------------------------------ status & runner


def sheets_status(
    con,
    *,
    min_messages: int | None = None,
    reader: str | None = None,
    lang: str | None = None,
    today: str | None = None,
) -> dict[str, object]:
    """Count eligible people, total/cached/missing blocks, summarized years, and estimated GPU time."""
    r_model = story.reader_model(reader)
    out_lang, _ = story.output_language(lang)
    today_iso = today or date.today().isoformat()
    min_msgs = min_messages_setting(min_messages)
    people = eligible_people(con, min_messages=min_msgs)
    known_stories = story._stored_stories_by_live_uid(con)
    has_notes_table = _has(con, "story_notes")

    prepared_by_pid: dict[int, tuple[list[str], str]] = {}
    all_hashes: list[str] = []
    for pid, uid in people:
        eff_lang = _person_lang(uid, out_lang, known_stories, lang_forced=(lang is not None))
        prep = story_notes.prepare_person(con, pid, today=today_iso)
        b_hashes = list(dict.fromkeys(b.digest(r_model, eff_lang) for b in prep.blocks))
        prepared_by_pid[pid] = (b_hashes, eff_lang)
        all_hashes.extend(b_hashes)

    unique_all = list(dict.fromkeys(all_hashes))
    stored: set[str] = set()
    if has_notes_table and unique_all:
        for start in range(0, len(unique_all), 900):
            chunk = unique_all[start : start + 900]
            stored.update(
                r[0] for r in con.execute(
                    "SELECT block_hash FROM story_notes WHERE block_hash IN (SELECT value FROM json_each(?))",
                    (json.dumps(chunk),),
                )
            )

    people_ready = people_pending = 0
    for pid, _uid in people:
        b_hashes, _ = prepared_by_pid[pid]
        if all(h in stored for h in b_hashes):
            people_ready += 1
        else:
            people_pending += 1
    total_blocks = len(unique_all)
    cached_blocks = sum(1 for h in unique_all if h in stored)

    years_written = 0
    if _has(con, "year_sheets"):
        years_written = int(con.execute(
            "SELECT COUNT(*) FROM year_sheets WHERE lang = ? AND text != ''", (out_lang,)
        ).fetchone()[0])

    missing_blocks = total_blocks - cached_blocks
    rate, measured = seconds_per_block(con)
    est_seconds = missing_blocks * rate
    return {
        "min_messages": min_msgs,
        "people": len(people),
        "people_ready": people_ready,
        "people_pending": people_pending,
        "blocks": total_blocks,
        "cached_blocks": cached_blocks,
        "missing_blocks": missing_blocks,
        "years_written": years_written,
        "seconds_per_block": rate,
        "rate_measured": measured,
        "estimated_seconds": est_seconds,
        "reader_model": r_model,
    }


def print_status(
    con=None,
    *,
    min_messages: int | None = None,
    reader: str | None = None,
    lang: str | None = None,
    today: str | None = None,
) -> dict[str, object]:
    """Print aggregate sheet counts and GPU time estimate (never names or message content)."""
    own = con is None
    con = con or db.connect()
    try:
        st = sheets_status(con, min_messages=min_messages, reader=reader, lang=lang, today=today)
    finally:
        if own:
            con.close()

    mins = float(st["estimated_seconds"]) / 60.0
    rate_str = i18n.fmt_num(float(st["seconds_per_block"]), 1)
    mins_str = i18n.fmt_num(mins, 1)
    if int(st["missing_blocks"]) == 0:
        est_text = t("tudo em dia")
    elif st["rate_measured"]:
        est_text = t("~{mins} min pelo ritmo medido ({rate}s/bloco)", mins=mins_str, rate=rate_str)
    else:
        est_text = t("~{mins} min pela estimativa inicial ({rate}s/bloco)", mins=mins_str, rate=rate_str)

    print(t(
        "Fichas ({min_msgs}+ mensagens num ano): {people} pessoas ({ready} em dia, {pending} pendentes) · "
        "{cached}/{total} blocos lidos, {missing} faltando ({estimate}) · {years} anos resumidos · leitor {model}.",
        min_msgs=i18n.fmt_num(int(st["min_messages"])),
        people=i18n.fmt_num(int(st["people"])),
        ready=i18n.fmt_num(int(st["people_ready"])),
        pending=i18n.fmt_num(int(st["people_pending"])),
        cached=i18n.fmt_num(int(st["cached_blocks"])),
        total=i18n.fmt_num(int(st["blocks"])),
        missing=i18n.fmt_num(int(st["missing_blocks"])),
        estimate=est_text,
        years=i18n.fmt_num(int(st["years_written"])),
        model=st["reader_model"],
    ))
    return st


def read_sheets(
    con=None,
    *,
    limit: int | None = None,
    minutes: float | None = None,
    min_messages: int | None = None,
    reader: str | None = None,
    model: str | None = None,
    lang: str | None = None,
    today: str | None = None,
    chat=None,
    year_chat=None,
    write_years: bool = True,
    mem: sqlite3.Connection | None = None,
    should_stop=None,
    quiet: bool = False,
) -> dict[str, object]:
    """Read missing correspondence blocks for eligible people (closest first) and write/refresh
    year sheets within the same limit/time budget."""
    started = time.monotonic()
    budget_s = (max(0.001, float(minutes)) * 60.0) if minutes is not None else None
    deadline = (started + budget_s) if budget_s is not None else None
    own = con is None
    con = con or db.connect()
    try:
        story_notes.ensure_schema(con)
        ensure_schema(con)
        r_model = story.reader_model(reader)
        w_model = story.writer_model(model)
        out_lang, fallback_from = story.output_language(lang)
        if fallback_from and not quiet:
            print(i18n.render(story.fallback_notice(fallback_from, out_lang)), flush=True)
        today_iso = today or date.today().isoformat()
        min_msgs = min_messages_setting(min_messages)
        if limit is not None and limit < 0:
            limit = 0

        people = eligible_people(con, min_messages=min_msgs)
        known_stories = story._stored_stories_by_live_uid(con)

        if not quiet:
            print(tn(
                len(people),
                "Fichas: {n} pessoa elegível ({min_msgs}+ mensagens num ano), leitor {model}.",
                "Fichas: {n} pessoas elegíveis ({min_msgs}+ mensagens num ano), leitor {model}.",
                min_msgs=i18n.fmt_num(min_msgs),
                model=r_model,
            ), flush=True)

        block_deadline = (
            (started + budget_s * (1.0 - YEAR_BUDGET_SHARE))
            if (budget_s is not None and write_years)
            else deadline
        )
        blocks_done = blocks_cached = failed = 0
        spent_blocks = 0.0
        stopped_early = False
        completed_pids: set[int] = set()

        def _should_halt() -> bool:
            return should_stop is not None and bool(should_stop())

        def _block_budget_expired() -> bool:
            return _should_halt() or (block_deadline is not None and time.monotonic() >= block_deadline)

        def _total_budget_expired() -> bool:
            return _should_halt() or (deadline is not None and time.monotonic() >= deadline)

        def _record_block(elapsed: float) -> None:
            nonlocal blocks_done, spent_blocks
            blocks_done += 1
            spent_blocks += elapsed
            if _has(con, "meta"):
                db.set_meta(con, "sheet_block_seconds", round(max(0.01, spent_blocks / blocks_done), 2))
                con.commit()

        with ollama.logged_step("fichas", con, lazy=True):
            for pid, uid in people:
                if _block_budget_expired() or (limit is not None and blocks_done >= limit):
                    stopped_early = True
                    break

                eff_lang = _person_lang(uid, out_lang, known_stories, lang_forced=(lang is not None))
                prep = story_notes.prepare_person(con, pid, today=today_iso)
                if _block_budget_expired():
                    stopped_early = True
                    break
                if not prep.blocks:
                    completed_pids.add(int(pid))
                    continue
                hashes = list(dict.fromkeys(b.digest(r_model, eff_lang) for b in prep.blocks))
                known_map = story_notes._stored_map(con, hashes)
                already = sum(1 for h in hashes if h in known_map)
                blocks_cached += already
                missing_here = len(hashes) - already
                if missing_here == 0:
                    completed_pids.add(int(pid))
                    continue

                rem_limit = (limit - blocks_done) if limit is not None else None
                before_person = blocks_done
                ollama.mark_step_used()
                try:
                    story_notes.read_person_notes(
                        con,
                        pid,
                        model=r_model,
                        lang=eff_lang,
                        today=today_iso,
                        chat=chat,
                        prepared=prep,
                        condense=False,
                        max_new_blocks=rem_limit,
                        deadline=block_deadline,
                        should_stop=should_stop,
                        on_block=_record_block,
                    )
                except SystemExit:
                    raise
                except Exception as exc:
                    failed += 1
                    if failed <= 3 and not quiet:
                        print("  " + t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
                    continue

                read_here = blocks_done - before_person
                if read_here < missing_here:
                    stopped_early = True
                    break
                completed_pids.add(int(pid))

            # Prune orphaned notes ONLY after a complete unfiltered pass with zero failures,
            # keeping current blocks of all people for every (model, lang) present in `story_notes`.
            if not stopped_early and limit is None and failed == 0 and not _total_budget_expired():
                keep_hashes = story_notes.active_hashes(con, today=today_iso)
                story_notes.prune_orphans(con, keep_hashes)

            years_written = 0
            if write_years and not _total_budget_expired():
                pending_pids = [int(pid) for pid, _ in people if int(pid) not in completed_pids]
                pending_years: set[int] = set()
                if pending_pids and _has(con, "interaction_years"):
                    for s_i in range(0, len(pending_pids), 900):
                        ch_pids = pending_pids[s_i : s_i + 900]
                        pending_years.update(
                            int(yr) for (yr,) in con.execute(
                                f"SELECT DISTINCT year FROM interaction_years"
                                f" WHERE person_id IN ({','.join('?' * len(ch_pids))}) AND (n_in + n_out) > 0",
                                ch_pids,
                            )
                        )
                y_res = write_year_sheets(
                    con,
                    mem=mem,
                    model=w_model,
                    lang=out_lang,
                    pending_years=pending_years or None,
                    deadline=deadline,
                    should_stop=should_stop,
                    chat=year_chat or chat,
                    today=today_iso,
                )
                years_written = int(y_res["written"])
                failed += int(y_res["failed"])
                if y_res["stopped"]:
                    stopped_early = True
            elif blocks_done > 0 and not _should_halt():
                from . import memoria

                if mem is not None:
                    sync_memoria(con, mem, today=today_iso, use_gpu=True)
                elif memoria.path().exists():
                    with contextlib.suppress(sqlite3.Error):
                        m_con = memoria.connect()
                        try:
                            sync_memoria(con, m_con, today=today_iso, use_gpu=True)
                        finally:
                            m_con.close()

        if _has(con, "meta") and (blocks_done > 0 or years_written > 0 or not stopped_early):
            db.set_meta(con, "sheets_built_at", int(time.time()))
            con.commit()

        st_after = sheets_status(con, min_messages=min_msgs, reader=r_model, lang=lang, today=today_iso)
        took = time.monotonic() - started
        if not quiet:
            print(t(
                "Fichas prontas: {done} blocos lidos agora, {cached} já guardados, "
                "{missing} restantes, {years} fichas do ano escritas, {failed} falhas ({mins} min).",
                done=i18n.fmt_num(blocks_done),
                cached=i18n.fmt_num(int(st_after["cached_blocks"]) - blocks_done),
                missing=i18n.fmt_num(int(st_after["missing_blocks"])),
                years=i18n.fmt_num(years_written),
                failed=i18n.fmt_num(failed),
                mins=i18n.fmt_num(took / 60.0, 1),
            ), flush=True)
        return {
            "blocks_read": blocks_done,
            "cached_blocks": int(st_after["cached_blocks"]),
            "missing_blocks": int(st_after["missing_blocks"]),
            "years_written": years_written,
            "failed": failed,
            "stopped_early": stopped_early,
            "seconds": round(took, 2),
        }
    finally:
        if own:
            con.close()


def register(sub) -> list[str]:
    p = sub.add_parser(
        "fichas",
        help=N_("lê notas datadas das conversas e fichas de cada ano para o Perguntar (retomável)"),
    )
    p.add_argument(
        "--limite",
        type=int,
        default=None,
        metavar="N",
        help=N_("no máximo N blocos novos nesta rodada"),
    )
    p.add_argument(
        "--minutos",
        type=int,
        default=None,
        metavar="N",
        help=N_("orçamento de tempo em minutos para esta rodada"),
    )
    p.add_argument(
        "--estado",
        action="store_true",
        help=N_("mostra só contagens e estimativa de tempo pelo ritmo medido, sem chamar modelo"),
    )
    p.add_argument(
        "--leitor",
        default=None,
        metavar="NOME",
        help=N_("modelo local leitor dos blocos (padrão: preferência story_reader_model)"),
    )
    p.add_argument(
        "--modelo",
        default=None,
        metavar="NOME",
        help=N_("modelo local para as fichas do ano (padrão: preferência story_writer_model)"),
    )
    p.add_argument(
        "--lang",
        default=None,
        metavar="IDIOMA",
        help=N_("língua das notas e fichas (padrão: a língua da interface)"),
    )
    return ["fichas"]


def run(args) -> None:
    if getattr(args, "estado", False):
        print_status(
            reader=getattr(args, "leitor", None),
            lang=getattr(args, "lang", None),
        )
    else:
        minutes = getattr(args, "minutos", None)
        if minutes is not None:
            minutes = budget_minutes_setting(minutes)
        read_sheets(
            limit=getattr(args, "limite", None),
            minutes=minutes,
            reader=getattr(args, "leitor", None),
            model=getattr(args, "modelo", None),
            lang=getattr(args, "lang", None),
        )
