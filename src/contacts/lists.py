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

Names and addresses: for the owner's eyes only (the local page); nothing here prints them.
"""

from __future__ import annotations

import json
import re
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
    PRIMARY KEY (list_id, address)
);
"""
MAX_NAME = 60
MAX_WORDS = 10
MAX_WORD = 40
SUGGESTIONS = 40        # suggestions sent at a time: the page asks for more as it empties
MAX_CIRCLES_SAID = 3    # circles named in a suggestion's reason


def ensure(con) -> None:
    db.ddl(con, SCHEMA)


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


def normalize_address(raw: str | None) -> str | None:
    """Canonical email address for list matching, or None if not an email address.
    Trims, lowercases, drops a leading 'mailto:', and for gmail.com / googlemail.com ignores
    dots and anything after '+' in the local part and folds googlemail.com into gmail.com."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().strip("<>\"'").strip()
    if s[:7].lower() == "mailto:":
        s = s[7:].strip()
        if "?" in s:
            s = s.split("?", 1)[0].strip()
    s = s.lower()
    if not _EMAIL_RE.fullmatch(s):
        return None
    local, domain = s.split("@", 1)
    if domain in ("gmail.com", "googlemail.com"):
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    if not local:
        return None
    return f"{local}@{domain}"


def extract_addresses(text: str | None) -> list[str]:
    """Every email address in free text (CSV, one per line, comma-separated), normalized and
    de-duplicated in order."""
    if not isinstance(text, str) or "@" not in text:
        return []
    seen: dict[str, None] = {}
    for m in _EXTRACT_RE.finditer(text):
        norm = normalize_address(m.group(0))
        if norm and norm not in seen:
            seen[norm] = None
    return list(seen)


def _list_addresses(con, list_id: int) -> set[str]:
    if not _has(con, "owner_list_addresses"):
        return set()
    return {r[0] for r in con.execute("SELECT address FROM owner_list_addresses WHERE list_id = ?", (list_id,))}


def _match_addresses(con, addrs: set[str]) -> tuple[set[int], set[str]]:
    """(person_ids, matched_addresses) among live people for a set of normalized addresses."""
    if not addrs or not (_has(con, "person_identities") and _has(con, "identities")):
        return set(), set()
    people_join = (f" JOIN people p ON p.id = pi.person_id AND p.is_me = 0 AND {kinds.PERSON_ONLY}"
                   if _has(con, "people") else "")
    gmail = {a for a in addrs if a.endswith("@gmail.com")}
    other = addrs - gmail
    pids: set[int] = set()
    matched: set[str] = set()
    if other:
        for pid, val in con.execute(
                "SELECT pi.person_id, i.value FROM person_identities pi"
                f" JOIN identities i ON i.id = pi.identity_id{people_join}"
                " WHERE i.kind = 'email' AND (lower(trim(i.value)) IN (SELECT value FROM json_each(?))"
                " OR lower(trim(i.value)) LIKE 'mailto:%')",
                (json.dumps(sorted(other)),)):
            norm = normalize_address(val)
            if norm in other:
                pids.add(pid)
                matched.add(norm)
    if gmail:
        for pid, val in con.execute(
                "SELECT pi.person_id, i.value FROM person_identities pi"
                f" JOIN identities i ON i.id = pi.identity_id{people_join}"
                " WHERE i.kind = 'email' AND (lower(trim(i.value)) LIKE '%@gmail.com'"
                " OR lower(trim(i.value)) LIKE '%@googlemail.com'"
                " OR lower(trim(i.value)) LIKE 'mailto:%')"):
            norm = normalize_address(val)
            if norm in gmail:
                pids.add(pid)
                matched.add(norm)
    return pids, matched


def _row(con, list_id: int, name: str, words: str, created_at: int) -> dict:
    explicit = said(con, list_id).get(list_id, {})
    addrs = _list_addresses(con, list_id)
    by_addr, _ = _match_addresses(con, addrs)
    return {"id": list_id, "name": name, "words": json.loads(words or "[]"),
            "n": len(member_ids(con, list_id)), "n_out": sum(not v for v in explicit.values()),
            "n_addresses": len(addrs), "n_matched": len(by_addr), "created_at": created_at}


def exists(con, list_id: int) -> bool:
    return _has(con, "owner_lists") and bool(
        con.execute("SELECT 1 FROM owner_lists WHERE id = ?", (list_id,)).fetchone())


def get(con, list_id: int) -> dict | None:
    if not _has(con, "owner_lists"):   # reads never create the tables: a GET writes nothing
        return None
    row = con.execute("SELECT id, name, words, created_at FROM owner_lists WHERE id = ?", (list_id,)).fetchone()
    return _row(con, *row) if row else None


def listing(con) -> list[dict]:
    """Every list, by name, with how many people are in it."""
    if not _has(con, "owner_lists"):
        return []
    rows = con.execute("SELECT id, name, words, created_at FROM owner_lists").fetchall()
    return sorted((_row(con, *r) for r in rows), key=lambda x: people_query._plain(x["name"]))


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
    (`mode` = 'add' or 'replace'), and return counts only. None if no such list."""
    if mode not in ("add", "replace"):
        raise ValueError(t("Modo inválido: use acrescentar ou substituir."))
    ensure(con)
    if con.execute("SELECT 1 FROM owner_lists WHERE id = ?", (list_id,)).fetchone() is None:
        return None
    addrs = extract_addresses(text)
    existing = _list_addresses(con, list_id)
    incoming = set(addrs)
    added = [a for a in addrs if a not in existing]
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
            "INSERT INTO owner_list_addresses(list_id, address, created_at) VALUES (?, ?, ?)",
            [(list_id, a, now) for a in added],
        )
    if added or (mode == "replace" and existing != incoming):
        con.execute("UPDATE owner_lists SET updated_at = ? WHERE id = ?", (now, list_id))
    con.commit()
    matched_pids, matched_addrs = _match_addresses(con, incoming)
    all_addrs = _list_addresses(con, list_id)
    all_pids, _ = _match_addresses(con, all_addrs)
    return {
        "read": len(addrs),
        "new": len(added),
        "already_there": already,
        "people_matched": len(matched_pids),
        "unmatched": len(addrs) - len(matched_addrs),
        "n_addresses": len(all_addrs),
        "n_matched": len(all_pids),
        "n": len(member_ids(con, list_id)),
    }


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
    found = {pid for pid, inside in members(con, list_id).items() if inside}
    if found and _has(con, "people"):
        found = {r[0] for r in con.execute(
            f"SELECT p.id FROM people p WHERE p.is_me = 0 AND {kinds.PERSON_ONLY}"
            " AND p.id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(found)),))}
    return found


def lists_of(con, pid: int) -> list[dict]:
    """Every list, with this person's place in it (True, False, or None: never said)."""
    every = said(con)
    return [{"id": x["id"], "name": x["name"],
             "member": True if pid in member_ids(con, x["id"]) else every.get(x["id"], {}).get(pid)}
            for x in listing(con)]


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
                "SELECT circle_id, person_id FROM circle_members WHERE core = 1"
                f" AND circle_id IN ({','.join('?' * len(named))})", list(named)):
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
