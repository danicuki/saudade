"""The lost accents that the archive's own words could not decide, read in context by a local model.

`accents.restore` looks at one word and its two neighbours, so "l\ufffd" alone often stays marked.
A model that reads the whole line sees that "o mundo l\ufffd fora" is "lá fora". It is asked only for
the damaged words, and `fits` refuses any answer that changes something other than a mark: the
model can choose a letter, never rewrite a message.

`run` (`contacts accents --ai`) keeps every answer in `accent_lines`, by what the line looks like
with all its accents lost. It can stop and go on later, and `accents.run` puts the same answers
back after a new `ingest` without asking the model again.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
import urllib.request

from . import accents, db, i18n, ollama, settings, text_index
from .accents import HIGH, LOST

WORD = re.compile(rf"[^\W_]*{LOST}(?:[^\W_]|{LOST})*")
BATCH = 16                    # pieces of text per question
PIECE = 600                   # characters: a longer line is cut at a space
CONTEXT = 70                  # characters of the lines around, when the damaged one is short
TOO_BROKEN = 0.25             # a line with more marks than this was never Latin text
UNSURE = "?"
SYMBOLS = "–—“”‘’•…·°ºª€£§«»¿¡®©™×±²³¼½¾\u00a0´¨¸"
SYSTEM = (
    "Old e-mails lost every accented letter and special symbol: each one became \ufffd. "
    "The texts are mostly Portuguese, also Spanish, English and others. "
    "Damaged words are written as [number:word]. For each one, reply with a line `number word`, "
    "where word is the same word with each \ufffd replaced by exactly one character, and nothing else changed. "
    "A \ufffd standing alone may be a word (é, à, É) or a symbol (– • “ ” º); choose by the sentence. "
    f"If the text does not let you tell, reply `number {UNSURE}`. No explanations."
)


def worth_asking(line: str) -> bool:
    marks = line.count(LOST)
    return 0 < marks <= TOO_BROKEN * len(line) and LOST * 3 not in line


def fits(broken: str, answer: str) -> bool:
    """Whether `answer` is `broken` with only its marks filled, each by a character that could be lost."""
    return len(answer) == len(broken) and all(
        (HIGH.match(now) and now.isalpha() or now in SYMBOLS) if was == LOST else now == was
        for was, now in zip(broken, answer, strict=True))


def question(items: list[tuple[str, str, str]]) -> tuple[str, list[list[re.Match]]]:
    """`items` are (text before, damaged line, text after)."""
    n, out, places = 0, [], []
    for before, line, after in items:
        words = list(WORD.finditer(line))
        places.append(words)
        text, at = "", 0
        for m in words:
            n += 1
            text += f"{line[at:m.start()]}[{n}:{m[0]}]"
            at = m.end()
        out.append("- " + " ".join(filter(None, (before, text + line[at:], after))))
    return "\n".join(out), places


def fill(items: list[tuple[str, str, str]], reply: str, places: list[list[re.Match]]) -> list[str]:
    """The damaged lines with every acceptable answer in its place."""
    answers = {int(m[1]): m[2] for m in re.finditer(r"^\W*(\d+)\s*[:.)\]]?[ \t]*(\S+?)\]?[ \t]*$", reply, re.M)}
    n, out = 0, []
    for (_, line, _), words in zip(items, places, strict=True):
        chars = list(line)
        for m in words:
            n += 1
            answer = _typographic(m[0], answers.get(n, ""), line[m.end():m.end() + 1])
            if fits(m[0], answer):
                chars[m.start():m.end()] = answer
        out.append("".join(chars))
    return out


def _typographic(broken: str, answer: str, following: str) -> str:
    """The model answers with the plain quotes and dashes of a keyboard; those are never lost."""
    if len(answer) != len(broken):
        return answer
    quote = "“" if following.strip() and not following[0].isspace() else "”"
    plain = {"-": "–", "'": "’", '"': quote}
    return "".join(plain.get(now, now) if was == LOST else now for was, now in zip(broken, answer, strict=True))


def ask(model: str, items: list[tuple[str, str, str]]) -> list[str]:
    ollama.check_local(model)
    text, places = question(items)
    think, predict = ollama.think_options(model, 40 + 16 * sum(map(len, places)))
    body = json.dumps({
        "model": model, "stream": False, "think": think, "keep_alive": "5m",
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
        "options": {"temperature": 0, "num_ctx": 8192, "num_predict": predict},
    }).encode()
    request = urllib.request.Request(ollama.CHAT_URL, body, {"Content-Type": "application/json"})
    with ollama.open_model(request, timeout=600) as response:
        return fill(items, ollama.require_text(json.load(response)), places)


def around(lines: list[str], i: int) -> tuple[str, str, str]:
    """A damaged piece with a little of its neighbours, which a wrapped sentence needs."""
    line = lines[i]
    if len(line) > 3 * CONTEXT:
        return "", line, ""
    return lines[i - 1][-CONTEXT:] if i else "", line, lines[i + 1][:CONTEXT] if i + 1 < len(lines) else ""


def _spans(text: str) -> list[tuple[int, int]]:
    """Where the pieces of `text` are: its lines without quote marks, cut when long. Depends only on
    ASCII characters, so a text gives the same pieces before and after a repair."""
    out, at = [], 0
    for line in text.split("\n"):
        start = at + len(line) - len(line.lstrip(" >\t"))
        end = at + len(line.rstrip(" >\t\r"))
        at += len(line) + 1
        while end - start > PIECE:
            cut = text.rfind(" ", start + 1, start + PIECE)
            cut = cut if cut > 0 else start + PIECE
            out.append((start, cut))
            start = cut + (text[cut] == " ")
        if start < end:
            out.append((start, end))
    return out


def _key(piece: str) -> str:
    return re.sub(r"[^\x00-\x7f]", LOST, piece)


def _questions(texts) -> dict[str, tuple[str, str, str]]:
    out = {}
    for text in texts:
        if text and LOST in text:
            pieces = [text[a:b] for a, b in _spans(text)]
            for i, piece in enumerate(pieces):
                if worth_asking(piece):
                    out.setdefault(_key(piece), around(pieces, i))
    return out


def answers(con) -> dict[str, str]:
    """What the model already said -> {line with its accents lost: line}."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'accent_lines'").fetchone():
        return {}
    return dict(con.execute("SELECT key, line FROM accent_lines"))


