"""Read a person's entire correspondence once into content-addressed dated notes.

Instead of handing the story writer a small sample of truncated snippets, a fast local
reader model reads the full one-to-one correspondence in deterministic ~24,000-character
chronological blocks that never cross into an open year (and only merge adjacent small
closed years). Adding a new message therefore changes only the last block.

The reader sees every line of a block numbered (`#12 [2019-04-02 whatsapp] CONTATO: ...`) and
ends each note with the numbers it came from (`(#12, #15)`), so a note can be traced back to
messages without guessing (`split_refs`, `Block.stamps`). The writer of the story never sees them.

Each block's notes are stored in `story_notes` keyed purely by the SHA-256 of
`(VERSION, model, lang, block_text)`. Merging, splitting, or renumbering people reuses
every block already read without calling the model again. People above `PERSON_CAP_CHARS`
(~300,000 characters) have their budget partitioned across active years with a per-year
floor, preferring passages with relationship cues (`evidence.cue_patterns`) and longer
exchanges within each year. When a person's assembled notes would still be too long for
the writer, they are condensed by decade (also cached by content hash). Orphaned notes
are pruned only at the end of a complete, failure-free story pass.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import date, datetime, timezone

from . import classify, db, evidence, markers, topics
from .people_query import _plain

VERSION = 2                  # 2: each note ends with the numbers of the lines it came from
MAX_ITEM_CHARS = 16_000      # uncut for normal messages; giant single emails/days are capped
BLOCK_CHARS = 24_000         # target maximum characters per chronological reader block
SMALL_YEAR_CHARS = 8_000     # adjacent closed years smaller than this may merge into one block
PERSON_CAP_CHARS = 300_000   # per-person character budget across the correspondence
YEAR_FLOOR_CHARS = 6_000     # minimum budget guaranteed to each active year above the cap
MAX_NOTES_CHARS = 32_000     # above this, block notes are condensed by decade for the writer
NOTE_CTX = 16384
NOTE_PREDICT = 900
DECADE_PREDICT = 900
CONDENSE_CHARS = 20_000      # notes condensed in one call; a longer decade goes in several parts

SCHEMA = """
CREATE TABLE IF NOT EXISTS story_notes (
    block_hash TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    lang TEXT NOT NULL,
    first_day TEXT,
    last_day TEXT,
    notes TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
"""

READER_SYSTEM_PT = (
    "Você lê um bloco cronológico de mensagens privadas entre EU (o dono do arquivo) e CONTATO "
    "e escreve notas curtas e datadas só com o que está escrito. Não invente nem deduza vínculos. "
    "Responda só com as notas, em português do Brasil."
)
_READER_SYSTEM_EN = (
    "You read a chronological block of private messages between {me} (the archive owner) and {contact} "
    "and write short dated notes stating only what is written. Do not invent or infer ties. "
    "Reply only with the notes, in {{lang_name}}."
).format(me=markers.ME, contact=markers.CONTACT)

READER_SYSTEM_BY_LANG: dict[str, str] = {
    "pt": READER_SYSTEM_PT,
    "en": _READER_SYSTEM_EN.format(lang_name="English"),
    "it": _READER_SYSTEM_EN.format(lang_name="Italian"),
    "es": _READER_SYSTEM_EN.format(lang_name="Spanish"),
}

READER_PROMPT_PT = f"""Tire notas curtas e factuais deste bloco de mensagens ({{period}}), uma por linha começando pela data ou mês ("- AAAA-MM: ..."):
- Anote fatos concretos com data: como e onde se conheceram, projetos, trabalho e empresas, estudos, viagens, família citada, eventos, ajuda pedida ou oferecida, conflitos ou afastamentos e retomadas, planos e interesses em comum.
- Diga sempre QUEM disse ou fez cada coisa ({markers.ME} ou {markers.CONTACT}) e cite pelo nome outras pessoas mencionadas no texto.
- REGRAS: anote SÓ o que está escrito. Não deduza parentesco, namoro/casamento nem sociedade entre {markers.ME} e {markers.CONTACT} por palavras de carinho ("amor", "querida", "beijos", "saudades"), por sobrenome igual ou porque alguém falou do pai, cônjuge ou sócio de outra pessoa. Não copie e-mails, telefones nem endereços. Se o bloco só tiver cumprimentos ou combinações rápidas sem fatos relevantes, escreva uma única linha resumindo isso com o período.
- PROVA: cada mensagem abaixo começa com um número (#1, #2...). Termine cada nota com o número da mensagem, ou das poucas mensagens, em que o fato está escrito, entre parênteses, como em "(#12)" ou "(#12, #15)". Não escreva nota de que você não saiba apontar a mensagem.

MENSAGENS ({markers.ME} = dono do arquivo; {markers.CONTACT} = contato):
{{block}}"""

_READER_PROMPT_EN = f"""Write short, factual notes from this message block ({{period}}), one per line starting with the date or month ("- YYYY-MM: ..."):
- Record concrete dated facts: how and where they met, projects, work and companies, studies, trips, family mentioned, events, help asked or offered, disagreements or breaks and resumptions, plans, and shared interests.
- Always state WHO said or did each thing ({markers.ME} or {markers.CONTACT}) and name any other people mentioned in the text.
- RULES: record ONLY what is explicitly written. Do not infer kinship, dating/marriage, or business partnership between {markers.ME} and {markers.CONTACT} from affectionate words ("love", "dear", "hugs", "kisses", "miss you"), shared surnames, or mentions of someone else's father, spouse, or business partner. Do not copy email addresses, phone numbers, or street addresses. If the block contains only greetings or quick scheduling with no relationship facts, write a single line noting that for the period.
- PROOF: each message below starts with a number (#1, #2...). End every note with the number of the message, or of the few messages, where the fact is written, in parentheses, as in "(#12)" or "(#12, #15)". Do not write a note whose message you cannot point to.

MESSAGES ({markers.ME} = archive owner; {markers.CONTACT} = contact):
{{block}}"""

READER_PROMPT_BY_LANG: dict[str, str] = {
    "pt": READER_PROMPT_PT,
    "en": _READER_PROMPT_EN,
    "it": _READER_PROMPT_EN + "\n\nWrite in Italian.",
    "es": _READER_PROMPT_EN + "\n\nWrite in Spanish.",
}

CONDENSE_PROMPT_PT = f"""Condense as notas abaixo da década de {{decade}} em notas curtas e datadas ("- AAAA-MM: ..."), preservando todos os fatos concretos, datas, quem disse ou fez cada coisa ({markers.ME} ou {markers.CONTACT}) e as pessoas citadas pelo nome, sem inventar nem deduzir vínculos e sem repetir o mesmo fato:

NOTAS DA DÉCADA DE {{decade}}:
{{notes}}"""

_CONDENSE_PROMPT_EN = f"""Condense the notes below from the {{decade}}s into concise dated notes ("- YYYY-MM: ..."), keeping every concrete fact, date, who said or did each thing ({markers.ME} or {markers.CONTACT}), and named people, without inventing or inferring ties and without repeating the same fact:

NOTES FROM THE {{decade}}s:
{{notes}}"""

CONDENSE_PROMPT_BY_LANG: dict[str, str] = {
    "pt": CONDENSE_PROMPT_PT,
    "en": _CONDENSE_PROMPT_EN,
    "it": _CONDENSE_PROMPT_EN + "\n\nWrite in Italian.",
    "es": _CONDENSE_PROMPT_EN + "\n\nWrite in Spanish.",
}


@dataclass(frozen=True)
class Block:
    first_day: str
    last_day: str
    first_year: int
    last_year: int
    text: str
    stamps: tuple[int, ...] = ()     # when each line of `text` happened (epoch seconds, 0: unknown)

    @property
    def numbered(self) -> str:
        """The text the reader sees: line n starts with `#n`."""
        return "\n".join(f"#{n} {line}" for n, line in enumerate(self.text.split("\n"), start=1))

    @property
    def period(self) -> str:
        if self.first_day and self.last_day and self.first_day != self.last_day:
            return f"{self.first_day}..{self.last_day}"
        return self.first_day or self.last_day or "?"

    def digest(self, model: str, lang: str = "pt") -> str:
        return block_hash(model, lang, self.text)


@dataclass(frozen=True)
class PreparedPerson:
    raw_chars: int
    kept_chars: int
    capped: bool
    blocks: list[Block]
    first_conversation: list[str]


def ensure_schema(con) -> None:
    db.ddl(con, SCHEMA)


def block_hash(model: str, lang: str, text: str, *, kind: str = "block") -> str:
    tag = f"{VERSION}" if kind == "block" else f"{VERSION}:{kind}"
    payload = f"{tag}|{model}|{lang}|{text}"
    return hashlib.sha256(payload.encode()).hexdigest()[:24]


def _item_day(ts: int, text: str) -> str:
    if text.startswith("[") and len(text) >= 11:
        cand = text[1:11]
        if cand[:4].isdigit() and cand[4] == "-" and cand[5:7].isdigit() and cand[7] == "-" and cand[8:10].isdigit():
            return cand
    if ts and ts > 0:
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
    return ""


def _item_year(ts: int, text: str) -> int:
    day = _item_day(ts, text)
    return int(day[:4]) if len(day) >= 4 and day[:4].isdigit() else 0


def cap_items(
    items: list[tuple[int, str]],
    *,
    cap: int = PERSON_CAP_CHARS,
    year_floor: int = YEAR_FLOOR_CHARS,
    langs: tuple[str, ...] | None = None,
) -> tuple[list[tuple[int, str]], bool]:
    """Enforce `cap` total characters across `items`. When over `cap`, partition the budget by
    year with at least `year_floor` per year, and within each capped year prefer items carrying
    relationship cues (`evidence.cue_patterns`) and longer texts, returning items in chronological order."""
    total = sum(len(text) for _, text in items)
    if total <= cap:
        return sorted(items, key=lambda r: r[0]), False
    if cap <= 0 or not items:
        return [], bool(items)

    ordered = sorted(enumerate(items), key=lambda r: (r[1][0], r[0]))
    by_year: dict[int, list[tuple[int, int, str]]] = {}
    for pos, (_, (ts, text)) in enumerate(ordered):
        by_year.setdefault(_item_year(ts, text), []).append((pos, ts, text))

    years = sorted(by_year)
    year_totals = {y: sum(len(text) for _, _, text in by_year[y]) for y in years}
    floor = min(year_floor, cap // max(len(years), 1))
    budget = {y: min(year_totals[y], floor) for y in years}
    rem = cap - sum(budget.values())
    active = [y for y in years if year_totals[y] > budget[y]]
    while rem > 0 and active:
        need = sum(year_totals[y] - budget[y] for y in active)
        if need <= 0:
            break
        added_any = 0
        next_active = []
        for y in active:
            room = year_totals[y] - budget[y]
            give = min(room, max(1, int(rem * room / need)))
            budget[y] += give
            added_any += give
            if budget[y] < year_totals[y]:
                next_active.append(y)
        rem -= added_any
        if added_any == 0:
            break
        active = next_active

    patterns = evidence.cue_patterns(langs)
    kept_indexed: list[tuple[int, int, str]] = []
    for y in years:
        y_items = by_year[y]
        y_budget = budget[y]
        if year_totals[y] <= y_budget:
            kept_indexed.extend(y_items)
            continue
        if y_budget <= 0:
            continue
        scored = []
        for idx, ts, text in y_items:
            flat = _plain(text)
            cues = sum(1 for pat in patterns.values() if pat.search(flat))
            scored.append(((cues > 0, cues, len(text), -idx), idx, ts, text))
        scored.sort(key=lambda r: r[0], reverse=True)
        picked: list[tuple[int, int, str]] = []
        used = 0
        for _, idx, ts, text in scored:
            if used + len(text) <= y_budget:
                picked.append((idx, ts, text))
                used += len(text)
        if not picked:
            _, idx, ts, text = scored[0]
            clipped = text[: max(1, y_budget - 1)] + "…" if len(text) > y_budget else text
            picked.append((idx, ts, clipped))
        picked.sort(key=lambda r: r[0])
        kept_indexed.extend(picked)

    kept_indexed.sort(key=lambda r: r[0])
    return [(ts, text) for _, ts, text in kept_indexed], True


def _year_block(year: int, lines: list[str], days: list[str], stamps: list[int]) -> Block:
    dated = [d for d in days if d]
    return Block(
        first_day=dated[0] if dated else "",
        last_day=dated[-1] if dated else "",
        first_year=year,
        last_year=year,
        text="\n".join(lines),
        stamps=tuple(stamps),
    )


def cut_blocks(
    items: list[tuple[int, str]],
    *,
    today: str | None = None,
    block_chars: int = BLOCK_CHARS,
    small_year_chars: int = SMALL_YEAR_CHARS,
) -> list[Block]:
    """Cut chronological `(ts, text)` items into ~`block_chars` blocks that NEVER cross into
    an open year (`>= open_year`) or out of a large year. Consecutive small closed years
    (`< small_year_chars`, `y == prev_year + 1`, `< open_year`) join deterministically while
    their combined size stays within `block_chars`."""
    if not items:
        return []
    today_iso = (today or date.today().isoformat())[:10]
    open_year = int(today_iso[:4]) if today_iso[:4].isdigit() else date.today().year

    by_year: dict[int, list[tuple[int, str, str]]] = {}
    for ts, raw_text in items:
        if not raw_text:
            continue
        raw_text = raw_text.replace("\n", " ")      # one item, one numbered line
        text = raw_text if len(raw_text) <= block_chars else raw_text[: max(1, block_chars - 1)] + "…"
        day = _item_day(ts, text)
        year = int(day[:4]) if len(day) >= 4 and day[:4].isdigit() else 0
        by_year.setdefault(year, []).append((ts or 0, day, text))

    per_year: list[tuple[Block, bool]] = []
    for year in sorted(by_year):
        entries = by_year[year]
        year_blocks: list[Block] = []
        lines: list[str] = []
        days: list[str] = []
        stamps: list[int] = []
        size = 0
        for ts, day, line in entries:
            extra = len(line) + (1 if lines else 0)
            if lines and size + extra > block_chars:
                year_blocks.append(_year_block(year, lines, days, stamps))
                lines, days, stamps, size = [], [], [], 0
            lines.append(line)
            days.append(day)
            stamps.append(ts)
            size += len(line) + (1 if len(lines) > 1 else 0)
        if lines:
            year_blocks.append(_year_block(year, lines, days, stamps))
        mergeable = (
            0 < year < open_year
            and len(year_blocks) == 1
            and len(year_blocks[0].text) < small_year_chars
        )
        for blk in year_blocks:
            per_year.append((blk, mergeable))

    merged: list[Block] = []
    prev_mergeable = False
    for blk, mergeable in per_year:
        if (
            mergeable
            and prev_mergeable
            and merged
            and blk.first_year == merged[-1].last_year + 1
            and len(merged[-1].text) + 1 + len(blk.text) <= block_chars
        ):
            prev = merged[-1]
            merged[-1] = Block(
                first_day=prev.first_day or blk.first_day,
                last_day=blk.last_day or prev.last_day,
                first_year=prev.first_year,
                last_year=blk.last_year,
                text=prev.text + "\n" + blk.text,
                stamps=prev.stamps + blk.stamps,
            )
        else:
            merged.append(blk)
            prev_mergeable = mergeable
    return merged


def _first_conversation(items: list[tuple[int, str]], max_items: int = 3, max_chars: int = 1200) -> list[str]:
    """Earliest 1..`max_items` exchanges within 30 days of first contact, capped at `max_chars`."""
    if not items:
        return []
    first_ts = items[0][0] or 0
    out: list[str] = []
    used = 0
    for ts, text in items[:max_items]:
        if out and first_ts and ts and (ts - first_ts) > 30 * 86400:
            break
        line = text if len(text) <= 500 else text[:499] + "…"
        if out and used + 1 + len(line) > max_chars:
            break
        if len(line) > max_chars:
            line = line[: max_chars - 1] + "…"
        out.append(line)
        used += len(line) + (1 if len(out) > 1 else 0)
    return out


def prepare_person(
    con,
    person_id: int,
    *,
    today: str | None = None,
    cap: int = PERSON_CAP_CHARS,
    block_chars: int = BLOCK_CHARS,
    small_year_chars: int = SMALL_YEAR_CHARS,
) -> PreparedPerson:
    """Cut a person's correspondence into deterministic blocks without calling any model."""
    has_mail = bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = 'message_flags'").fetchone())
    has_chat = bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = 'chat_messages'").fetchone())
    if not has_mail and not has_chat:
        return PreparedPerson(0, 0, False, [], [])
    if not has_mail:
        # Chat-only synthetic DB lacking `message_flags`
        raw_items = _chat_only_snippets(con, person_id)
    else:
        raw_items = classify.snippets(con, person_id, snippet_chars=MAX_ITEM_CHARS)
    raw_chars = sum(len(t) for _, t in raw_items)
    first_conv = _first_conversation(raw_items)
    kept, capped = cap_items(raw_items, cap=cap)
    kept_chars = sum(len(t) for _, t in kept)
    blocks = cut_blocks(kept, today=today, block_chars=block_chars, small_year_chars=small_year_chars)
    return PreparedPerson(
        raw_chars=raw_chars,
        kept_chars=kept_chars,
        capped=capped,
        blocks=blocks,
        first_conversation=first_conv,
    )


def _chat_only_snippets(con, person_id: int) -> list[tuple[int, str]]:
    return sorted(classify.chat_snippets(con, person_id, MAX_ITEM_CHARS))


# "(#12, #15)" at the end of a note; also "[#12]", "(#12-#15)", "(#12 e #15)", and "(#12, #15" in a reply cut short.
# Something has to stand between two numbers: with one way to read each digit, a long list that does not match is
# given up at once. When "#123" could also be read as "#1", "2" and "3", one such list took hours.
_REFS = re.compile(r"\s*[(\[]\s*(#\d+(?:(?:\s*(?:,|;|-|–|e|and|y)\s*#?|\s*#|\s+)\d+)*)\s*(?:[)\]]\s*\.?|[,;]?\s*#?)\s*$")
MAX_REF_SPAN = 8             # a range longer than this points at nothing in particular


def split_refs(line: str) -> tuple[str, list[int]]:
    """A note without the numbers of the lines it came from, and those numbers in order."""
    numbers: list[int] = []
    while found := _REFS.search(line):
        inside = found.group(1)
        got: list[int] = []
        for a, b in re.findall(r"#?(\d+)(?:\s*[-–]\s*#?(\d+))?", inside):
            first, last = int(a), int(b or a)
            got += range(first, last + 1) if first <= last < first + MAX_REF_SPAN else {first, last}
        numbers = got + numbers
        line = line[:found.start()].rstrip()
    return line, sorted(set(numbers))


def without_refs(notes: str) -> str:
    """Notes as the story's writer reads them: the numbers mean nothing outside their block."""
    return "\n".join(split_refs(line)[0] for line in notes.split("\n"))


def _clean_notes(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.strip().splitlines() if line.strip()]
    return "\n".join(lines)


def _stored_map(con, hashes: list[str]) -> dict[str, str]:
    if not hashes:
        return {}
    return dict(con.execute(
        "SELECT block_hash, notes FROM story_notes WHERE block_hash IN (SELECT value FROM json_each(?))",
        (json.dumps(hashes),),
    ).fetchall())


def cached_notes(con, prepared: PreparedPerson, *, model: str, lang: str = "pt") -> str | None:
    """Return formatted notes if EVERY block in `prepared` is already stored in `story_notes`,
    without calling any model; `None` if any block is missing or `prepared` has no blocks."""
    if not prepared.blocks:
        return ""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'story_notes'").fetchone():
        return None
    hashes = [b.digest(model, lang) for b in prepared.blocks]
    known = _stored_map(con, hashes)
    if any(h not in known for h in hashes):
        return None
    return _format_sections([(b.period, without_refs(known[h])) for b, h in zip(prepared.blocks, hashes)], lang=lang)


def _format_sections(parts: list[tuple[str, str]], lang: str = "pt") -> str:
    return "\n\n".join(f"[{period}]\n{notes}" for period, notes in parts)


def _decade_parts(entries: list[tuple[Block, str]], lang: str) -> list[tuple[str, str | None, str | None]]:
    """A decade's notes in consecutive parts of up to `CONDENSE_CHARS`, none left out ->
    `[(text, first_day, last_day)]`. Closed parts keep their hash when a newer block arrives."""
    groups: list[list[tuple[Block, str]]] = []
    size = 0
    for blk, notes in entries:
        extra = len(_format_sections([(blk.period, notes)], lang=lang)) + 2
        if not groups or size + extra > CONDENSE_CHARS:
            groups.append([])
            size = 0
        groups[-1].append((blk, notes))
        size += extra
    return [(_format_sections([(b.period, n) for b, n in g], lang=lang), g[0][0].first_day or None, g[-1][0].last_day or None)
            for g in groups]


def _fit(text: str, limit: int) -> str:
    """Cut the middle, never the end: how things started and, above all, the latest notes stay."""
    if len(text) <= limit:
        return text
    head = limit // 4
    return text[:head].rstrip() + "\n[…]\n" + text[-(limit - head - 5):].lstrip()


def block_messages(blk: Block, lang: str) -> list[dict]:
    return [
        {"role": "system", "content": READER_SYSTEM_BY_LANG[lang]},
        {"role": "user", "content": READER_PROMPT_BY_LANG[lang].format(period=blk.period, block=blk.numbered)},
    ]


class ReadAhead:
    """A `chat` that asks for the next blocks while the one before is still being answered, for a
    model server that answers several requests at once. Its threads only talk to the model: who reads
    the notes still takes the answers one by one, in their order, and alone touches the database.
    `upcoming` gives the messages of the blocks to come, in the order they will be asked for."""

    def __init__(self, ask, at_once: int, upcoming) -> None:
        self._ask, self._at_once, self._upcoming = ask, at_once, upcoming
        self.waiting: dict[str, Future] = {}        # by the text asked about, in order

    def _start(self, model: str, messages: list[dict], options: dict) -> None:
        if messages[-1]["content"] in self.waiting:
            return
        answer = self.waiting[messages[-1]["content"]] = Future()

        def work() -> None:
            try:
                answer.set_result(self._ask(model, messages, **options))
            except BaseException as exc:            # raised again where the answer is read
                answer.set_exception(exc)

        threading.Thread(target=work, daemon=True).start()      # daemon: a stopped run does not wait for the model

    def __call__(self, model: str, messages: list[dict], **options) -> str:
        text = messages[-1]["content"]
        while self.waiting and next(iter(self.waiting)) != text:
            self.waiting.pop(next(iter(self.waiting)))          # of a person who failed: nobody will read it
        self._start(model, messages, options)
        while len(self.waiting) < self._at_once and (coming := next(self._upcoming, None)) is not None:
            self._start(model, coming, options)
        return self.waiting.pop(text).result()


def read_person_notes(
    con,
    person_id: int,
    *,
    model: str,
    lang: str = "pt",
    today: str | None = None,
    max_notes_chars: int = MAX_NOTES_CHARS,
    chat=None,
    prepared: PreparedPerson | None = None,
    condense: bool = True,
    max_new_blocks: int | None = None,
    deadline: float | None = None,
    should_stop=None,
    on_block=None,
) -> tuple[str, PreparedPerson, set[str]]:
    """Read any uncached blocks of `person_id` with `model`, store them in `story_notes`,
    condense by decade if assembled notes exceed `max_notes_chars`, and return
    `(notes_text, prepared, used_hashes)`."""
    ensure_schema(con)
    eff_lang = lang if lang in READER_SYSTEM_BY_LANG else "en"
    ask_chat = chat or topics.chat
    prep = prepared if prepared is not None else prepare_person(con, person_id, today=today)
    if not prep.blocks:
        return "", prep, set()

    hashes = [b.digest(model, eff_lang) for b in prep.blocks]
    known = _stored_map(con, hashes)
    used_hashes: set[str] = set(hashes)

    block_notes: list[tuple[Block, str]] = []
    new_blocks = 0
    stopped = False
    for blk, h in zip(prep.blocks, hashes):
        if h in known:
            block_notes.append((blk, without_refs(known[h])))
            continue
        if (
            (should_stop is not None and should_stop())
            or (max_new_blocks is not None and new_blocks >= max_new_blocks)
            or (deadline is not None and time.monotonic() >= deadline)
        ):
            stopped = True
            break
        t0 = time.monotonic()
        note_text = _clean_notes(ask_chat(model, block_messages(blk, eff_lang), num_predict=NOTE_PREDICT, num_ctx=NOTE_CTX, temperature=0.1))
        con.execute(
            "INSERT OR REPLACE INTO story_notes(block_hash, model, lang, first_day, last_day, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (h, model, eff_lang, blk.first_day or None, blk.last_day or None, note_text, int(time.time())),
        )
        con.commit()
        known[h] = note_text
        block_notes.append((blk, without_refs(note_text)))
        new_blocks += 1
        if on_block is not None:
            on_block(time.monotonic() - t0)

    formatted = _format_sections([(blk.period, txt) for blk, txt in block_notes], lang=eff_lang)
    if not condense or stopped or len(formatted) <= max_notes_chars or len(block_notes) <= 1:
        return formatted, prep, used_hashes

    # Condense older/multi-block decades until the notes fit for the writer.
    by_decade: dict[int, list[tuple[Block, str]]] = {}
    for blk, txt in block_notes:
        decade = (blk.first_year // 10) * 10 if blk.first_year >= 1900 else 0
        by_decade.setdefault(decade, []).append((blk, txt))

    decades = sorted(by_decade)
    decade_sections: dict[int, tuple[str, str]] = {}
    for dec in decades:
        entries = by_decade[dec]
        raw_dec = _format_sections([(b.period, t) for b, t in entries], lang=eff_lang)
        label = f"{dec}–{dec + 9}" if dec else "?"
        decade_sections[dec] = (label, raw_dec)

    for dec in decades:
        current_total = sum(len(lbl) + len(txt) + 4 for lbl, txt in decade_sections.values())
        if current_total <= max_notes_chars:
            break
        entries = by_decade[dec]
        raw_dec = decade_sections[dec][1]
        if len(raw_dec) <= 600 and len(entries) == 1:
            continue
        dec_label = str(dec) if dec else ("sem data" if eff_lang == "pt" else "undated")
        condensed: list[str] = []
        for part, first_d, last_d in _decade_parts(entries, eff_lang):
            dec_hash = block_hash(model, eff_lang, part, kind=f"decade:{dec_label}")
            used_hashes.add(dec_hash)
            cached = _stored_map(con, [dec_hash]).get(dec_hash)
            if cached is None:
                messages = [
                    {"role": "system", "content": READER_SYSTEM_BY_LANG[eff_lang]},
                    {"role": "user", "content": CONDENSE_PROMPT_BY_LANG[eff_lang].format(decade=dec_label, notes=part)},
                ]
                cached = _clean_notes(ask_chat(model, messages, num_predict=DECADE_PREDICT, num_ctx=NOTE_CTX, temperature=0.1))
                con.execute(
                    "INSERT OR REPLACE INTO story_notes(block_hash, model, lang, first_day, last_day, notes, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (dec_hash, model, eff_lang, first_d, last_d, cached, int(time.time())),
                )
                con.commit()
            condensed.append(cached)
        span_label = f"{dec}s" if eff_lang != "pt" and dec else (f"década de {dec}" if dec else "?")
        decade_sections[dec] = (span_label, "\n".join(condensed))

    assembled = _format_sections([decade_sections[d] for d in decades], lang=eff_lang)
    return _fit(assembled, max_notes_chars), prep, used_hashes


def active_hashes(con, *, today: str | None = None) -> set[str]:
    """Current block hashes (and cached decade hashes) of ALL people across every `(model, lang)`
    pair present in `story_notes`, whether or not a person is currently eligible for stories or
    sheets. Prevents language switches, model overrides, or threshold changes from pruning notes."""
    from . import kinds

    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'story_notes'").fetchone():
        return set()
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'people'").fetchone():
        return set()
    model_langs = [
        (str(mdl), str(lg) if str(lg) in READER_SYSTEM_BY_LANG else "en")
        for mdl, lg in con.execute("SELECT DISTINCT model, lang FROM story_notes")
    ]
    if not model_langs:
        return set()
    cols = {r[1] for r in con.execute("PRAGMA table_info(people)")}
    where = f"p.is_me = 0 AND {kinds.PERSON_ONLY}" if "kind" in cols else "p.is_me = 0"
    has_inter = (
        bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = 'interactions'").fetchone())
        and bool(con.execute("SELECT 1 FROM interactions LIMIT 1").fetchone())
    )
    inter_clause = (
        " AND EXISTS (SELECT 1 FROM interactions i WHERE i.person_id = p.id AND i.kind != 'call')"
        if has_inter else ""
    )
    pids = [int(pid) for (pid,) in con.execute(f"SELECT p.id FROM people p WHERE {where}{inter_clause} ORDER BY p.id")]
    keep: set[str] = set()
    for pid in pids:
        prep = prepare_person(con, pid, today=today)
        if not prep.blocks:
            continue
        for mdl, eff_lang in model_langs:
            hashes = [b.digest(mdl, eff_lang) for b in prep.blocks]
            keep.update(hashes)
            if len(prep.blocks) > 1:
                known = _stored_map(con, hashes)
                if len(known) == len(hashes):
                    by_decade: dict[int, list[tuple[Block, str]]] = {}
                    for blk, h in zip(prep.blocks, hashes):
                        dec = (blk.first_year // 10) * 10 if blk.first_year >= 1900 else 0
                        by_decade.setdefault(dec, []).append((blk, without_refs(known[h])))
                    for dec, entries in by_decade.items():
                        dec_label = str(dec) if dec else ("sem data" if eff_lang == "pt" else "undated")
                        keep.update(
                            block_hash(mdl, eff_lang, part, kind=f"decade:{dec_label}")
                            for part, _, _ in _decade_parts(entries, eff_lang)
                        )
    return keep


def prune_orphans(con, active_hashes: set[str], *, langs: set[str] | None = None) -> int:
    """Delete `story_notes` rows no longer referenced by `active_hashes` (scoped to `langs`
    when given, so notes written in untouched output languages stay intact). Call ONLY at the
    end of a complete, failure-free pass."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'story_notes'").fetchone():
        return 0
    if langs is not None:
        if not langs:
            return 0
        rows = con.execute(
            "SELECT block_hash FROM story_notes WHERE lang IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(langs)),),
        ).fetchall()
    else:
        rows = con.execute("SELECT block_hash FROM story_notes").fetchall()
    stale = [h for (h,) in rows if h not in active_hashes]
    if not stale:
        return 0
    con.execute("DELETE FROM story_notes WHERE block_hash IN (SELECT value FROM json_each(?))", (json.dumps(stale),))
    con.commit()
    return len(stale)
