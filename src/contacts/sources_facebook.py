"""Import the Facebook "Download your information" export (HTML flavour) into the common format.

The export is a zip of HTML pages (sources/facebook/*.zip), read in place. A large one
comes split in several zips, each holding different files: all the zips of the newest
download are read as one (see find_export), and an import that would replace chats or
friends already imported with none is refused (a part is missing).
Every record is a `<section class="_a6-g">`: an `<h2>` with a person's name or a sentence
("<owner> curtiu o post de <name>"), a `<div class="_a6-p">` body and a
`<footer><div class="_a72d">` date written in the account's language and time zone
("mar 05, 2014 3:04:05 da tarde/noite"); the zone comes from timezone.html.

HTML pages carry no user ids, only display names. So a Facebook person is the identity
("facebook", normalised display name) with one card holding the name as Facebook shows it;
people.py's name matching then links them to the same person in other sources. Two
homonyms on Facebook become one identity: the export gives no way to tell them apart.
Placeholders ("Usuário do Facebook", deleted accounts) are never people.

- Messenger threads (inbox, archived, requests...) become chat threads. A thread is a group
  when its header lists participants or a group invite link; otherwise the partner is the
  page title. The owner, recognised by the profile name, writes the from_me messages.
  Group bookkeeping lines (left the group, changed the photo) are dropped, as for
  WhatsApp; calls are kept as kind 'call' (missed ones as 'other').
- Friends, friend requests, follows, pokes, photo tags and the owner's comments and
  reactions on someone's content become social_events, only when a known sentence
  template names the person. Follows, requests, likes and comments alone make no person
  (pages, brands, strangers in a public thread): they are recorded for someone known
  through friendship, a chat, a tag or a poke. Kinds beyond the common list: unfriend (owner removed them),
  friend_request (in/out), friend_rejected (they asked, the owner declined), unfollow
  (owner hid them from the feed). Event invitations name no inviter and are skipped.
- contacts_uploaded_before_2021 is an address book the owner once uploaded: one card per
  entry with its email. Its "user_id" is a Facebook account number, not a phone.
- owner_facts() gives the owner's own profile (work, education, places, family) as text.

Console output is aggregate numbers only.
"""

from __future__ import annotations

import functools
import json
import posixpath
import re
import time
import unicodedata
import zipfile
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, i18n, voice
from .paths import SOURCES
from .phones import normalize_phone

# --- a minimal DOM over html.parser ---------------------------------------------------

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_BLOCK = {"div", "p", "li", "ul", "ol", "tr", "td", "th", "table", "section", "footer", "header", "h1", "h2", "h3"}


class Node:
    __slots__ = ("tag", "classes", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict | None = None, parent: Node | None = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.classes = set((self.attrs.get("class") or "").split())
        self.children: list[Node | str] = []
        self.parent = parent

    def elements(self) -> list[Node]:
        return [c for c in self.children if isinstance(c, Node)]

    def iter(self):
        yield self
        for c in self.elements():
            yield from c.iter()

    def find_all(self, tag: str | None = None, cls: str | None = None) -> list[Node]:
        return [n for n in self.iter() if (tag is None or n.tag == tag) and (cls is None or cls in n.classes)]

    def child(self, tag: str, cls: str | None = None) -> Node | None:
        return next((c for c in self.elements() if c.tag == tag and (cls is None or cls in c.classes)), None)

    def text(self) -> str:
        """Text content, <br> and block elements as line breaks, whitespace inside lines collapsed."""
        parts = []
        for c in self.children:
            if isinstance(c, str):
                parts.append(c)
            elif c.tag == "br":
                parts.append("\n")
            elif c.tag in _BLOCK:
                parts.append("\n" + c.text() + "\n")
            elif c.tag not in ("script", "style"):
                parts.append(c.text())
        lines = (" ".join(line.split()) for line in "".join(parts).split("\n"))
        return fix_text("\n".join(line for line in lines if line))


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root")
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs), self.cur)
        self.cur.children.append(node)
        if tag not in _VOID:
            self.cur = node

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, dict(attrs), self.cur))

    def handle_endtag(self, tag):
        node = self.cur
        while node is not self.root and node.tag != tag:
            node = node.parent
        if node is not self.root:  # a stray end tag closes nothing
            self.cur = node.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def parse_html(raw: bytes | str) -> Node:
    builder = _Builder()
    builder.feed(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
    builder.close()
    return builder.root


# --- text, names, dates ----------------------------------------------------------------

# UTF-8 bytes read back as Latin-1/CP1252 ("JoÃ£o", "â€™"): Facebook's JSON exports are
# known for it; the HTML ones are checked and repaired the same way.
_MOJIBAKE = re.compile("[ÂÃ][\u0080-¿]|â€")


def _reread(text: str) -> str:
    for codec in ("latin-1", "cp1252"):
        try:
            return text.encode(codec).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return text


def fix_text(text: str) -> str:
    return _reread(text) if _MOJIBAKE.search(text) else text


# The same damage wherever it shows: a letter, a curly quote, an emoji alone.
_META_JSON = re.compile("[\u00c2-\u00df][\u0080-\u00bf]|[\u00e0-\u00ef][\u0080-\u00bf]{2}"
                        "|[\u00f0-\u00f4][\u0080-\u00bf]{3}|â€")


def fix_json_text(text: str | None) -> str:
    """`fix_text` for Meta's JSON files, where every text is damaged ("\\u00f0\\u009f\\u0098\\u0080"
    for an emoji), also the ones without an accented letter that `fix_text` looks for."""
    if not text:
        return ""
    out = fix_text(text)
    return _reread(out) if _META_JSON.search(out) else out


@functools.lru_cache(maxsize=65536)   # asked several times for each message, of few distinct names
def fb_key(name: str) -> str:
    """Display name -> identity value: lowercase, no accents, dots and commas as spaces,
    whitespace collapsed."""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[.,]", " ", s).split())


# Names Facebook shows instead of a person (deleted or unknown accounts, system senders).
PLACEHOLDERS = {fb_key(n) for n in (
    "Usuário do Facebook", "Facebook user", "Facebook User", "Usuário do Instagram", "Instagram user",
    "Usuário do Messenger", "Messenger user", "Conta excluída", "Deleted account", "Foto do grupo",
    "Facebook", "Messenger", "Meta AI", "Participante", "Participant",
)}

_MONTHS = {m: i for i, m in enumerate("jan fev mar abr mai jun jul ago set out nov dez".split(), 1)}
_MONTHS.update({m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)})
_DATE = re.compile(
    r"(?P<mon>[^\W\d_]{3})[^\W\d_]*\.? (?P<d>\d{1,2}),? (?P<y>\d{4}),? (?:às |at )?"
    r"(?P<h>\d{1,2}):(?P<mi>\d\d)(?::(?P<s>\d\d))?\s*(?P<ampm>da manhã|da tarde/noite|am|pm)?",
    re.I,
)


