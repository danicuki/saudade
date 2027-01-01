"""Your own lists: people you gather yourself ("fizeram Vipassana", "do coral", "padrinhos"),
kept as your word, with suggestions so a group you know by heart is quick to put together.

- A list has a name and, optionally, words that hint at who belongs. A word counts when it was
  said in your conversations with someone (people_query.mentioners: e-mail and one-to-one chats
  either way, what they wrote in a group; accents and case aside) or when it is in the name of
  a circle they are in ("Vipassana BR", "Dhamma Sul"). With no words, the list's name is the
  word.
- Who is in, and who you turned down, is kept by identity (owner_list_members), like every
  word of yours: it survives every rebuild, follows a merge, and a suggestion you turned down
  is not offered again.
- Suggestions come closest first (closeness today or at its peak, whichever is higher): a list
  of friends is made of the people you are close to, and the strangers of a big group, who
  share the subject but not your life, come last.
- An imported address nobody here has waits in its own queue (unmatched): each comes with the
  people whose name fits it, so you find who it belongs to and link it, or set it aside.

Names and addresses: for the owner's eyes only (the local page); nothing here prints them.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import time
from collections import defaultdict

from . import db, kinds, people_query
from .i18n import t

SCHEMA = """
CREATE TABLE IF NOT EXISTS owner_lists (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    words TEXT NOT NULL DEFAULT '[]',   -- JSON: words that hint at who belongs; [] = the name itself
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS owner_list_members (
    list_id INTEGER NOT NULL,
    anchor INTEGER NOT NULL,     -- the person's identity (their smallest when you said it)
    member INTEGER NOT NULL,     -- 1: in the list; 0: not (a suggestion you turned down, or taken out)
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (list_id, anchor)
);
CREATE TABLE IF NOT EXISTS owner_list_addresses (
    list_id INTEGER NOT NULL,
    address TEXT NOT NULL,       -- normalized email address (normalize_address)
    created_at INTEGER NOT NULL,
    raw TEXT,                    -- the address as it was written (written_address), when known
    hint TEXT,                   -- the name its line carried, when there was one
    aside INTEGER NOT NULL DEFAULT 0,   -- 1: nobody you keep here; out of the waiting queue
    PRIMARY KEY (list_id, address)
);
"""
# Columns a table made by an earlier version gains on the first write.
ADDED_COLUMNS = (("raw", "TEXT"), ("hint", "TEXT"), ("aside", "INTEGER NOT NULL DEFAULT 0"))
MAX_NAME = 60
MAX_WORDS = 10
MAX_WORD = 40
SUGGESTIONS = 40        # suggestions sent at a time: the page asks for more as it empties
MAX_CIRCLES_SAID = 3    # circles named in a suggestion's reason
MAX_HINT = 80           # characters kept of the name an imported line carried
UNMATCHED = 10          # addresses without a person sent at a time
MAX_UNMATCHED = 100     # ... and at most, when the page asks for more
MAX_ASIDE = 999         # addresses set aside sent at once (no candidates to work out)
MAX_LOCAL = 64          # letters of an address start read for a name (the longest a mailbox can be)
MAX_NAME_WORDS = 6      # words of a name tried when it is written together
CANDIDATES = 3          # people offered for one address
CANDIDATE_MIN = 45      # a fit weaker than this is not offered
CANDIDATE_LEAD = 15     # ... nor one this far behind the best fit for the address
RARE = 5                # a word of a name is rare when at most this many people carry it
SAME_START = 3          # an address start shared by more people than this says nothing
SAME_START_FIT = 60     # ... and one shared by few is a fair guess, below a name that fits well


def ensure(con) -> None:
    db.ddl(con, SCHEMA)
    have = _address_columns(con)
    for column, declaration in ADDED_COLUMNS:
        if column not in have:
            try:
                con.execute(f"ALTER TABLE owner_list_addresses ADD COLUMN {column} {declaration}")
            except sqlite3.OperationalError:   # another first write added it meanwhile
                if column not in _address_columns(con):
                    raise


def _address_columns(con) -> set[str]:
    return {r[1] for r in con.execute("PRAGMA table_info(owner_list_addresses)")}


def _has(con, table: str) -> bool:
    return bool(con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone())


def clean_name(name) -> str:
    text = " ".join(str(name or "").split())[:MAX_NAME]
    if not text:
        raise ValueError(t("Dê um nome à lista."))
    return text


def clean_words(words) -> list[str]:
    """Words or phrases, from a list or a text separated by commas or new lines; each once
    (accents and case aside), at most MAX_WORDS."""
    if isinstance(words, str):
        words = words.replace("\n", ",").split(",")
    if not isinstance(words, (list, tuple)):
        return []
    out: dict[str, str] = {}
    for word in words:
        text = " ".join(str(word or "").split())[:MAX_WORD]
        key = people_query._plain(text)
        if len(key) >= 2 and key not in out:
            out[key] = text
    return list(out.values())[:MAX_WORDS]


_EMAIL_RE = re.compile(
    r"[a-z0-9_][a-z0-9._%+'=-]*@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.(?:[a-z]{2,}|xn--[a-z0-9-]+)"
)
_EXTRACT_RE = re.compile(
    r"(?:\bmailto:)?" + _EMAIL_RE.pattern,
    re.IGNORECASE,
)


def written_address(raw: str | None) -> str | None:
    """An email address as it was written, tidied (trimmed, lower case, no 'mailto:'), or None
    if it is not one. This is the form an address is sent to and shown in."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().strip("<>\"'").strip()
    if s[:7].lower() == "mailto:":
        s = s[7:].strip()
        if "?" in s:
            s = s.split("?", 1)[0].strip()
    s = s.lower()
    return s if _EMAIL_RE.fullmatch(s) else None


