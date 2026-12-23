"""Import old ICQ conversations: the databases of the classic ICQ (99a to 2003a).

ICQ kept each account in two files named after its number, `<uin>.idx` and `<uin>.dat`,
in a folder per version (`2001a`, `2002a`, `2003a`...). Copy those folders, or a zip of
them, into sources/icq/. Every copy found is read and the same message kept in two copies
counts once.

A copy can be someone else's database: a family member's ICQ on the same computer, or a
friend's database brought over to read. Contacts and conversations come only from the
owner's own databases. From anyone else's database only their conversation with the owner
is taken, seen from the other side; their talks with third parties stay out.

The file format, after the notes of the Miranda IM import plugin (ICQ_Db_Specs.txt):
- `.idx`: a 20-byte header, then pages of a 205-byte header and 1000 slots of 20 bytes. A
  slot whose first LONG is -2 is in use; its last LONG is where its entry starts in `.dat`.
- `.dat`: an 8-byte header, then pages of a 205-byte header and 1000 slots of 64 bytes. An
  entry longer than what is left of its page goes on after the next page's header.
- An entry: LONG length of what follows, LONG filing, LONG number, then 16 bytes that say
  what it is (a message, a contact, the owner's own details, ...).
Every number is little-endian; text is the Windows code page of the computer (the rich
text copy of a message names it), and newer messages also keep a UTF-8 copy.
Console output is aggregate numbers only.
"""

from __future__ import annotations

import re
import struct
import time
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import db, i18n
from .i18n import t
from .paths import SOURCES

_TAIL = bytes.fromhex("23A3DBDFB8D1118A6500600871A391")       # shared by the classic entry kinds
SHORT = {0xE0: "message", 0xE4: "me", 0xE5: "contact"}       # first byte of the signature
LONG_MESSAGE = bytes.fromhex("503BC15C5C95D3118DD700104B06462E")
URL_MESSAGE = bytes.fromhex("A0C00C2F5C95D3118DD700104B06462E")
PAGE_HEADER = 205
IDX_PAGE = PAGE_HEADER + 1000 * 20
DAT_PAGE = PAGE_HEADER + 1000 * 64
DAT_START = 8

TEXT, URL, CONTACTS = 1, 4, 19     # message sub types worth keeping; the rest are system notices
FIRST_TS = 846_806_400             # 1996-11-01: ICQ did not exist before
STRAY_DAYS = 365                   # a date this far outside the rest of its database is damage
MATCH_WINDOW = 6 * 3600            # two computers' clocks: the same message, minutes apart
MATCH_MIN = 5                      # messages another database must share with the owner's
MATCH_SHARE = 0.9                  # ... almost all with one person, to say whose it is
_ANSICPG = re.compile(rb"\\ansicpg(\d{3,4})")


@dataclass
class Message:
    uin: int                       # the other person
    ts: int                        # UTC epoch seconds
    from_me: int                   # 1 = written by the database's owner
    kind: str                      # text | contact
    text: str | None


@dataclass
class Database:
    label: str
    account: int                   # the number whose database this is
    email: str | None              # the owner's own address, from "My Details"
    contacts: dict[int, dict] = field(default_factory=dict)
    messages: list[Message] = field(default_factory=list)
    newest: int = 0                # the newest message: a later copy's contact details win


# --- reading one database -----------------------------------------------------


def _slots(idx: bytes) -> list[int]:
    """Where in `.dat` each entry in use starts, page by page."""
    out, page, seen = [], 20, set()
    while 0 <= page and page + PAGE_HEADER <= len(idx) and page not in seen:
        seen.add(page)
        following = struct.unpack_from("<i", idx, page + 0x14)[0]
        for off in range(page + PAGE_HEADER, min(page + IDX_PAGE, len(idx) - 19), 20):
            status, _number, _next, _prev, at = struct.unpack_from("<5i", idx, off)
            if status == -2 and at >= DAT_START:
                out.append(at)
        page = following
    return out


def _entry(dat: bytes, at: int) -> bytes | None:
    """The entry that starts at `at`, with the page headers it runs across cut out."""
    def take(pos: int, n: int) -> bytes:
        out = bytearray()
        while n > 0:
            page = (pos - DAT_START) // DAT_PAGE
            pos = max(pos, DAT_START + page * DAT_PAGE + PAGE_HEADER)
            end = DAT_START + (page + 1) * DAT_PAGE
            chunk = dat[pos:min(end, pos + n)]
            if not chunk:
                break
            out += chunk
            n -= len(chunk)
            pos += len(chunk)
        return bytes(out)

    head = take(at, 4)
    if len(head) < 4:
        return None
    length = struct.unpack("<I", head)[0]
    if not 24 <= length <= len(dat):
        return None    # a small bookkeeping record, or not an entry at all
    entry = take(at, length + 4)
    return entry if len(entry) == length + 4 else None