def put_back(text: str | None, known: dict[str, str]) -> str | None:
    """`text` with the model's answers in its marks; everything else stays."""
    if not text or not known or LOST not in text:
        return text
    chars = list(text)
    for start, end in _spans(text):
        piece = text[start:end]
        if LOST in piece and (line := known.get(_key(piece))) and len(line) == len(piece):
            chars[start:end] = [new if old == LOST else old for old, new in zip(piece, line, strict=True)]
    return "".join(chars)


def run(con=None, model: str | None = None, show=None) -> dict:
    """Ask about every damaged line not asked yet, then repair the messages -> counts."""
    own = con is None
    con = con or db.connect()
    model = model or settings.get("story_reader_model")
    ollama.check_local(model)
    try:
        cols = ", ".join(accents.COLUMNS)
        where = " OR ".join(f"instr({col}, '{LOST}') > 0" for col in accents.COLUMNS)
        con.execute("CREATE TABLE IF NOT EXISTS accent_lines (key TEXT PRIMARY KEY, line TEXT NOT NULL, model TEXT) WITHOUT ROWID")
        con.commit()
        known = answers(con)
        todo = [(key, item) for key, item in _questions(
            text for row in con.execute(f"SELECT {cols} FROM messages WHERE {where}") for text in row).items() if key not in known]
        failed = 0
        with (ollama.logged_step("accents", con) if todo else contextlib.nullcontext()):
            for at in range(0, len(todo), BATCH):
                batch = todo[at:at + BATCH]
                try:
                    lines = ask(model, [item for _, item in batch])
                except ValueError:      # an empty or cut reply: asked again next time
                    failed += len(batch)
                    continue
                con.executemany("INSERT OR REPLACE INTO accent_lines VALUES (?, ?, ?)",
                                [(key, line, model) for (key, _), line in zip(batch, lines, strict=True)])
                con.commit()
                if show:
                    show(min(at + BATCH, len(todo)), len(todo))
        known = answers(con)
        out = {"lines": len(todo) - failed, "failed": failed, "messages": 0, "lost": 0, "restored": 0}
        changed = []
        for mid, *old in con.execute(f"SELECT id, {cols} FROM messages WHERE {where}"):
            new = [put_back(text, known) for text in old]
            lost = sum(text.count(LOST) for text in old[:2] if text)
            out["lost"] += lost
            out["restored"] += lost - sum(text.count(LOST) for text in new[:2] if text)
            if new != old:
                changed.append((*new, mid))
        con.executemany(f"UPDATE messages SET {', '.join(f'{col} = ?' for col in accents.COLUMNS)} WHERE id = ?", changed)
        if changed and con.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone():
            con.execute("DELETE FROM meta WHERE key = ?", (accents.META,))  # the words put back may help others
        con.commit()
        out["messages"] = len(changed)
        if changed:
            text_index.sync_if_present(con, chat=False)
        return out
    finally:
        if own:
            con.close()


def report() -> None:
    """`contacts accents --ai`."""
    started = said = time.monotonic()

    def show(done: int, total: int) -> None:
        nonlocal said
        if done == total or time.monotonic() - said > 60:
            said = time.monotonic()
            print("  " + i18n.t("{done} de {total} trechos lidos ({secs}s)", done=i18n.fmt_num(done),
                                total=i18n.fmt_num(total), secs=f"{said - started:.0f}"), flush=True)

    out = run(show=show)
    print(i18n.t("Acentos lidos pelo modelo local: {restored} de {lost} recuperados, em {messages} mensagens ({secs}s).",
                 restored=i18n.fmt_num(out["restored"]), lost=i18n.fmt_num(out["lost"]),
                 messages=i18n.fmt_num(out["messages"]), secs=f"{time.monotonic() - started:.0f}"))
    if out["failed"]:
        print("  " + i18n.t("{n} trechos sem resposta; rode de novo para tentar outra vez", n=i18n.fmt_num(out["failed"])))