def normalize_address(raw: str | None) -> str | None:
    """Canonical email address for list matching, or None if not an email address.
    Trims, lowercases, drops a leading 'mailto:', and for gmail.com / googlemail.com ignores
    dots and anything after '+' in the local part and folds googlemail.com into gmail.com."""
    s = written_address(raw)
    if s is None:
        return None
    local, domain = s.split("@", 1)
    if domain in ("gmail.com", "googlemail.com"):
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    if not local:
        return None
    return f"{local}@{domain}"


# A column of an exported table that holds a person's name, by its heading (accent-free, lower
# case, words apart): "Name", "First name", "Nome completo", not "Username" or "Company name".
_NAME_HEADING = re.compile(
    r"(?:(?:full|first|last|given|family|display|primeiro|ultimo|segundo) )?(?:name|nome|nombre)(?: completo)?"
    r"|firstname|lastname|fullname|surname|sobrenome|apellidos?|cognome")
# A lone line that is a heading or a title of the file, not somebody's name.
_HEADING_LINE = re.compile(
    r"e ?mails?(?: address(?:es)?)?|address(?:es)?|enderecos?(?: de e ?mail)?|names?|nomes?"
    r"|subscribers?|assinantes|contacts?|contatos?|members?|membros?")
_NAME_TEXT = re.compile(r"[^\W\d_]+(?:[ .'’-]+[^\W\d_]+)*\.?")


def _heading(text: str) -> str:
    return " ".join(re.findall(r"[a-z]+", people_query._plain(text)))


def _fields(line: str, delimiter: str | None = None) -> list[str]:
    """One line of a table as its fields; without a delimiter, the separator it uses most
    (comma, semicolon, tab, bar)."""
    delimiter = delimiter or max(",;\t|", key=line.count)
    try:
        return next(csv.reader([line], delimiter=delimiter), [])
    except csv.Error:
        return line.split(delimiter)


def _name_in(text: str) -> str:
    """The name-like fields of a stretch of text: letters only (no dates or numbers), and
    either two words or a capital letter, so a flag of a table ("free", "active") is no name."""
    kept = []
    for field in _fields(text):
        field = " ".join(field.strip(" <>\"'()[]:").split())
        if 2 <= len(field) <= 60 and _NAME_TEXT.fullmatch(field) and (" " in field or field[0].isupper()):
            kept.append(field)
    return " ".join(kept[:3])[:MAX_HINT].strip()


def _name_of_columns(fields: list[str], columns: list[int]) -> str:
    """The name a row of a table carries in its name columns: each word once ("Name" and
    "First name" say the same), no address, nothing but text."""
    words: dict[str, str] = {}
    for i in columns:
        value = fields[i] if i < len(fields) else ""
        if "@" in value:
            continue
        for word in "".join(c if c.isprintable() else " " for c in value).split():
            words.setdefault(people_query._plain(word), word)
    return " ".join(words.values())[:MAX_HINT].strip()


def _lone_name(line: str) -> str:
    """A line that is one name and nothing else ("Ana Souza"), or ""; never a heading."""
    if not line.strip() or len(_fields(line)) != 1 or _HEADING_LINE.fullmatch(_heading(line)):
        return ""
    return _name_in(line)


def extract_entries(text: str | None) -> list[dict]:
    """Every email address in free text (CSV, one per line, comma-separated) -> [{"address"
    (normalized), "raw" (as written), "hint"}], each address once, in order. The hint is the
    name that came with it: the name columns of a table with headings, "Name <address>", the
    name-like text beside a lone address, or a name alone on the line before it (after it, in
    a text that starts with an address); "" when there is none."""
    if not isinstance(text, str) or "@" not in text:
        return []
    lines = text.splitlines()
    name_columns: list[int] | None = None
    delimiter = None
    first = next((line for line in lines if line.strip()), "")
    if "@" not in first and len(_fields(first)) > 1:   # a table with headings: one separator for every row
        delimiter = max(",;\t|", key=first.count)
        name_columns = [i for i, heading in enumerate(_fields(first, delimiter))
                        if _NAME_HEADING.fullmatch(_heading(heading))]
    names_first = True      # a name alone on a line: over its address, or under it?
    for line in lines if name_columns is None else ():
        if "@" in line:
            if _EXTRACT_RE.fullmatch(line.strip()):    # an address alone comes first: names go under
                names_first = False
                break
        elif _lone_name(line):
            break
    seen: dict[str, dict] = {}
    above = ""              # the line before, when it was a name alone
    waiting: dict | None = None   # the entry before, when its line was an address alone and nameless
    for line in lines:
        found = list(_EXTRACT_RE.finditer(line))
        if not found:
            lone = _lone_name(line) if name_columns is None else ""
            if names_first:
                above = lone
            elif lone and waiting is not None and not waiting["hint"]:
                waiting["hint"] = lone
            waiting = None
            continue
        hints = [""] * len(found)
        if name_columns is not None:
            hints[0] = _name_of_columns(_fields(line, delimiter), name_columns)
        elif len(found) == 1:
            m = found[0]
            hints = [_name_in(line[:m.start()] + " , " + line[m.end():]) or above]
        else:   # several on a line: each one's name is what comes right before it
            start = 0
            for i, m in enumerate(found):
                hints[i] = _name_in(line[start:m.start()])
                start = m.end()
        above, waiting = "", None
        for m, hint in zip(found, hints):
            raw = written_address(m.group(0))
            norm = normalize_address(raw)
            if not norm:
                continue
            entry = seen.setdefault(norm, {"address": norm, "raw": raw, "hint": ""})
            if hint and not entry["hint"]:
                entry["hint"] = hint
            if len(found) == 1 and name_columns is None and not names_first and line.strip() == m.group(0):
                waiting = entry
    return list(seen.values())


