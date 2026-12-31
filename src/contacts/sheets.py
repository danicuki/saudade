"""Dated person correspondence sheets and year sheets for Ask (`contacts sheets` / `fichas`).

Shares `story_notes` (same reader model, language, prompts, and content-addressed block hashes)
with `story.py` so blocks read for stories serve Ask and vice versa without calling the model twice.
"""

from __future__ import annotations

import calendar
import contextlib
import hashlib
import itertools
import json
import math
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import numpy as np

from . import db, evidence, i18n, interactions, lexicon, markers, ollama, settings, story, story_notes, topics
from .i18n import N_, t, tn
from .identity import norm_name

SECONDS_PER_BLOCK, GROUNDING_VERSION, YEAR_VERSION, MAX_NOTE_PASSAGES = 18.0, "2", 1, 3
BLOCK_TOKEN_OVERLAP_MIN, MIN_IDF_COVERAGE, SINGLE_WORD_COVERAGE_MIN = 0.60, 0.25, 0.45
VEC_WITH_LEX_MIN, VEC_ONLY_MIN = 0.45, 0.62
YEAR_MAX_PEOPLE, YEAR_MAX_NOTES_PER_PERSON, YEAR_MAX_GROUPS = 30, 18, 8
YEAR_MIN_GROUP_MESSAGES, YEAR_SNIPPETS_PER_GROUP, YEAR_PART_CHARS = 2, 3, 18_000
YEAR_PREDICT, YEAR_MIN_READY_NOTES, YEAR_BUDGET_SHARE = 650, 3, 0.25
WIDE_PERIOD_DAYS, WIDE_MAX_NOTES, POINT_MAX_NOTES = 300, 24, 4

_WIDE_EVOLUTION_RE = re.compile(
    r"\bao longo d[eo]s?\s+(?:tempo|anos)\b|\bcom o tempo\b|\bcomo\s+(?:mudou|mudaram|evoluiu|evoluiram)\b"
    r"|\b(?:mudou|evoluiu|transformou)\s+(?:minha|nossa|o|a)\b|\bevolucao\b|\btrajetoria\b|\bfases\s+d[aeo]\b|\bpanorama\b"
    r"|\bover\s+(?:time|the\s+years)\b|\bthrough\s+the\s+years\b|\bacross\s+the\s+years\b"
    r"|\bhow\s+(?:did|has|have)\b.{0,50}\b(?:chang\w*|evolv\w*)\b|\bevolution\s+of\b|\bnel\s+tempo\b|\bnegli\s+anni\b|\ba\s+lo\s+largo\b"
)
_RELATIONSHIP_RE = re.compile(
    r"\b(?:minha|nossa)\s+(?:relacao|amizade|historia|convivencia)\b|\brelacionamento\s+com\b|\brelacao\s+com\b"
    r"|\bamizade\s+com\b|\bhistoria\s+com\b|\bquem\s+(?:e|foi)\b"
    r"|\b(?:my|our)\s+(?:relationship|friendship|history|story)\b|\b(?:relationship|friendship|history)\s+with\b|\bwho\s+(?:is|was)\b"
)
_MULTI_CITE_GROUP_RE = re.compile(r"\[(\s*[PN]\d{1,4}(?:\s*[,;/]\s*[PN]\d{1,4})+\s*)\]")
_BRACKET_HANDLE_RE = re.compile(r"\[\s*([PN]\d{1,4})\s*\]")
_DUP_NUM_CITE_RE = re.compile(r"(\[\d+\])(?:\s*\1)+")

YEAR_SCHEMA = """
CREATE TABLE IF NOT EXISTS year_sheets (
    year INTEGER NOT NULL, lang TEXT NOT NULL, model TEXT NOT NULL, input_hash TEXT NOT NULL,
    text TEXT NOT NULL, sentences TEXT NOT NULL, created_at INTEGER NOT NULL, PRIMARY KEY (year, lang)
);
"""

_ORIG_PREPARE_PERSON = story_notes.prepare_person

MEMORIA_SCHEMA = """
CREATE TABLE IF NOT EXISTS sheet_notes (id INTEGER PRIMARY KEY, uid TEXT NOT NULL, when_date TEXT NOT NULL, sort_day TEXT NOT NULL, end_day TEXT NOT NULL, text TEXT NOT NULL, block_hash TEXT NOT NULL, passage_keys TEXT NOT NULL, score REAL NOT NULL, backed INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_sheet_notes_uid ON sheet_notes(uid, sort_day);
CREATE INDEX IF NOT EXISTS idx_sheet_notes_day ON sheet_notes(sort_day, backed);
CREATE INDEX IF NOT EXISTS idx_sheet_notes_block ON sheet_notes(block_hash);
CREATE VIRTUAL TABLE IF NOT EXISTS sheet_notes_fts USING fts5(text, content='sheet_notes', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS sheet_notes_ai AFTER INSERT ON sheet_notes WHEN new.backed = 1 BEGIN INSERT INTO sheet_notes_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS sheet_notes_ad AFTER DELETE ON sheet_notes WHEN old.backed = 1 BEGIN INSERT INTO sheet_notes_fts(sheet_notes_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
CREATE TRIGGER IF NOT EXISTS sheet_notes_au AFTER UPDATE ON sheet_notes BEGIN INSERT INTO sheet_notes_fts(sheet_notes_fts, rowid, text) SELECT 'delete', old.id, old.text WHERE old.backed = 1; INSERT INTO sheet_notes_fts(rowid, text) SELECT new.id, new.text WHERE new.backed = 1; END;
CREATE TABLE IF NOT EXISTS sheet_years (id INTEGER PRIMARY KEY, year INTEGER NOT NULL, lang TEXT NOT NULL, ord INTEGER NOT NULL, text TEXT NOT NULL, passage_keys TEXT NOT NULL, UNIQUE (year, lang, ord));
CREATE INDEX IF NOT EXISTS idx_sheet_years_year ON sheet_years(year, lang);
CREATE TABLE IF NOT EXISTS sheet_person_state (uid TEXT PRIMARY KEY, con_fp TEXT NOT NULL, passages_fp TEXT NOT NULL, vec_fp TEXT NOT NULL, block_slots TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sheet_blocks (block_hash TEXT PRIMARY KEY, uid TEXT NOT NULL, notes_hash TEXT NOT NULL, passages_fp TEXT NOT NULL, vec_stamp TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sheet_note_vectors (space TEXT NOT NULL, text_hash TEXT NOT NULL, vector BLOB NOT NULL, PRIMARY KEY (space, text_hash)) WITHOUT ROWID;
CREATE VIRTUAL TABLE IF NOT EXISTS passages_vocab USING fts5vocab(passages_fts, 'row');
"""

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
    "pt": YEAR_SYSTEM_PT, "en": _YEAR_SYSTEM_EN.format(lang_name="English"),
    "it": _YEAR_SYSTEM_EN.format(lang_name="Italian"), "es": _YEAR_SYSTEM_EN.format(lang_name="Spanish"),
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
    "pt": YEAR_PROMPT_PT, "en": _YEAR_PROMPT_EN,
    "it": _YEAR_PROMPT_EN + "\n\nWrite in Italian.", "es": _YEAR_PROMPT_EN + "\n\nWrite in Spanish.",
}

YEAR_PART_PROMPT_PT = f"""Resuma esta parte das notas do ano de {{year}} em 2 a 4 frases curtas e factuais (sem título e sem lista), tratando o dono do arquivo ({markers.ME}) por "você", citando as pessoas pelo nome e terminando CADA frase com os códigos das notas que a sustentam ([N1], [N2, N4]...). Afirme só o que está escrito, não deduza vínculos e mantenha explícito o que ocorreu em grupo:

PARTE DAS NOTAS DE {{year}} ({markers.ME} = você, dono do arquivo):
{{notes}}"""

_YEAR_PART_PROMPT_EN = f"""Summarize this part of the notes from {{year}} in 2 to 4 concise, factual sentences (with no heading and no list), addressing the archive owner ({markers.ME}) as "you", naming other people, and ending EVERY sentence with the codes of the notes that support it ([N1], [N2, N4]...). State only what is written, do not infer ties, and keep explicit anything that took place in a group:

PART OF THE NOTES FROM {{year}} ({markers.ME} = you, archive owner):
{{notes}}"""

YEAR_PART_PROMPT_BY_LANG: dict[str, str] = {
    "pt": YEAR_PART_PROMPT_PT, "en": _YEAR_PART_PROMPT_EN,
    "it": _YEAR_PART_PROMPT_EN + "\n\nWrite in Italian.", "es": _YEAR_PART_PROMPT_EN + "\n\nWrite in Spanish.",
}

_NOTE_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?((?:19|20)\d\d(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?)?"
    r"(?:\s*(?:\.\.|–|—|\ba\b|\bto\b|-)\s*(?:19|20)\d\d(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?)?)?)"
    r"\s*[:\-–—]\s*(.+?)\s*$", re.I,
)
_SINGLE_DATE_RE = re.compile(r"^((?:19|20)\d\d)(?:-(0[1-9]|1[0-2])(?:-([0-2]\d|3[01]))?)?$")
_RANGE_SPLIT_RE = re.compile(r"\s*(?:\.\.|–|—|\ba\b|\bto\b)\s*|(?<=\d)-(?=(?:19|20)\d\d)")
_BLOCK_STAMP_RE = re.compile(r"\[((?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01]))\s+([^\]]+)\]")
_SPEAKER_PREFIX_RE = re.compile(r"^[^:\n]{1,40}:\s*", re.M)
_SECTION_HEAD_RE = re.compile(r"^\[[^\]]+\]$")
_NOTE_CODE_RE = re.compile(r"\b(N\d{1,4})\b")
_POST_PUNCT_CITE_RE = re.compile(r"([.!?])\s*(\[(?:N\d{1,4}(?:[\s,;/e&and]+N\d{1,4})*)\](?:\s*\[(?:N\d{1,4}(?:[\s,;/e&and]+N\d{1,4})*)\])*)")
_BRACKET_NOTE_CITE_RE = re.compile(r"\[\s*(N\d{1,4}(?:[\s,;/e&and]+N\d{1,4})*)\s*\]")
_CONTACT_TOKEN_RE = re.compile(rf"\b{re.escape(markers.CONTACT)}\b")

_NOTE_META_WORDS = frozenset(
    "eu contato dono arquivo archive owner contact mensagem mensagens message messages email emails conversa conversas "
    "conversaram conversou chat chats whatsapp telegram signal linkedin facebook instagram twitter icq disse contou "
    "falou falaram comentou escreveu enviou mandou perguntou respondeu mencionou lembrou combinou combinaram trocaram "
    "pediu ofereceu citou relatou explicou avisou confirmou agradeceu cumprimentos cumprimento combinacoes combinacao "
    "rapidas rapidos rapida rapido relevantes relevante fatos fato apenas somente periodo bloco linha resumindo resumo "
    "registro registrada registrado nenhuma nenhum sobre entre para como onde quando disso isso este esta esse essa "
    "mes meses ano anos dia dias semana semanas said told spoke talked wrote sent asked replied mentioned recalled "
    "discussed exchanged requested offered noted explained confirmed thanked greetings quick scheduling relationship "
    "facts period block only no month months year years week weeks day days transcrito audio".split()
)
_VERB_SUFFIXES = ("aram", "eram", "iram", "ando", "endo", "indo", "ou", "ei", "eu", "iu")
_has = story._has