def parse_date(text: str, tz=timezone.utc) -> int | None:
    """'mar 05, 2014 3:04:05 da tarde/noite' (or 'Mar 05, 2014 3:04:05 pm') -> UTC epoch."""
    m = _DATE.search(text or "")
    if not m or m["mon"].lower() not in _MONTHS:
        return None
    hour, ampm = int(m["h"]), (m["ampm"] or "").lower()
    if ampm in ("da manhã", "am") and hour == 12:
        hour = 0
    elif ampm in ("da tarde/noite", "pm") and hour < 12:
        hour += 12
    try:
        local = datetime(int(m["y"]), _MONTHS[m["mon"].lower()], int(m["d"]), hour, int(m["mi"]),
                         int(m["s"] or 0), tzinfo=tz)
    except ValueError:
        return None
    return int(local.timestamp())


def _footer_ts(node: Node | None, tz) -> int | None:
    """Date of the record a node belongs to: the footer of the nearest enclosing section."""
    while node is not None:
        if node.tag == "section":
            footer = node.child("footer")
            if footer is not None:
                return parse_date(footer.text(), tz)
        node = node.parent
    return None


def _labelled(root: Node) -> list[tuple[str, str, Node]]:
    """(label, value, row) for every two-cell table row: <td class=_a6_q>label<td class=_a6_r>value."""
    out = []
    for tr in root.find_all("tr"):
        tds = tr.elements()
        if len(tds) == 2 and "_a6_q" in tds[0].classes:
            out.append((tds[0].text().strip(), tds[1].text().strip(), tr))
    return out


# --- the export ------------------------------------------------------------------------


DOWNLOAD_DAYS = 7  # the parts of one download are fetched within days of each other
PART_OVERLAP = 0.5  # a zip holding this share of files already seen is another download of them


