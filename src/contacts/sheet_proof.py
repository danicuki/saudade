"""What a dated note rests on (`sheets`): its line read back, and the messages that prove it.

The reader numbers the lines each note came from (`(#12, #15)`). A note keeps its proof only when those lines
exist, fall on its dates and do not disagree on a "not"; the proof is the passage that holds the line. No model.
"""

from __future__ import annotations

import calendar
import functools
import itertools
import re
from dataclasses import dataclass

from . import lexicon, markers, story_notes

_YMD = r"(?:19|20)\d\d(?:-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?)?"
_UNTIL = r"(?:\.\.|–|—|,|/|\b(?:a|at[eé]|e|to|until|through|and|al|hasta|y|fino a)\b)"
# "- 2019-04: x", "2019-04 até 2019-06 – x", "[2019-04]: x", "1. 2019-04 (e-mail): x"; never "2019" out of "2019-04".
_NOTE_LINE_RE = re.compile(
    rf"^\s*(?:[-*•]\s*|\d{{1,2}}[.)]\s+)?\[?({_YMD}(?:\s*(?:{_UNTIL}|-)\s*{_YMD})?)(?![\d]|-\d)\]?(?:\s*\([^)]{{0,24}}\))?\s*(?::|[-–—])\s*(.+?)\s*$", re.I)
_SINGLE_DATE_RE = re.compile(r"^((?:19|20)\d\d)(?:-(0[1-9]|1[0-2])(?:-([0-2]\d|3[01]))?)?$")
_RANGE_SPLIT_RE = re.compile(rf"\s*{_UNTIL}\s*|\s+-\s+|(?<=\d)-(?=(?:19|20)\d\d)", re.I)
_BLOCK_LINE_RE = re.compile(
    r"^\[((?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01]))\s+([^\]]+)\]\s*"
    rf"(?:(?:{re.escape(markers.ME)}|{re.escape(markers.CONTACT)}):\s*)?(.*)$"
)
_SECTION_HEAD_RE = re.compile(r"^\[[^\]]+\]$")
_APOSTROPHES = re.compile(r"[\u2018\u2019\u02bc\u00b4`]")
# A day of chat joins its messages with " / "; "but" and "because" open another clause.
_CLAUSE_RE = re.compile(r"(?<=[.!?;…])\s+|\n+|\s+/\s+|,\s+|:\s+|\s+[–—-]\s+|\s+(?=(?:mas|por[eé]m|porque|pois|but|however|because|pero|sino|ma|per[oò]|perch[eé])\s)", re.I)
# "I can't believe I passed": the "not" says nothing about what happened.
_NOT_A_NOT_RE = re.compile(r"\bn[aã]o (?:acredito|creio) que\b|\bnem acredito(?: que)?\b|\bn[aã]o s[oó]\b|\b(?:can't|cannot|couldn't|can not) believe\b|\bnot only\b"
                           r"|\bno (?:puedo creer|me lo creo)(?: que)?\b|\bno s[oó]lo\b|\bnon (?:ci credo|posso credere)(?: che)?\b|\bnon solo\b|\bn[aã]o (?:v[eê]s?|via) a hora\b", re.I)
SHORT_MESSAGE_CLAUSES = 3
_SUBJECT_RE = re.compile(rf"^{re.escape(markers.SUBJECT)}[^)]*\)\s*")
SAID_CHARS = 80              # a long message is looked for piece by piece: a passage may hold only its end
MIN_SAID_CHARS = 12          # a shorter message ("ok", "bom dia") tells no passage from another
_VERB_SUFFIXES = ("aram", "eram", "iram", "amos", "emos", "imos", "ando", "endo", "indo", "ou", "ei", "eu", "iu")


@dataclass(frozen=True)
class ParsedNote:
    when_date: str; sort_day: str; end_day: str; text: str; refs: tuple[int, ...] = ()  # noqa: E702