@dataclass(frozen=True)
class ParsedNote:
    when_date: str; sort_day: str; end_day: str; win_start: str; win_end: str; exact_day: str | None; text: str  # noqa: E702


@dataclass(frozen=True)
class _BlockFilter:
    first_day: str; last_day: str; days: frozenset[str]; tokens: frozenset[str]  # noqa: E702


@dataclass(frozen=True)
class YearInputItem:
    sort_day: str; kind_order: int; actor_key: str; line: str; passage_keys: tuple[str, ...]; person_id: int | None = None  # noqa: E702


def ensure_schema(con: sqlite3.Connection) -> None:
    db.ddl(con, YEAR_SCHEMA)


def ensure_memoria_schema(mem: sqlite3.Connection) -> None:
    db.ddl(mem, MEMORIA_SCHEMA)


def min_messages_setting(override: int | None = None) -> int:
    return max(1, int(override) if override is not None else int(settings.get("sheets_min_messages")))


def budget_minutes_setting(override: int | None = None) -> int | None:
    return None if override is None else max(1, int(override))


def seconds_per_block(con) -> tuple[float, bool]:
    if _has(con, "meta") and (raw := db.get_meta(con, "sheet_block_seconds")) is not None:
        with contextlib.suppress(TypeError, ValueError):
            return max(0.01, float(raw)), True
    return float(SECONDS_PER_BLOCK), False


def eligible_people(con, *, min_messages: int | None = None) -> list[tuple[int, str]]:
    if not _has(con, "people"):
        return []
    min_msgs = min_messages_setting(min_messages)
    if all(_has(con, tbl) for tbl in ("people", "person_identities", "chat_threads", "chat_messages", "meta")):
        interactions.ensure(con)
    if not _has(con, "interaction_years"):
        return []
    has_close = _has(con, "closeness")
    close_join = " LEFT JOIN closeness c ON c.person_id = p.id" if has_close else ""
    close_rank = "MAX(COALESCE(c.today, 0.0), COALESCE(c.peak, 0.0) * 0.6)" if has_close else "0.0"
    rows = con.execute(
        f"SELECT p.id, p.uid FROM people p "
        f"JOIN (SELECT person_id, SUM(n_in + n_out) AS total_msgs FROM interaction_years GROUP BY person_id HAVING MAX(n_in + n_out) >= ?) iy "
        f"ON iy.person_id = p.id{close_join} WHERE {story._person_only_sql(con)} "
        f"ORDER BY {close_rank} DESC, iy.total_msgs DESC, p.id ASC",
        (min_msgs,),
    ).fetchall()
    return [(int(pid), str(uid)) for pid, uid in rows if uid]


def _person_lang(uid: str, out_lang: str, known_stories: dict, *, lang_forced: bool) -> str:
    p_lang = known_stories[uid][3] if (not lang_forced and uid in known_stories and story.has_safety_filters(known_stories[uid][3])) else out_lang
    return p_lang if p_lang in story_notes.READER_SYSTEM_BY_LANG else "en"


