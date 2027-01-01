"""Accents lost before the archive got here.

Google Takeout writes mail sent in an old 8-bit encoding (Latin-1, common until the 2010s) with
every accented letter already replaced by U+FFFD, the "unknown character" mark: "você" arrives as
"voc�". The letter is not in the file any more, so no decoding brings it back. What is left is the
rest of the word, and an archive full of the same people's intact words: "voc�" can only be "você".

`run` learns the words from intact mail and chats, and fills in each lost letter when one word
clearly fits, by itself or by the words around it ("d�" is "dá" or "dê"). When none does, the mark
stays: a visible gap is better than an invented letter. No model is used here; `accents_ai` asks
one about what is left, only when told to. `contacts ingest` redoes it all from the original files.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter, defaultdict

from . import db, i18n, text_index

LOST = "\ufffd"
# The mark's own bytes read as Latin-1: how databases built before this module kept it.
LOST_AS_LATIN1 = "\u00ef\u00bf\u00bd"
VERSION = 1
SURE = 0.9           # how clearly one word must beat the others that fit
MIN_SEEN = 2         # a word seen once may be a typo, or damaged some other way
MAX_WORD = 30
SMOOTH = 0.5
TOKEN = re.compile(rf"(?:[^\W\d_]|{LOST})+")
HIGH = re.compile("[\u0080-\u00ff\u0152\u0153\u0160\u0161\u0178\u017d\u017e]")   # what an 8-bit encoding could lose
META = "accents:done"


class Words:
    """The archive's intact words, by what they look like with their accents lost."""

    def __init__(self) -> None:
        self.seen: Counter[str] = Counter()
        self.fits: dict[str, list[str]] = {}
        self.before: Counter[tuple[str, str]] = Counter()   # (neighbour, word)
        self.after: Counter[tuple[str, str]] = Counter()

    @classmethod
    def learn(cls, texts) -> Words:
        """`texts` is a list, read twice: first the words, then the neighbours of those that look alike."""
        words = cls()
        for text in texts:
            words.seen.update(w for w in TOKEN.findall(text.lower()) if len(w) < MAX_WORD and LOST not in w)
        fits = defaultdict(list)
        for word, n in words.seen.items():
            if n >= MIN_SEEN and HIGH.search(word):
                fits[HIGH.sub(LOST, word)].append(word)
        words.fits = dict(fits)
        rivals = {w for group in fits.values() if len(group) > 1 for w in group}
        for text in texts:
            if not HIGH.search(text):
                continue
            tokens = TOKEN.findall(text.lower())
            for i, word in enumerate(tokens):
                if word in rivals:
                    words.before[tokens[i - 1] if i else "", word] += 1
                    words.after[tokens[i + 1] if i + 1 < len(tokens) else "", word] += 1
        return words

    def best(self, broken: str, before: str = "", after: str = "") -> str | None:
        """The one word that `broken` (lower case, with marks) must have been, or None."""
        group = self.fits.get(broken)
        if not group:
            return None
        if len(group) == 1:
            return group[0]
        # A neighbour never seen beside any of them (or damaged itself) says nothing.
        sides = [(side, neighbour) for side, neighbour in ((self.before, before), (self.after, after))
                 if any((neighbour, word) in side for word in group)]
        scores = []
        for word in group:
            n = self.seen[word]
            scores.append((math.log(n) + sum(math.log((side[neighbour, word] + SMOOTH) / (n + SMOOTH * 50))
                                             for side, neighbour in sides), word))
        top = max(scores)
        if 1 / sum(math.exp(s - top[0]) for s, _ in scores) < SURE:
            return None
        return top[1]


def _as_written(broken: str, word: str, starts: bool) -> str:
    """`word` with the capitals of `broken`; `starts`: at the start of a sentence or a name."""
    kept = [c for c in broken if c != LOST]
    shout = len(kept) > 1 and all(c.isupper() for c in kept)
    out = []
    for i, (was, now) in enumerate(zip(broken, word, strict=True)):
        if was != LOST:
            out.append(was)
        else:
            out.append(now.upper() if shout or (i == 0 and starts and len(broken) > 1) else now)
    return "".join(out)


def restore(text: str, words: Words, name: bool = False) -> str:
    """`text` with every lost letter that one word clearly explains; the others keep the mark."""
    text = text.replace(LOST_AS_LATIN1, LOST)
    if LOST not in text:
        return text
    tokens = list(TOKEN.finditer(text))
    plain = [m[0].lower() for m in tokens]
    broken = [i for i, word in enumerate(plain) if LOST in word]
    found: dict[int, str] = {}
    for _ in range(3):   # a word filled in helps to tell its neighbours
        news = {}
        for i in broken:
            if i not in found and (word := words.best(
                    plain[i], plain[i - 1] if i else "", plain[i + 1] if i + 1 < len(plain) else "")):
                news[i] = word
        if not news:
            break
        found |= news
        for i, word in news.items():
            plain[i] = word
    out, at = [], 0
    for i in sorted(found):
        m = tokens[i]
        lead = text[max(0, m.start() - 40):m.start()].rstrip(" \t>\"'(*-") if not name else ""
        out += [text[at:m.start()], _as_written(m[0], found[i], name or not lead or lead[-1] in ".!?\n")]
        at = m.end()
    return "".join(out) + text[at:]