def _kind(entry: bytes) -> str | None:
    signature = entry[12:28]
    if signature in (LONG_MESSAGE, URL_MESSAGE):
        return "message"
    return SHORT.get(signature[0]) if signature[1:] == _TAIL else None


class _Reader:
    def __init__(self, data: bytes, pos: int = 28):
        self.data, self.pos = data, pos

    def num(self, fmt: str):
        value = struct.unpack_from("<" + fmt, self.data, self.pos)[0]
        self.pos += struct.calcsize("<" + fmt)
        return value

    def raw(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ValueError("past the end of the entry")
        value = self.data[self.pos:self.pos + n]
        self.pos += n
        return value

    def text(self) -> bytes:
        """A WORD length and that many bytes, the closing NUL dropped."""
        return self.raw(self.num("H")).split(b"\0", 1)[0]


def _message(entry: bytes) -> dict:
    r = _Reader(entry)
    r.num("H")                                     # the version that wrote it
    r.num("I")                                     # filing flags
    sub, uin = r.num("H"), r.num("I")
    ansi = r.text()
    r.num("i")                                     # the receiver's status
    sent = r.num("i")
    r.num("H")
    ts = r.num("I")
    rich = utf8 = b""
    if entry[12:28] == LONG_MESSAGE:               # also a rich text and a UTF-8 copy
        try:
            r.raw(19)
            rich, utf8 = r.text(), r.text()
        except (ValueError, struct.error):
            pass
    return {"sub": sub, "uin": uin, "sent": sent, "ts": ts, "ansi": ansi, "rich": rich, "utf8": utf8}


def _property(r: _Reader, props: dict) -> None:
    name = r.text().decode("latin-1")
    kind = r.num("B")
    if kind in (0x64, 0x65):
        value = r.num("B")
    elif kind in (0x66, 0x67):
        value = r.num("h" if kind == 0x67 else "H")
    elif kind in (0x68, 0x69):
        value = r.num("I" if kind == 0x68 else "i")
    elif kind == 0x6B:
        value = r.text()
    elif kind == 0x6D:                             # a list of strings or of property blocks
        n, of = r.num("I"), r.num("B")
        value = []
        for _ in range(n):
            if of == 0x6B:
                value.append(r.text())
            elif of == 0x6E:
                r.num("H")
                block: dict = {}
                for _ in range(r.num("I")):
                    _property(r, block)
                value.append(block)
            else:
                raise ValueError("unknown list")
    elif kind == 0x6F:
        r.raw(r.num("I"))
        return
    else:
        raise ValueError("unknown property type")
    props.setdefault(name, value)


def _details(entry: bytes) -> dict:
    """A contact's (or the owner's) properties. What comes before them depends on the
    version of ICQ that last wrote the entry (sounds in 2000a/b, one more field from
    2002a on), so each layout is tried in turn."""
    error: Exception = ValueError("no layout")
    for sounds, extra in ((False, True), (False, False), (True, False), (True, True)):
        try:
            r = _Reader(entry)
            r.num("H")
            if r.raw(4) != b"RESU":                # 'USER'
                raise ValueError("not a user")
            r.num("I")                             # status on the list
            r.num("I")                             # group
            r.num("H")
            if sounds:
                for _ in range(r.num("I")):
                    r.num("H"), r.num("I"), r.num("I"), r.text()
                r.num("H")
            if extra:
                if r.num("I") != 0:
                    raise ValueError("not this layout")
                r.num("H")
            props: dict = {}
            for _ in range(r.num("I")):
                r.num("H")
                for _ in range(r.num("I")):
                    _property(r, props)
            if not isinstance(props.get("UIN"), int) or props["UIN"] <= 0:
                raise ValueError("no number")
            return props
        except (ValueError, struct.error) as exc:
            error = exc
    raise error


def _decode(raw: bytes, codepage: str) -> str:
    try:
        return raw.decode(codepage)
    except (UnicodeDecodeError, LookupError):
        return raw.decode("cp1252", "replace")


def _clean(text: str) -> str | None:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip() or None


def _email(raw) -> str | None:
    if not isinstance(raw, bytes):
        return None
    value = raw.decode("latin-1").strip().strip("<>").lower()
    local, at, domain = value.partition("@")
    return value if at and local and "." in domain and " " not in value else None


def _without_stray_dates(messages: list[dict]) -> list[dict]:
    """Drop the few messages whose date sits alone, more than a year from all the others: a
    damaged entry lands years away, while a database covers one stretch of someone's life."""
    stamps = sorted(m["ts"] for m in messages)
    if len(stamps) < 20:
        return messages
    runs, start = [], 0
    for i in range(1, len(stamps) + 1):
        if i == len(stamps) or stamps[i] - stamps[i - 1] > STRAY_DAYS * 86400:
            runs.append((stamps[start], stamps[i - 1], i - start))
            start = i
    keep = [(lo, hi) for lo, hi, n in runs if n > 3] or [(stamps[0], stamps[-1])]
    return [m for m in messages if any(lo <= m["ts"] <= hi for lo, hi in keep)]


def read_database(idx: bytes, dat: bytes, label: str = "", account: int = 0, now: int | None = None) -> Database:
    """Everything worth keeping in one `<uin>.idx` + `<uin>.dat` pair. `account` is the
    number in the file name, used when the owner's own details cannot be read."""
    now = int(time.time()) if now is None else now
    me, contacts, raw_messages, pages = None, {}, [], Counter()
    for at in _slots(idx):
        entry = _entry(dat, at)
        kind = entry and _kind(entry)
        try:
            if kind == "message":
                m = _message(entry)
                if m["sub"] in (TEXT, URL, CONTACTS) and m["sent"] in (0, 1) and FIRST_TS <= m["ts"] <= now:
                    raw_messages.append(m)
                    if found := _ANSICPG.search(m["rich"]):
                        pages[found.group(1).decode()] += 1
            elif kind in ("contact", "me"):
                props = _details(entry)
                if kind == "me":
                    me = props
                else:
                    contacts[props["UIN"]] = props
        except (ValueError, struct.error):
            continue                               # a damaged entry; the rest still reads
    codepage = "cp" + pages.most_common(1)[0][0] if pages else "cp1252"
    raw_messages = _without_stray_dates(raw_messages)
    database = Database(label, (me or {}).get("UIN") or account, _email((me or {}).get("PrimaryEmail")))
    for uin, props in contacts.items():
        text = {k: _clean(_decode(v, codepage)) for k, v in props.items() if isinstance(v, bytes)}
        more = [x.get("Email") if isinstance(x, dict) else x for x in props.get("MoreEmails") or ()]
        emails = [e for e in map(_email, [props.get("PrimaryEmail"), *more]) if e]
        database.contacts[uin] = {
            "given": text.get("FirstName"), "family": text.get("LastName"), "nickname": text.get("NickName"),
            "handle": text.get("MyDefinedHandle"), "org": text.get("WorkCompany"),
            "emails": list(dict.fromkeys(emails)), "city": text.get("HomeCity"),
        }
    for m in raw_messages:
        if m["sub"] == CONTACTS:
            kind, text = "contact", None
        else:
            text = None
            if m["utf8"]:
                try:
                    text = m["utf8"].decode("utf-8")
                except UnicodeDecodeError:
                    pass
            if text is None:  # a link is "description<FE>address"
                text = _decode(m["ansi"].replace(b"\xfe", b" ") if m["sub"] == URL else m["ansi"], codepage)
            text = _clean(text)
            kind = "text"
        database.messages.append(Message(m["uin"], m["ts"], m["sent"], kind, text))
    database.newest = max((m.ts for m in database.messages), default=0)
    return database


# --- finding and combining the copies ------------------------------------------


def _pairs(folder: Path) -> list[tuple[str, int, bytes, bytes]]:
    """Every `<number>.idx` with its `.dat`, in folders and in zips: (label, number, idx, dat)."""
    found = []
    for idx_path in sorted(folder.rglob("*.idx")):
        dat_path = idx_path.with_suffix(".dat")
        if idx_path.stem.isdigit() and dat_path.exists() and "__MACOSX" not in idx_path.parts:
            found.append((str(idx_path.relative_to(folder).parent), int(idx_path.stem),
                          idx_path.read_bytes(), dat_path.read_bytes()))
    for zip_path in sorted(folder.rglob("*.zip")):
        with zipfile.ZipFile(zip_path) as z:
            names = set(z.namelist())
            for name in sorted(names):
                stem, _, ext = name.rpartition(".")
                base = stem.rsplit("/", 1)[-1]
                if ext.lower() == "idx" and base.isdigit() and not name.startswith("__MACOSX/") \
                        and (dat := stem + ".dat") in names:
                    found.append((f"{zip_path.name}/{stem}", int(base), z.read(name), z.read(dat)))
    return found


def _owner_emails(con) -> set[str]:
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    out: set[str] = set()
    if "me" in tables:
        from .identity import MINE

        out |= {r[0] for r in con.execute(f"SELECT email FROM me WHERE {MINE}")}
    if {"me_identities", "identities"} <= tables:
        out |= {r[0] for r in con.execute(
            "SELECT i.value FROM me_identities m JOIN identities i ON i.id = m.identity_id AND i.kind = 'email'")}
    if {"people", "person_identities", "identities"} <= tables:
        out |= {r[0] for r in con.execute(
            "SELECT i.value FROM people p JOIN person_identities pi ON pi.person_id = p.id"
            " JOIN identities i ON i.id = pi.identity_id AND i.kind = 'email' WHERE p.is_me = 1")}
    return {e.lower() for e in out if e}


def _owner_uins(con) -> set[int]:
    """ICQ numbers the owner said are theirs ("Isto sou eu")."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'me_identities'").fetchone():
        return set()
    return {int(v) for (v,) in con.execute(
        "SELECT i.value FROM me_identities m JOIN identities i ON i.id = m.identity_id AND i.kind = 'icq'")
        if v.isdigit()}


def whose(databases: list[Database], owner_emails: set[str], owner_uins: set[int]) -> set[int]:
    """The owner's ICQ numbers. A database whose account also shows up as someone it talked
    to was renamed after another person's number and says nothing; of the others, those
    whose own details carry one of the owner's addresses (or a number the owner claimed)
    are the owner's. With no address to go by, the account most copies belong to."""
    honest = [d for d in databases if not any(m.uin == d.account for m in d.messages)]
    mine = set(owner_uins) | {d.account for d in honest if d.email and d.email in owner_emails}
    if not mine and honest:
        counts = Counter(d.account for d in honest)
        volume = Counter()
        for d in honest:
            volume[d.account] += len(d.messages)
        mine = {max(counts, key=lambda a: (counts[a], volume[a]))}
    return mine


def _key(m: Message) -> tuple:
    return (m.uin, m.ts, m.from_me, m.kind, m.text)


def combine(databases: list[Database], mine: set[int]) -> tuple[dict[int, dict], list[Message], Counter]:
    """The owner's contacts (by number) and every message once: from the owner's copies, then
    the conversations with the owner that only someone else's copy kept."""
    counts: Counter = Counter()
    own = [d for d in databases if d.account in mine and not any(m.uin == d.account for m in d.messages)]
    others = [d for d in databases if d not in own]
    counts["seus"], counts["de outras pessoas"] = len(own), len(others)
    contacts: dict[int, dict] = {}
    for d in sorted(own, key=lambda d: d.newest):  # the newest copy's details win
        for uin, details in d.contacts.items():
            if uin not in mine:
                merged = contacts.setdefault(uin, {})
                emails = merged.get("emails", []) + details.get("emails", [])
                merged.update({k: v for k, v in details.items() if v})
                merged["emails"] = list(dict.fromkeys(emails))
    messages: dict[tuple, Message] = {}
    for d in own:
        for m in d.messages:
            if m.uin not in mine:
                messages.setdefault(_key(m), m)
    by_text: defaultdict[tuple, list[Message]] = defaultdict(list)
    for m in messages.values():
        by_text[(m.kind, m.text)].append(m)

    def twin(m: Message, uin: int | None) -> Message | None:
        """The owner's copy of a message another database kept (same text, other direction
        there, close in time), with `uin` the one it must be with when known."""
        return next((o for o in by_text.get((m.kind, m.text), ()) if o.from_me != m.from_me
                     and abs(o.ts - m.ts) <= MATCH_WINDOW and (uin is None or o.uin == uin)), None)

    for d in others:
        with_owner = [m for m in d.messages if m.uin in mine]
        if not with_owner:
            continue
        partner = d.account if d.account not in mine else None
        if partner is None:                        # renamed to the owner's number: whose is it?
            seen = Counter(o.uin for m in with_owner if m.text and (o := twin(m, None)))
            if seen:
                top, n = seen.most_common(1)[0]
                if n >= MATCH_MIN and n >= MATCH_SHARE * sum(seen.values()):
                    partner = top
        if partner is None:
            counts["mensagens de dono desconhecido"] += len(with_owner)
            continue
        for m in with_owner:
            if twin(m, partner) is None:
                flipped = Message(partner, m.ts, 1 - m.from_me, m.kind, m.text)
                if _key(flipped) not in messages:
                    messages[_key(flipped)] = flipped
                    counts["só na cópia de outra pessoa"] += 1
    return contacts, sorted(messages.values(), key=lambda m: (m.uin, m.ts)), counts


# --- writing -------------------------------------------------------------------


def _names(details: dict) -> tuple[str | None, str | None]:
    """(name, nickname) for the card. The name is the fullest one: what the person wrote as
    first and last name, else the name the owner gave them on the list (ICQ shows it in place
    of the nickname) when it has two words or more. The nickname is the owner's name for them
    when it says something else, else the one they chose."""
    full = " ".join(x for x in (details.get("given"), details.get("family")) if x) or None
    handle, nickname = details.get("handle"), details.get("nickname")
    if full and len(full.split()) >= 2:
        name = full
    elif handle and len(handle.split()) >= 2:
        name = handle
    else:
        name = full or handle or nickname
    if handle and handle.lower() != (name or "").lower():
        nickname = handle
    return name, (nickname if nickname and nickname.lower() != (name or "").lower() else None)


def import_icq(con) -> bool | None:
    folder = SOURCES / "icq"
    try:
        pairs = _pairs(folder) if folder.exists() else []
    except (OSError, zipfile.BadZipFile):
        print(t("ICQ: os arquivos não abrem (cópia incompleta?); mantendo o que já foi importado"))
        return None
    if not pairs:
        print(t("ICQ: nenhum banco ({example} com o .dat) em sources/icq/", example=f"<{t('número')}>.idx"))
        return None
    databases = [read_database(idx, dat, label, account) for label, account, idx, dat in pairs]
    mine = whose(databases, _owner_emails(con), _owner_uins(con))
    contacts, messages, counts = combine(databases, mine)
    if not messages and not contacts:
        print(t("ICQ: nenhuma conversa sua nos bancos encontrados; mantendo o que já foi importado"))
        return None

    db.clear_chats(con, "icq")
    db.clear_cards(con, "icq")
    by_uin: defaultdict[int, list[Message]] = defaultdict(list)
    for m in messages:
        by_uin[m.uin].append(m)
    for uin in sorted(set(contacts) | set(by_uin)):
        details = contacts.get(uin, {})
        identities = [("icq", str(uin), "", "")] + [("email", e, "icq", "") for e in details.get("emails", ())]
        name, nickname = _names(details)
        db.add_card(con, "icq", "contacts" if uin in contacts else "chats", identities, name=name,
                    given=details.get("given"), family=details.get("family"), nickname=nickname,
                    org=details.get("org"), city=details.get("city"))
    rows = []
    for uin, chat in by_uin.items():
        partner = db.identity_id(con, "icq", str(uin))
        cur = con.execute("INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('icq', ?, NULL, 0)",
                          (str(uin),))
        con.execute("INSERT INTO chat_members VALUES (?, ?)", (cur.lastrowid, partner))
        rows += [(cur.lastrowid, m.ts, None if m.from_me else partner, m.from_me, m.kind, m.text) for m in chat]
    con.executemany("INSERT INTO chat_messages(thread_id, ts, sender_id, from_me, kind, text) VALUES (?, ?, ?, ?, ?, ?)",
                    rows)
    now = int(time.time())
    db.set_meta(con, "imported_at:icq", now)
    db.record_seen(con, now)
    con.commit()
    from . import sources as _sources, text_index

    if not _sources._IN_IMPORT_ALL:
        text_index.sync_if_present(con, chat=True, email=False)
    mine_n = sum(m.from_me for m in messages)
    print(t(
        "ICQ: {dbs} bancos ({yours} seus, {others} de outras pessoas), "
        "{contacts} contatos ({with_email} com e-mail), "
        "{chats} conversas, {mine} mensagens suas e {received} recebidas.",
        dbs=i18n.fmt_num(len(databases)),
        yours=i18n.fmt_num(counts["seus"]),
        others=i18n.fmt_num(counts["de outras pessoas"]),
        contacts=i18n.fmt_num(len(contacts)),
        with_email=i18n.fmt_num(sum(1 for c in contacts.values() if c.get("emails"))),
        chats=i18n.fmt_num(len(by_uin)),
        mine=i18n.fmt_num(mine_n),
        received=i18n.fmt_num(len(messages) - mine_n),
    ))
    if counts["só na cópia de outra pessoa"]:
        print(t("ICQ: {n} mensagens com você só existiam no banco de outra pessoa.",
                n=i18n.fmt_num(counts["só na cópia de outra pessoa"])))
    if counts["mensagens de dono desconhecido"]:
        print(t(
            "ICQ: aviso: {n} mensagens com você num banco de dono desconhecido ficaram de fora.",
            n=i18n.fmt_num(counts["mensagens de dono desconhecido"]),
        ))
    return True