def _month_end(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"


def _shift_iso_day(iso_day: str, delta_days: int) -> str:
    try:
        return (date.fromisoformat(iso_day[:10]) + timedelta(days=delta_days)).isoformat()
    except ValueError:
        return iso_day[:10]


def _date_bounds(spec: str, blk: story_notes.Block) -> tuple[str, str, str | None] | None:
    if not (m := _SINGLE_DATE_RE.match(spec.strip())):
        return None
    yr, mo, dy = int(m.group(1)), (int(m.group(2)) if m.group(2) else None), (int(m.group(3)) if m.group(3) else None)
    if mo is not None and dy is not None:
        exact = f"{yr:04d}-{mo:02d}-{min(dy, calendar.monthrange(yr, mo)[1]):02d}"
        return exact, exact, exact
    if mo is not None:
        return f"{yr:04d}-{mo:02d}-01", _month_end(yr, mo), None
    y_start, y_end = f"{yr:04d}-01-01", f"{yr:04d}-12-31"
    b_start, b_end = (blk.first_day[:10] if blk.first_day else y_start), (blk.last_day[:10] if blk.last_day else y_end)
    start = max(y_start, b_start) if b_start <= y_end and b_end >= y_start else b_start
    end = min(y_end, b_end) if b_start <= y_end and b_end >= y_start else b_end
    return (b_start, b_end, None) if start > end else (start, end, None)


def parse_note_lines(notes_text: str, blk: story_notes.Block) -> list[ParsedNote]:
    out: list[ParsedNote] = []
    for raw in (notes_text or "").splitlines():
        line = " ".join(story_notes.split_refs(raw)[0].split()).strip()
        if not line or _SECTION_HEAD_RE.match(line) or not (m := _NOTE_LINE_RE.match(line)):
            continue
        raw_when, body = m.group(1).strip(), m.group(2).strip()
        if not body:
            continue
        parts = [p.strip() for p in _RANGE_SPLIT_RE.split(raw_when) if p.strip()]
        if len(parts) == 1:
            if (parsed := _date_bounds(parts[0], blk)) is None:
                continue
            sort_day, end_day, exact_day = parsed
            when_norm = exact_day if exact_day else (sort_day[:7] if len(parts[0].strip()) >= 7 else parts[0][:4])
            if exact_day:
                win_start, win_end = _shift_iso_day(f"{exact_day[:7]}-01", -1), _shift_iso_day(_month_end(int(exact_day[:4]), int(exact_day[5:7])), 1)
            else:
                win_start, win_end = _shift_iso_day(sort_day, -1), _shift_iso_day(end_day, 1)
        else:
            p1, p2 = _date_bounds(parts[0], blk), _date_bounds(parts[-1], blk)
            if p1 is None or p2 is None:
                continue
            sort_day, end_day, exact_day = min(p1[0], p2[0]), max(p1[1], p2[1]), None
            if blk.first_day and blk.last_day:
                if sort_day < blk.first_day[:10] <= end_day:
                    sort_day = blk.first_day[:10]
                if sort_day <= blk.last_day[:10] < end_day:
                    end_day = blk.last_day[:10]
            w1, w2 = (parts[0][:7] if len(parts[0]) >= 7 else parts[0][:4]), (parts[-1][:7] if len(parts[-1]) >= 7 else parts[-1][:4])
            when_norm = f"{w1}..{w2}" if w1 != w2 else w1
            win_start, win_end = _shift_iso_day(sort_day, -1), _shift_iso_day(end_day, 1)
        out.append(ParsedNote(when_norm, sort_day, end_day, win_start, win_end, exact_day, body))
    return out


def _note_stem(token: str) -> str:
    from . import memoria

    s = memoria.stem(token)
    for suf in _VERB_SUFFIXES:
        if token.endswith(suf) and len(token) - len(suf) >= 4:
            if len(cand := token[:-len(suf)]) < len(s):
                s = cand
            break
    return s


def _strip_passage_speakers(kind: str, title: str | None, body: str) -> str:
    cleaned = _SPEAKER_PREFIX_RE.sub("", body or "") if kind != "email" else (body or "")
    return f"{title}\n{cleaned}" if title else cleaned


def _prepare_block_filter(blk: story_notes.Block) -> _BlockFilter:
    from . import memoria

    days = frozenset(d for d, _ch in _BLOCK_STAMP_RE.findall(blk.text or ""))
    tokens = frozenset(re.findall(r"[a-z0-9]{3,}", memoria.flat(blk.text or "")))
    return _BlockFilter(blk.first_day[:10] if blk.first_day else "", blk.last_day[:10] if blk.last_day else "", days, tokens)


def _passage_in_block(p_info: dict, bf: _BlockFilter) -> bool:
    s_day, e_day = p_info["start_day"], p_info["end_day"]
    if (bf.first_day and e_day < _shift_iso_day(bf.first_day, -1)) or (bf.last_day and s_day > _shift_iso_day(bf.last_day, 1)):
        return False
    if bf.days and s_day not in bf.days and e_day not in bf.days and _shift_iso_day(s_day, -1) not in bf.days and _shift_iso_day(e_day, 1) not in bf.days:
        return False
    words = p_info["block_words"]
    return bool(words) and (sum(1 for w in words if w in bf.tokens) / len(words)) >= BLOCK_TOKEN_OVERLAP_MIN


def _note_content_terms(note_text: str, person_tokens: set[str], when_date: str) -> list[str]:
    from . import memoria

    skip = person_tokens | _NOTE_META_WORDS | memoria.STOPWORDS | set(memoria.MONTHS)
    date_nums = set(re.findall(r"\d+", when_date))
    seen: set[str] = set()
    out: list[str] = []
    for tok in re.findall(r"[a-z0-9]+", memoria.flat(note_text)):
        if tok in seen or tok in skip or (tok.isdigit() and (tok in date_nums or len(tok) < 2)) or (not tok.isdigit() and len(tok) < 3):
            continue
        seen.add(tok)
        out.append(tok)
    return out


def _ground_note(
    note: ParsedNote, candidates: list[dict], person_tokens: set[str], *, n_docs: int,
    doc_freq: Counter[str] | dict[str, int], stem_freq: Counter[str] | dict[str, int],
    note_vec: np.ndarray | None = None, vecs_by_pid: dict[int, np.ndarray] | None = None,
) -> tuple[list[str], float, bool]:
    in_window = [p for p in candidates if p["end_day"] >= note.win_start and p["start_day"] <= note.win_end]
    if not in_window:
        return [], 0.0, False
    terms = _note_content_terms(note.text, person_tokens, note.when_date)
    if not terms and note_vec is None:
        return [], 0.0, False
    _idf = lambda tok: math.log(1.0 + (n_docs + 1.0) / (doc_freq.get(tok, 0) + 1.0))  # noqa: E731
    _stem_idf = lambda st: math.log(1.0 + (n_docs + 1.0) / (stem_freq.get(st, 0) + 1.0))  # noqa: E731
    term_stems = [(w, _note_stem(w) if len(w) >= 5 and not w.isdigit() else w) for w in terms]
    total_note_idf = sum(_idf(w) for w in terms)
    scored: list[tuple[float, str, int]] = []
    best_raw, rare_doc_cap = 0.0, max(3, n_docs // 4)

    for p in in_window:
        p_tokens, p_stems = p["tokens"], p["stems"]
        exact_hits = [w for w, _ in term_stems if w in p_tokens]
        stem_hits = [(w, st) for w, st in term_stems if w not in p_tokens and len(st) >= 4 and st in p_stems]
        n_matched = len(exact_hits) + len(stem_hits)
        lex_idf = sum(_idf(w) for w in exact_hits) + sum(0.85 * _stem_idf(st) for _, st in stem_hits)
        coverage = (lex_idf / total_note_idf) if total_note_idf > 1e-9 else 0.0
        vec_sim = max(0.0, float(note_vec @ vecs_by_pid[p["id"]])) if (note_vec is not None and vecs_by_pid and p["id"] in vecs_by_pid) else 0.0
        day_bonus = 0.0
        if note.exact_day:
            if p["start_day"] <= note.exact_day <= p["end_day"]:
                day_bonus = 0.20
            elif _shift_iso_day(p["start_day"], -1) <= note.exact_day <= _shift_iso_day(p["end_day"], 1):
                day_bonus = 0.08
        raw_score = lex_idf + (3.0 * vec_sim if vec_sim > 0 else 0.0) + day_bonus
        best_raw = max(best_raw, raw_score)
        lex_ok = n_matched >= 2 and coverage >= MIN_IDF_COVERAGE
        if not lex_ok and n_matched == 1 and len(terms) <= 3 and coverage >= SINGLE_WORD_COVERAGE_MIN:
            tok = exact_hits[0] if exact_hits else stem_hits[0][0]
            df_val = doc_freq.get(tok, 0) if exact_hits else stem_freq.get(stem_hits[0][1], 0)
            lex_ok = len(tok) >= 5 and df_val <= rare_doc_cap
        if lex_ok or vec_sim >= VEC_ONLY_MIN or (n_matched >= 1 and vec_sim >= VEC_WITH_LEX_MIN):
            scored.append((raw_score, p["key"], p["ts"]))

    if not scored:
        return [], round(best_raw, 4), False
    scored.sort(key=lambda r: (-r[0], r[2], r[1]))
    top_score = scored[0][0]
    return [key for sc, key, _ts in scored if sc >= top_score * 0.55][:MAX_NOTE_PASSAGES], round(top_score, 4), True


def _short_hash(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:16]


def _compute_sheets_stamp(con: sqlite3.Connection, mem: sqlite3.Connection, space: str) -> tuple[str, bool]:
    notes_h = years_h = "0"
    if _has(con, "story_notes"):
        nh = hashlib.sha256()
        for r in con.execute("SELECT block_hash, model, lang, created_at, length(notes), substr(notes, 1, 80) FROM story_notes ORDER BY block_hash"):
            nh.update(("|".join(str(x) for x in r) + "\n").encode())
        notes_h = nh.hexdigest()[:16]
    if _has(con, "year_sheets"):
        yh = hashlib.sha256()
        for r in con.execute("SELECT year, lang, model, input_hash, created_at FROM year_sheets ORDER BY year, lang"):
            yh.update(("|".join(str(x) for x in r) + "\n").encode())
        years_h = yh.hexdigest()[:16]
    p_cnt, p_max = con.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM people").fetchone() if _has(con, "people") else (0, 0)
    a_cnt = con.execute("SELECT COUNT(*) FROM uid_alias").fetchone()[0] if _has(con, "uid_alias") else 0
    pi_cnt = con.execute("SELECT COUNT(*) FROM person_identities").fetchone()[0] if _has(con, "person_identities") else 0
    idx_at = mem.execute("SELECT value FROM meta WHERE key = 'indexed_at'").fetchone()
    m_cnt, m_max = mem.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM passages").fetchone()
    vec_v = mem.execute("SELECT value FROM meta WHERE key = 'vectors_version'").fetchone()
    has_v = bool(mem.execute("SELECT 1 FROM vectors WHERE space = ? LIMIT 1", (space,)).fetchone())
    prep_tag = 0 if story_notes.prepare_person is _ORIG_PREPARE_PERSON else id(story_notes.prepare_person)
    return (
        f"{GROUNDING_VERSION}|{notes_h}|{years_h}|{p_cnt}:{p_max}:{a_cnt}:{pi_cnt}|"
        f"{idx_at[0] if idx_at else ''}|{m_cnt}:{m_max}|{space}:{int(has_v)}:{vec_v[0] if vec_v else '0'}|{prep_tag}"
    ), has_v


def _project_year_sheets_to_memoria(con: sqlite3.Connection, mem: sqlite3.Connection) -> int:
    mem.execute("DELETE FROM sheet_years")
    if not _has(con, "year_sheets"):
        return 0
    parsed_years, wanted_keys = [], set()
    for yr, lg, sents_json in con.execute("SELECT year, lang, sentences FROM year_sheets ORDER BY year ASC, lang ASC"):
        with contextlib.suppress(ValueError):
            if items := [it for it in json.loads(sents_json or "[]") if isinstance(it, dict)]:
                parsed_years.append((int(yr), str(lg), items))
                wanted_keys.update(str(k) for it in items for k in (it.get("passage_keys") or ()) if k)
    if not wanted_keys:
        return 0
    live_keys, wanted_list = set(), sorted(wanted_keys)
    for s in range(0, len(wanted_list), 900):
        live_keys.update(k for (k,) in mem.execute("SELECT key FROM passages WHERE key IN (SELECT value FROM json_each(?))", (json.dumps(wanted_list[s : s + 900]),)))
    inserts = []
    for yr, lg, items in parsed_years:
        ord_n = 0
        for it in items:
            txt = str(it.get("text") or "").strip()
            pks = list(dict.fromkeys(str(k) for k in (it.get("passage_keys") or ()) if str(k) in live_keys))
            if txt and pks:
                ord_n += 1
                inserts.append((yr, lg, ord_n, txt, json.dumps(pks)))
    if inserts:
        mem.executemany("INSERT OR REPLACE INTO sheet_years(year, lang, ord, text, passage_keys) VALUES (?, ?, ?, ?, ?)", inserts)
    return len(inserts)


def _fill_vocab_freqs(mem: sqlite3.Connection, terms: list[str], n_docs: int, df_cache: dict[str, int], stem_df_cache: dict[str, int]) -> None:
    missing_t = [w for w in terms if w not in df_cache]
    for w in missing_t:
        df_cache[w] = 0
    for start in range(0, len(missing_t), 200):
        batch = missing_t[start : start + 200]
        for term, doc in mem.execute(f"SELECT term, doc FROM passages_vocab WHERE term IN ({','.join('?' * len(batch))})", batch):
            df_cache[str(term)] = int(doc)
    for w in terms:
        st = _note_stem(w) if len(w) >= 5 and not w.isdigit() else w
        if st not in stem_df_cache:
            if len(st) < 4 or st.isdigit():
                stem_df_cache[st] = df_cache.get(st, 0)
            else:
                row = mem.execute("SELECT COALESCE(SUM(doc), 0) FROM passages_vocab WHERE term >= ? AND term < ?", (st, st[:-1] + chr(ord(st[-1]) + 1))).fetchone()
                stem_df_cache[st] = min(n_docs, int(row[0] or 0))


def _load_person_passages(mem: sqlite3.Connection, uids: list[str]) -> list[dict]:
    from . import memoria

    p_ids = [int(pid) for (pid,) in mem.execute(f"SELECT DISTINCT passage_id FROM passage_people WHERE uid IN ({','.join('?' * len(uids))}) ORDER BY ts ASC, passage_id ASC", uids)]
    out: list[dict] = []
    for start in range(0, len(p_ids), 900):
        chunk = p_ids[start : start + 900]
        rows = {
            int(pid): r for pid, *r in mem.execute(
                f"SELECT id, key, kind, ts, ts_end, title, body FROM passages WHERE id IN ({','.join('?' * len(chunk))}) AND kind != 'group'", chunk
            )
        }
        for pid in chunk:
            if (row := rows.get(pid)) is None:
                continue
            key, kind, ts, ts_end, title, body = row
            all_words = re.findall(r"[a-z0-9]{3,}", memoria.flat(_strip_passage_speakers(kind, title, body)))
            tok_set = set(all_words)
            out.append({
                "id": pid, "key": key, "ts": ts,
                "start_day": datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d"),
                "end_day": datetime.fromtimestamp(ts_end, timezone.utc).strftime("%Y-%m-%d"),
                "block_words": [w for w in all_words if w not in ("audio", "transcrito")],
                "tokens": tok_set, "stems": {_note_stem(w) if len(w) >= 5 and not w.isdigit() else w for w in tok_set},
            })
    return out


def _sync_counts(mem: sqlite3.Connection) -> dict[str, int]:
    total_n, backed_n = mem.execute("SELECT COUNT(*), COALESCE(SUM(backed = 1), 0) FROM sheet_notes").fetchone()
    total_n, backed_n = int(total_n or 0), int(backed_n or 0)
    years_n = int(mem.execute("SELECT COUNT(*) FROM sheet_years").fetchone()[0] or 0)
    return {"notes": total_n, "backed": backed_n, "unbacked": total_n - backed_n, "year_sentences": years_n}


def sync_memoria(
    con: sqlite3.Connection, mem: sqlite3.Connection, *, embedder=None,
    space: str | None = None, today: str | None = None, use_gpu: bool = False,
) -> dict[str, int]:
    from . import memoria

    ensure_memoria_schema(mem)
    eff_space = space or memoria.active_space(mem)
    base_stamp, has_vecs = _compute_sheets_stamp(con, mem, eff_space)
    stored_row = mem.execute("SELECT value FROM meta WHERE key = 'sheets_stamp'").fetchone()
    stored_stamp = str(stored_row[0]) if stored_row else ""
    if (use_gpu and has_vecs and stored_stamp == f"{base_stamp}|gpu1") or (
        not (use_gpu and has_vecs) and stored_stamp in (f"{base_stamp}|gpu1", f"{base_stamp}|gpu0")
    ):
        return _sync_counts(mem)

    stored_notes: dict[str, tuple[str, str]] = {}
    model_langs: list[tuple[str, str]] = []
    if _has(con, "story_notes"):
        seen_ml: set[tuple[str, str]] = set()
        for bh, mdl, lg, ntxt in con.execute("SELECT block_hash, model, lang, notes FROM story_notes"):
            if ntxt:
                stored_notes[str(bh)] = (str(ntxt), _short_hash(ntxt))
            if (pair := (str(mdl), str(lg))) not in seen_ml:
                seen_ml.add(pair)
                model_langs.append(pair)

    has_year_rows = _has(con, "year_sheets") and bool(con.execute("SELECT 1 FROM year_sheets LIMIT 1").fetchone())
    if (not stored_notes or not _has(con, "people")) and not has_year_rows:
        mem.execute("BEGIN IMMEDIATE")
        try:
            for tbl in ("sheet_notes", "sheet_blocks", "sheet_person_state", "sheet_years"):
                mem.execute(f"DELETE FROM {tbl}")
            mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (f"{base_stamp}|gpu1",))
            mem.commit()
        except BaseException:
            if mem.in_transaction:
                mem.rollback()
            raise
        return {"notes": 0, "backed": 0, "unbacked": 0, "year_sentences": 0}

    with contextlib.suppress(SystemExit):
        if (pref_pair := (story.reader_model(), story.output_language()[0])) in model_langs:
            model_langs.remove(pref_pair)
            model_langs.insert(0, pref_pair)

    idx_at_r = mem.execute("SELECT value FROM meta WHERE key = 'indexed_at'").fetchone()
    m_cnt, m_max = mem.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM passages").fetchone()
    vec_v_r = mem.execute("SELECT value FROM meta WHERE key = 'vectors_version'").fetchone()
    mem_fp = f"{idx_at_r[0] if idx_at_r else ''}|{m_cnt}:{m_max}|{eff_space}:{int(has_vecs)}:{vec_v_r[0] if vec_v_r else '0'}"
    prev_mem_fp_r = mem.execute("SELECT value FROM meta WHERE key = 'sheets_mem_fp'").fetchone()
    mem_changed = (not prev_mem_fp_r) or (str(prev_mem_fp_r[0]) != mem_fp)

    prev_person_state = {str(u): (str(c), str(p), str(v), str(b)) for u, c, p, v, b in mem.execute("SELECT uid, con_fp, passages_fp, vec_fp, block_slots FROM sheet_person_state")}
    prev_blocks = {str(bh): (str(u), str(nh), str(pf), str(vs)) for bh, u, nh, pf, vs in mem.execute("SELECT block_hash, uid, notes_hash, passages_fp, vec_stamp FROM sheet_blocks")}

    raw_uid_pfp: dict[str, tuple[str, str]] = {}
    if mem_changed and m_cnt > 0:
        cur = mem.execute(
            "SELECT pp.uid, p.id, p.text_hash, CASE WHEN v.passage_id IS NOT NULL THEN 1 ELSE 0 END "
            "FROM passage_people pp JOIN passages p ON p.id = pp.passage_id "
            "LEFT JOIN vectors v ON v.space = ? AND v.passage_id = p.id AND v.text_hash = p.text_hash "
            "WHERE p.kind != 'group' ORDER BY pp.uid, p.id", (eff_space,),
        )
        for raw_u, grp in itertools.groupby(cur, key=lambda r: r[0]):
            ph, vh = hashlib.sha256(), hashlib.sha256()
            for _u, pid, th, hv in grp:
                ph.update(f"{pid}:{th}\n".encode())
                if hv:
                    vh.update(f"{pid}:{th}\n".encode())
            raw_uid_pfp[str(raw_u)] = (ph.hexdigest()[:16], vh.hexdigest()[:16])

    all_active_bhs: set[str] = set()
    live_uids: set[str] = set()
    person_state_upserts: list[tuple[str, str, str, str, str]] = []
    block_inserts: dict[str, tuple[tuple[str, str, str, str, str], list[tuple]]] = {}
    new_note_vecs: list[tuple[str, str, bytes]] = []
    any_vec_pending = embed_failed = False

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
            for pid, icnt, ichars, imax in con.execute("SELECT person_id, COUNT(*), COALESCE(SUM(chars), 0), COALESCE(MAX(ts), 0) FROM interactions WHERE kind != 'call' GROUP BY person_id"):
                inter_by_pid[int(pid)] = (int(icnt), int(ichars), int(imax))

        inter_filter = " AND EXISTS (SELECT 1 FROM interactions i WHERE i.person_id = p.id AND i.kind != 'call')" if has_inter_rows else ""
        people_rows = con.execute(f"SELECT p.id, p.uid, p.name FROM people p WHERE {story._person_only_sql(con)}{inter_filter} ORDER BY p.id").fetchall()
        today_iso = today or date.today().isoformat()
        open_yr, ml_key = today_iso[:4], ",".join(f"{m}:{l}" for m, l in model_langs)
        custom_prep = 0 if story_notes.prepare_person is _ORIG_PREPARE_PERSON else id(story_notes.prepare_person)
        has_any_cached_nvecs = has_vecs and bool(mem.execute("SELECT 1 FROM sheet_note_vectors WHERE space = ? LIMIT 1", (eff_space,)).fetchone())
        todo_people = []

        for person_id, raw_uid, name in people_rows:
            if not raw_uid:
                continue
            uid, pid = str(raw_uid), int(person_id)
            live_uids.add(uid)
            uids = [uid, *alias_by_live.get(uid, ())]
            prev_ps = prev_person_state.get(uid)
            if not mem_changed and prev_ps is not None:
                p_fp, v_fp = prev_ps[1], prev_ps[2]
            else:
                p_parts = [raw_uid_pfp.get(u, ("0", "0")) for u in uids]
                p_fp, v_fp = _short_hash(*(x[0] for x in p_parts)), _short_hash(*(x[1] for x in p_parts))
            con_fp = _short_hash(pid, name or "", uids, idents_by_pid.get(pid, ()), inter_by_pid.get(pid, ()) if has_inter_rows else p_fp, open_yr, ml_key, custom_prep)
            prep_cached = None
            if prev_ps is not None and prev_ps[0] == con_fp:
                block_slots = json.loads(prev_ps[3])
                if prev_ps[1] != p_fp or prev_ps[2] != v_fp:
                    person_state_upserts.append((uid, con_fp, p_fp, v_fp, prev_ps[3]))
            else:
                prep_cached = story_notes.prepare_person(con, pid, today=today_iso)
                block_slots = [[blk.digest(mdl, lg) for mdl, lg in model_langs] for blk in prep_cached.blocks]
                person_state_upserts.append((uid, con_fp, p_fp, v_fp, json.dumps(block_slots)))

            matched_slots: list[tuple[int, str]] = []
            seen_person_bh: set[str] = set()
            for slot_idx, slot_hashes in enumerate(block_slots):
                if (bh := next((h for h in slot_hashes if h in stored_notes), None)) is not None and bh not in seen_person_bh:
                    seen_person_bh.add(bh)
                    matched_slots.append((slot_idx, bh))
                    all_active_bhs.add(bh)
            if not matched_slots:
                continue

            want_vec_stamp = f"{eff_space}:{v_fp}" if has_vecs else ""
            dirty_slots: list[tuple[int, str]] = []
            for slot_idx, bh in matched_slots:
                sb = prev_blocks.get(bh)
                if sb is not None and sb[0] == uid and sb[1] == stored_notes[bh][1] and sb[2] == p_fp:
                    if not has_vecs or sb[3] == want_vec_stamp:
                        continue
                    if not use_gpu and ((sb[3] != "" and prev_ps is not None and prev_ps[2] == v_fp) or (sb[3] == "" and not has_any_cached_nvecs)):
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
            step_ctx = ollama.logged_step("memoria: vetores", con, lazy=True) if (use_gpu and has_vecs) else contextlib.nullcontext()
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
                            ch_ids = pp_ids[s_i : s_i + 900]
                            for passage_id, blob in mem.execute(
                                f"SELECT v.passage_id, v.vector FROM vectors v JOIN passages p ON p.id = v.passage_id AND p.text_hash = v.text_hash "
                                f"WHERE v.space = ? AND v.passage_id IN ({','.join('?' * len(ch_ids))})", (eff_space, *ch_ids),
                            ):
                                if len(arr := np.frombuffer(blob, dtype=np.float16)) == v_dim:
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
                        parsed_by_bh.append((bh, parsed_lines, [p for p in person_passages if _passage_in_block(p, bf)] if parsed_lines else []))
                        if has_vecs:
                            for pnote in parsed_lines:
                                if (nth := _short_hash(pnote.text)) not in cached_nvecs_mem:
                                    needed_ths[nth] = pnote.text

                    if has_vecs and needed_ths:
                        th_list = list(needed_ths)
                        for s_i in range(0, len(th_list), 900):
                            ch_th = th_list[s_i : s_i + 900]
                            for th_k, blob in mem.execute(f"SELECT text_hash, vector FROM sheet_note_vectors WHERE space = ? AND text_hash IN ({','.join('?' * len(ch_th))})", (eff_space, *ch_th)):
                                if len(arr := np.frombuffer(blob, dtype=np.float16)) == v_dim:
                                    cached_nvecs_mem[str(th_k)] = arr.astype(np.float32)
                        if missing_ths := [th_k for th_k in th_list if th_k not in cached_nvecs_mem]:
                            if use_gpu and not embed_failed:
                                ollama.mark_step_used()
                                try:
                                    for s_i in range(0, len(missing_ths), 64):
                                        batch_th = missing_ths[s_i : s_i + 64]
                                        vecs_arr = emb_fn([query_p + needed_ths[k] for k in batch_th], v_model, v_dim)
                                        if len(vecs_arr) != len(batch_th):
                                            raise ValueError("unexpected embedding batch length")
                                        for k, v_row in zip(batch_th, vecs_arr):
                                            v32 = np.asarray(v_row, dtype=np.float32)
                                            cached_nvecs_mem[k] = v32
                                            new_note_vecs.append((eff_space, k, v32.astype(np.float16).tobytes()))
                                except (Exception, SystemExit):
                                    embed_failed = any_vec_pending = True
                            else:
                                any_vec_pending = True

                    want_vec_stamp = f"{eff_space}:{v_fp}" if has_vecs else ""
                    for bh, parsed_lines, block_passages in parsed_by_bh:
                        block_rows: list[tuple] = []
                        all_ready, new_backed = True, 0
                        for pnote in parsed_lines:
                            if (terms := _note_content_terms(pnote.text, person_tokens, pnote.when_date)) and n_docs > 0:
                                _fill_vocab_freqs(mem, terms, n_docs, df_cache, stem_df_cache)
                            n_vec = cached_nvecs_mem.get(_short_hash(pnote.text)) if has_vecs else None
                            if has_vecs and n_vec is None:
                                all_ready = False
                            p_keys, score, is_backed = _ground_note(
                                pnote, block_passages, person_tokens, n_docs=max(1, n_docs),
                                doc_freq=df_cache, stem_freq=stem_df_cache,
                                note_vec=n_vec, vecs_by_pid=person_vecs if n_vec is not None else None,
                            )
                            backed_int = 1 if (is_backed and p_keys) else 0
                            new_backed += backed_int
                            block_rows.append((uid, pnote.when_date, pnote.sort_day, pnote.end_day, pnote.text, bh, json.dumps(p_keys if backed_int else []), score, backed_int))
                        if embed_failed and bh in prev_blocks:
                            old_backed = int(mem.execute("SELECT COUNT(*) FROM sheet_notes WHERE block_hash = ? AND backed = 1", (bh,)).fetchone()[0] or 0)
                            if new_backed < old_backed:
                                continue
                        if has_vecs and not all_ready:
                            any_vec_pending = True
                        block_inserts[bh] = ((bh, uid, stored_notes[bh][1], p_fp, want_vec_stamp if (has_vecs and all_ready) else ""), block_rows)
                    del person_passages, person_vecs

    stale_bhs = [bh for bh in prev_blocks if bh not in all_active_bhs]
    stale_uids = [u for u in prev_person_state if u not in live_uids]
    mem.execute("BEGIN IMMEDIATE")
    try:
        if new_note_vecs:
            mem.executemany("INSERT OR REPLACE INTO sheet_note_vectors(space, text_hash, vector) VALUES (?, ?, ?)", new_note_vecs)
        for bh in stale_bhs:
            mem.execute("DELETE FROM sheet_notes WHERE block_hash = ?", (bh,))
            mem.execute("DELETE FROM sheet_blocks WHERE block_hash = ?", (bh,))
        for bh, (sb_row, note_rows) in block_inserts.items():
            mem.execute("DELETE FROM sheet_notes WHERE block_hash = ?", (bh,))
            if note_rows:
                mem.executemany("INSERT INTO sheet_notes(uid, when_date, sort_day, end_day, text, block_hash, passage_keys, score, backed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", note_rows)
            mem.execute("INSERT OR REPLACE INTO sheet_blocks(block_hash, uid, notes_hash, passages_fp, vec_stamp) VALUES (?, ?, ?, ?, ?)", sb_row)
        for u in stale_uids:
            mem.execute("DELETE FROM sheet_person_state WHERE uid = ?", (u,))
        if person_state_upserts:
            mem.executemany("INSERT OR REPLACE INTO sheet_person_state(uid, con_fp, passages_fp, vec_fp, block_slots) VALUES (?, ?, ?, ?, ?)", person_state_upserts)
        _project_year_sheets_to_memoria(con, mem)
        mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_mem_fp', ?)", (mem_fp,))
        if not embed_failed:
            mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (base_stamp + ("|gpu0" if (has_vecs and any_vec_pending) else "|gpu1"),))
        mem.commit()
    except BaseException:
        if mem.in_transaction:
            mem.rollback()
        raise
    return _sync_counts(mem)