def extract_addresses(text: str | None) -> list[str]:
    """Every email address in free text (CSV, one per line, comma-separated), normalized and
    de-duplicated in order."""
    return [entry["address"] for entry in extract_entries(text)]


def _list_addresses(con, list_id: int) -> set[str]:
    if not _has(con, "owner_list_addresses"):
        return set()
    return {r[0] for r in con.execute("SELECT address FROM owner_list_addresses WHERE list_id = ?", (list_id,))}


def _address_rows(con, list_id: int) -> list[dict]:
    """The imported addresses of a list, as written when that is known: [{"address", "written",
    "hint", "aside"}]. Reads a table of an earlier version (without those columns) as it is."""
    if not _has(con, "owner_list_addresses"):
        return []
    have = _address_columns(con)
    columns = ", ".join(c if c in have else f"NULL AS {c}" for c in ("raw", "hint", "aside"))
    return [{"address": address, "written": raw or address, "hint": hint or "", "aside": bool(aside)}
            for address, raw, hint, aside in con.execute(
                f"SELECT address, {columns} FROM owner_list_addresses WHERE list_id = ?", (list_id,))]


def _people_at(con, addrs: set[str]) -> dict[str, set[int]]:
    """{normalized address: ids of the live people who have it}, for those of `addrs` somebody has.
    Reads every email identity once, however many addresses are asked about."""
    if not addrs or not (_has(con, "person_identities") and _has(con, "identities")):
        return {}
    people_join = (f" JOIN people p ON p.id = pi.person_id AND p.is_me = 0 AND {kinds.PERSON_ONLY}"
                   if _has(con, "people") else "")
    wanted = ["lower(trim(i.value)) IN (SELECT value FROM json_each(?))", "lower(trim(i.value)) LIKE 'mailto:%'"]
    if any(a.endswith("@gmail.com") for a in addrs):   # written with dots, a "+tag" or googlemail.com
        wanted += ["lower(trim(i.value)) LIKE '%@gmail.com'", "lower(trim(i.value)) LIKE '%@googlemail.com'"]
    found: dict[str, set[int]] = defaultdict(set)
    for pid, val in con.execute(
            "SELECT pi.person_id, i.value FROM person_identities pi"
            f" JOIN identities i ON i.id = pi.identity_id{people_join}"
            f" WHERE i.kind = 'email' AND ({' OR '.join(wanted)})", (json.dumps(sorted(addrs)),)):
        norm = normalize_address(val)
        if norm in addrs:
            found[norm].add(pid)
    return found


def _match_addresses(con, addrs: set[str]) -> tuple[set[int], set[str]]:
    """(person_ids, matched_addresses) among live people for a set of normalized addresses."""
    found = _people_at(con, addrs)
    return {pid for pids in found.values() for pid in pids}, set(found)


def _rows_of(con, lists: list[tuple]) -> list[dict]:
    """What the screen shows of each (id, name, words, created_at)."""
    addresses = {list_id: _address_rows(con, list_id) for list_id, *_ in lists}
    found = _people_at(con, {r["address"] for rows in addresses.values() for r in rows})
    every = said(con)
    out = []
    for list_id, name, words, created_at in lists:
        rows, explicit = addresses[list_id], every.get(list_id, {})
        by_addr = {pid for r in rows for pid in found.get(r["address"], ())}
        alone = [r for r in rows if r["address"] not in found]
        inside = {pid for pid in by_addr if explicit.get(pid, True)} | {pid for pid, ok in explicit.items() if ok}
        out.append({"id": list_id, "name": name, "words": json.loads(words or "[]"),
                    "n": len(_people_only(con, inside)), "n_out": sum(not v for v in explicit.values()),
                    "n_addresses": len(rows), "n_matched": len(by_addr),
                    "n_unmatched": sum(not r["aside"] for r in alone), "n_aside": sum(r["aside"] for r in alone),
                    "created_at": created_at})
    return out


def exists(con, list_id: int) -> bool:
    return _has(con, "owner_lists") and bool(
        con.execute("SELECT 1 FROM owner_lists WHERE id = ?", (list_id,)).fetchone())


def get(con, list_id: int) -> dict | None:
    if not _has(con, "owner_lists"):   # reads never create the tables: a GET writes nothing
        return None
    row = con.execute("SELECT id, name, words, created_at FROM owner_lists WHERE id = ?", (list_id,)).fetchone()
    return _rows_of(con, [row])[0] if row else None


def listing(con) -> list[dict]:
    """Every list, by name, with how many people are in it."""
    if not _has(con, "owner_lists"):
        return []
    rows = con.execute("SELECT id, name, words, created_at FROM owner_lists").fetchall()
    return sorted(_rows_of(con, rows), key=lambda x: people_query._plain(x["name"]))


