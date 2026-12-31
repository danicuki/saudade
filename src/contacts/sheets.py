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
"""

from __future__ import annotations

import calendar
import contextlib
import json
import math
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import numpy as np

from . import db, i18n, interactions, kinds, ollama, settings, story, story_notes
from .i18n import N_, t, tn
from .identity import norm_name

SECONDS_PER_BLOCK = 18.0   # initial estimate per ~24k-char block before measurement on this computer
GROUNDING_VERSION = "1"
MAX_NOTE_PASSAGES = 3
BLOCK_TOKEN_OVERLAP_MIN = 0.60
MIN_IDF_COVERAGE = 0.25
SINGLE_WORD_COVERAGE_MIN = 0.45
VEC_WITH_LEX_MIN = 0.45
VEC_ONLY_MIN = 0.62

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
CREATE VIRTUAL TABLE IF NOT EXISTS sheet_notes_fts USING fts5(
    text, content='sheet_notes', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
"""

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


def active_hashes(
    con,
    *,
    model: str,
    out_lang: str = "pt",
    known_stories: dict | None = None,
    lang_forced: bool = False,
    min_messages: int | None = None,
    today: str | None = None,
) -> tuple[set[str], set[str]]:
    """All `story_notes` block hashes (and decade hashes if present) referenced by eligible
    sheet people -> `(hashes, langs_used)`. Computed with zero model calls."""
    people = eligible_people(con, min_messages=min_messages)
    if not people:
        return set(), set()
    known = known_stories if known_stories is not None else story._stored_stories_by_live_uid(con)
    langs_by_pid = {
        pid: _person_lang(uid, out_lang, known, lang_forced=lang_forced)
        for pid, uid in people
    }
    hashes = story_notes.active_hashes_for(
        con, [pid for pid, _ in people], model=model, langs_by_pid=langs_by_pid, today=today,
    )
    return hashes, set(langs_by_pid.values())


def _story_people_for_prune(con, *, story_limit: int | None = None) -> list[tuple[int, str]]:
    """All people whose `story_notes` a story pass wants to keep (top `story_people` + existing stories)."""
    if not _has(con, "people"):
        return []
    lim = story.default_limit(story_limit)
    person_where = _person_only_sql(con)
    known = story._stored_stories_by_live_uid(con)
    top = con.execute(
        f"SELECT c.person_id, p.uid FROM closeness c JOIN people p ON p.id = c.person_id"
        f" WHERE {person_where} ORDER BY MAX(c.today, c.peak * 0.6) DESC LIMIT ?",
        (lim,),
    ).fetchall() if _has(con, "closeness") else []
    seen = {u for _, u in top}
    more = [
        (pid, u) for pid, u in con.execute(f"SELECT p.id, p.uid FROM people p WHERE {person_where} ORDER BY p.id")
        if u in known and u not in seen
    ]
    return [(int(pid), str(u)) for pid, u in (*top, *more)]


# ------------------------------------------------------------------ Step 2: grounding notes in passages


def ensure_memoria_schema(mem: sqlite3.Connection) -> None:
    mem.executescript(MEMORIA_SCHEMA)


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
    # Year only: restrict to the source block's period (intersected with that year when inside it).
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
            # Candidate passages for a day or month are searched across that entire month (±1 day UTC slack).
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
    days: set[str] = set()
    for d, _ch in stamps:
        days.add(d)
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
        # Check whether any day in [s_day - 1 .. e_day + 1] (UTC midnight slack for chat sessions) is in `bf.days`.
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
        qualifies = lex_ok or vec_ok
        if qualifies:
            scored.append((raw_score, True, p["key"], p["ts"]))

    if not scored:
        return [], round(best_raw, 4), False

    scored.sort(key=lambda r: (-r[0], r[3], r[2]))
    top_score = scored[0][0]
    floor = top_score * 0.55
    chosen = [key for sc, _ok, key, _ts in scored if sc >= floor][:MAX_NOTE_PASSAGES]
    return chosen, round(top_score, 4), True