def year_input_hash(model: str, lang: str, year: int, items: list[YearInputItem]) -> str:
    canonical = json.dumps([[it.sort_day, it.kind_order, it.actor_key, it.line] for it in items], ensure_ascii=False)
    return hashlib.sha256(f"{YEAR_VERSION}|{model}|{lang}|{year}|{canonical}".encode()).hexdigest()[:24]


def _name_contact_in_note(note_text: str, person_name: str) -> str:
    return _CONTACT_TOKEN_RE.sub((person_name or "").strip() or markers.CONTACT, note_text)


def extract_verified_year_sentences(
    raw_text: str, code_to_keys: dict[str, list[str]], *, lang: str = "pt",
    allowed_dates_text: str = "", code_to_roles: dict[str, set[str]] | None = None,
    supported_roles: set[str] | None = None,
) -> list[dict]:
    if not raw_text or not raw_text.strip() or not code_to_keys:
        return []
    eff_lang, _ = story.output_language(lang)
    empty_doubt, keep_fact = story.EMPTY_DOUBT_BY_LANG[eff_lang], story.KEEP_FACT_BY_LANG.get(eff_lang, story.KEEP_FACT)
    fallback_supp = supported_roles if supported_roles is not None else set()
    cleaned = _POST_PUNCT_CITE_RE.sub(r" \2\1", re.sub(r"^\s*#+.*$", "", raw_text, flags=re.M).replace("**", ""))
    candidates = [
        " ".join(piece.split()).strip()
        for line in cleaned.splitlines()
        if (stripped := re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line.strip()))
        for piece in re.split(r"(?<=[.!?])\s+", stripped) if piece.strip()
    ]
    kept: list[dict] = []
    for cand in candidates:
        found_codes = list(dict.fromkeys(c for grp in _BRACKET_NOTE_CITE_RE.findall(cand) for c in _NOTE_CODE_RE.findall(grp)))
        if not (valid_codes := [c for c in found_codes if c in code_to_keys and code_to_keys[c]]):
            continue
        prose = re.sub(r"\s+([.,;:!?])", r"\1", re.sub(r"\s{2,}", " ", _BRACKET_NOTE_CITE_RE.sub("", cand))).strip(" ,;:-–—")
        if not prose:
            continue
        if prose[-1] not in ".!?":
            prose += "."
        if len(prose.split()) < 2 or (empty_doubt.search(prose) and not keep_fact.search(prose)):
            continue
        if allowed_dates_text and story.unbacked_dates(prose, allowed_dates_text):
            continue
        sent_supp = set().union(*(code_to_roles.get(c, set()) for c in valid_codes)) if code_to_roles is not None else fallback_supp
        if story.unsupported(prose, sent_supp, lang=eff_lang):
            continue
        if not (p_keys := list(dict.fromkeys(pk for c in valid_codes for pk in code_to_keys[c] if pk))):
            continue
        kept.append({"text": prose, "passage_keys": p_keys, **({"roles": sent_supp} if code_to_roles is not None else {})})
    return kept