def find_export(folder: Path | None = None) -> list[Path]:
    """The zips of the newest download, newest first; [] when there is none.

    A large export comes split in several zips, each holding different files, all of
    which are needed. An older download left in the folder is not part of it: zips
    fetched more than DOWNLOAD_DAYS before the newest are left out (Export also drops a
    zip that repeats the files of a newer one)."""
    zips = sorted((folder or SOURCES / "facebook").glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not zips:
        return []
    newest = zips[0].stat().st_mtime
    return [p for p in zips if p.stat().st_mtime >= newest - DOWNLOAD_DAYS * 86400]


class Export:
    """The zip(s) of one download, with lookup by path inside the export. Raises
    zipfile.BadZipFile (or OSError) when a zip does not open, as while still downloading."""

    def __init__(self, paths: Path | list[Path]):
        paths = [paths] if isinstance(paths, Path) else list(paths)
        self.path = paths[0]
        self.zips: list[zipfile.ZipFile] = []
        self.skipped = 0  # zips that repeat a newer one's files: another download
        self._where: dict[str, tuple[zipfile.ZipFile, str]] = {}   # path in the export -> (zip, its name there)
        self._by_end: dict[str, str] | None = None
        try:
            for path in paths:  # newest first: a file is read from the newest zip holding it
                z = zipfile.ZipFile(path)
                files = [n for n in z.namelist() if not n.endswith("/")]
                if self.zips and sum(n in self._where for n in files) > PART_OVERLAP * len(files):
                    self.skipped += 1
                    z.close()
                    continue
                self.zips.append(z)
                for name in files:
                    self._where.setdefault(name, (z, name))
            self.names = list(self._where)
            self.tz = self._timezone()
        except BaseException:   # a part that does not open: let go of the others
            self.close()
            raise

    def read_bytes(self, name: str) -> bytes | None:
        hit = self._where.get(name)
        return hit[0].read(hit[1]) if hit is not None else None

    def page(self, name: str) -> Node | None:
        raw = self.read_bytes(name)
        return parse_html(raw) if raw is not None else None

    def read_json(self, name: str):
        raw = self.read_bytes(name)
        return json.loads(raw.decode("utf-8-sig")) if raw is not None else None

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        while self.zips:
            z = self.zips.pop()
            try:
                z.close()
            except OSError:
                pass

    def store_voice_uri(
        self, uri: str | None, page_name: str | None, sources_dir: Path
    ) -> tuple[str, str, str, int] | None:
        """Resolve an audio `uri` (from HTML `<audio src>` or JSON `audio_files`) inside the export's
        zips and keep its file: `(sha256, ext, mime, bytes)`, or None."""
        if not isinstance(uri, str) or not uri.strip() or "\x00" in uri:
            return None
        raw = uri.strip().split("?", 1)[0].split("#", 1)[0].replace("\\", "/")
        if raw.startswith(("http://", "https://", "data:")):
            return None
        ext = voice.ext_for(name=raw)
        if ext is None:
            return None
        norm = posixpath.normpath(raw).lstrip("/")
        if not norm or norm == "." or norm.startswith("../"):
            return None
        candidates = self._voice_places(norm)
        if page_name:
            rel_to_page = posixpath.normpath(posixpath.join(posixpath.dirname(page_name), raw)).lstrip("/")
            if rel_to_page and not rel_to_page.startswith("../"):
                candidates.append(rel_to_page)
        hit = next((self._where[c] for c in candidates if c in self._where), None) or self._voice_elsewhere(norm, candidates)
        if hit is None:
            return None
        z, member = hit
        try:
            info = z.getinfo(member)
        except KeyError:
            return None
        return voice.try_store_member(z, info, ext, sources_dir=sources_dir)

    def _voice_places(self, norm: str) -> list[str]:
        """Where a file the export calls `norm` may be: as said, with or without the activity folder."""
        folder = "your_facebook_activity/"
        return [norm, norm.removeprefix(folder) if norm.startswith(folder) else folder + norm]

    def _voice_elsewhere(self, norm: str, _candidates: list[str]) -> tuple[zipfile.ZipFile, str] | None:
        """The first file whose path ends in `norm`, under any folder."""
        if self._by_end is None:   # every ending of every audio path, made once: an export has many thousands
            self._by_end = {}
            for name in self.names:
                if voice.ext_for(name=name) is not None:
                    at = name.find("/")
                    while at >= 0:
                        self._by_end.setdefault(name[at + 1:], name)
                        at = name.find("/", at + 1)
        name = self._by_end.get(norm)
        return self._where[name] if name is not None else None

    def _timezone(self):
        root = self.page("logged_information/location/timezone.html")
        for _label, value, _row in _labelled(root) if root else []:
            try:
                return ZoneInfo(value)
            except (ValueError, KeyError, OSError):
                continue
        return timezone.utc

    def profile(self) -> dict[str, Node]:
        """profile_information.html rows: label (<th>) -> value cell (<td>)."""
        root = self.page("personal_information/profile_information/profile_information.html")
        rows = {}
        for tr in root.find_all("tr") if root else []:
            th, td = tr.child("th"), tr.child("td")
            if th is not None and td is not None:
                rows.setdefault(th.text().strip(), td)
        return rows

    def owner(self) -> str:
        rows = self.profile()
        cell = rows.get("Nome") or rows.get("Name")
        if cell is not None:
            return cell.text().strip()
        for jname in (
            "personal_information/profile_information/profile_information.json",
            *[n for n in self.names if n.endswith("/personal_information/profile_information/profile_information.json")],
        ):
            data = self.read_json(jname)
            if isinstance(data, dict):
                prof = data.get("profile_v2") or data.get("profile")
                if isinstance(prof, dict):
                    nm = prof.get("name")
                    if isinstance(nm, dict):
                        full = fix_json_text(str(nm.get("full_name") or "")).strip()
                        if full:
                            return full
                    elif isinstance(nm, str) and nm.strip():
                        return fix_json_text(nm).strip()
        return ""


# --- owner's profile ---------------------------------------------------------------------

# Rows of the profile worth telling the model, as Facebook labels them (pt, en).
_FACT_ROWS = (
    ("Cidade atual", "Current city"), ("Cidade natal", "Hometown"),
    ("Locais onde você morou", "Places lived"), ("Local de trabalho", "Work"),
    ("Educação", "Education"), ("Idiomas falados", "Languages"),
    ("Status de relacionamento", "Relationship"), ("Família", "Family members"),
    ("Data de nascimento", "Birthday"),
)
_STAMP = re.compile(r"\s*\([^()]*\d{4}[^()]*\)")  # "(jun 05, 2015 3:04:05 da manhã)": when it was edited


def _fact_lines(cell: Node) -> list[str]:
    items = cell.find_all("li") or [cell]
    out = []
    for item in items:
        if item.find_all("li")[1:]:
            continue  # a list of lists: its own items are listed too
        text = ", ".join(line for line in (_STAMP.sub("", x).strip() for x in item.text().split("\n")) if line)
        if text:
            out.append(text)
    return out


def owner_facts(path: Path | None = None) -> str:
    """The owner's own Facebook profile as plain text lines, for owner.py; '' if absent."""
    paths = [path] if path else find_export()
    if not paths:
        return ""
    try:
        with Export(paths) as export:
            rows = export.profile()
    except (zipfile.BadZipFile, OSError):  # a zip still downloading: no facts rather than no prompt
        return ""
    lines = []
    for labels in _FACT_ROWS:
        label = next((x for x in labels if x in rows), None)
        if label is None:
            continue
        values = _fact_lines(rows[label])
        if len(values) == 1:
            lines.append(f"- {label}: {values[0]}")
        elif values:
            lines.append(f"- {label}:" + "".join(f"\n  - {v}" for v in values))
    return "\n".join(lines)


# --- Messenger ---------------------------------------------------------------------------

_MESSAGE_FILE = re.compile(r"(?:^|/)messages/(?P<thread>[^/]+/[^/]+)/message_(?P<n>\d+)\.html$")
_MESSAGE_JSON_FILE = re.compile(r"(?:^|/)messages/(?P<thread>[^/]+/[^/]+)/message_(?P<n>\d+)\.json$")

# Lines Messenger writes itself, matched whole so that a person writing "ele ligou para
# mim" stays a text message. A call also shows its duration under the line.
_CALL = re.compile(r"^((você|you) (ligou para|called) .{1,80}|.{1,80} (ligou para você|called you)"
                   r"|(a|the) (ligação|chamada|call|video call)( de vídeo)? (terminou|ended))\.?$", re.I)
_MISSED = re.compile(r"^.{1,80} (perdeu (sua|uma) (ligação|chamada)( de vídeo)?( (de|com) .{1,80})?"
                     r"|não atendeu (sua|uma) (ligação|chamada).*|missed (your|a) (video )?call.*)\.?$", re.I)
_SENT = re.compile(r"^.{1,80} (enviou (um|uma) (anexo|link|foto|vídeo|áudio|mensagem de voz|figurinha|gif)|sent an? "
                   r"(attachment|link|photo|video|audio|voice (?:message|clip)|sticker|gif))\.?$", re.I)
_SENT_VOICE = re.compile(
    r"^(?:.{1,80} )?(?:enviou (?:um|uma) (?:áudio|mensagem de voz)|sent an? (?:audio|voice (?:message|clip)))\.?$",
    re.I,
)
_SYSTEM = re.compile(
    r"^.{1,80} (saiu do grupo|left the group|mudou a foto do grupo|alterou a foto do grupo|changed the group photo"
    r"|criou a conversa em grupo|created the group|iniciou esta conversa|started this chat"
    r"|começou uma amizade com .{1,80}|adicionou .{1,200} ao grupo|adicionou você (ao|no) .{1,80}"
    r"|added .{1,200} to the group|removeu .{1,200} do grupo|removed .{1,200} from the group"
    r"|nomeou o grupo .{1,120}|named the group .{1,120})\.?$",
    re.I,
)


def _participants(line: str) -> list[str]:
    """'Participantes: Ana Souza, Beto Lima e Carla' -> the three names."""
    names = line.split(":", 1)[1].strip()
    parts = [p.strip() for p in names.split(", ")]
    if parts and (" e " in parts[-1] or " and " in parts[-1]):
        parts[-1:] = re.split(r" (?:e|and) ", parts[-1], maxsplit=1)
    return [p for p in parts if p]


def _extract_html_voice_uri(body: Node) -> str | None:
    """Return the first voice clip URI from `<audio>` (or `/audio/` link) inside `body`, else `None`."""
    for audio_node in body.find_all("audio"):
        src = (audio_node.attrs.get("src") or "").strip()
        if src and voice.ext_for(name=src) is not None:
            return src
        for source_node in audio_node.find_all("source"):
            ssrc = (source_node.attrs.get("src") or "").strip()
            if ssrc and voice.ext_for(name=ssrc) is not None:
                return ssrc
        for a_node in audio_node.find_all("a"):
            href = (a_node.attrs.get("href") or "").strip()
            if href and voice.ext_for(name=href) is not None:
                return href
    for a_node in body.find_all("a"):
        href = (a_node.attrs.get("href") or "").strip()
        if (
            href
            and not re.match(r"https?://", href)
            and "/audio/" in ("/" + href.replace("\\", "/"))
            and voice.ext_for(name=href) is not None
        ):
            return href
    return None


def _message_with_voice(section: Node) -> tuple[str, str | None, int, str | None] | None:
    """A message section -> `(kind, text, n_att, voice_uri)`; `None` for group bookkeeping lines."""
    body = section.child("div", "_a6-p")
    if body is None:
        return "other", None, 0, None
    top = body.elements()
    parts = top[0].elements() if len(top) == 1 and top[0].tag == "div" else top
    text = parts[1].text().strip() if len(parts) >= 4 else ""
    share = parts[2].text().strip() if len(parts) >= 4 else ""
    media = ("img", "video", "audio")
    n_att = sum(1 for n in body.iter() if n.tag in media)
    n_att += sum(1 for a in body.find_all("a")  # a file sent: a link into the export, not around a picture
                 if not re.match(r"https?://", a.attrs.get("href") or "") and a.parent.tag not in media
                 and not any(x.tag in media for x in a.iter()))
    voice_uri = _extract_html_voice_uri(body)
    duration = any(p.text().startswith(("Duração", "Duration")) for p in parts[3:])
    if text and len(text) < 300:
        if _MISSED.match(text):
            return "other", None, 0, None
        if _CALL.match(text) or duration:
            return "call", None, 0, None
        if _SENT.match(text):
            if voice_uri is not None or (n_att == 0 and _SENT_VOICE.match(text)):
                return "voice", None, max(n_att, 1), voice_uri
            return "media", None, max(n_att, 1), None
        if _SYSTEM.match(text):
            return None
    if text:
        return "text", text, n_att, None
    if voice_uri is not None:
        return "voice", None, max(n_att, 1), voice_uri
    if n_att:
        return "media", None, n_att, None
    if share:  # a shared link with no words of one's own
        return "media", share, 1, None
    return "other", None, 0, None


def _message(section: Node) -> tuple[str, str | None, int] | None:
    """A message section -> (kind, text, n_att); None for group bookkeeping lines."""
    parsed = _message_with_voice(section)
    return parsed[:3] if parsed is not None else None


def json_message_parts(m: dict) -> tuple[str, str | None, bool, str | None, int, bool | None]:
    """What a message of Meta's JSON (Messenger and Instagram write the same) holds: its text, the
    link shared, whether it is audio, the audio's path, how many files, and for a call whether it
    lasted (None when it is not a call)."""
    text = fix_json_text(str(m.get("content") or "")).strip()
    share = m.get("share") if isinstance(m.get("share"), dict) else {}
    share_link = fix_json_text(str(share.get("link") or "")).strip() or None
    audio = m.get("audio_files") if isinstance(m.get("audio_files"), list) else []
    voice_uri = next((a["uri"].strip() for a in audio
                      if isinstance(a, dict) and isinstance(a.get("uri"), str) and a["uri"].strip()), None)
    n_att = sum(len(m[k]) for k in ("photos", "videos", "audio_files", "gifs", "files") if isinstance(m.get(k), list))
    lasted = None
    if m.get("call_duration") is not None:
        try:
            lasted = int(m["call_duration"]) > 0
        except (TypeError, ValueError):
            lasted = False
    return text, share_link, bool(audio), voice_uri, n_att, lasted


def json_thread_head(data: dict, title: str, participants: dict[str, None]) -> str:
    """The title of a thread's JSON page (the one already known wins), its people added to `participants`."""
    for p in data.get("participants") or ():
        if name := fix_json_text(str(p.get("name") if isinstance(p, dict) else p or "")).strip():
            participants.setdefault(name)
    return title or fix_json_text(str(data.get("title") or "")).strip()


def _classify_fb_json_msg(m: dict) -> tuple[str, str | None, int, str | None] | None:
    """Classify a Facebook JSON message (`audio_files: [{"uri": "…/audio/….mp4"}]`)."""
    if m.get("is_unsent"):
        return "deleted", None, 0, None
    text, share_link, audio, voice_uri, n_att, lasted = json_message_parts(m)
    if lasted is not None:
        return ("call" if lasted and not (text and _MISSED.match(text)) else "other"), None, 0, None
    if text and len(text) < 300:
        if _MISSED.match(text):
            return "other", None, 0, None
        if _CALL.match(text):
            return "call", None, 0, None
        if _SYSTEM.match(text):
            return None
        if _SENT.match(text):
            if audio or (n_att == 0 and _SENT_VOICE.match(text)):
                return "voice", None, max(n_att, 1), voice_uri
            return "media", share_link, max(n_att, 1), None
    if text:
        return "text", text, n_att, None
    if m.get("sticker"):
        return "sticker", None, max(n_att, 1), None
    if audio:
        return "voice", None, max(n_att, 1), voice_uri
    if n_att:
        return "media", None, n_att, None
    if share_link:
        return "media", share_link, 1, None
    return "other", None, 0, None


def parse_threads(
    export: Export, owner: str, *, store_voice_dir: Path | None = None
) -> tuple[list[dict], Counter]:
    """Messenger threads: {ext_id, title, is_group, members[names], messages[(ts, sender, from_me, kind, text, n_att)]}."""
    files: dict[str, list[tuple[int, str]]] = {}
    json_files: dict[str, list[tuple[int, str]]] = {}
    for name in export.names:
        if m := _MESSAGE_FILE.search(name):
            files.setdefault(m["thread"], []).append((int(m["n"]), name))
        elif mj := _MESSAGE_JSON_FILE.search(name):
            json_files.setdefault(mj["thread"], []).append((int(mj["n"]), name))
    owner_key = fb_key(owner)

    def person(name: str) -> bool:
        return fb_key(name) not in PLACEHOLDERS and fb_key(name) not in ("", owner_key)

    def voice_of(uri: str | None, page_name: str) -> tuple:
        stored = export.store_voice_uri(uri, page_name, store_voice_dir) if store_voice_dir is not None and uri else None
        return (*stored, None) if stored is not None else (None, None, None, None, None)

    def add_thread(ext_id: str, title: str, listed, is_group: bool, messages: list, voice_media: dict) -> None:
        """Say who is who in a thread read from either format, and keep it."""
        listed = [n for n in listed if person(n)]
        others = list(dict.fromkeys(listed + [m[1] for m in messages if not m[2] and person(m[1])]))
        if is_group or len(listed) > 1:
            is_group, members = True, others
        else:
            partner = title if person(title) else (others[0] if len(others) == 1 else None)
            if partner is None:
                counts["conversas sem pessoa identificável"] += 1
                return
            members = [partner]
            # In a one-to-one chat everyone but the owner is the partner (renamed, deactivated).
            messages = [(ts, None if me else partner, me, kind, text, n) for ts, _s, me, kind, text, n in messages]
            title = ""
        messages = [(ts, s if s is None or person(s) else None, me, kind, text, n)
                    for ts, s, me, kind, text, n in messages]
        threads.append({"ext_id": ext_id, "title": title or None, "is_group": int(is_group),
                        "members": members, "messages": messages, "voice_media": voice_media})

    threads, counts = [], Counter()
    for ext_id, pages in sorted(files.items()):
        title, participants, is_group, sections = "", None, False, []
        for _n, name in sorted(pages):
            root = export.page(name)
            if not title and (h1 := root.find_all("h1")):
                title = h1[0].text().strip()
            for section in root.find_all("section", "_a6-g"):
                h2 = section.child("h2")
                if h2 is None:
                    continue
                if "_a6-i" in h2.classes:
                    sections.append((name, section))
                    continue
                line = h2.text().strip()  # header: participants, invite link, pending status
                if line.startswith(("Participantes:", "Participants:")):
                    participants = _participants(line)
                    is_group = True
                elif line.startswith(("Link de convite do grupo", "Group invite link")):
                    is_group = True
        messages = []
        voice_media: dict[int, tuple] = {}
        for page_name, section in sections:
            sender = section.child("h2").text().strip()
            parsed = _message_with_voice(section)
            if parsed is None:
                counts["avisos de grupo"] += 1
                continue
            kind, text, n_att, v_uri = parsed
            from_me = int(fb_key(sender) == owner_key)
            if kind == "voice":
                voice_media[len(messages)] = voice_of(v_uri, page_name)
            messages.append((_footer_ts(section, export.tz), sender, from_me, kind, text, n_att))
        if title.startswith(("Participantes:", "Participants:")):  # an unnamed thread is titled by its people
            participants = participants or _participants(title)
            title = ""
        add_thread(ext_id, title, participants or [], is_group, messages, voice_media)

    # Optional JSON Messenger threads (`messages/<thread>/message_<n>.json`) when absent in HTML
    for ext_id, pages in sorted(json_files.items()):
        if ext_id in files:
            continue
        title, people, messages, voice_media = "", {}, [], {}
        for _n, page_name in sorted(pages):
            data = export.read_json(page_name)
            if not isinstance(data, dict):
                continue
            title = json_thread_head(data, title, people)
            raw_list = data.get("messages") or ()
            for m_obj in reversed(raw_list) if isinstance(raw_list, list) else ():
                if not isinstance(m_obj, dict):
                    continue
                parsed_j = _classify_fb_json_msg(m_obj)
                if parsed_j is None:
                    counts["avisos de grupo"] += 1
                    continue
                kind, text, n_att, v_uri = parsed_j
                sender = fix_json_text(str(m_obj.get("sender_name") or "")).strip()
                raw_ms = m_obj.get("timestamp_ms")
                ts = int(raw_ms) // 1000 if isinstance(raw_ms, (int, float)) and raw_ms > 0 else None
                if kind == "voice":
                    voice_media[len(messages)] = voice_of(v_uri, page_name)
                messages.append((ts, sender, int(fb_key(sender) == owner_key), kind, text, n_att))
        add_thread(ext_id, title, people, False, messages, voice_media)
    return threads, counts


# --- relationships (social_events) ----------------------------------------------------------

# List pages: one person per <h2>, the date in the footer.
LIST_PAGES = {
    "connections/friends/your_friends.html": ("friend", "mutual"),
    "connections/friends/removed_friends.html": ("unfriend", "out"),
    "connections/friends/sent_friend_requests.html": ("friend_request", "out"),
    "connections/friends/received_friend_requests.html": ("friend_request", "in"),
    "connections/friends/rejected_friend_requests.html": ("friend_rejected", "in"),
    "connections/followers/people_who_followed_you.html": ("follower", "in"),
    "connections/followers/who_you've_followed.html": ("follow", "out"),
}
# Pages of labelled tables where the row "Nome" names the other person.
NAME_ROW_PAGES = {
    "your_facebook_activity/activity_you're_tagged_in/photos_and_videos_you're_tagged_in.html": ("tag", "in"),
    "your_facebook_activity/activity_you're_tagged_in/video_tags.html": ("tag", "in"),
    "preferences/feed/unfollowed_profiles.html": ("unfollow", "out"),
}
ACTIVITY_PAGES = (
    "your_facebook_activity/comments_and_reactions/comments.html",
    "your_facebook_activity/groups/your_comments_in_groups.html",
)
_REACTIONS_PAGE = re.compile(r"(?:^|/)comments_and_reactions/likes_and_reactions(?:_\d+)?\.html$")

_VERB = {"curtiu": "like", "reagiu": "like", "comentou": "comment", "respondeu": "comment",
         "liked": "like", "reacted to": "like", "commented on": "comment", "replied to": "comment"}
_ON_PT = re.compile(
    r"^(?P<verb>curtiu|reagiu|comentou|respondeu)(?: (?:o|a|ao|à|no|na|em))? "
    r"(?:post|publicação|foto|vídeo|link|comentário|álbum|reel|nota|acontecimento|gif|story|status|evento|resposta)"
    r" de (?P<name>.+?)\.?$"
)
_ON_EN = re.compile(
    r"^(?P<verb>liked|reacted to|commented on|replied to) (?P<name>.+?)['’]s? "
    r"(?:post|photo|video|link|comment|album|reel|note|life event|gif|story|status|event)\.?$"
)
_POKE = re.compile(r"^(?P<a>.+?) (?:cutucou|poked) (?P<b>.+?)(?: (?:de volta|back))?\.?$")


def activity_target(sentence: str, owner: str) -> tuple[str, str] | None:
    """'<owner> curtiu o post de Ana Souza' -> ('like', 'Ana Souza'); None when the sentence is
    not the owner acting on a named person's content (own posts, 'um post')."""
    if not owner or not sentence.startswith(owner + " "):
        return None
    rest = sentence[len(owner) + 1:].strip()
    m = _ON_PT.match(rest) or _ON_EN.match(rest)
    return (_VERB[m["verb"]], m["name"].strip()) if m else None


def parse_social(export: Export, owner: str) -> tuple[list[tuple], dict[str, str]]:
    """Social events as (kind, ts, name, direction), and emails a friend entry shows."""
    events, emails = [], {}
    for path, (kind, direction) in LIST_PAGES.items():
        root = export.page(path)
        for section in root.find_all("section", "_a6-g") if root else []:
            h2 = section.child("h2")
            if h2 is None:
                continue
            name = h2.text().strip()
            events.append((kind, _footer_ts(section, export.tz), name, direction))
            extra = section.child("div", "_a6-p")
            if kind == "friend" and extra is not None and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", extra.text().strip()):
                emails[name] = extra.text().strip().lower()
    for path, (kind, direction) in NAME_ROW_PAGES.items():
        root = export.page(path)
        for label, value, row in _labelled(root) if root else []:
            if label.lower() in ("nome", "name") and value:
                events.append((kind, _footer_ts(row, export.tz), value, direction))
    for path in ACTIVITY_PAGES:
        root = export.page(path)
        for h2 in root.find_all("h2") if root else []:
            if target := activity_target(h2.text().strip(), owner):
                events.append((target[0], _footer_ts(h2, export.tz), target[1], "out"))
    for path in (n for n in export.names if _REACTIONS_PAGE.search(n)):
        root = export.page(path)
        for h2 in root.find_all("h2"):
            text = h2.text().strip()
            if target := activity_target(text, owner):
                events.append((target[0], _footer_ts(h2, export.tz), target[1], "out"))
            elif text in ("Dono", "Owner"):  # newer layout: whose content it was, in a "Nome" row
                label = next((d for d in h2.parent.find_all("div", "_a6_q") if d.text().strip() in ("Nome", "Name")), None)
                siblings = label.parent.elements() if label is not None else []
                if label is not None and siblings.index(label) + 1 < len(siblings):
                    name = siblings[siblings.index(label) + 1].text().strip()
                    events.append(("like", _footer_ts(h2, export.tz), name, "out"))
    root = export.page("your_facebook_activity/other_activity/pokes.html")
    for h2 in root.find_all("h2") if root else []:
        if m := _POKE.match(h2.text().strip()):
            a, b = m["a"], m["b"]
            if b in (owner, "você", "you"):
                events.append(("poke", _footer_ts(h2, export.tz), a, "in"))
            elif a in (owner, "Você", "You"):
                events.append(("poke", _footer_ts(h2, export.tz), b, "out"))
    return events, emails


# --- uploaded address book ------------------------------------------------------------------


def parse_uploaded(export: Export, region: str) -> list[tuple[str, list[tuple[str, str, str, str]]]]:
    """contacts_uploaded_before_2021: (name, identities) per entry with an email or phone."""
    from .sources import _email

    root = export.page("personal_information/profile_information/contacts_uploaded_before_2021.html")
    entries = []
    for table in root.find_all("table") if root else []:
        if table.find_all("table")[1:]:
            continue  # only the innermost tables are entries
        fields: dict[str, list[str]] = {}
        for label, value, _row in _labelled(table):
            fields.setdefault(label, []).append(value)
        identities = []
        for raw in fields.get("Ponto de contato", []) + fields.get("Contact point", []):
            if email := _email(raw):
                identities.append(("email", email, "facebook", raw))
            elif phone := normalize_phone(raw, region):
                identities.append(("phone", phone, "facebook", raw))
        if identities:
            name = (fields.get("Nome") or fields.get("Name") or [""])[0]
            entries.append((name, identities))
    return entries


# --- import -----------------------------------------------------------------------------------


# Social events that alone do not make someone a person (see import_facebook).
WEAK_KINDS = {"friend_rejected", "follower", "follow", "unfollow", "friend_request", "like", "comment"}


def import_facebook(con, path: Path | None = None) -> dict | None:
    """Rebuild every 'facebook' row (cards, chats, social events) from the export, in one
    transaction: if anything stops it halfway, the previous import stays whole.
    Everything is parsed first, so the shared database is locked only while writing."""
    from .sources import _region

    paths = [path] if path else find_export()
    if not paths:
        print(i18n.t("Facebook: nenhum zip em sources/facebook/"))
        return None
    try:
        export = Export(paths)
    except (zipfile.BadZipFile, OSError):
        print(i18n.t("Facebook: um zip não abre (download incompleto?); mantendo o que já foi importado"))
        return None
    n_zips = 1 if path else len(list((SOURCES / "facebook").glob("*.zip")))
    if n_zips > 1:
        print(i18n.t(
            "Facebook: {read} zip(s) do download mais recente lidos juntos; "
            "{ignored} de downloads anteriores ignorado(s).",
            read=len(export.zips), ignored=n_zips - len(export.zips),
        ))
    try:
        owner = export.owner()
        if not owner:
            print(i18n.t("Facebook: o zip não tem profile_information.html; sem o seu nome não dá para separar suas mensagens"))
            return None
        owner_key = fb_key(owner)
        threads, counts = parse_threads(export, owner, store_voice_dir=SOURCES)
        events, friend_emails = parse_social(export, owner)
        uploaded = parse_uploaded(export, _region())
    finally:
        export.close()

    # A download split in parts, with a part missing, would otherwise replace the whole
    # previous import with a fraction of it.
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    had_chats = "chat_threads" in tables and con.execute(
        "SELECT 1 FROM chat_threads WHERE source = 'facebook' LIMIT 1").fetchone()
    had_friends = "social_events" in tables and con.execute(
        "SELECT 1 FROM social_events WHERE source = 'facebook' AND kind = 'friend' LIMIT 1").fetchone()
    missing = [what for what, had, has in ((i18n.t("conversas"), had_chats, threads),
                                           (i18n.t("amigos"), had_friends, any(e[0] == "friend" for e in events)))
               if had and not has]
    if missing:
        what_missing = i18n.t("{a} nem {b}", a=missing[0], b=missing[1]) if len(missing) == 2 else missing[0]
        print(i18n.t(
            "Facebook: o export não tem {missing}, que a importação anterior tinha (download "
            "dividido em partes? baixe todas para sources/facebook/); mantendo o que já foi importado",
            missing=what_missing,
        ))
        return None

    db.clear_chats(con, "facebook")
    db.clear_cards(con, "facebook")
    db.clear_social(con, "facebook")

    ids: dict[str, int | None] = {}
    friends_since = {name: ts for kind, ts, name, _d in events if kind == "friend" and ts}

    def identity(name: str) -> int | None:
        """Display name -> identity id, creating the person's card on first sight."""
        name = " ".join(name.split())
        key = fb_key(name)
        if key in ids:
            return ids[key]
        if not key or key in PLACEHOLDERS or key == owner_key:
            ids[key] = None
            return None
        found = [("facebook", key, "", "")]
        if email := friend_emails.get(name):
            found.append(("email", email, "facebook", email))
        since = friends_since.get(name)
        note = f"Amizade no Facebook desde {datetime.fromtimestamp(since, timezone.utc):%Y-%m-%d}" if since else ""
        db.add_card(con, "facebook", export.path.name, found, name=name, note=note)
        ids[key] = db.identity_id(con, "facebook", key)
        return ids[key]

    # Friends first, so a person's card takes the spelling of the friends list. A request
    # the owner turned down, a follower, a profile he followed or unfollowed, the author of
    # something he liked or commented on is mostly a stranger, a page or a brand: it does
    # not make a person (a homonym would then merge by name); it is recorded only for
    # someone who is already there through stronger evidence (friendship, a chat, a tag).
    for kind, _ts, name, _d in sorted(events, key=lambda e: e[0] != "friend"):
        if kind not in WEAK_KINDS:
            identity(name)

    rows, by_year = [], Counter()
    n_groups = n_direct = 0
    for t in threads:
        members = [i for i in (identity(n) for n in t["members"]) if i is not None]
        if not t["is_group"] and not members:
            continue
        cur = con.execute(
            "INSERT INTO chat_threads(source, ext_id, title, is_group) VALUES ('facebook', ?, ?, ?)",
            (t["ext_id"], t["title"], t["is_group"]),
        )
        n_groups += t["is_group"]
        n_direct += not t["is_group"]
        con.executemany("INSERT INTO chat_members VALUES (?, ?)", [(cur.lastrowid, i) for i in dict.fromkeys(members)])
        vmedia_map = t.get("voice_media") or {}
        for msg_idx, (ts, sender, from_me, kind, text, n_att) in enumerate(t["messages"]):
            sender_id = None if from_me or sender is None else identity(sender)
            vmeta = vmedia_map.get(msg_idx) if kind == "voice" else None
            rows.append((cur.lastrowid, ts, sender_id, from_me, kind, text, n_att, 0, vmeta))
            if ts:
                by_year[(datetime.fromtimestamp(ts, timezone.utc).year, from_me)] += 1
    voice.insert_chat_messages_with_media(con, rows)

    social, by_kind = [], Counter()
    for kind, ts, name, direction in events:
        iid = ids.get(fb_key(" ".join(name.split()))) if kind in WEAK_KINDS else identity(name)
        if iid is not None:
            social.append(("facebook", kind, ts, iid, direction))
            by_kind[f"{kind}/{direction}"] += 1
    con.executemany(
        "INSERT INTO social_events(source, kind, ts, identity_id, direction) VALUES (?, ?, ?, ?, ?)", social)

    n_phone = n_email = 0
    for name, found in uploaded:
        db.add_card(con, "facebook", "contacts_uploaded", found, name=name)
        n_phone += any(k == "phone" for k, *_ in found)
        n_email += any(k == "email" for k, *_ in found)
    now = int(time.time())
    db.set_meta(con, "imported_at:facebook", now)
    db.record_seen(con, now)
    con.commit()
    from . import sources as _sources, text_index

    if not _sources._IN_IMPORT_ALL:
        text_index.sync_if_present(con, chat=True, email=False)

    n_people = sum(1 for i in ids.values() if i is not None)
    calls = sum(1 for r in rows if r[4] == "call")
    mine = sum(r[3] for r in rows)
    result = {
        "people": n_people, "direct": n_direct, "groups": n_groups, "mine": mine, "received": len(rows) - mine,
        "calls": calls, "skipped_threads": counts["conversas sem pessoa identificável"],
        "group_notices": counts["avisos de grupo"], "social": dict(by_kind), "by_year": dict(by_year),
        "uploaded": len(uploaded), "uploaded_phone": n_phone, "uploaded_email": n_email,
    }
    _report(con, result)
    return result


def _report(con, r: dict) -> None:
    print(i18n.t(
        "Facebook: {people} pessoas; {direct} conversas individuais e {groups} grupos "
        "({skipped} conversas com conta excluída ou sem ninguém além de você ficaram de fora); "
        "{mine} mensagens suas e {received} recebidas, {calls} ligações; "
        "{notices} avisos de grupo descartados.",
        people=i18n.fmt_num(r["people"]),
        direct=i18n.fmt_num(r["direct"]),
        groups=i18n.fmt_num(r["groups"]),
        skipped=i18n.fmt_num(r["skipped_threads"]),
        mine=i18n.fmt_num(r["mine"]),
        received=i18n.fmt_num(r["received"]),
        calls=i18n.fmt_num(r["calls"]),
        notices=i18n.fmt_num(r["group_notices"]),
    ))
    years = sorted({y for y, _ in r["by_year"]})
    if years:
        print("  " + i18n.t("Mensagens por ano (suas / recebidas):"))
        for y in years:
            print(f"    {y}: {i18n.fmt_num(r['by_year'].get((y, 1), 0)):>6} / {i18n.fmt_num(r['by_year'].get((y, 0), 0)):>6}")
    signals = ", ".join(f"{k} {i18n.fmt_num(v)}" for k, v in sorted(r["social"].items(), key=lambda kv: -kv[1]))
    print("  " + i18n.t("Sinais de relação por tipo/direção: {signals}", signals=signals))
    print("  " + i18n.t(
        "Agenda enviada ao Facebook (até 2021): {uploaded} contatos, "
        "{email} com e-mail, {phone} com telefone.",
        uploaded=i18n.fmt_num(r["uploaded"]),
        email=i18n.fmt_num(r["uploaded_email"]),
        phone=i18n.fmt_num(r["uploaded_phone"]),
    ))
    overlap = name_overlap(con)
    if overlap:
        print("  " + i18n.t(
            "Nomes completos do Facebook que já existem em outra fonte: {any} de {names} "
            "(em fichas de outras fontes: {cards}; como nome em e-mails: {email}).",
            any=i18n.fmt_num(overlap["any"]),
            names=i18n.fmt_num(overlap["names"]),
            cards=i18n.fmt_num(overlap["cards"]),
            email=i18n.fmt_num(overlap["email"]),
        ))


def name_overlap(con) -> dict | None:
    """How many Facebook people (full names) already appear by the same name in other
    sources: an estimate of how many will be linked across sources by name."""
    from .people import name_key

    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    fb = {k for (n,) in con.execute(
        "SELECT name FROM cards WHERE origin = 'facebook' AND source != 'contacts_uploaded'") if (k := name_key(n))}
    if not fb:
        return None
    cards = {name_key(n) for (n,) in con.execute("SELECT DISTINCT name FROM cards WHERE origin != 'facebook'")}
    email = set()
    if "message_addresses" in tables:
        email = {name_key(n) for (n,) in con.execute(
            "SELECT DISTINCT name FROM message_addresses WHERE name IS NOT NULL AND name != ''")}
    return {"names": len(fb), "cards": len(fb & cards), "email": len(fb & email), "any": len(fb & (cards | email))}


# --- command line --------------------------------------------------------------------------------


def register(sub) -> list[str]:
    sub.add_parser("facebook", help="importa o arquivo do Facebook (sources/facebook/*.zip): conversas, "
                                    "amigos, curtidas, comentários e a agenda enviada")
    return ["facebook"]


def run(args) -> None:
    if args.cmd == "facebook":
        from . import text_index

        con = db.connect()
        import_facebook(con)
        text_index.sync(con, chat=True, email=False)
        con.close()