def _compute_sheets_stamp(con: sqlite3.Connection, mem: sqlite3.Connection, space: str) -> str:
    notes_part = "0:0"
    if _has(con, "story_notes"):
        cnt, mx = con.execute("SELECT COUNT(*), COALESCE(MAX(created_at), 0) FROM story_notes").fetchone()
        notes_part = f"{cnt}:{mx}"
    idx_at = mem.execute("SELECT value FROM meta WHERE key = 'indexed_at'").fetchone()
    vec_v = mem.execute("SELECT value FROM meta WHERE key = 'vectors_version'").fetchone()
    has_v = int(bool(mem.execute("SELECT 1 FROM vectors WHERE space = ? LIMIT 1", (space,)).fetchone()))
    p_cnt = con.execute("SELECT COUNT(*) FROM people").fetchone()[0] if _has(con, "people") else 0
    return f"{GROUNDING_VERSION}|{notes_part}|{p_cnt}|{idx_at[0] if idx_at else ''}|{space}:{has_v}:{vec_v[0] if vec_v else '0'}"


def sync_memoria(
    con: sqlite3.Connection,
    mem: sqlite3.Connection,
    *,
    embedder=None,
    space: str | None = None,
    today: str | None = None,
) -> dict[str, int]:
    """Rebuild `sheet_notes` (and `sheet_notes_fts`) in `memoria.db` from `story_notes` +
    `passages` (+ `vectors` when present). Model-free by default; uses `embedder` for note
    vectors only if `memoria.db` already holds vectors in `space` and `embedder` succeeds."""
    from . import memoria

    ensure_memoria_schema(mem)
    eff_space = space or memoria.active_space(mem)

    stored_notes: dict[str, str] = {}
    model_langs: list[tuple[str, str]] = []
    if _has(con, "story_notes"):
        rows = con.execute("SELECT block_hash, model, lang, notes FROM story_notes").fetchall()
        seen_ml: set[tuple[str, str]] = set()
        for bh, mdl, lg, ntxt in rows:
            if ntxt:
                stored_notes[bh] = ntxt
            if (mdl, lg) not in seen_ml:
                seen_ml.add((mdl, lg))
                model_langs.append((mdl, lg))

    if not stored_notes or not _has(con, "people"):
        has_existing = mem.execute("SELECT 1 FROM sheet_notes LIMIT 1").fetchone()
        if has_existing:
            mem.execute("BEGIN IMMEDIATE")
            mem.execute("DELETE FROM sheet_notes")
            mem.execute("INSERT INTO sheet_notes_fts(sheet_notes_fts) VALUES ('rebuild')")
            mem.commit()
        stamp = _compute_sheets_stamp(con, mem, eff_space)
        mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (stamp,))
        mem.commit()
        return {"notes": 0, "backed": 0, "unbacked": 0}

    # Prefer the configured reader model and active output language first when checking block digests.
    with contextlib.suppress(SystemExit):
        pref_model = story.reader_model()
        pref_lang, _ = story.output_language()
        if (pref_model, pref_lang) in model_langs:
            model_langs.remove((pref_model, pref_lang))
            model_langs.insert(0, (pref_model, pref_lang))

    # Build passage corpus & IDF tables from non-group passages in `memoria.db`.
    p_rows = mem.execute(
        "SELECT id, key, kind, ts, ts_end, title, body FROM passages WHERE kind != 'group'"
    ).fetchall()
    if not p_rows:
        mem.execute("BEGIN IMMEDIATE")
        mem.execute("DELETE FROM sheet_notes")
        mem.execute("INSERT INTO sheet_notes_fts(sheet_notes_fts) VALUES ('rebuild')")
        mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (_compute_sheets_stamp(con, mem, eff_space),))
        mem.commit()
        return {"notes": 0, "backed": 0, "unbacked": 0}

    doc_freq: Counter[str] = Counter()
    stem_freq: Counter[str] = Counter()
    passages_by_id: dict[int, dict] = {}
    for pid, key, kind, ts, ts_end, title, body in p_rows:
        raw_msg = _strip_passage_speakers(kind, title, body)
        flat_msg = memoria.flat(raw_msg)
        all_words = re.findall(r"[a-z0-9]{3,}", flat_msg)
        block_words = [w for w in all_words if w not in ("audio", "transcrito")]
        tok_set = set(all_words)
        st_set = {_note_stem(w) if len(w) >= 5 and not w.isdigit() else w for w in tok_set}
        for w in tok_set:
            doc_freq[w] += 1
        for st in st_set:
            stem_freq[st] += 1
        s_day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
        e_day = datetime.fromtimestamp(ts_end, timezone.utc).strftime("%Y-%m-%d")
        passages_by_id[pid] = {
            "id": pid,
            "key": key,
            "ts": ts,
            "start_day": s_day,
            "end_day": e_day,
            "block_words": block_words,
            "tokens": tok_set,
            "stems": st_set,
        }
    n_docs = len(passages_by_id)

    pp_by_uid: dict[str, list[int]] = {}
    for u, passage_id in mem.execute("SELECT uid, passage_id FROM passage_people ORDER BY ts ASC, passage_id ASC"):
        if passage_id in passages_by_id:
            pp_by_uid.setdefault(u, []).append(passage_id)

    alias_by_live: dict[str, list[str]] = {}
    if _has(con, "uid_alias"):
        for old_u, live_u in con.execute("SELECT old_uid, uid FROM uid_alias"):
            alias_by_live.setdefault(live_u, []).append(old_u)

    # Load passage vectors for `eff_space` if any exist.
    vecs_by_pid: dict[int, np.ndarray] = {}
    has_vecs = bool(mem.execute("SELECT 1 FROM vectors WHERE space = ? LIMIT 1", (eff_space,)).fetchone())
    if has_vecs:
        dim = memoria.parse_space(eff_space)[3]
        for passage_id, blob in mem.execute(
            "SELECT v.passage_id, v.vector FROM vectors v JOIN passages p ON p.id = v.passage_id"
            " AND p.text_hash = v.text_hash WHERE v.space = ? AND p.kind != 'group'",
            (eff_space,),
        ):
            arr = np.frombuffer(blob, dtype=np.float16)
            if len(arr) == dim:
                vecs_by_pid[int(passage_id)] = arr.astype(np.float32)

    # Candidate people who have one-to-one interactions (or all people in minimal synthetic DBs).
    person_where = _person_only_sql(con)
    if _has(con, "interactions"):
        people_rows = con.execute(
            f"SELECT p.id, p.uid, p.name FROM people p WHERE {person_where}"
            " AND EXISTS (SELECT 1 FROM interactions i WHERE i.person_id = p.id AND i.kind != 'call')"
            " ORDER BY p.id"
        ).fetchall()
    else:
        people_rows = con.execute(
            f"SELECT p.id, p.uid, p.name FROM people p WHERE {person_where} ORDER BY p.id"
        ).fetchall()

    today_iso = today or date.today().isoformat()
    pending_notes: list[tuple[str, set[str], str, ParsedNote, list[dict]]] = []

    for person_id, uid, name in people_rows:
        if not uid:
            continue
        uids = [uid, *alias_by_live.get(uid, ())]
        p_ids = list(dict.fromkeys(pid for u in uids for pid in pp_by_uid.get(u, ())))
        person_passages = [passages_by_id[pid] for pid in p_ids]
        prep = story_notes.prepare_person(con, int(person_id), today=today_iso)
        if not prep.blocks:
            continue
        # Match blocks against stored `story_notes` (picking the preferred `(model, lang)` per block).
        matched_blocks: list[tuple[story_notes.Block, str, str]] = []
        for blk in prep.blocks:
            for mdl, lg in model_langs:
                bh = blk.digest(mdl, lg)
                if bh in stored_notes:
                    matched_blocks.append((blk, bh, stored_notes[bh]))
                    break
        if not matched_blocks:
            continue

        person_tokens = set(norm_name(name or "").split())
        for blk, bh, notes_txt in matched_blocks:
            parsed_lines = parse_note_lines(notes_txt, blk)
            if not parsed_lines:
                continue
            bf = _prepare_block_filter(blk)
            block_passages = [p for p in person_passages if _passage_in_block(p, bf)]
            for pnote in parsed_lines:
                pending_notes.append((uid, person_tokens, bh, pnote, block_passages))

    # Optionally batch-embed note texts when `memoria.db` has vectors and an embedder is reachable.
    note_vecs: list[np.ndarray] | None = None
    if vecs_by_pid and pending_notes:
        emb_fn = embedder or memoria.ollama_embed
        v_model, _doc_p, query_p, v_dim = memoria.parse_space(eff_space)
        try:
            vecs_out: list[np.ndarray] = []
            batch_size = 64
            for start in range(0, len(pending_notes), batch_size):
                chunk_texts = [query_p + item[3].text for item in pending_notes[start : start + batch_size]]
                arr = emb_fn(chunk_texts, v_model, v_dim)
                vecs_out.extend(arr)
            if len(vecs_out) == len(pending_notes):
                note_vecs = vecs_out
        except (Exception, SystemExit):
            note_vecs = None

    rows_to_insert: list[tuple] = []
    backed_count = unbacked_count = 0
    for idx, (uid, person_tokens, bh, pnote, block_passages) in enumerate(pending_notes):
        n_vec = note_vecs[idx] if note_vecs is not None else None
        p_keys, score, is_backed = _ground_note(
            pnote,
            block_passages,
            person_tokens,
            n_docs=n_docs,
            doc_freq=doc_freq,
            stem_freq=stem_freq,
            note_vec=n_vec,
            vecs_by_pid=vecs_by_pid if note_vecs is not None else None,
        )
        if is_backed and p_keys:
            backed_count += 1
            backed_int = 1
        else:
            unbacked_count += 1
            backed_int = 0
            p_keys = []
        rows_to_insert.append((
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

    stamp = _compute_sheets_stamp(con, mem, eff_space)
    mem.execute("BEGIN IMMEDIATE")
    try:
        mem.execute("DELETE FROM sheet_notes")
        if rows_to_insert:
            mem.executemany(
                "INSERT INTO sheet_notes(uid, when_date, sort_day, end_day, text, block_hash, passage_keys, score, backed)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows_to_insert,
            )
        # Index ONLY backed notes (`backed = 1`) in FTS so unbacked notes never surface in keyword search.
        mem.execute("INSERT INTO sheet_notes_fts(sheet_notes_fts) VALUES ('delete-all')")
        mem.execute("INSERT INTO sheet_notes_fts(rowid, text) SELECT id, text FROM sheet_notes WHERE backed = 1")
        mem.execute("INSERT OR REPLACE INTO meta VALUES ('sheets_stamp', ?)", (stamp,))
        mem.commit()
    except BaseException:
        if mem.in_transaction:
            mem.rollback()
        raise

    return {
        "notes": len(rows_to_insert),
        "backed": backed_count,
        "unbacked": unbacked_count,
    }


def ensure_memoria(memoria_obj) -> None:
    """Ensure `memoria_obj.mem`'s `sheet_notes` reflect current `story_notes` and `vectors`."""
    ensure_memoria_schema(memoria_obj.mem)
    want = _compute_sheets_stamp(memoria_obj.con, memoria_obj.mem, memoria_obj.space)
    row = memoria_obj.mem.execute("SELECT value FROM meta WHERE key = 'sheets_stamp'").fetchone()
    if not row or row[0] != want:
        sync_memoria(
            memoria_obj.con,
            memoria_obj.mem,
            embedder=memoria_obj.embedder,
            space=memoria_obj.space,
        )


# ------------------------------------------------------------------ status & runner


def sheets_status(
    con,
    *,
    min_messages: int | None = None,
    reader: str | None = None,
    lang: str | None = None,
    today: str | None = None,
) -> dict[str, object]:
    """Count eligible people, total/cached/missing blocks, and estimated GPU time without calling any model."""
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
        b_hashes = [b.digest(r_model, eff_lang) for b in prep.blocks]
        prepared_by_pid[pid] = (b_hashes, eff_lang)
        all_hashes.extend(b_hashes)

    stored: set[str] = set()
    if has_notes_table and all_hashes:
        unique_h = list(dict.fromkeys(all_hashes))
        for start in range(0, len(unique_h), 900):
            chunk = unique_h[start : start + 900]
            stored.update(
                r[0] for r in con.execute(
                    "SELECT block_hash FROM story_notes WHERE block_hash IN (SELECT value FROM json_each(?))",
                    (json.dumps(chunk),),
                )
            )

    people_ready = people_pending = total_blocks = cached_blocks = 0
    for pid, _uid in people:
        b_hashes, _ = prepared_by_pid[pid]
        total_blocks += len(b_hashes)
        c = sum(1 for h in b_hashes if h in stored)
        cached_blocks += c
        if c == len(b_hashes):
            people_ready += 1
        else:
            people_pending += 1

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
        "{cached}/{total} blocos lidos, {missing} faltando ({estimate}) · leitor {model}.",
        min_msgs=i18n.fmt_num(int(st["min_messages"])),
        people=i18n.fmt_num(int(st["people"])),
        ready=i18n.fmt_num(int(st["people_ready"])),
        pending=i18n.fmt_num(int(st["people_pending"])),
        cached=i18n.fmt_num(int(st["cached_blocks"])),
        total=i18n.fmt_num(int(st["blocks"])),
        missing=i18n.fmt_num(int(st["missing_blocks"])),
        estimate=est_text,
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
    should_stop=None,
    quiet: bool = False,
) -> dict[str, object]:
    """Read missing correspondence blocks for eligible people (closest first), committing each
    block as it finishes so interrupted runs resume without repeating a single block."""
    own = con is None
    con = con or db.connect()
    try:
        story_notes.ensure_schema(con)
        r_model = story.reader_model(model if (reader is None and model is not None) else reader)
        out_lang, fallback_from = story.output_language(lang)
        if fallback_from and not quiet:
            print(i18n.render(story.fallback_notice(fallback_from, out_lang)), flush=True)
        today_iso = today or date.today().isoformat()
        min_msgs = min_messages_setting(min_messages)
        if limit is not None and limit < 0:
            limit = 0
        budget_s = (max(0.001, float(minutes)) * 60.0) if minutes is not None else None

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

        started = time.monotonic()
        deadline = (started + budget_s) if budget_s is not None else None
        blocks_done = blocks_cached = failed = 0
        spent_blocks = 0.0
        stopped_early = False
        active_langs: set[str] = set()

        def _record_block(elapsed: float) -> None:
            nonlocal blocks_done, spent_blocks
            blocks_done += 1
            spent_blocks += elapsed
            if _has(con, "meta"):
                db.set_meta(con, "sheet_block_seconds", round(max(0.01, spent_blocks / blocks_done), 2))
                con.commit()

        with ollama.logged_step("fichas", con, lazy=True):
            for pid, uid in people:
                if (
                    (should_stop is not None and should_stop())
                    or (limit is not None and blocks_done >= limit)
                    or (deadline is not None and time.monotonic() >= deadline)
                ):
                    stopped_early = True
                    break

                eff_lang = _person_lang(uid, out_lang, known_stories, lang_forced=(lang is not None))
                active_langs.add(eff_lang)
                prep = story_notes.prepare_person(con, pid, today=today_iso)
                if not prep.blocks:
                    continue
                hashes = [b.digest(r_model, eff_lang) for b in prep.blocks]
                known_map = story_notes._stored_map(con, hashes)
                already = sum(1 for h in hashes if h in known_map)
                blocks_cached += already
                missing_here = len(hashes) - already
                if missing_here == 0:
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
                        deadline=deadline,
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

        # Prune orphaned notes ONLY after a complete unfiltered pass with zero failures,
        # preserving BOTH sheet people's notes and story people's notes.
        if not stopped_early and limit is None and failed == 0:
            keep_hashes, sheet_langs = active_hashes(
                con,
                model=r_model,
                out_lang=out_lang,
                known_stories=known_stories,
                lang_forced=(lang is not None),
                min_messages=min_msgs,
                today=today_iso,
            )
            story_people = _story_people_for_prune(con)
            if story_people:
                story_langs_by_pid = {
                    spid: _person_lang(suid, out_lang, known_stories, lang_forced=(lang is not None))
                    for spid, suid in story_people
                }
                keep_hashes |= story_notes.active_hashes_for(
                    con, [spid for spid, _ in story_people],
                    model=r_model, langs_by_pid=story_langs_by_pid, today=today_iso,
                )
                active_langs |= set(story_langs_by_pid.values())
            active_langs |= sheet_langs
            if active_langs:
                story_notes.prune_orphans(con, keep_hashes, langs=active_langs)

        if _has(con, "meta") and (blocks_done > 0 or not stopped_early):
            db.set_meta(con, "sheets_built_at", int(time.time()))
            con.commit()

        if blocks_done > 0:
            from . import memoria

            if memoria.path().exists():
                with contextlib.suppress(sqlite3.Error):
                    mem = memoria.connect()
                    try:
                        sync_memoria(con, mem, today=today_iso)
                    finally:
                        mem.close()

        st_after = sheets_status(con, min_messages=min_msgs, reader=r_model, lang=lang, today=today_iso)
        took = time.monotonic() - started
        if not quiet:
            print(t(
                "Fichas prontas: {done} blocos lidos agora, {cached} já guardados, "
                "{missing} restantes, {failed} falhas ({mins} min).",
                done=i18n.fmt_num(blocks_done),
                cached=i18n.fmt_num(int(st_after["cached_blocks"]) - blocks_done),
                missing=i18n.fmt_num(int(st_after["missing_blocks"])),
                failed=i18n.fmt_num(failed),
                mins=i18n.fmt_num(took / 60.0, 1),
            ), flush=True)
        return {
            "blocks_read": blocks_done,
            "cached_blocks": int(st_after["cached_blocks"]),
            "missing_blocks": int(st_after["missing_blocks"]),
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
            reader=getattr(args, "leitor", None) or getattr(args, "modelo", None),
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