def _collect_year_inputs(con: sqlite3.Connection, mem: sqlite3.Connection, *, lang: str = "pt") -> dict[int, list[YearInputItem]]:
    ensure_memoria_schema(mem)
    eff_lang, _ = story.output_language(lang)
    people_by_uid: dict[str, tuple[int, str]] = {}
    pid_to_uid: dict[int, str] = {}
    if _has(con, "people"):
        for pid, uid, name in con.execute(f"SELECT p.id, p.uid, p.name FROM people p WHERE {story._person_only_sql(con)}"):
            if uid:
                people_by_uid[str(uid)] = (int(pid), (name or "").strip() or str(uid))
                pid_to_uid[int(pid)] = str(uid)
    presence_by_year: dict[int, dict[str, tuple[int, int]]] = {}
    if _has(con, "interaction_years"):
        for pid, yr, days, n_in, n_out in con.execute("SELECT person_id, year, days, n_in, n_out FROM interaction_years WHERE (n_in + n_out) > 0"):
            if u := pid_to_uid.get(int(pid)):
                presence_by_year.setdefault(int(yr), {})[u] = (int(days), int(n_in + n_out))

    notes_by_year_uid: dict[int, dict[str, list[tuple[str, str, str, list[str]]]]] = {}
    for uid, when_date, sort_day, end_day, txt, pk_json in mem.execute("SELECT uid, when_date, sort_day, end_day, text, passage_keys FROM sheet_notes WHERE backed = 1 ORDER BY sort_day ASC, id ASC"):
        if uid in people_by_uid and (pks := [str(k) for k in json.loads(pk_json or "[]") if k]):
            y1 = int(sort_day[:4]) if sort_day[:4].isdigit() else 0
            y2 = int(end_day[:4]) if end_day[:4].isdigit() else y1
            if y1 >= 1970:
                for yr in range(y1, max(y1, min(y2, y1 + 5)) + 1):
                    notes_by_year_uid.setdefault(yr, {}).setdefault(str(uid), []).append((str(when_date), str(sort_day), str(txt), pks))

    groups_by_year: dict[int, dict[str, list[tuple[int, str, str, str, int, str]]]] = {}
    for key, ch, ts, title, n_msgs, body, src in mem.execute("SELECT key, channel, ts, title, n_messages, body, src FROM passages WHERE kind = 'group' ORDER BY ts ASC, part ASC"):
        day_s = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
        if (yr := int(day_s[:4])) >= 1970:
            groups_by_year.setdefault(yr, {}).setdefault(str(src or f"{ch}:{title or ''}"), []).append((int(ts), day_s, str(ch), str(title or ""), int(n_msgs or 1), f"{key}\x00{body}"))

    out: dict[int, list[YearInputItem]] = {}
    arch_langs = lexicon.langs("archive")
    for yr in sorted(set(notes_by_year_uid) | set(groups_by_year)):
        year_items: list[YearInputItem] = []
        by_uid, pres = notes_by_year_uid.get(yr, {}), presence_by_year.get(yr, {})
        for u in sorted(by_uid, key=lambda u: (-pres.get(u, (0, len(by_uid[u])))[0], -pres.get(u, (0, len(by_uid[u])))[1], u))[:YEAR_MAX_PEOPLE]:
            pid, pname = people_by_uid[u]
            u_notes = by_uid[u]
            if len(u_notes) > YEAR_MAX_NOTES_PER_PERSON:
                u_notes = [u_notes[int(i * len(u_notes) / YEAR_MAX_NOTES_PER_PERSON)] for i in range(YEAR_MAX_NOTES_PER_PERSON)]
            for when_d, s_day, n_txt, pks in u_notes:
                year_items.append(YearInputItem(max(f"{yr:04d}-01-01", min(f"{yr:04d}-12-31", s_day)), 0, u, f"{when_d} · {pname}: {_name_contact_in_note(n_txt, pname)}", tuple(pks), pid))

        ranked_groups = sorted(
            ((tot, g_id, safe) for g_id, entries in groups_by_year.get(yr, {}).items()
             if (tot := sum(e[4] for e in entries)) >= YEAR_MIN_GROUP_MESSAGES
             and (safe := [e for e in entries if not evidence.is_sensitive(f"{e[3]}\n{e[5].partition('\x00')[2]}", arch_langs)])),
            key=lambda r: (-r[0], r[1]),
        )
        for total_g_msgs, g_id, entries in ranked_groups[:YEAR_MAX_GROUPS]:
            picked = entries if len(entries) <= YEAR_SNIPPETS_PER_GROUP else [entries[i] for i in sorted({round(j * (len(entries) - 1) / (YEAR_SNIPPETS_PER_GROUP - 1)) for j in range(YEAR_SNIPPETS_PER_GROUP)})]
            for _ts_val, day_s, ch, g_title, _nm, key_and_body in picked:
                p_key, _, raw_body = key_and_body.partition("\x00")
                snippet = " / ".join(" ".join(ln.split()) for ln in raw_body.splitlines() if ln.strip())
                snippet = snippet[:259] + "…" if len(snippet) > 260 else snippet
                title_lbl = g_title or ("sem nome" if eff_lang == "pt" else "unnamed")
                line = f"{day_s} · em grupo '{title_lbl}' ({ch}, {total_g_msgs} mensagens no ano): {snippet}" if eff_lang == "pt" else f"{day_s} · in group '{title_lbl}' ({ch}, {total_g_msgs} messages in year): {snippet}"
                year_items.append(YearInputItem(day_s, 1, g_id, line, (p_key,), None))

        if year_items:
            year_items.sort(key=lambda it: (it.sort_day, it.kind_order, it.actor_key, it.line))
            out[yr] = year_items
    return out


def _split_year_parts(items: list[YearInputItem], *, part_chars: int = YEAR_PART_CHARS) -> list[list[YearInputItem]]:
    parts: list[list[YearInputItem]] = []
    cur: list[YearInputItem] = []
    size = 0
    for it in items:
        if cur and size + len(it.line) + 8 > part_chars:
            parts.append(cur)
            cur, size = [], 0
        cur.append(it)
        size += len(it.line) + 8
    if cur:
        parts.append(cur)
    return parts


def _summarize_numbered_entries(w_model: str, eff_lang: str, year: int, entries: list[tuple[str, tuple[str, ...] | list[str], set[str]]], *, prompt_template: str, ask_chat) -> list[dict]:
    notes_block = "\n".join(f"[N{idx}] {line}" for idx, (line, _pks, _roles) in enumerate(entries, 1))
    code_to_keys = {f"N{idx}": list(pks) for idx, (_line, pks, _roles) in enumerate(entries, 1)}
    code_to_roles = {f"N{idx}": set(roles) for idx, (_line, _pks, roles) in enumerate(entries, 1)}
    messages = [{"role": "system", "content": YEAR_SYSTEM_BY_LANG[eff_lang]}, {"role": "user", "content": prompt_template.format(year=year, notes=notes_block)}]
    raw = ask_chat(w_model, messages, num_predict=YEAR_PREDICT, num_ctx=story_notes.NOTE_CTX, temperature=0.1)
    return extract_verified_year_sentences(raw, code_to_keys, lang=eff_lang, allowed_dates_text=f"{year}\n{notes_block}", code_to_roles=code_to_roles)