COLUMNS = ("subject", "body", "body_new")
_DAMAGED = " OR ".join(f"instr({col}, '{mark}') > 0" for col in COLUMNS for mark in (LOST, LOST_AS_LATIN1))
_DAMAGED_NAME = f"instr(name, '{LOST}') > 0 OR instr(name, '{LOST_AS_LATIN1}') > 0"
LONGEST = 20_000     # learn from mail people write, not from a pasted log


def _count(texts) -> int:
    return sum(text.count(LOST) + text.count(LOST_AS_LATIN1) for text in texts if text)


def _state(con, tables: set[str]) -> str:
    """What the last run saw: the same again means there is nothing new to repair."""
    broken = con.execute(f"SELECT COUNT(*) FROM messages WHERE {_DAMAGED}").fetchone()[0]
    names = con.execute(f"SELECT COUNT(*) FROM message_addresses WHERE {_DAMAGED_NAME}").fetchone()[0]
    chats = con.execute("SELECT MAX(id) FROM chat_messages").fetchone()[0] if "chat_messages" in tables else 0
    newest = con.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    # Only a damaged archive depends on how much there is to learn from.
    return f"{VERSION}:{broken}:{names}" + (f":{(newest or 0) // 5000}:{(chats or 0) // 50_000}" if broken or names else "")


def _mail_mark(con, tables: set[str]) -> str:
    """Cheap to read, and the same while no mail came in and the chats grew little: then the
    archive need not be searched for marks again (seconds on a large one). Empty: cannot tell."""
    if (ingested := db.get_meta(con, "ingested_at")) is None:
        return ""
    newest = con.execute("SELECT MAX(id) FROM messages").fetchone()[0]
    chats = con.execute("SELECT MAX(id) FROM chat_messages").fetchone()[0] if "chat_messages" in tables else 0
    return f"{ingested}:{newest}:{db.get_meta(con, 'body_new_langs')}:{(chats or 0) // 50_000}"


def run(con=None, force: bool = False) -> dict:
    """Repair the archive in place -> {"messages", "names", "lost", "restored"} (counts)."""
    own = con is None
    con = con or db.connect()
    try:
        out = {"messages": 0, "names": 0, "lost": 0, "restored": 0}
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"messages", "message_addresses", "meta"} <= tables:
            return out
        done, _, seen = (db.get_meta(con, META) or "").partition("|")
        mark = _mail_mark(con, tables)
        if not force and mark and seen == mark:
            return out
        if not force and done == _state(con, tables):
            db.set_meta(con, META, f"{done}|{mark}")
            con.commit()
            return out
        mail = con.execute(f"SELECT id, {', '.join(COLUMNS)} FROM messages WHERE {_DAMAGED}").fetchall()
        names = [n for (n,) in con.execute(f"SELECT DISTINCT name FROM message_addresses WHERE {_DAMAGED_NAME}")]
        if mail or names:
            texts = [" ".join(filter(None, r)) for r in con.execute(
                f"SELECT subject, body FROM messages WHERE NOT COALESCE({_DAMAGED}, 0) AND LENGTH(body) < {LONGEST}")]
            texts += [n for (n,) in con.execute("SELECT DISTINCT name FROM message_addresses WHERE name IS NOT NULL")
                      if LOST not in n and LOST_AS_LATIN1 not in n]
            if "chat_messages" in tables:
                texts += [t for (t,) in con.execute("SELECT text FROM chat_messages WHERE text IS NOT NULL") if LOST not in t]
            words = Words.learn(texts)
            del texts
            from . import accents_ai

            known = accents_ai.answers(con)
            changed = []
            for mid, *old in mail:
                new = [accents_ai.put_back(restore(text, words), known) if text else text for text in old]
                out["lost"] += _count(old[:2])
                out["restored"] += _count(old[:2]) - _count(new[:2])
                if new != old:
                    changed.append((*new, mid))
            renamed = [(new, old) for old in names if (new := restore(old, words, name=True)) != old]
            con.executemany(f"UPDATE messages SET {', '.join(f'{col} = ?' for col in COLUMNS)} WHERE id = ?", changed)
            if renamed:  # all in one pass: no index finds an address line by its name
                con.execute("CREATE TEMP TABLE IF NOT EXISTS mended_names (old TEXT PRIMARY KEY, new TEXT) WITHOUT ROWID")
                con.executemany("INSERT OR REPLACE INTO mended_names(new, old) VALUES (?, ?)", renamed)
                con.execute("UPDATE message_addresses SET name = (SELECT new FROM mended_names WHERE old = name)"
                            " WHERE name IN (SELECT old FROM mended_names)")
                con.execute("DROP TABLE mended_names")
            out["messages"], out["names"] = len(changed), len(renamed)
        db.set_meta(con, META, f"{_state(con, tables)}|{mark}")
        con.commit()
        if out["messages"]:
            text_index.sync_if_present(con, chat=False)
        return out
    finally:
        if own:
            con.close()


def report(force: bool = False) -> None:
    """`contacts accents`, and the end of `ingest` and `import`: says something only when it did something."""
    started = time.monotonic()
    out = run(force=force)
    if out["lost"] or out["names"] or force:
        print(i18n.t("Acentos perdidos na exportação: {restored} de {lost} recuperados pelas palavras do próprio arquivo, "
                     "em {messages} mensagens e {names} nomes ({secs}s).",
                     restored=i18n.fmt_num(out["restored"]), lost=i18n.fmt_num(out["lost"]),
                     messages=i18n.fmt_num(out["messages"]), names=i18n.fmt_num(out["names"]),
                     secs=f"{time.monotonic() - started:.0f}"))