def _same_name(con, name: str, but: int | None = None) -> bool:
    key = people_query._plain(name)
    return any(people_query._plain(n) == key for i, n in con.execute("SELECT id, name FROM owner_lists") if i != but)


def create(con, name, words=None) -> dict:
    """A new list -> its row. ValueError when the name is empty or another list has it."""
    ensure(con)
    name = clean_name(name)
    if _same_name(con, name):
        raise ValueError(t("Já existe uma lista com esse nome."))
    now = int(time.time())
    cur = con.execute("INSERT INTO owner_lists(name, words, created_at, updated_at) VALUES (?, ?, ?, ?)",
                      (name, json.dumps(clean_words(words), ensure_ascii=False), now, now))
    con.commit()
    return get(con, cur.lastrowid)


def update(con, list_id: int, name=None, words=None) -> dict | None:
    """A new name and/or new words for a list -> its row; None if there is no such list."""
    ensure(con)
    if get(con, list_id) is None:
        return None
    if name is not None:
        name = clean_name(name)
        if _same_name(con, name, but=list_id):
            raise ValueError(t("Já existe uma lista com esse nome."))
        con.execute("UPDATE owner_lists SET name = ?, updated_at = ? WHERE id = ?", (name, int(time.time()), list_id))
    if words is not None:
        con.execute("UPDATE owner_lists SET words = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(clean_words(words), ensure_ascii=False), int(time.time()), list_id))
    con.commit()
    return get(con, list_id)


def delete(con, list_id: int) -> bool:
    """The list and everything said about it, gone (the owner asked)."""
    ensure(con)
    found = con.execute("DELETE FROM owner_lists WHERE id = ?", (list_id,)).rowcount
    con.execute("DELETE FROM owner_list_members WHERE list_id = ?", (list_id,))
    con.execute("DELETE FROM owner_list_addresses WHERE list_id = ?", (list_id,))
    con.commit()
    return bool(found)


def import_addresses(con, list_id: int, text: str, mode: str = "add") -> dict | None:
    """Pull every email address from `text`, store normalized in `owner_list_addresses`
    (`mode` = 'add' or 'replace') with the address as written and the name its line carried,
    and return counts only. An address already there gains what this text says of it.
    None if no such list."""
    if mode not in ("add", "replace"):
        raise ValueError(t("Modo inválido: use acrescentar ou substituir."))
    ensure(con)
    if con.execute("SELECT 1 FROM owner_lists WHERE id = ?", (list_id,)).fetchone() is None:
        return None
    entries = extract_entries(text)
    addrs = [entry["address"] for entry in entries]
    existing = _list_addresses(con, list_id)
    incoming = set(addrs)
    added = [entry for entry in entries if entry["address"] not in existing]
    already = len(addrs) - len(added)
    now = int(time.time())
    if mode == "replace":
        removed = existing - incoming
        if removed:
            con.execute(
                "DELETE FROM owner_list_addresses WHERE list_id = ? AND address IN (SELECT value FROM json_each(?))",
                (list_id, json.dumps(sorted(removed))),
            )
    if added:
        con.executemany(
            "INSERT INTO owner_list_addresses(list_id, address, created_at, raw, hint) VALUES (?, ?, ?, ?, ?)",
            [(list_id, entry["address"], now, entry["raw"], entry["hint"] or None) for entry in added],
        )
    con.executemany(
        "UPDATE owner_list_addresses SET raw = ?, hint = COALESCE(?, hint) WHERE list_id = ? AND address = ?",
        [(entry["raw"], entry["hint"] or None, list_id, entry["address"])
         for entry in entries if entry["address"] in existing],
    )
    if added or (mode == "replace" and existing != incoming):
        con.execute("UPDATE owner_lists SET updated_at = ? WHERE id = ?", (now, list_id))
    con.commit()
    matched_pids, matched_addrs = _match_addresses(con, incoming)
    found = get(con, list_id)
    return {
        "read": len(addrs),
        "new": len(added),
        "already_there": already,
        "people_matched": len(matched_pids),
        "unmatched": len(addrs) - len(matched_addrs),
        "n_addresses": found["n_addresses"],
        "n_matched": found["n_matched"],
        "n_unmatched": found["n_unmatched"],
        "n_aside": found["n_aside"],
        "n": found["n"],
    }


# ---------------------------------------------------------------- addresses without a person

def _local_key(address: str) -> str:
    """The start of an address as people keep it across providers: letters and digits only,
    without a '+tag' ("ana.souza+news@..." and "anasouza@..." are one)."""
    return re.sub(r"[^a-z0-9]", "", address.split("@", 1)[0].split("+", 1)[0].lower())


def _name_words(name: str | None) -> list[str]:
    from .relations import _tokens
    return _tokens(name or "")


def _spelled(blob: str, words: list[str], used: int = 0) -> bool:
    """Is `blob` exactly two or more of these words written together, in any order?"""
    if not blob:
        return used >= 2
    words = list(dict.fromkeys(words))[:MAX_NAME_WORDS] if not used else words
    return any(blob.startswith(w) and _spelled(blob[len(w):], [x for x in words if x != w], used + 1)
               for w in words)


def _apart(blob: str, a: str, b: str) -> bool:
    """Both words are in `blob` without sharing letters ("ana" inside "mariana" does not count)."""
    at = blob.find(a)
    while at >= 0:
        if b in blob[:at] or b in blob[at + len(a):]:
            return True
        at = blob.find(a, at + 1)
    return False


def _name_fit(parts: list[str], blob: str, words: list[str], rare) -> int:
    """How well a person's name fits the start of an address, 0 to 100. `parts` are the
    stretches of letters of that start ("ana.souza77" -> ana, souza) and `blob` is all of
    them together; `rare(word)` says whether few people carry that word."""
    if not words:
        return 0
    have = set(words)
    best = 0
    if len(parts) >= 2:                                   # ana.souza, souza_ana, a.souza
        whole = {p for p in parts if len(p) >= 2 and p in have}
        initials = [p for p in parts if len(p) == 1 and any(w[0] == p for w in have - whole)]
        if len(whole) >= 2:
            best = 100 if len(whole) + len(initials) >= len(parts) else 90
        elif len(whole) == 1 and initials and len(next(iter(whole))) >= 3:
            best = 70
    if len(blob) >= 5:
        if _spelled(blob, words):                         # anasouza, souzaana
            best = max(best, 95)
        inside = [w for w in have if len(w) >= 3 and w in blob]
        if best < 75 and any(_apart(blob, a, b) for i, a in enumerate(inside) for b in inside[i + 1:]):
            best = 75                                     # anapsouza, ana_souza_rj
        if best < 65 and any(blob == a[0] + b for a in words for b in words if a != b and len(b) >= 4):
            best = 65                                     # asouza
        if best < CANDIDATE_MIN and any(len(w) >= 5 and rare(w) for w in inside):
            best = CANDIDATE_MIN                          # a word few people carry
    return best


def _hint_fit(hint_words: list[str], words: list[str], rare) -> int:
    """How well a person's name fits the name an imported line carried, 0 to 100."""
    if not hint_words or not words:
        return 0
    shared = set(hint_words) & set(words)
    if len(shared) >= 2:
        if set(hint_words) == set(words):
            return 100                                    # the same name, word for word
        whole = shared == set(hint_words) or shared == set(words)   # one name within the other
        return 80 if whole and words[0] in shared else 70
    if len(shared) == 1 and any(len(w) >= 5 and rare(w) for w in shared):
        return CANDIDATE_MIN
    return 0


class _People:
    """The people an address may belong to, indexed once for a page of addresses: the words
    of each name, who carries each word, and who has an address with a given start."""

    def __init__(self, con):
        self.words: dict[int, list[str]] = {}
        self.by_word: dict[str, set[int]] = defaultdict(set)
        self.by_start: dict[str, set[int]] = defaultdict(set)
        self.emails: dict[int, list[str]] = defaultdict(list)
        if not _has(con, "people"):
            return
        for pid, name in con.execute(f"SELECT p.id, p.name FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"):
            self.words[pid] = words = _name_words(name)
            for word in words:
                self.by_word[word].add(pid)
        if _has(con, "person_identities") and _has(con, "identities"):
            for pid, value in con.execute(
                    "SELECT pi.person_id, i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
                    " WHERE i.kind = 'email' ORDER BY i.id"):
                address = written_address(value)
                if address and pid in self.words:
                    self.emails[pid].append(address)
                    key = _local_key(address)
                    if len(key) >= 6:
                        self.by_start[key].add(pid)

    def rare(self, word: str) -> bool:
        return len(self.by_word.get(word, ())) <= RARE

    def candidates(self, written: str, hint: str) -> list[tuple[int, int, str]]:
        """[(person id, fit, why)] for one address, best first and before any tie-break by
        closeness: why is 'file' (the name its line carried), 'name' (the name fits the
        address) or 'address' (another address of theirs starts the same way)."""
        from . import orgs
        from .dossier import _free_mail

        local, domain = written.split("@", 1)
        local = local.split("+", 1)[0]
        parts = re.findall(r"[a-z]+", people_query._plain(local[:MAX_LOCAL]))
        blob = "".join(parts)
        hint_words = _name_words(hint)
        start = _local_key(written)
        same_start = self.by_start.get(start, set()) if len(start) >= 6 else set()
        if len(same_start) > SAME_START or orgs.desk_address(local):   # "contato@", "financeiro@": anybody's
            same_start = set()
        pool: set[int] = set(same_start)
        for word in set(parts) | set(hint_words):
            pool |= self.by_word.get(word, set())
        for i in range(len(blob)):
            for j in range(i + 3, len(blob) + 1):
                pool |= self.by_word.get(blob[i:j], set())
        out = []
        for pid in pool:
            words = self.words[pid]
            fits = (("file", _hint_fit(hint_words, words, self.rare)),
                    ("name", _name_fit(parts, blob, words, self.rare)),
                    ("address", SAME_START_FIT if pid in same_start else 0))
            why, fit = max(fits, key=lambda x: x[1])
            if fit < CANDIDATE_MIN:
                continue
            if hint_words and why == "name" and words[0] == hint_words[0]:
                fit = min(100, fit + 15)               # the line's first name agrees
            if not _free_mail(domain) and any(e.endswith("@" + domain) for e in self.emails.get(pid, ())):
                fit = min(100, fit + 10)               # and they write from the same house
            out.append((pid, fit, why))
        return out


def _holders(con, addresses: list[str]) -> dict[str, dict]:
    """Addresses that already belong to an entry that is no person of a list (the owner, a
    company, a mailing list): {address: {"uid", "name", "me"}}."""
    if not addresses or not all(_has(con, x) for x in ("people", "person_identities", "identities")):
        return {}
    out: dict[str, dict] = {}
    for value, uid, name, is_me in con.execute(
            "SELECT lower(trim(i.value)), p.uid, p.name, p.is_me FROM person_identities pi"
            " JOIN identities i ON i.id = pi.identity_id JOIN people p ON p.id = pi.person_id"
            " WHERE i.kind = 'email' AND lower(trim(i.value)) IN (SELECT value FROM json_each(?))"
            " ORDER BY p.is_me, p.id", (json.dumps(sorted(set(addresses))),)):
        out[value] = {"uid": uid, "name": name or "", "me": bool(is_me)}
    return out


def unmatched(con, list_id: int, aside: bool = False, limit: int = UNMATCHED) -> dict | None:
    """The imported addresses nobody here has, in the order of the alphabet -> {"total",
    "aside", "items": [{"address", "written", "hint", "aside", "holder", "candidates"}]}.
    `total` waits for an answer and `aside` were set aside; `aside=True` lists those instead.
    Each waiting address comes with up to CANDIDATES people it may belong to ({pid, uid, name,
    today, peak, why, email}: best fit first, closest first among equals), and with its `holder` when it
    already belongs to an entry that cannot be in a list. None if there is no such list."""
    if not exists(con, list_id):
        return None
    rows = _address_rows(con, list_id)
    _, matched = _match_addresses(con, {r["address"] for r in rows})
    alone = sorted((r for r in rows if r["address"] not in matched), key=lambda r: r["written"])
    waiting = [r for r in alone if not r["aside"]]
    set_aside = [r for r in alone if r["aside"]]
    items = set_aside[:MAX_ASIDE] if aside else waiting[:max(1, min(int(limit), MAX_UNMATCHED))]
    holders = _holders(con, [r["written"] for r in items] + [r["address"] for r in items])
    people = _People(con) if items and not aside else None
    picked: dict[str, list[tuple[int, int, str]]] = {}
    for r in items:
        r["holder"] = holders.get(r["written"]) or holders.get(r["address"])
        picked[r["address"]] = [] if people is None or r["holder"] else people.candidates(r["written"], r["hint"])
    pool = sorted({pid for found in picked.values() for pid, _, _ in found})
    near = {pid: max(today or 0, peak or 0) for pid, today, peak in con.execute(
        "SELECT person_id, today, peak FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))",
        (json.dumps(pool),))} if pool and _has(con, "closeness") else {}
    chosen = {}
    for r in items:   # best fit first, closest first among equals; a clear best stands alone
        ranked = sorted(picked[r["address"]], key=lambda c: (-c[1], -near.get(c[0], 0), c[0]))
        chosen[r["address"]] = [c for c in ranked if c[1] >= ranked[0][1] - CANDIDATE_LEAD][:CANDIDATES]
    shown = sorted({pid for found in chosen.values() for pid, _, _ in found})
    facts = {pid: (uid, name) for pid, uid, name in con.execute(
        "SELECT id, uid, name FROM people WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(shown),))} if shown else {}
    scores = {pid: (today, peak) for pid, today, peak in con.execute(
        "SELECT person_id, today, peak FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))",
        (json.dumps(shown),))} if shown and _has(con, "closeness") else {}
    for r in items:
        start = _local_key(r["written"])
        r["candidates"] = []
        for pid, _, why in chosen[r["address"]]:
            emails = people.emails.get(pid, [])
            alike = [e for e in emails if _local_key(e) == start] if why == "address" else []
            today, peak = scores.get(pid, (None, None))
            r["candidates"].append({"pid": pid, "uid": facts[pid][0], "name": facts[pid][1] or "", "today": today,
                                    "peak": peak, "why": why, "email": (alike or emails or [""])[0]})
    return {"total": len(waiting), "aside": len(set_aside), "items": items}


def address_row(con, list_id: int, address) -> dict | None:
    """One imported address of a list, by its normalized or written form (_address_rows)."""
    norm = normalize_address(address)
    return next((r for r in _address_rows(con, list_id) if r["address"] == norm), None) if norm else None


def set_aside(con, list_id: int, address, aside: bool) -> dict | None:
    """You say an imported address is nobody you keep here (True), or bring it back to the
    queue (False) -> {"address", "aside", "before"}; None if the list does not have it, or
    when it has a person (there is nothing to set aside)."""
    found = address_row(con, list_id, address)
    if found is None or (aside and _match_addresses(con, {found["address"]})[1]):
        return None
    ensure(con)
    con.execute("UPDATE owner_list_addresses SET aside = ? WHERE list_id = ? AND address = ?",
                (int(bool(aside)), list_id, found["address"]))
    con.commit()
    return {"address": found["address"], "aside": bool(aside), "before": found["aside"]}


def said(con, list_id: int | None = None) -> dict[int, dict[int, bool]]:
    """Your word on who is in which list: list id -> {person id (this build): in?}. When two
    identities of one person (two entries merged) disagree, the latest word wins."""
    out: dict[int, dict[int, bool]] = defaultdict(dict)
    if not (_has(con, "owner_list_members") and _has(con, "person_identities")):
        return out
    where, args = ("WHERE o.list_id = ?", [list_id]) if list_id is not None else ("", [])
    for lid, pid, member in con.execute(
            "SELECT o.list_id, MIN(pi.person_id), o.member FROM owner_list_members o"
            f" JOIN person_identities pi ON pi.identity_id = o.anchor {where}"
            " GROUP BY o.list_id, o.anchor ORDER BY MAX(o.updated_at), o.anchor", args):
        out[lid][pid] = bool(member)
    return out


def members(con, list_id: int) -> dict[int, bool]:
    """{person id: in?} of one list: True for those in it (put in by hand or matched by an
    imported email address), False for those turned down or taken out (your word wins)."""
    by_addr, _ = _match_addresses(con, _list_addresses(con, list_id))
    out = {pid: True for pid in by_addr}
    out.update(said(con, list_id).get(list_id, {}))
    return out


def member_ids(con, list_id: int) -> set[int]:
    return _people_only(con, {pid for pid, inside in members(con, list_id).items() if inside})


def _people_only(con, pids: set[int]) -> set[int]:
    """Without the owner and whoever is not a person."""
    if not pids or not _has(con, "people"):
        return pids
    return {r[0] for r in con.execute(
        f"SELECT p.id FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"
        " AND p.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(pids)),))}


def lists_of(con, pid: int) -> list[dict]:
    """Every list, with this person's place in it (True, False, or None: never said)."""
    if not _has(con, "owner_lists"):
        return []
    names = sorted(con.execute("SELECT id, name FROM owner_lists").fetchall(),
                   key=lambda r: people_query._plain(r[1]))
    own: set[str] = set()
    if names and _has(con, "person_identities") and _people_only(con, {pid}):
        own = {normalize_address(value) for (value,) in con.execute(
            "SELECT i.value FROM person_identities pi JOIN identities i ON i.id = pi.identity_id"
            " WHERE pi.person_id = ? AND i.kind = 'email'", (pid,))} - {None}
    every = said(con)
    return [{"id": list_id, "name": name,
             "member": every.get(list_id, {}).get(pid, True if own & _list_addresses(con, list_id) else None)}
            for list_id, name in names]


def set_member(con, list_id: int, pid: int, member: bool | None) -> dict | None:
    """You say a person is (True) or is not (False) in a list, or take your word back (None).
    Kept by identity; -> {"list_id", "member", "before"} (what it was, for "Desfazer"), or None
    if there is no such list or person."""
    ensure(con)
    if con.execute("SELECT 1 FROM owner_lists WHERE id = ?", (list_id,)).fetchone() is None:
        return None
    own = [r[0] for r in con.execute(
        "SELECT identity_id FROM person_identities WHERE person_id = ? ORDER BY identity_id", (pid,))]
    if not own:
        return None
    before = said(con, list_id).get(list_id, {}).get(pid)
    con.execute("DELETE FROM owner_list_members WHERE list_id = ? AND anchor IN (SELECT value FROM json_each(?))",
                (list_id, json.dumps(own)))
    if member is not None:
        con.execute("INSERT INTO owner_list_members(list_id, anchor, member, updated_at) VALUES (?, ?, ?, ?)",
                    (list_id, own[0], int(bool(member)), int(time.time())))
    con.commit()
    return {"list_id": list_id, "member": member, "before": before}


def _terms(word: str) -> list[str]:
    return people_query.normalize({"mentions": word.split()})["mentions"] or []


def _circles_with(con, terms: list[str]) -> dict[int, list[str]]:
    """{person id: names of the circles they are a member of whose name carries every term}."""
    if not (_has(con, "circles") and _has(con, "circle_members")):
        return {}
    named = {cid: name for cid, name in con.execute("SELECT id, COALESCE(name, auto_name) FROM circles")
             if name and all(term in people_query._plain(name) for term in terms)}
    out: dict[int, list[str]] = defaultdict(list)
    if named:
        for cid, pid in con.execute(
                f"SELECT m.circle_id, p.id FROM circle_members m {people_query.MEMBER_NOW}"
                f" WHERE m.core = 1 AND m.circle_id IN ({','.join('?' * len(named))})", list(named)):
            out[pid].append(named[cid])
    return out


def suggestions(con, list_id: int, limit: int = SUGGESTIONS) -> dict | None:
    """Who may belong to the list, closest first -> {"total", "words", "items": [{pid, uid,
    name, today, peak, mentions, words, circles}]}: people who said one of its words in your
    conversations or are in a circle named by one, minus those you already put in or turned
    down, the owner and whoever is not a person. None if there is no such list."""
    found = get(con, list_id)
    if found is None:
        return None
    words = found["words"] or [found["name"]]
    mentions: dict[int, int] = defaultdict(int)
    said_words: dict[int, list[str]] = defaultdict(list)
    circles: dict[int, list[str]] = defaultdict(list)
    for word in words:
        terms = _terms(word)
        if not terms:
            continue
        for pid, n in people_query.mentioners(con, terms).items():
            mentions[pid] += n
            said_words[pid].append(word)
        for pid, names in _circles_with(con, terms).items():
            circles[pid].extend(n for n in names if n not in circles[pid])
    decided = members(con, list_id)
    candidates = (set(mentions) | set(circles)) - set(decided)
    if not candidates:
        return {"total": 0, "words": words, "items": []}
    rows = con.execute(
        f"SELECT p.id, p.uid, p.name FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"
        " AND p.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(candidates)),)).fetchall()
    near = {pid: (today, peak) for pid, today, peak in con.execute(
        "SELECT person_id, today, peak FROM closeness WHERE person_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(candidates)),))} if _has(con, "closeness") else {}

    def rank(row):
        today, peak = near.get(row[0], (None, None))
        return (-max(today or 0, peak or 0), -mentions.get(row[0], 0), row[0])

    rows.sort(key=rank)
    items = []
    for pid, uid, name in rows[:limit]:
        today, peak = near.get(pid, (None, None))
        items.append({"pid": pid, "uid": uid, "name": name or "", "today": today, "peak": peak,
                      "mentions": mentions.get(pid, 0), "words": said_words.get(pid, []),
                      "circles": circles.get(pid, [])[:MAX_CIRCLES_SAID]})
    return {"total": len(rows), "words": words, "items": items}


SNIPPETS = 12        # messages shown per person, newest first
AROUND = 160         # characters kept on each side of the word


def _locate(text: str, term: str) -> tuple[int, int] | None:
    """Where `term` (accent-free, lower case) is in `text`, as a span of the original text."""
    flat, where = [], []
    for i, ch in enumerate(text):
        for c in people_query._plain(ch):
            flat.append(c)
            where.append(i)
    at = "".join(flat).find(term)
    if at < 0:
        return None
    return where[at], where[at + len(term) - 1] + 1


def _snippet(text: str, terms: list[str]) -> dict | None:
    """The words around the first term found: {"before", "word", "after"} (whole words, one line)."""
    text = " ".join((text or "").split())
    for term in terms:
        span = _locate(text, term)
        if span:
            a, b = span
            start, end = max(0, a - AROUND), min(len(text), b + AROUND)
            if start > 0 and " " in text[start:a]:
                start = text.index(" ", start) + 1
            if end < len(text) and " " in text[b:end]:
                end = text.rindex(" ", b, end)
            return {"before": ("…" if start > 0 else "") + text[start:a], "word": text[a:b],
                    "after": text[b:end] + ("…" if end < len(text) else "")}
    return None


def evidence(con, list_id: int, pid: int, limit: int = SNIPPETS) -> dict | None:
    """The messages behind a suggestion: where this person and the owner said one of the
    list's words, newest first -> {"total", "items": [{ts, channel, mine, group, subject,
    message_id, account, snippet}]}, with only the words around it. None if no such list."""
    found = get(con, list_id)
    if found is None:
        return None
    from .interactions import EMAIL_HITS, chat_pairs

    con.create_function("plain_text", 1, people_query._plain, deterministic=True)
    rows: dict[tuple, dict] = {}
    for word in found["words"] or [found["name"]]:
        terms = _terms(word)
        if not terms:
            continue
        rough = {f"r{i}": "%" + re.sub(r"[aeiouc]", "_", term) + "%" for i, term in enumerate(terms)}
        exact = {f"e{i}": "%" + term + "%" for i, term in enumerate(terms)}

        def where(col: str) -> str:
            return " AND ".join(f"{col} LIKE :r{i} AND plain_text({col}) LIKE :e{i}" for i in range(len(terms)))

        args = {"pid": pid, **rough, **exact}
        if all(_has(con, name) for name in ("messages", "message_addresses", "message_flags")):
            body = "(COALESCE(m.subject, '') || ' ' || COALESCE(m.body_new, ''))"
            for mid, ts, subject, text, mine, msgid, account in con.execute(
                    f"SELECT m.id, m.ts, m.subject, m.body_new, f.from_me, m.message_id, "
                    f"{'m.mbox_file' if _column(con, 'messages', 'mbox_file') else 'NULL'}"
                    f" FROM ({EMAIL_HITS}) h JOIN messages m ON m.id = h.message_id"
                    f" JOIN message_flags f ON f.message_id = m.id WHERE h.person_id = :pid AND {where(body)}", args):
                rows[("email", mid)] = {"ts": ts, "channel": "email", "mine": bool(mine), "group": None,
                                        "subject": subject or "", "message_id": msgid, "account": account,
                                        "snippet": _snippet(f"{subject or ''} — {text or ''}", terms)}
        if _has(con, "chat_messages") and _has(con, "chat_threads"):
            for mid, ts, text, mine, source in con.execute(
                    f"SELECT cm.id, cm.ts, cm.text, cm.from_me, pr.source FROM ({chat_pairs(con, ':pid')}) pr"
                    f" JOIN chat_messages cm ON cm.thread_id = pr.thread_id"
                    f" WHERE pr.person_id = :pid AND {where('cm.text')}", args):
                rows[("chat", mid)] = {"ts": ts, "channel": source, "mine": bool(mine), "group": None,
                                       "subject": "", "message_id": None, "account": None,
                                       "snippet": _snippet(text, terms)}
            for mid, ts, text, source, title in con.execute(
                    "SELECT cm.id, cm.ts, cm.text, t.source, t.title FROM chat_messages cm"
                    " JOIN chat_threads t ON t.id = cm.thread_id AND t.is_group = 1"
                    " JOIN person_identities pi ON pi.identity_id = cm.sender_id"
                    f" WHERE pi.person_id = :pid AND cm.from_me = 0 AND {where('cm.text')}", args):
                rows[("chat", mid)] = {"ts": ts, "channel": source, "mine": False, "group": title or "",
                                       "subject": "", "message_id": None, "account": None,
                                       "snippet": _snippet(text, terms)}
    items = sorted((r for r in rows.values() if r["snippet"]), key=lambda r: -(r["ts"] or 0))
    return {"total": len(items), "items": items[:limit]}


def _column(con, table: str, column: str) -> bool:
    return any(r[1] == column for r in con.execute(f"PRAGMA table_info({table})"))