def write_year_sheets(
    con: sqlite3.Connection, mem: sqlite3.Connection | None = None, *,
    model: str | None = None, lang: str | None = None, years: list[int] | None = None,
    pending_years: set[int] | None = None, min_ready_notes: int = YEAR_MIN_READY_NOTES,
    part_chars: int = YEAR_PART_CHARS, deadline: float | None = None, should_stop=None,
    chat=None, today: str | None = None, synced: bool = False,
) -> dict[str, int]:
    from . import memoria

    ensure_schema(con)
    w_model = story.writer_model(model)
    eff_lang, _ = story.output_language(lang)
    ask_chat, today_iso, own_mem = chat or topics.chat, today or date.today().isoformat(), mem is None
    mem = mem or memoria.connect()
    try:
        if not synced:
            memoria.index(con=con, mem=mem, quiet=True) if not mem.execute("SELECT 1 FROM passages LIMIT 1").fetchone() else sync_memoria(con, mem, today=today_iso)
        inputs_by_year = _collect_year_inputs(con, mem, lang=eff_lang)
        if years is not None:
            wanted = {int(y) for y in years}
            inputs_by_year = {y: its for y, its in inputs_by_year.items() if y in wanted}
        if pending_years:
            inputs_by_year = {y: its for y, its in inputs_by_year.items() if y not in pending_years or len(its) >= min_ready_notes}
        existing = {int(yr): (str(mdl), str(ih)) for yr, mdl, ih in con.execute("SELECT year, model, input_hash FROM year_sheets WHERE lang = ?", (eff_lang,))}
        roles_cache: dict[int, set[str]] = {}

        def _roles_for(it: YearInputItem) -> set[str]:
            if it.person_id is None:
                return set()
            if it.person_id not in roles_cache:
                roles_cache[it.person_id] = story.roles(con, it.person_id, lang=eff_lang)[2]
            return roles_cache[it.person_id]

        written = current = failed = empty_cut = 0
        stopped = False
        _halted = lambda: (should_stop is not None and should_stop()) or (deadline is not None and time.monotonic() >= deadline)  # noqa: E731
        with ollama.logged_step("fichas", con, lazy=True):
            for yr in sorted(inputs_by_year, reverse=True):
                if _halted():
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
                        raw_sents = _summarize_numbered_entries(w_model, eff_lang, yr, [(it.line, it.passage_keys, _roles_for(it)) for it in parts[0]], prompt_template=YEAR_PROMPT_BY_LANG[eff_lang], ask_chat=ask_chat)
                    else:
                        part_sents: list[dict] = []
                        for part in parts:
                            if _halted():
                                stopped = True
                                break
                            part_sents.extend(_summarize_numbered_entries(w_model, eff_lang, yr, [(it.line, it.passage_keys, _roles_for(it)) for it in part], prompt_template=YEAR_PART_PROMPT_BY_LANG[eff_lang], ask_chat=ask_chat))
                        if stopped:
                            break
                        merge_entries = [(f"{yr}: {s['text']}", s["passage_keys"], set(s.get("roles") or ())) for s in part_sents]
                        raw_sents = _summarize_numbered_entries(w_model, eff_lang, yr, merge_entries, prompt_template=YEAR_PROMPT_BY_LANG[eff_lang], ask_chat=ask_chat) if merge_entries else []
                except SystemExit:
                    raise
                except Exception:
                    failed += 1
                    continue
                sents = [{"text": s["text"], "passage_keys": s["passage_keys"]} for s in raw_sents]
                empty_cut += int(not sents)
                con.execute("INSERT OR REPLACE INTO year_sheets(year, lang, model, input_hash, text, sentences, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (yr, eff_lang, w_model, in_hash, " ".join(s["text"] for s in sents), json.dumps(sents, ensure_ascii=False), int(time.time())))
                con.commit()
                written += 1

        if written > 0:
            prev_row = mem.execute("SELECT value FROM meta WHERE key = 'sheets_stamp'").fetchone()
            gpu_tail = "|gpu0" if (prev_row and str(prev_row[0]).endswith("|gpu0")) else "|gpu1"
            stamp_before, _ = _compute_sheets_stamp(con, mem, memoria.active_space(mem))
            mem.execute("BEGIN IMMEDIATE")
            try:
                _project_year_sheets_to_memoria(con, mem)
                mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (stamp_before + gpu_tail,))
                mem.commit()
            except BaseException:
                if mem.in_transaction:
                    mem.rollback()
                raise
        return {"written": written, "current": current, "failed": failed, "empty_cut": empty_cut, "stopped": int(stopped)}
    finally:
        if own_mem:
            mem.close()


def is_wide_or_relationship(question: str, plan: dict) -> bool:
    from . import memoria

    period = plan.get("period")
    if period and (int(period["end"]) - int(period["start"])) >= WIDE_PERIOD_DAYS * 86400:
        return True
    q_flat = " ".join(re.findall(r"[a-z0-9']+", memoria.flat(question)))
    return bool(_WIDE_EVOLUTION_RE.search(q_flat) or (plan.get("match") and (_RELATIONSHIP_RE.search(q_flat) or not plan.get("terms"))))


def _filter_passage_keys_for_plan(mem: sqlite3.Connection, keys: list[str], filt: dict, cache: dict[str, tuple[int, int, str, str] | None]) -> list[tuple[str, int]]:
    unknown = [k for k in keys if k not in cache]
    for start in range(0, len(unknown), 500):
        batch = unknown[start : start + 500]
        found = {k: (int(pid), int(ts), str(ch), str(kind)) for pid, k, ts, ch, kind in mem.execute(f"SELECT id, key, ts, channel, kind FROM passages WHERE key IN ({','.join('?' * len(batch))})", batch)}
        for k in batch:
            cache[k] = found.get(k)
    want_ch, groups_mode = filt.get("channel"), filt.get("groups")
    return [
        (k, info[0]) for k in keys if (info := cache.get(k)) is not None
        and not (want_ch and info[2] != want_ch) and not (groups_mode is False and info[3] == "group") and not (groups_mode == "only" and info[3] != "group")
    ]


def _even_chronological_sample(items: list[dict], limit: int) -> list[dict]:
    if len(items) <= limit or limit <= 0:
        return list(items[: max(0, limit)])
    if limit <= 2:
        return [items[-1]] if limit == 1 else [items[0], items[-1]]
    middle, slots = items[1:-1], limit - 2
    picked, width, used_idx = [items[0]], len(middle) / slots, set()
    for b in range(slots):
        lo, hi = int(b * width), max(int(b * width) + 1, int((b + 1) * width))
        if window := [(middle[idx].get("score", 0.0), idx) for idx in range(lo, min(hi, len(middle))) if idx not in used_idx]:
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
    return sum(1 for term in terms if term in toks or (len(st := (_note_stem(term) if len(term) >= 5 and not term.isdigit() else term)) >= 4 and st in stems))


def _select_person_notes(
    memoria_obj, search_terms: list[str], filt: dict, *, named: list[str] | None = None,
    panorama: bool = False, exclude_ids: set[int] = frozenset(), limit: int = 80, ord_start: int = 0,
    pk_cache: dict[str, tuple[int, int, str, str] | None] | None = None,
    people_names: dict[str, str] | None = None, fallback_name: str = "",
) -> list[dict]:
    from . import memoria

    mem = memoria_obj.mem
    if filt.get("groups") == "only" or not _has(mem, "sheet_notes"):
        return []
    pk_cache = {} if pk_cache is None else pk_cache
    if people_names is None:
        people_names = {str(u): (nm or "").strip() or str(u) for u, nm in memoria_obj.con.execute("SELECT uid, name FROM people WHERE uid IS NOT NULL")} if _has(memoria_obj.con, "people") else {}
    named_tokens, pinned_uids = list(named or ()), (set(memoria_obj.uids_for(filt["uid"])) if filt.get("uid") else set())
    n_where, n_args = ["sn.backed = 1"], []
    if pinned_uids and not named_tokens:
        n_where.append(f"sn.uid IN ({','.join('?' * len(pinned_uids))})")
        n_args.extend(sorted(pinned_uids))
    if filt.get("start") is not None:
        n_where.append("sn.end_day >= ?")
        n_args.append(datetime.fromtimestamp(filt["start"], timezone.utc).strftime("%Y-%m-%d"))
    if filt.get("end") is not None:
        n_where.append("sn.sort_day <= ?")
        n_args.append(datetime.fromtimestamp(max(0, filt["end"] - 1), timezone.utc).strftime("%Y-%m-%d"))

    rows, seen_row_ids = [], set(exclude_ids)
    _add_rows = lambda fetched: [rows.append(r) or seen_row_ids.add(int(r[0])) for r in fetched if int(r[0]) not in seen_row_ids]  # noqa: E731
    if search_terms and _has(mem, "sheet_notes_fts") and (fts_q := memoria.fts_match(search_terms)):
        with contextlib.suppress(sqlite3.OperationalError):
            _add_rows(mem.execute(f"SELECT sn.id, sn.uid, sn.when_date, sn.sort_day, sn.text, sn.passage_keys, sn.score FROM sheet_notes_fts JOIN sheet_notes sn ON sn.id = sheet_notes_fts.rowid WHERE sheet_notes_fts MATCH ? AND {' AND '.join(n_where)} ORDER BY bm25(sheet_notes_fts) ASC, sn.sort_day ASC LIMIT {int(limit)}", (fts_q, *n_args)).fetchall())
    if panorama and not rows:
        if pinned_uids and named_tokens:
            uid_where = [*n_where, f"sn.uid IN ({','.join('?' * len(pinned_uids))})"]
            _add_rows(mem.execute(f"SELECT sn.id, sn.uid, sn.when_date, sn.sort_day, sn.text, sn.passage_keys, sn.score FROM sheet_notes sn WHERE {' AND '.join(uid_where)} ORDER BY sn.sort_day ASC, sn.id ASC", (*n_args, *sorted(pinned_uids))).fetchall())
            if _has(mem, "sheet_notes_fts") and (name_q := memoria.fts_match(named_tokens)):
                with contextlib.suppress(sqlite3.OperationalError):
                    _add_rows(mem.execute(f"SELECT sn.id, sn.uid, sn.when_date, sn.sort_day, sn.text, sn.passage_keys, sn.score FROM sheet_notes_fts JOIN sheet_notes sn ON sn.id = sheet_notes_fts.rowid WHERE sheet_notes_fts MATCH ? AND {' AND '.join(n_where)} ORDER BY sn.sort_day ASC, sn.id ASC LIMIT 40", (name_q, *n_args)).fetchall())
        else:
            _add_rows(mem.execute(f"SELECT sn.id, sn.uid, sn.when_date, sn.sort_day, sn.text, sn.passage_keys, sn.score FROM sheet_notes sn WHERE {' AND '.join(n_where)} ORDER BY sn.sort_day ASC, sn.id ASC", n_args).fetchall())

    out, ord_n = [], ord_start
    for rank_idx, (nid, u, when_d, s_day, txt, pk_json, sc) in enumerate(rows):
        if not (valid_pairs := _filter_passage_keys_for_plan(mem, json.loads(pk_json or "[]"), filt, pk_cache)):
            continue
        pname = people_names.get(str(u)) or fallback_name or str(u)
        named_txt = _name_contact_in_note(str(txt), pname)
        ord_n += 1
        t_hits = _match_terms_score(named_txt, search_terms) if search_terms else 0
        person_boost = 1.5 if (named_tokens and (str(u) in pinned_uids or _match_terms_score(f"{pname} {named_txt}", named_tokens) > 0)) else 0.0
        out.append({"id": int(nid), "kind": "note", "sort_day": str(s_day), "ord": ord_n,
                    "score": float(t_hits) * 3.0 + person_boost + float(sc or 0.0) - rank_idx * 0.001,
                    "line": f"{when_d} · {pname}: {named_txt}", "passage_keys": [k for k, _ in valid_pairs], "passage_ids": [pid for _, pid in valid_pairs]})
    return out