def _month_end(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"


def _date_bounds(spec: str, blk: story_notes.Block) -> tuple[str, str, bool] | None:
    if not (m := _SINGLE_DATE_RE.match(spec.strip())):
        return None
    yr, mo, dy = int(m.group(1)), (int(m.group(2)) if m.group(2) else None), (int(m.group(3)) if m.group(3) else None)
    if mo is not None and dy is not None:
        exact = f"{yr:04d}-{mo:02d}-{min(dy, calendar.monthrange(yr, mo)[1]):02d}"
        return exact, exact, True
    if mo is not None:
        return f"{yr:04d}-{mo:02d}-01", _month_end(yr, mo), False
    y_start, y_end = f"{yr:04d}-01-01", f"{yr:04d}-12-31"
    b_start, b_end = (blk.first_day[:10] if blk.first_day else y_start), (blk.last_day[:10] if blk.last_day else y_end)
    start = max(y_start, b_start) if b_start <= y_end and b_end >= y_start else b_start
    end = min(y_end, b_end) if b_start <= y_end and b_end >= y_start else b_end
    return (b_start, b_end, False) if start > end else (start, end, False)


def parse_note_lines(notes_text: str, blk: story_notes.Block) -> list[ParsedNote]:
    out: list[ParsedNote] = []
    for raw in (notes_text or "").splitlines():
        clean_raw, refs = story_notes.split_refs(raw)
        line = " ".join(clean_raw.replace("**", "").split()).strip()
        if not line or _SECTION_HEAD_RE.match(line) or not (m := _NOTE_LINE_RE.match(line)):
            continue
        raw_when, body = m.group(1).strip(), m.group(2).strip()
        if not body:
            continue
        parts = [p.strip() for p in _RANGE_SPLIT_RE.split(raw_when) if p.strip()]
        if len(parts) == 1:
            if (parsed := _date_bounds(parts[0], blk)) is None:
                continue
            sort_day, end_day, is_exact = parsed
            when_norm = sort_day if is_exact else (sort_day[:7] if len(parts[0].strip()) >= 7 else parts[0][:4])
        else:
            p1, p2 = _date_bounds(parts[0], blk), _date_bounds(parts[-1], blk)
            if p1 is None or p2 is None:
                continue
            sort_day, end_day = min(p1[0], p2[0]), max(p1[1], p2[1])
            if blk.first_day and blk.last_day:
                if sort_day < blk.first_day[:10] <= end_day:
                    sort_day = blk.first_day[:10]
                if sort_day <= blk.last_day[:10] < end_day:
                    end_day = blk.last_day[:10]
            w1, w2 = (parts[0][:7] if len(parts[0]) >= 7 else parts[0][:4]), (parts[-1][:7] if len(parts[-1]) >= 7 else parts[-1][:4])
            when_norm = f"{w1}..{w2}" if w1 != w2 else w1
        out.append(ParsedNote(when_norm, sort_day, end_day, body, tuple(refs)))
    return out


def _parse_block_lines(blk: story_notes.Block) -> list[tuple[str, str, str, int] | None]:
    raw_lines = blk.text.split("\n") if blk.text else []
    n = min(len(raw_lines), len(blk.stamps))
    out: list[tuple[str, str, str, int] | None] = []
    for idx in range(n):
        m = _BLOCK_LINE_RE.match(raw_lines[idx])
        if not m:
            out.append(None)
            continue
        raw_ch = m.group(2).strip().lower()
        ch = "email" if raw_ch in ("e-mail", "email") else raw_ch
        out.append((m.group(1), ch, m.group(3), int(blk.stamps[idx] or 0)))
    return out


@functools.lru_cache(maxsize=None)
def _small_words() -> dict[str, frozenset[str]]:
    lists = [lexicon.by_language(key, lexicon.LANGS)
             for key in ("detect.words", "search.stopwords", "question.framing", "kin.connector")]
    return {lg: frozenset().union(*(words.get(lg, ()) for words in lists)) for lg in lexicon.LANGS}


def _detect_line_lang(text: str, fallback: str) -> str:
    """The language whose small words a line has most of; `fallback` unless another one clearly wins."""
    from . import memoria

    said = {*re.findall(r"[^\W\d_]+", text.lower()), *re.findall(r"[a-z0-9']+", memoria.flat(text))}
    scores = {lg: len(said & words) for lg, words in _small_words().items()}
    fb = fallback if fallback in lexicon.LANGS else "pt"
    best = max(lexicon.LANGS, key=lambda lg: (scores[lg], lg == fb))
    return best if scores[best] > scores[fb] else fb


@functools.lru_cache(maxsize=None)
def _negations(lang: str) -> frozenset[str]:
    both = lexicon.words("note.negation", lexicon.LANGS, strict=True) | lexicon.words("note.negation", (lang if lang in lexicon.LANGS else "pt",))
    return frozenset(w.replace("'", "") for w in both)


def _has_negation(text: str, lang: str) -> bool:
    """Whether `text`, in `lang`, says "not"; "don’t" and "dont" read as "don't"."""
    from . import memoria

    return bool({w.replace("'", "") for w in re.findall(r"[a-z0-9']+", memoria.flat(_APOSTROPHES.sub("'", text)))} & _negations(lang))


def _content_words(text: str) -> set[str]:
    from . import memoria

    return {_note_stem(w) for w in re.findall(r"[a-z0-9]{4,}", memoria.flat(text.replace(markers.CONTACT, " ")))}


def _verb(note_text: str) -> str:
    """The stem of what the note says was done: the first word with a verb's ending, or the first of all."""
    from . import memoria

    words = re.findall(r"[a-z0-9]{3,}", memoria.flat(note_text.replace(markers.CONTACT, " ")))
    words = [w for w in words if len(w) >= 4 and not _has_negation(w, "pt")] or words
    return _note_stem(next((w for w in words if w.endswith(_VERB_SUFFIXES)), words[0])) if words else ""


def _denied(note_text: str, note_lang: str, cited: list[str], lang: str) -> bool:
    """Whether the note and its messages disagree on a "not". Only the clauses that speak of the same
    thing count (those with the note's verb, or the most words in common): a long email, or a day of
    chat, says "not" somewhere."""
    said_not, mine, verb = _has_negation(note_text, note_lang), _content_words(note_text), _verb(note_text)
    clauses, spoken = [], note_lang
    for line in cited:
        text = _SUBJECT_RE.sub("", line) or line
        spoken = _detect_line_lang(text, lang)
        clauses += [(_content_words(x), _has_negation(_NOT_A_NOT_RE.sub(" ", _APOSTROPHES.sub("'", x)), spoken)) for x in _CLAUSE_RE.split(text) if x and x.strip()]
    if len(clauses) == 1:                   # nothing to choose from: the two must agree, in any language
        return clauses[0][1] != said_not
    if with_verb := [(len(mine & words), no) for words, no in clauses if verb in words]:
        closest = max(n for n, _no in with_verb)        # "I did not lose the job. I almost lost the bus."
        about = [no for n, no in with_verb if n == closest]
        return not any(about) if said_not else all(about)
    most = max((len(mine & words) for words, _no in clauses), default=0)
    if said_not:                            # "The offer? I did not take it": the "not" may sit next door
        return bool(clauses) and not any(no for words, no in clauses if mine & words or not most)
    if not most:                            # another language: a short message that says "not" proves nothing
        return spoken != note_lang and len(clauses) <= SHORT_MESSAGE_CLAUSES and any(no for _words, no in clauses)
    return most >= 2 and all(no for words, no in clauses if len(mine & words) == most)


def _holding(entry: tuple[str, str, str, int], mine: set[str], passages: list[tuple[str, str, int, int]], body_of) -> list[str]:
    """The passages that hold a cited line, the closest to the note first. A long email is cut in parts
    of one date, and a chat line is a person's whole day stamped with its first message: neither the first
    part nor the first hour has to be the one that says it. Two at most, and the second only in a tie."""
    _day, channel, text, stamp = entry
    midnight = stamp - stamp % 86400 + 86400
    said = [x for piece in text.split(" / ") for whole in (_plain(piece).rstrip("…"),)
            for n in range(0, len(whole), SAID_CHARS) if len(x := whole[n : n + SAID_CHARS]) >= MIN_SAID_CHARS]
    found: list[tuple[int, int, str]] = []
    for key, ch, ts, ts_end in passages:
        if ch != channel or not (ts <= stamp <= ts_end or (ch != "email" and stamp < ts < midnight)):
            continue
        body, words = body_of(key)
        near = len(mine & words)
        if ts <= stamp or (near and any(x in body for x in said)):
            found.append((-near, len(found), key))
    found.sort()
    if len(found) > 1 and not found[0][0]:
        return []                           # several parts and no word to tell them apart: no guessing
    return [key for near, _n, key in found if near == found[0][0]][:2]


def _plain(text: str) -> str:
    from . import memoria

    return " ".join(memoria.flat(text).split())


def _prove_note(
    pnote: ParsedNote, parsed_blk: list[tuple[str, str, str, int] | None], note_lang: str,
    person_lang: str | None, person_passages: list[tuple[str, str, int, int]], body_of,
) -> list[str]:
    """The passages behind the lines the reader numbered (`#n`), best first; none when a number is
    unknown, a date is outside the note's, or the note and the messages disagree on a "not"."""
    if not pnote.refs or not parsed_blk:
        return []
    cited: list[tuple[str, str, str, int]] = []
    for n in pnote.refs:
        if n < 1 or n > len(parsed_blk) or (entry := parsed_blk[n - 1]) is None or entry[3] <= 0:
            return []
        if not (pnote.sort_day <= entry[0] <= pnote.end_day):
            return []
        cited.append(entry)
    if _denied(pnote.text, note_lang, [e[2] for e in cited], person_lang or note_lang):
        return []
    mine = _content_words(pnote.text)
    per_line = [_holding(e, mine, person_passages, body_of) for e in cited]
    return list(dict.fromkeys(k for rank in itertools.zip_longest(*per_line) for k in rank if k))


@functools.lru_cache(maxsize=100_000)       # a proof reads every word of the messages a note may come from
def _note_stem(token: str) -> str:
    from . import memoria

    s = memoria.stem(token)
    for suf in _VERB_SUFFIXES:
        if token.endswith(suf) and len(token) - len(suf) >= 4:
            if len(cand := token[:-len(suf)]) < len(s):
                s = cand
            break
    return s