def open_context(memoria_obj, question: str, plan: dict, lang: str = "pt") -> tuple[bool, dict[str, dict], list[int]]:
    mem = memoria_obj.mem
    has_notes = _has(mem, "sheet_notes") and bool(mem.execute("SELECT 1 FROM sheet_notes WHERE backed = 1 LIMIT 1").fetchone())
    has_years = _has(mem, "sheet_years") and bool(mem.execute("SELECT 1 FROM sheet_years LIMIT 1").fetchone())
    if not has_notes and not has_years:
        return False, {}, []

    wide = is_wide_or_relationship(question, plan)
    filt, match, named = plan["filt"], plan.get("match"), list(plan.get("named") or ())
    terms = list(plan.get("terms") or ())
    framing = lexicon.words("question.framing", lexicon.LANGS)
    topic_terms = [w for w in terms if w not in framing]
    has_subject = bool(topic_terms)
    if not wide and not terms:
        return False, {}, []

    start_day = datetime.fromtimestamp(filt["start"], timezone.utc).strftime("%Y-%m-%d") if filt.get("start") is not None else None
    end_day = datetime.fromtimestamp(max(0, filt["end"] - 1), timezone.utc).strftime("%Y-%m-%d") if filt.get("end") is not None else None
    people_names = {str(u): (nm or "").strip() or str(u) for u, nm in memoria_obj.con.execute("SELECT uid, name FROM people WHERE uid IS NOT NULL")} if _has(memoria_obj.con, "people") else {}
    pk_cache: dict[str, tuple[int, int, str, str] | None] = {}
    selected: list[dict] = []
    ord_counter, strict_uid = 0, bool(filt.get("uid") and not named)
    search_t = topic_terms if wide else (topic_terms or terms)

    if has_years and not strict_uid and not (match and not has_subject) and filt.get("groups") != "only":
        y_where, y_args = [], []
        if start_day:
            y_where.append("year >= ?")
            y_args.append(int(start_day[:4]))
        if end_day:
            y_where.append("year <= ?")
            y_args.append(int(end_day[:4]))
        raw_y = mem.execute("SELECT year, lang, ord, text, passage_keys FROM sheet_years" + (f" WHERE {' AND '.join(y_where)}" if y_where else "") + " ORDER BY year ASC, ord ASC", y_args).fetchall()
        langs_by_yr: dict[int, str] = {}
        for yr, lg, *_ in raw_y:
            if yr not in langs_by_yr or lg == lang:
                langs_by_yr[yr] = lg
        year_candidates: list[dict] = []
        for yr, lg, o_num, txt, pk_json in raw_y:
            if langs_by_yr.get(yr) != lg or not (valid_pairs := _filter_passage_keys_for_plan(mem, json.loads(pk_json or "[]"), filt, pk_cache)):
                continue
            t_hits = _match_terms_score(txt, search_t) if search_t else 1
            if search_t and t_hits == 0:
                continue
            ord_counter += 1
            lbl = f"Resumo de {yr}" if lang == "pt" else f"{yr} summary"
            year_candidates.append({
                "kind": "year", "sort_day": f"{int(yr):04d}-00-{int(o_num):02d}", "ord": ord_counter,
                "score": float(t_hits) + 1.0, "line": f"{lbl}: {txt}",
                "passage_keys": [k for k, _ in valid_pairs], "passage_ids": [pid for _, pid in valid_pairs],
            })
        if wide and not has_subject:
            selected.extend(_even_chronological_sample(year_candidates, 10))
        elif year_candidates:
            year_candidates.sort(key=lambda it: (-it["score"], it["sort_day"]))
            selected.extend(year_candidates[:2])

    if has_notes:
        note_candidates = _select_person_notes(
            memoria_obj, search_t, filt, named=named, panorama=(wide and not has_subject),
            ord_start=ord_counter, pk_cache=pk_cache, people_names=people_names, fallback_name=match["name"] if match else "",
        )
        if wide and not has_subject:
            note_candidates.sort(key=lambda it: (it["sort_day"], it["ord"]))
            selected.extend(_even_chronological_sample(note_candidates, max(4, WIDE_MAX_NOTES - len(selected))))
        else:
            note_candidates.sort(key=lambda it: (-it["score"], it["sort_day"]))
            selected.extend(note_candidates[: max(0, (WIDE_MAX_NOTES if wide else POINT_MAX_NOTES) - len(selected))])

    if not selected:
        return False, {}, []
    selected.sort(key=lambda it: (it["sort_day"], it["ord"]))
    selected = selected[: (WIDE_MAX_NOTES if wide else POINT_MAX_NOTES)]

    notes_shown, supporting_pids, seen_pids = {}, [], set()
    for idx, item in enumerate(selected, 1):
        notes_shown[f"N{idx}"] = item
        if (pid := item["passage_ids"][0]) not in seen_pids:
            seen_pids.add(pid)
            supporting_pids.append(pid)
    return wide, notes_shown, (supporting_pids[:2] if (wide and has_subject) else supporting_pids)


def blend_wide_passages(sheet_pids: list[int], search_pids: list[int], *, k: int = 8) -> list[int]:
    if not sheet_pids:
        return list(search_pids)
    if len(sheet_pids) <= max(2, k // 2):
        sampled = list(sheet_pids)
    else:
        slots = max(2, k - min(len(search_pids), k // 2))
        sampled = [sheet_pids[i] for i in sorted({round(j * (len(sheet_pids) - 1) / max(1, slots - 1)) for j in range(slots)})]
    keep_search = max(2, k - len(sampled)) if len(sampled) < k // 2 else max(2, k // 2)
    return list(dict.fromkeys([*search_pids[:keep_search], *sampled, *search_pids, *sheet_pids]))


def extend_notes_for_search(
    memoria_obj, q_terms: list[str], filt: dict, lang: str, notes_shown: dict[str, dict],
    *, notes_first: bool = False, named: list[str] | None = None,
) -> None:
    max_total = WIDE_MAX_NOTES if notes_first else (POINT_MAX_NOTES + 2)
    if not q_terms or len(notes_shown) >= max_total:
        return
    have_ids = {int(it["id"]) for it in notes_shown.values() if it.get("id") is not None}
    for item in _select_person_notes(memoria_obj, q_terms, filt, named=named, exclude_ids=have_ids, limit=6, ord_start=len(notes_shown))[: min(2, max_total - len(notes_shown))]:
        notes_shown[f"N{len(notes_shown) + 1}"] = item


def format_notes_section(notes_shown: dict[str, dict], shown_passages: dict[str, dict], *, notes_first: bool = False) -> str:
    p_by_key = {p["key"]: ph for ph, p in shown_passages.items()}
    lines = []
    for nh, item in sorted(notes_shown.items(), key=lambda kv: (kv[1]["sort_day"], kv[1]["ord"])):
        linked_p = [p_by_key[pk] for pk in item["passage_keys"] if pk in p_by_key]
        lines.append(f"- [{f'{nh} -> ' + ', '.join(linked_p) if linked_p else nh}] {item['line']}")
    heading = "NOTAS DO PERÍODO (do mais antigo ao mais recente):" if notes_first else "NOTAS RELACIONADAS (do mais antigo ao mais recente):"
    return heading + "\n" + "\n".join(lines)


def resolve_open_citations(
    memoria_obj, reply: dict, shown_passages: dict[str, dict], notes_shown: dict[str, dict],
) -> tuple[str | None, list[dict], bool]:
    from . import memoria

    handles: list[str] = []
    for entry in (reply.get("citacoes") if isinstance(reply.get("citacoes"), list) else []):
        for tok in re.split(r"[\s,;]+", str(entry).strip().strip("[]()")):
            if tok and tok not in handles:
                handles.append(tok)

    shown_by_key = {p["key"]: p for p in shown_passages.values()}
    cited_passages: list[dict] = []
    num_by_pid: dict[int, int] = {}
    handle_to_nums: dict[str, list[int]] = {}

    def _fetch(p_key: str) -> dict | None:
        if p_key not in shown_by_key and (loaded := memoria.read_passage(memoria_obj, p_key)) is not None:
            shown_by_key[p_key] = loaded
        return shown_by_key.get(p_key)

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
                if (p := _fetch(pk)) is not None:
                    if p["id"] not in num_by_pid:
                        cited_passages.append(p)
                        num_by_pid[p["id"]] = len(cited_passages)
                    if (n_val := num_by_pid[p["id"]]) not in nums:
                        nums.append(n_val)
            if nums:
                handle_to_nums[h] = nums

    if not cited_passages:
        return None, [], False
    if not (raw_answer := str(reply.get("resposta") or "").strip()):
        return None, cited_passages, True

    for ph, p in shown_passages.items():
        if p["id"] in num_by_pid:
            handle_to_nums.setdefault(ph, [num_by_pid[p["id"]]])
    for nh, item in notes_shown.items():
        if nh not in handle_to_nums and (mapped := [num_by_pid[shown_by_key[pk]["id"]] for pk in item["passage_keys"] if pk in shown_by_key and shown_by_key[pk]["id"] in num_by_pid]):
            handle_to_nums[nh] = list(dict.fromkeys(mapped))

    expanded = _MULTI_CITE_GROUP_RE.sub(lambda m: "".join(f"[{c.strip()}]" for c in re.split(r"[,;/]", m.group(1)) if c.strip()), raw_answer)
    sub = lambda m: "".join(f"[{n}]" for n in handle_to_nums.get(m.group(1), ()))  # noqa: E731
    cleaned = markers.PASSAGE_CODE.sub(sub, _BRACKET_HANDLE_RE.sub(sub, expanded))
    return re.sub(r"\s+([.,;:])", r"\1", re.sub(r"[ \t]{2,}", " ", _DUP_NUM_CITE_RE.sub(r"\1", cleaned))).strip(), cited_passages, True


def sheets_status(con, *, min_messages: int | None = None, reader: str | None = None, lang: str | None = None, today: str | None = None) -> dict[str, object]:
    r_model, (out_lang, _) = story.reader_model(reader), story.output_language(lang)
    today_iso, min_msgs = today or date.today().isoformat(), min_messages_setting(min_messages)
    people, known_stories = eligible_people(con, min_messages=min_msgs), story._stored_stories_by_live_uid(con)
    prepared_by_pid = {
        pid: list(dict.fromkeys(b.digest(r_model, _person_lang(uid, out_lang, known_stories, lang_forced=(lang is not None))) for b in story_notes.prepare_person(con, pid, today=today_iso).blocks))
        for pid, uid in people
    }
    unique_all = list(dict.fromkeys(h for hs in prepared_by_pid.values() for h in hs))
    stored: set[str] = set()
    if _has(con, "story_notes") and unique_all:
        for s in range(0, len(unique_all), 900):
            stored.update(r[0] for r in con.execute("SELECT block_hash FROM story_notes WHERE block_hash IN (SELECT value FROM json_each(?))", (json.dumps(unique_all[s : s + 900]),)))
    people_ready = sum(1 for pid, _ in people if all(h in stored for h in prepared_by_pid[pid]))
    total_blocks, cached_blocks = len(unique_all), sum(1 for h in unique_all if h in stored)
    years_written = int(con.execute("SELECT COUNT(*) FROM year_sheets WHERE lang = ? AND text != ''", (out_lang,)).fetchone()[0]) if _has(con, "year_sheets") else 0
    missing_blocks = total_blocks - cached_blocks
    rate, measured = seconds_per_block(con)
    return {"min_messages": min_msgs, "people": len(people), "people_ready": people_ready, "people_pending": len(people) - people_ready,
            "blocks": total_blocks, "cached_blocks": cached_blocks, "missing_blocks": missing_blocks, "years_written": years_written,
            "seconds_per_block": rate, "rate_measured": measured, "estimated_seconds": missing_blocks * rate, "reader_model": r_model}


def print_status(con=None, *, min_messages: int | None = None, reader: str | None = None, lang: str | None = None, today: str | None = None) -> dict[str, object]:
    own, con = con is None, con or db.connect()
    try:
        st = sheets_status(con, min_messages=min_messages, reader=reader, lang=lang, today=today)
    finally:
        if own:
            con.close()
    rate_str, mins_str = i18n.fmt_num(float(st["seconds_per_block"]), 1), i18n.fmt_num(float(st["estimated_seconds"]) / 60.0, 1)
    est_text = t("tudo em dia") if int(st["missing_blocks"]) == 0 else (t("~{mins} min pelo ritmo medido ({rate}s/bloco)", mins=mins_str, rate=rate_str) if st["rate_measured"] else t("~{mins} min pela estimativa inicial ({rate}s/bloco)", mins=mins_str, rate=rate_str))
    print(t("Fichas ({min_msgs}+ mensagens num ano): {people} pessoas ({ready} em dia, {pending} pendentes) · {cached}/{total} blocos lidos, {missing} faltando ({estimate}) · {years} anos resumidos · leitor {model}.",
            min_msgs=i18n.fmt_num(int(st["min_messages"])), people=i18n.fmt_num(int(st["people"])), ready=i18n.fmt_num(int(st["people_ready"])),
            pending=i18n.fmt_num(int(st["people_pending"])), cached=i18n.fmt_num(int(st["cached_blocks"])), total=i18n.fmt_num(int(st["blocks"])),
            missing=i18n.fmt_num(int(st["missing_blocks"])), estimate=est_text, years=i18n.fmt_num(int(st["years_written"])), model=st["reader_model"]))
    return st


def read_sheets(
    con=None, *, limit: int | None = None, minutes: float | None = None,
    min_messages: int | None = None, reader: str | None = None, model: str | None = None,
    lang: str | None = None, today: str | None = None, chat=None, year_chat=None,
    write_years: bool = True, mem: sqlite3.Connection | None = None, should_stop=None, quiet: bool = False,
) -> dict[str, object]:
    started = time.monotonic()
    budget_s = (max(0.001, float(minutes)) * 60.0) if minutes is not None else None
    deadline = (started + budget_s) if budget_s is not None else None
    own = con is None
    con = con or db.connect()
    try:
        story_notes.ensure_schema(con)
        ensure_schema(con)
        r_model, w_model = story.reader_model(reader), story.writer_model(model)
        out_lang, fallback_from = story.output_language(lang)
        if fallback_from and not quiet:
            print(i18n.render(story.fallback_notice(fallback_from, out_lang)), flush=True)
        today_iso, min_msgs = today or date.today().isoformat(), min_messages_setting(min_messages)
        limit = 0 if (limit is not None and limit < 0) else limit
        people, known_stories = eligible_people(con, min_messages=min_msgs), story._stored_stories_by_live_uid(con)
        if not quiet:
            print(tn(len(people), "Fichas: {n} pessoa elegível ({min_msgs}+ mensagens num ano), leitor {model}.",
                     "Fichas: {n} pessoas elegíveis ({min_msgs}+ mensagens num ano), leitor {model}.",
                     min_msgs=i18n.fmt_num(min_msgs), model=r_model), flush=True)

        block_deadline = (started + budget_s * (1.0 - YEAR_BUDGET_SHARE)) if (budget_s is not None and write_years) else deadline
        blocks_done = failed = 0
        spent_blocks, stopped_early, completed_pids = 0.0, False, set()
        _should_halt = lambda: should_stop is not None and bool(should_stop())  # noqa: E731
        _block_expired = lambda: _should_halt() or (block_deadline is not None and time.monotonic() >= block_deadline)  # noqa: E731
        _total_expired = lambda: _should_halt() or (deadline is not None and time.monotonic() >= deadline)  # noqa: E731

        def _record_block(elapsed: float) -> None:
            nonlocal blocks_done, spent_blocks
            blocks_done += 1
            spent_blocks += elapsed
            if _has(con, "meta"):
                db.set_meta(con, "sheet_block_seconds", round(max(0.01, spent_blocks / blocks_done), 2))
                con.commit()

        with ollama.logged_step("fichas", con, lazy=True):
            for pid, uid in people:
                if _block_expired() or (limit is not None and blocks_done >= limit):
                    stopped_early = True
                    break
                eff_lang = _person_lang(uid, out_lang, known_stories, lang_forced=(lang is not None))
                prep = story_notes.prepare_person(con, pid, today=today_iso)
                if _block_expired():
                    stopped_early = True
                    break
                if not prep.blocks:
                    completed_pids.add(int(pid))
                    continue
                hashes = list(dict.fromkeys(b.digest(r_model, eff_lang) for b in prep.blocks))
                known_map = story_notes._stored_map(con, hashes)
                if (missing_here := len(hashes) - sum(1 for h in hashes if h in known_map)) == 0:
                    completed_pids.add(int(pid))
                    continue
                rem_limit = (limit - blocks_done) if limit is not None else None
                before_person = blocks_done
                ollama.mark_step_used()
                try:
                    story_notes.read_person_notes(
                        con, pid, model=r_model, lang=eff_lang, today=today_iso, chat=chat,
                        prepared=prep, condense=False, max_new_blocks=rem_limit,
                        deadline=block_deadline, should_stop=should_stop, on_block=_record_block,
                    )
                except SystemExit:
                    raise
                except Exception as exc:
                    failed += 1
                    if failed <= 3 and not quiet:
                        print("  " + t("falha ({error}); seguindo", error=type(exc).__name__), flush=True)
                    continue
                if (blocks_done - before_person) < missing_here:
                    stopped_early = True
                    break
                completed_pids.add(int(pid))

            if not stopped_early and limit is None and failed == 0 and not _total_expired():
                story_notes.prune_orphans(con, story_notes.active_hashes(con, today=today_iso))

            years_written = 0
            if write_years and not _total_expired():
                pending_pids = [int(pid) for pid, _ in people if int(pid) not in completed_pids]
                pending_years: set[int] = set()
                if pending_pids and _has(con, "interaction_years"):
                    for s_i in range(0, len(pending_pids), 900):
                        ch_pids = pending_pids[s_i : s_i + 900]
                        pending_years.update(int(yr) for (yr,) in con.execute(f"SELECT DISTINCT year FROM interaction_years WHERE person_id IN ({','.join('?' * len(ch_pids))}) AND (n_in + n_out) > 0", ch_pids))
                y_res = write_year_sheets(con, mem=mem, model=w_model, lang=out_lang, pending_years=pending_years or None, deadline=deadline, should_stop=should_stop, chat=year_chat or chat, today=today_iso)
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
                done=i18n.fmt_num(blocks_done), cached=i18n.fmt_num(int(st_after["cached_blocks"]) - blocks_done),
                missing=i18n.fmt_num(int(st_after["missing_blocks"])), years=i18n.fmt_num(years_written),
                failed=i18n.fmt_num(failed), mins=i18n.fmt_num(took / 60.0, 1),
            ), flush=True)
        return {
            "blocks_read": blocks_done, "cached_blocks": int(st_after["cached_blocks"]),
            "missing_blocks": int(st_after["missing_blocks"]), "years_written": years_written,
            "failed": failed, "stopped_early": stopped_early, "seconds": round(took, 2),
        }
    finally:
        if own:
            con.close()


def register(sub) -> list[str]:
    p = sub.add_parser("fichas", help=N_("lê notas datadas das conversas e fichas de cada ano para o Perguntar (retomável)"))
    p.add_argument("--limite", type=int, default=None, metavar="N", help=N_("no máximo N blocos novos nesta rodada"))
    p.add_argument("--minutos", type=int, default=None, metavar="N", help=N_("orçamento de tempo em minutos para esta rodada"))
    p.add_argument("--estado", action="store_true", help=N_("mostra só contagens e estimativa de tempo pelo ritmo medido, sem chamar modelo"))
    p.add_argument("--leitor", default=None, metavar="NOME", help=N_("modelo local leitor dos blocos (padrão: preferência story_reader_model)"))
    p.add_argument("--modelo", default=None, metavar="NOME", help=N_("modelo local para as fichas do ano (padrão: preferência story_writer_model)"))
    p.add_argument("--lang", default=None, metavar="IDIOMA", help=N_("língua das notas e fichas (padrão: a língua da interface)"))
    return ["fichas"]


def run(args) -> None:
    if getattr(args, "estado", False):
        print_status(reader=getattr(args, "leitor", None), lang=getattr(args, "lang", None))
    else:
        minutes = getattr(args, "minutos", None)
        read_sheets(
            limit=getattr(args, "limite", None), minutes=budget_minutes_setting(minutes) if minutes is not None else None,
            reader=getattr(args, "leitor", None), model=getattr(args, "modelo", None), lang=getattr(args, "lang", None),
        )
